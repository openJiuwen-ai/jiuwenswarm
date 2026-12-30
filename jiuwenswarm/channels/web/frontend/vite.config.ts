import type { Plugin } from 'vite'
import { defineConfig, searchForWorkspaceRoot } from 'vite'
import react from '@vitejs/plugin-react'
import svgr from 'vite-plugin-svgr'
import { spawn, spawnSync, type ChildProcess } from 'child_process'
import { createHash, randomUUID } from 'node:crypto'
import { createHmac, timingSafeEqual } from 'node:crypto'
import type { IncomingMessage, ServerResponse } from 'http'
import { createInterface } from 'node:readline'
import { pipeline } from 'node:stream/promises'
import path from 'path'
import fs from 'fs'
import os from 'os'

type ConfigWithLogger = { logger?: { error?: (msg: string, opts?: { error?: Error }) => void } }

interface ErrorWithCode {
  code?: string
}

/**
 * 敏感字段键名判断：与后端 jiuwenswarm.common.utils._KV_SENSITIVE_PATTERN +
 * _NAMED_SENSITIVE_KV_PATTERN 的并集语义保持一致。
 *
 * 后端用通用单词边界 ``(?<![A-Za-z0-9])...(?![A-Za-z0-9])``，可正确匹配连字符/
 * 点号等分隔的键名（``my-api-key`` / ``my.token``）。这里采用与之等价的 token 化
 * 方案：将键名按非字母数字切分，若 token 集合命中敏感词即判定为敏感键。该方案
 * 与后端 ``stream_logger._looks_secret`` 思路一致，天然覆盖各种分隔符，且能排除
 * ``context_window_tokens``（``tokens`` 复数 = 计数，非凭证）。
 */
const SECRET_TOKENS = new Set([
  'token', 'password', 'passwd', 'pwd', 'secret', 'apikey', 'authorization',
  'authorisation', 'credential', 'userid',
])
// 显式排除的非凭证键名（含敏感子串但语义非凭证）。
const NON_SENSITIVE_KEY_OVERRIDES = new Set(['context_window_tokens', 'context_window_token'])

function looksSecretKey(keyLower: string): boolean {
  if (!keyLower || NON_SENSITIVE_KEY_OVERRIDES.has(keyLower)) return false
  // 按非字母数字切分（与后端 _looks_secret 一致：_ - . / 等都是分隔符）。
  const tokens = new Set(
    keyLower.split(/[^a-z0-9]+/i).filter((t) => t.length > 0)
  )
  if (tokens.size === 0) return false
  // "tokens" 复数 = 计数字段（tokens_used / total_tokens），非凭证，排除。
  if (tokens.has('tokens')) return false
  if (setIntersect(tokens, SECRET_TOKENS)) return true
  // api_key / api-key → {api, key}；private_key → {private, key}；
  // access_token → {access, token}（token 已覆盖，但显式列出双 token 防漏）；
  // user_id → {user, id}；refresh_token → token 已覆盖。
  if (tokens.has('api') && tokens.has('key')) return true
  if (tokens.has('private') && tokens.has('key')) return true
  if (tokens.has('user') && tokens.has('id')) return true
  return false
}

function setIntersect(a: Set<string>, b: Set<string>): boolean {
  // 用 Array.from 规避 Set 直接迭代在某些 TS target 下的 TS2802。
  for (const x of Array.from(a)) if (b.has(x)) return true
  return false
}

/**
 * 凭证值形态：即便没有敏感键名上下文，值本身是已知前缀的凭证（OpenAI/Bearer/JWT/
 * GitHub/GitLab token）也要脱敏。与后端 _SENSITIVE_PATTERNS 对齐。
 *
 * Bearer 用后行断言只捕获令牌值本体（不含 "Bearer " 前缀），使指纹与后端
 * _BEARER_SENSITIVE_PATTERN 的 group(2)（token 本体）一致，跨端可关联。
 */
const SENSITIVE_VALUE_PATTERNS: { re: RegExp }[] = [
  { re: /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/g }, // JWT
  { re: /\bsk-[A-Za-z0-9]{8,}\b/g },                                 // OpenAI 风格
  { re: /\bghp_[A-Za-z0-9]{20,}\b/g },                               // GitHub PAT
  { re: /\bglpat-[A-Za-z0-9_-]{20,}\b/g },                           // GitLab PAT
  { re: /(?<=\bBearer\s+)[A-Za-z0-9\-._~+/]+=*/gi },                // Authorization Bearer（仅 token 本体）
]

/**
 * 对单个敏感值做带指纹的脱敏：``******(fp:xxxxxxxx)``。
 * 指纹 = SHA256(值) 前 4 字节（8 位 hex），与后端 _fingerprint 算法一致，
 * 同一 key 在前后端两套日志中指纹相同，便于跨端关联排查。不可逆。
 *
 * 若 value 本身已是脱敏产物（``******`` 或 ``******(fp:..)``），原样返回不重算，
 * 与后端 _masked_with_fp 的 _is_already_masked 判断一致——避免对"指纹值"再算
 * 指纹导致跨日志关联失效。
 */
const ALREADY_MASKED_RE = new RegExp(
  '^' + '******'.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '(\\(fp:[0-9a-f]{8}\\))?$'
)

function isAlreadyMasked(value: string): boolean {
  return !!value && ALREADY_MASKED_RE.test(value)
}

function maskWithFp(value: string): string {
  if (!value) return '******'
  if (isAlreadyMasked(value)) return value
  try {
    const fp = createHash('sha256').update(value, 'utf8').digest('hex').slice(0, 8)
    return `******(fp:${fp})`
  } catch {
    return '******'
  }
}

/**
 * 对值做形态脱敏：把值中出现的凭证片段（sk-/Bearer/JWT 等）原地替换为带指纹掩码。
 * 用于无敏感键名但值含凭证的场景（如一段日志文本里夹带 sk-xxx）。
 */
function maskValueShapes(value: string): string {
  let out = value
  for (const { re } of SENSITIVE_VALUE_PATTERNS) {
    out = out.replace(re, (m) => maskWithFp(m))
  }
  return out
}

/**
 * 递归脱敏任意结构（对象/数组/字符串）。键名命中敏感词的值整体替换为 ``******(fp:..)``；
 * 字符串值再做形态脱敏兜底。与后端 SensitiveDataFilter 行为对齐。
 */
function maskSensitive(payload: unknown): unknown {
  if (payload === null || payload === undefined) return payload
  if (Array.isArray(payload)) {
    return payload.map((item) => maskSensitive(item))
  }
  if (typeof payload === 'object') {
    const result: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(payload as Record<string, unknown>)) {
      if (looksSecretKey(k.toLowerCase())) {
        // 敏感键：整体脱敏（保留指纹）。非字符串值先序列化再算指纹，便于关联。
        const strVal = typeof v === 'string' ? v : safeStringify(v)
        result[k] = maskWithFp(strVal)
      } else {
        result[k] = maskSensitive(v)
      }
    }
    return result
  }
  if (typeof payload === 'string') {
    return maskValueShapes(payload)
  }
  return payload
}

function safeStringify(v: unknown): string {
  try {
    return typeof v === 'string' ? v : JSON.stringify(v)
  } catch {
    return String(v)
  }
}


/**
 * file-api 使用的项目根目录，需与后端 get_root_dir() 一致。
 * 优先级：环境变量 > 已存在的用户工作区 ~/.jiuwenswarm > 仓库根。
 */
function resolveProjectRootDir(): string {
  const envRoot = process.env.JIUWENSWARM_ROOT || process.env.JIUWENSWARM_PROJECT_ROOT
  if (envRoot) {
    const resolved = path.resolve(envRoot)
    console.log('[file-api] 使用环境变量根目录:', resolved)
    return resolved
  }
  const home = process.env.USERPROFILE || process.env.HOME || ''
  if (home) {
    // 优先检查多实例环境变量
    const envWorkspace = process.env.JIUWENSWARM_DATA_DIR
    if (envWorkspace) {
      console.log('[file-api] 使用 JIUWENSWARM_DATA_DIR:', path.resolve(envWorkspace))
      return path.resolve(envWorkspace)
    }
    const userWorkspace = path.join(home, '.jiuwenswarm')
    if (fs.existsSync(userWorkspace)) {
      console.log('[file-api] 使用用户工作区:', path.resolve(userWorkspace))
      return path.resolve(userWorkspace)
    }
  }
  const repoRoot = path.resolve(__dirname, '../../../')
  console.log('[file-api] 使用仓库根目录:', repoRoot)
  return repoRoot
}

/** 前端 file-api 契约：agent/... → profile/agent（profile 契约，其余相对数据根） */
function resolveFileApiPath(projectRootDir: string, relPath: string): string {
  const normalized = relPath.replace(/\\/g, '/')
  if (normalized === 'agent' || normalized.startsWith('agent/')) {
    return path.resolve(projectRootDir, 'profile', normalized)
  }
  return path.resolve(projectRootDir, normalized)
}

const FILE_CONTENT_ENCODING_ALIASES: Record<string, string> = {
  utf8: 'utf-8',
  'utf_8': 'utf-8',
  gb2312: 'gb18030',
  gbk: 'gb18030',
  'shift-jis': 'shift_jis',
  sjis: 'shift_jis',
  euc_kr: 'euc-kr',
  latin1: 'iso-8859-1',
}

function normalizeFileContentEncoding(encoding: string): string {
  const key = encoding.trim().toLowerCase()
  return FILE_CONTENT_ENCODING_ALIASES[key] ?? key
}

function decodeFileContent(raw: Buffer, requestedEncoding: string): { content: string; encoding: string } {
  const normalizedEncoding = normalizeFileContentEncoding(requestedEncoding || 'utf-8')
  if (normalizedEncoding !== 'auto') {
    return {
      content: new TextDecoder(normalizedEncoding, { fatal: true }).decode(raw),
      encoding: normalizedEncoding,
    }
  }

  const candidates = ['utf-8', 'gb18030', 'big5', 'shift_jis', 'euc-kr', 'iso-8859-1']
  for (const candidate of candidates) {
    try {
      return {
        content: new TextDecoder(candidate, { fatal: true }).decode(raw),
        encoding: candidate,
      }
    } catch {
      /* try next encoding */
    }
  }
  throw new Error('Unable to decode file with any known encoding')
}

const DOWNLOAD_CONTENT_TYPES: Record<string, string> = {
  '.md': 'text/markdown; charset=utf-8',
  '.markdown': 'text/markdown; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.jsonl': 'application/x-ndjson; charset=utf-8',
  '.csv': 'text/csv; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.htm': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.ts': 'text/plain; charset=utf-8',
  '.tsx': 'text/plain; charset=utf-8',
  '.py': 'text/plain; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
  '.svg': 'image/svg+xml',
  '.bmp': 'image/bmp',
  '.avif': 'image/avif',
  '.pdf': 'application/pdf',
  '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}

function downloadContentType(filePath: string): string {
  return DOWNLOAD_CONTENT_TYPES[path.extname(filePath).toLowerCase()] || 'application/octet-stream'
}

// Parse one HTTP byte range without accepting multipart ranges; mirrors the
// gateway ``_parse_single_byte_range`` semantics for the dev middleware.
function parseSingleByteRange(rangeHeader: string, fileSize: number): [number, number] | null {
  if (fileSize <= 0 || !rangeHeader.startsWith('bytes=') || rangeHeader.includes(',')) return null
  const value = rangeHeader.slice('bytes='.length)
  const dash = value.indexOf('-')
  if (dash < 0) return null
  const startText = value.slice(0, dash)
  const endText = value.slice(dash + 1)
  if (!startText) {
    if (!/^\d+$/.test(endText) || Number(endText) <= 0) return null
    return [Math.max(0, fileSize - Number(endText)), fileSize - 1]
  }
  if (!/^\d+$/.test(startText) || (endText && !/^\d+$/.test(endText))) return null
  const start = Number(startText)
  if (start >= fileSize) return null
  const end = endText ? Math.min(Number(endText), fileSize - 1) : fileSize - 1
  return end >= start ? [start, end] : null
}

function handleFileStreamError(res: ServerResponse, error: NodeJS.ErrnoException): void {
  if (res.headersSent) {
    res.destroy(error)
    return
  }

  res.statusCode = error.code === 'EACCES' || error.code === 'EPERM' ? 403 : 500
  res.removeHeader('content-length')
  res.removeHeader('content-disposition')
  res.removeHeader('accept-ranges')
  res.removeHeader('content-range')
  res.setHeader('content-type', 'application/json; charset=utf-8')
  res.end(JSON.stringify({
    error: res.statusCode === 403 ? 'file_access_denied' : 'file_read_failed',
  }))
}

/** 从 multipart/form-data 请求体中取出 file 字段；找不到时返回 null。 */
function readMultipartFileField(
  body: Buffer,
  contentType: string,
): { buffer: Buffer; filename: string } | null {
  const boundaryMatch = contentType.match(/boundary=(?:"([^"]+)"|([^;]+))/)
  if (!boundaryMatch) return null
  const boundary = boundaryMatch[1] || boundaryMatch[2]
  const boundaryBuf = Buffer.from(`--${boundary}`)
  let start = body.indexOf(boundaryBuf)
  if (start === -1) return null
  start += boundaryBuf.length

  while (start < body.length) {
    const nextBoundary = body.indexOf(boundaryBuf, start)
    if (nextBoundary === -1) break
    const part = body.slice(start, nextBoundary)
    start = nextBoundary + boundaryBuf.length
    const headerEnd = part.indexOf('\r\n\r\n')
    if (headerEnd === -1) continue
    const header = part.slice(0, headerEnd).toString('utf-8')
    const nameMatch = header.match(/name="([^"]+)"/)
    if (!nameMatch || nameMatch[1] !== 'file') continue
    const filenameMatch = header.match(/filename="([^"]+)"/)
    return {
      buffer: part.slice(headerEnd + 4, part.length - 2),
      filename: filenameMatch ? filenameMatch[1] : 'upload.bin',
    }
  }
  return null
}

function resolveFileDownloadSecret(): string | null {
  const envSecret = process.env.JIUWENSWARM_FILE_DOWNLOAD_SECRET
  if (envSecret && envSecret.length >= 32) return envSecret

  const workspace = process.env.JIUWENSWARM_WORKSPACE || process.env.JIUWENSWARM_DATA_DIR || path.join(process.env.HOME || process.env.USERPROFILE || '', '.jiuwenswarm')
  const secretPath = path.join(workspace, 'config', '.file_download_secret')
  try {
    const secret = fs.readFileSync(secretPath, 'utf8').trim()
    return secret.length >= 32 && !secret.startsWith('sg://') ? secret : null
  } catch {
    return null
  }
}

function validateFileDownloadToken(token: string): { path: string } | null {
  const parts = token.split('.')
  if (parts.length !== 2) return null
  const [payloadBase64, signature] = parts

  const secret = resolveFileDownloadSecret()
  if (!secret) return null
  const expected = createHmac('sha256', secret).update(payloadBase64).digest('hex')
  const actual = Buffer.from(signature, 'hex')
  const expectedBuffer = Buffer.from(expected, 'hex')
  if (actual.length !== expectedBuffer.length || !timingSafeEqual(actual, expectedBuffer)) return null

  try {
    const payload = JSON.parse(Buffer.from(payloadBase64, 'base64url').toString('utf8')) as Record<string, unknown>
    // 普通 file download token：携带 path 字段
    if (typeof payload.path === 'string' && payload.path && typeof payload.sid === 'string') {
      return { path: payload.path }
    }
    // skill_content_image token：携带 name + relative_path，需解析为绝对路径
    if (String(payload.purpose || '').trim() === 'skill_content_image') {
      const name = String(payload.name || '').trim()
      const relativePath = String(payload.relative_path || '').trim()
      if (!name || !relativePath) return null
      const rootDir = resolveProjectRootDir()
      const skillDir = path.resolve(rootDir, 'profile', 'agent', 'workspace', 'skills', name)
      const fullPath = path.resolve(skillDir, relativePath)
      // 安全检查：确保路径在 skills 目录下
      const skillsRoot = path.resolve(rootDir, 'profile', 'agent', 'workspace', 'skills')
      const rel = path.relative(skillsRoot, fullPath)
      if (rel.startsWith('..') || path.isAbsolute(rel)) return null
      return { path: fullPath }
    }
    return null
  } catch {
    return null
  }
}

/** WS proxy 中常见的、可安全忽略的 socket 错误码（跨平台） */
const WS_PROXY_IGNORABLE_CODES = new Set([
  'EPIPE',          // 对端已关闭
  'ECONNRESET',     // 连接被重置
  'ECONNABORTED',   // 连接被中止 (Windows 常见)
  'ECONNREFUSED',   // 后端未启动 / 端口不可达
  'ERR_STREAM_WRITE_AFTER_END',
])

/** 过滤 Vite 内置的 ws proxy socket 报错，避免控制台刷屏 */
function suppressWsProxySocketErrors(): Plugin {
  return {
    name: 'suppress-ws-proxy-socket-errors',
    config(config) {
      const logger = (config as ConfigWithLogger).logger
      if (!logger?.error) return
      const orig = logger.error.bind(logger)
      logger.error = (msg: string, opts?: unknown) => {
        if (typeof msg === 'string' && msg.includes('ws proxy socket error')) {
          const code = (opts as { error?: ErrorWithCode } | undefined)?.error?.code
          if (code && WS_PROXY_IGNORABLE_CODES.has(code)) return
        }
        orig(msg, opts as { error?: Error } | undefined)
      }
    },
  }
}

/** 在 dev 模式下将前端上报的 /ws req/res/event 记录到本地文件 */
function devWsTrafficLogger(): Plugin {
  return {
    name: 'dev-ws-traffic-logger',
    configureServer(server) {
      const projectRootDir = resolveProjectRootDir()
      const logDir = path.resolve(projectRootDir, 'profile', 'agent', '.logs')
      const logFile = path.resolve(logDir, 'ws-dev.log')
      fs.mkdirSync(logDir, { recursive: true })
      // 每次前端 dev 服务启动时清空日志，避免历史数据干扰排查。
      fs.writeFileSync(logFile, '', 'utf8')

      server.middlewares.use('/__dev/ws-log', (req, res) => {
        if (req.method === 'GET') {
          const url = new URL(req.url || '/__dev/ws-log', 'http://localhost')
          const limitRaw = Number(url.searchParams.get('limit') || '300')
          const limit = Number.isFinite(limitRaw) ? Math.max(1, Math.min(2000, Math.floor(limitRaw))) : 300
          fs.readFile(logFile, 'utf8', (error, content) => {
            if (error) {
              const code = (error as NodeJS.ErrnoException).code
              if (code === 'ENOENT') {
                res.statusCode = 200
                res.setHeader('content-type', 'application/json; charset=utf-8')
                res.end(JSON.stringify({ ok: true, entries: [], count: 0 }))
                return
              }
              server.config.logger.error(`[dev-ws-logger] read failed: ${error.message}`)
              res.statusCode = 500
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ ok: false, error: 'read_failed' }))
              return
            }
            const lines = content
              .split('\n')
              .map((line) => line.trim())
              .filter(Boolean)
              .slice(-limit)
            const entries = lines.map((line) => {
              try {
                return JSON.parse(line)
              } catch {
                return line
              }
            })
            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ ok: true, entries, count: entries.length }))
          })
          return
        }

        if (req.method !== 'POST') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ ok: false, error: 'method_not_allowed' }))
          return
        }

        let raw = ''
        req.on('data', (chunk) => {
          raw += chunk.toString()
        })
        req.on('end', () => {
          const now = new Date().toISOString()
          let payload: unknown = raw
          if (raw) {
            try {
              payload = JSON.parse(raw)
            } catch {
              payload = raw
            }
          }
          // 写盘前脱敏：前端会把 config.get/config.validate_model 等报文（含
          // api_key/token/secret）原样上报给 vite dev server，vite 再 appendFile
          // 写进 ws-dev.log。此处对 payload 递归脱敏，避免 api_key 明文落盘。
          // 与后端 SensitiveDataFilter 行为/指纹算法一致，便于跨端关联排查。
          const maskedPayload = maskSensitive(payload)
          const line = `${JSON.stringify({ ts: now, payload: maskedPayload })}\n`
          fs.appendFile(logFile, line, (error) => {
            if (error) {
              server.config.logger.error(`[dev-ws-logger] write failed: ${error.message}`)
              res.statusCode = 500
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ ok: false, error: 'write_failed' }))
              return
            }
            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ ok: true }))
          })
        })
      })
    },
  }
}

const DESIGNER_UPLOAD_MAX_BYTES = 32 * 1024 * 1024
const DESIGNER_VIDEO_UPLOAD_MAX_BYTES = 1024 * 1024 * 1024
const DESIGNER_UPLOAD_REQUEST_MAX_BYTES = DESIGNER_VIDEO_UPLOAD_MAX_BYTES + 64 * 1024

interface MultipartFilePart {
  filename: string
  mimeType: string
  data: Buffer
}

function parseMultipartFiles(contentType: string, body: Buffer): MultipartFilePart[] {
  const boundaryMatch = contentType.match(/boundary=(?:"([^"]+)"|([^;]+))/)
  const boundary = (boundaryMatch?.[1] || boundaryMatch?.[2] || '').trim()
  if (!boundary) return []
  const boundaryBuf = Buffer.from(`--${boundary}`)
  const files: MultipartFilePart[] = []
  let start = body.indexOf(boundaryBuf)
  if (start < 0) return []
  start += boundaryBuf.length
  while (start < body.length) {
    if (body[start] === 45 && body[start + 1] === 45) break
    if (body[start] === 13 && body[start + 1] === 10) start += 2
    const nextBoundary = body.indexOf(boundaryBuf, start)
    if (nextBoundary < 0) break
    const part = body.subarray(start, nextBoundary)
    start = nextBoundary + boundaryBuf.length
    const headerEnd = part.indexOf('\r\n\r\n')
    if (headerEnd < 0) continue
    const header = part.subarray(0, headerEnd).toString('utf-8')
    let content = part.subarray(headerEnd + 4)
    if (content.length >= 2 && content[content.length - 2] === 13 && content[content.length - 1] === 10) {
      content = content.subarray(0, content.length - 2)
    }
    const nameMatch = header.match(/name="([^"]+)"/)
    const filenameMatch = header.match(/filename="([^"]*)"/)
    if (!nameMatch || nameMatch[1] !== 'file' || !filenameMatch) continue
    const typeMatch = header.match(/Content-Type:\s*([^\r\n]+)/i)
    files.push({
      filename: filenameMatch[1] || 'upload.bin',
      mimeType: typeMatch?.[1]?.trim() || 'application/octet-stream',
      data: Buffer.from(content),
    })
  }
  return files
}

/** 将文件读取接口挂到 Vite dev server，避免额外占用 3003 端口 */
function devFileContentApi(): Plugin {
  const projectRootDir = resolveProjectRootDir()
  const sourceRepoRootDir = path.resolve(__dirname, '../../../..')
  const workspaceRootDir = path.resolve(projectRootDir, 'profile', 'agent')
  const sessionsRootDir = path.resolve(workspaceRootDir, 'sessions')
  const agentTeamsRootDir = path.resolve(projectRootDir, 'profile', '.agent_teams')
  // Team-organization summaries live here, outside .agent_teams. A group
  // attachment points at this tree; rejecting it makes the chat card call an
  // existing file expired.
  const organizationsRootDir = path.resolve(projectRootDir, '.organizations')
  const webLogsRootDir = path.resolve(projectRootDir, 'logs', 'agent')
  const autoHarnessDir = path.resolve(projectRootDir, 'auto-harness')
  // Projectless tasks (no bound project_dir) write generated media under
  // <Documents>/JiuwenSwarm/<date>/chat-<n>/outputs/ (see
  // jiuwenswarm/common/projectless_workspace.py::get_projectless_tasks_dir) --
  // outside workspaceRootDir, so it needs its own allowed-root entry or any
  // @-referenced or inline-rendered media from a projectless task 403s here.
  const projectlessTasksDir = path.resolve(
    (process.env.JIUWENSWARM_TASKS_DIR || '').trim() || path.join(os.homedir(), 'Documents', 'JiuwenSwarm'),
  )
  const generateAgentFoldersScriptPath = path.resolve(__dirname, '../../../scripts/generate-agent-folders.js')
  // dev 模式默认开启调试视图，与“前端 dev 即调试模式”一致。
  let wsDisableCompress = true
  type DevShareImageJob = {
    jobId: string
    sessionId: string
    filename: string
    state: 'queued' | 'running' | 'completed' | 'failed'
    phase: string
    error: string | null
    updatedAt: number
    directory: string
    snapshotPath: string
    resultPath: string
    process: ChildProcess | null
    renderer: 'checking' | 'server' | 'browser'
    clientToken: string
    claimId?: string
    progress: number | null
    locale: string
    downloadClaimedAt: number | null
    downloadAttemptId: string | null
    uploadInProgress?: boolean
  }
  const shareImageJobs = new Map<string, DevShareImageJob>()
  const shareImageJobTtlMs = 60 * 60 * 1000
  let shareImageServerClosed = false

  const writeJson = (res: ServerResponse, statusCode: number, payload: unknown) => {
    res.statusCode = statusCode
    res.setHeader('content-type', 'application/json; charset=utf-8')
    res.setHeader('cache-control', 'no-store')
    res.end(JSON.stringify(payload))
  }

  const buildShareSnapshot = (sessionId: string) => {
    const sessionDir = path.resolve(sessionsRootDir, sessionId)
    const relativeSessionPath = path.relative(sessionsRootDir, sessionDir)
    if (relativeSessionPath.startsWith('..') || path.isAbsolute(relativeSessionPath)) {
      throw new Error('history_not_found')
    }

    const jsonlHistoryPath = path.resolve(sessionDir, 'history.jsonl')
    const legacyHistoryPath = path.resolve(sessionDir, 'history.json')
    const historyPath = fs.existsSync(jsonlHistoryPath) ? jsonlHistoryPath : legacyHistoryPath
    if (!fs.existsSync(sessionDir) || !fs.existsSync(historyPath)) {
      throw new Error('history_not_found')
    }

    const historyText = fs.readFileSync(historyPath, 'utf-8')
    const historyRaw = historyPath.endsWith('.jsonl')
      ? historyText
          .split(/\r?\n/)
          .map((line) => line.trim())
          .filter(Boolean)
          .map((line) => JSON.parse(line) as unknown)
      : (JSON.parse(historyText) as unknown)
    if (!Array.isArray(historyRaw)) {
      throw new Error('invalid_history_shape')
    }

    let title = path.basename(sessionDir)
    const metadataPath = path.resolve(sessionDir, 'metadata.json')
    if (fs.existsSync(metadataPath)) {
      const metadata = JSON.parse(fs.readFileSync(metadataPath, 'utf-8')) as { title?: unknown }
      if (typeof metadata.title === 'string' && metadata.title.trim()) {
        title = metadata.title.trim()
      }
    }
    if (title === path.basename(sessionDir)) {
      for (const record of historyRaw) {
        if (!record || typeof record !== 'object') continue
        const item = record as { role?: unknown; content?: unknown }
        if (item.role === 'user' && typeof item.content === 'string' && item.content.trim()) {
          title = item.content.trim().replace(/\n/g, ' ').slice(0, 80)
          break
        }
      }
    }

    const now = new Date()
    const filename = `jiuwenswarm-share-${now.toISOString().replace(/[-:]/g, '').replace(/\..+$/, '').replace('T', '-')}.png`
    return {
      filename,
      snapshot: {
        session_id: sessionId,
        metadata: { title, exported_at: now.toISOString(), filename },
        records: historyRaw,
      },
    }
  }

  const cleanupShareImageJobs = () => {
    const cutoff = Date.now() - shareImageJobTtlMs
    for (const [jobId, job] of shareImageJobs) {
      // Browser jobs stay fresh through 30s heartbeat reports; an expired
      // running browser job lost its renderer without a closing beacon.
      if (job.updatedAt >= cutoff || job.uploadInProgress || job.phase === 'download_started'
        || (job.renderer !== 'browser' && job.state !== 'completed' && job.state !== 'failed')) continue
      shareImageJobs.delete(jobId)
      fs.rmSync(job.directory, { recursive: true, force: true })
    }
  }
  const findActiveShareImageJob = (sessionId: string) => Array.from(shareImageJobs.values()).find(
    job => job.sessionId === sessionId && (job.state === 'queued' || job.state === 'running'),
  )
  const shareImageJobStatus = (job: DevShareImageJob) => ({
    job_id: job.jobId,
    session_id: job.sessionId,
    filename: job.filename,
    state: job.state,
    phase: job.phase,
    error: job.error,
    renderer: job.renderer,
    progress: job.progress,
    locale: job.locale,
  })
  const isMarkdownFile = (targetPath: string) => {
    const ext = path.extname(targetPath).toLowerCase()
    return ext === '.md' || ext === '.mdx'
  }
  let registeredProjectDirCache: { mtimeMs: number; dirs: string[] } = { mtimeMs: -1, dirs: [] }
  const registeredProjectDirs = () => {
    const file = path.join(workspaceRootDir, 'projects.json')
    try {
      const stat = fs.statSync(file)
      if (stat.mtimeMs === registeredProjectDirCache.mtimeMs) return registeredProjectDirCache.dirs
      const raw = JSON.parse(fs.readFileSync(file, 'utf8')) as { projects?: Array<{ project_dir?: string }> }
      const projects = raw && Array.isArray(raw.projects) ? raw.projects : []
      const dirs = projects
        .map((item) => (item && typeof item.project_dir === 'string' ? item.project_dir.trim() : ''))
        .filter(Boolean)
        .map((dir) => path.resolve(dir))
      registeredProjectDirCache = { mtimeMs: stat.mtimeMs, dirs }
      return dirs
    } catch {
      return []
    }
  }
  const isInsideRoot = (root: string, targetPath: string) => {
    const relative = path.relative(root, targetPath)
    return relative === '' || (!relative.startsWith('..') && !path.isAbsolute(relative))
  }
  const isPathUnderAllowedRoot = (targetPath: string) => {
    const relativeWorkspacePath = path.relative(workspaceRootDir, targetPath)
    const inWorkspace = !relativeWorkspacePath.startsWith('..') && !path.isAbsolute(relativeWorkspacePath)
    const relativeAgentTeamsPath = path.relative(agentTeamsRootDir, targetPath)
    const inAgentTeams = !relativeAgentTeamsPath.startsWith('..') && !path.isAbsolute(relativeAgentTeamsPath)
    const relativeLogsPath = path.relative(webLogsRootDir, targetPath)
    const inWebLogs = !relativeLogsPath.startsWith('..') && !path.isAbsolute(relativeLogsPath)
    const relativeAutoHarnessPath = path.relative(autoHarnessDir, targetPath)
    const inAutoHarness = !relativeAutoHarnessPath.startsWith('..') && !path.isAbsolute(relativeAutoHarnessPath)
    const relativeOrganizationsPath = path.relative(organizationsRootDir, targetPath)
    const inOrganizations = !relativeOrganizationsPath.startsWith('..') && !path.isAbsolute(relativeOrganizationsPath)
    const relativeProjectlessTasksPath = path.relative(projectlessTasksDir, targetPath)
    const inProjectlessTasks =
      !relativeProjectlessTasksPath.startsWith('..') && !path.isAbsolute(relativeProjectlessTasksPath)
    return inWorkspace || inAgentTeams || inWebLogs || inAutoHarness || inOrganizations || inProjectlessTasks
      || registeredProjectDirs().some((dir) => isInsideRoot(dir, targetPath))
  }

  return {
    name: 'dev-file-content-api',
    configureServer(server) {
      const requestTimers = new WeakMap<IncomingMessage, ReturnType<typeof setTimeout>>()
      if (server.httpServer) {
        const requestTimeout = server.httpServer.requestTimeout
        // Node's receive deadline is server-wide. Keep a body deadline for
        // every request, then exempt only an accepted share-image upload.
        // Header parsing retains Node's separate headersTimeout protection.
        server.httpServer.requestTimeout = 0
        if (requestTimeout > 0) {
          server.httpServer.prependListener('request', (req: IncomingMessage, res: ServerResponse) => {
            const timer = setTimeout(() => {
              if (req.complete || req.destroyed) return
              if (res.headersSent) req.destroy()
              else {
                res.writeHead(408, { Connection: 'close' })
                res.end(() => req.destroy())
              }
            }, requestTimeout)
            const clear = () => {
              clearTimeout(timer)
              requestTimers.delete(req)
            }
            requestTimers.set(req, timer)
            req.once('end', clear)
            req.once('close', clear)
          })
        }
      }
      server.middlewares.use((req, res, next) => {
        const requestUrl = new URL(req.url || '/', 'http://localhost')
        if (!requestUrl.pathname.startsWith('/share-api/jobs')) {
          next()
          return
        }
        cleanupShareImageJobs()

        if (requestUrl.pathname === '/share-api/jobs') {
          if (req.method === 'GET' || req.method === 'HEAD') {
            const sessionId = (requestUrl.searchParams.get('session_id') || '').trim()
            if (!sessionId) {
              writeJson(res, 400, { error: 'missing_session_id' })
              return
            }
            const activeJob = findActiveShareImageJob(sessionId)
            writeJson(res, 200, activeJob ? shareImageJobStatus(activeJob) : null)
            return
          }
          if (req.method !== 'POST') {
            writeJson(res, 405, { error: 'method_not_allowed' })
            return
          }
          const chunks: Buffer[] = []
          let receivedBytes = 0
          req.on('data', (chunk: Buffer) => {
            receivedBytes += chunk.length
            if (receivedBytes <= 64 * 1024) chunks.push(chunk)
          })
          req.on('end', () => {
            if (receivedBytes > 64 * 1024) {
              writeJson(res, 413, { error: 'request_too_large' })
              return
            }
            try {
              const body = JSON.parse(Buffer.concat(chunks).toString('utf-8') || '{}') as {
                session_id?: unknown
                locale?: unknown
                allow_browser_render?: unknown
                job_id?: unknown
              }
              const sessionId = typeof body.session_id === 'string' ? body.session_id.trim() : ''
              if (!sessionId) {
                writeJson(res, 400, { error: 'missing_session_id' })
                return
              }
              if (body.job_id !== undefined) {
                const resumed = typeof body.job_id === 'string' ? shareImageJobs.get(body.job_id) : undefined
                if (!resumed || resumed.sessionId !== sessionId) {
                  writeJson(res, 404, { error: 'job_not_found' }); return
                }
                writeJson(res, 200, { ...shareImageJobStatus(resumed), reused: true, client_token: resumed.clientToken })
                return
              }
              const activeJob = findActiveShareImageJob(sessionId)
              if (activeJob) {
                writeJson(res, 200, { ...shareImageJobStatus(activeJob), reused: true, client_token: activeJob.clientToken })
                return
              }
              const locale = typeof body.locale === 'string' && body.locale.trim() ? body.locale.trim() : 'zh'
              const { filename, snapshot } = buildShareSnapshot(sessionId)
              const jobId = randomUUID().replace(/-/g, '')
              const directory = fs.mkdtempSync(path.join(os.tmpdir(), `jiuwenswarm-share-${jobId}-`))
              const snapshotPath = path.resolve(directory, 'snapshot.json')
              const resultPath = path.resolve(directory, filename)
              fs.writeFileSync(snapshotPath, JSON.stringify({ filename, locale, snapshot }), 'utf-8')
              const job: DevShareImageJob = {
                jobId,
                sessionId,
                filename,
                state: 'queued',
                phase: 'snapshot_ready',
                error: null,
                updatedAt: Date.now(),
                directory,
                snapshotPath,
                resultPath,
                process: null,
                renderer: body.allow_browser_render === true ? 'checking' : 'server',
                clientToken: randomUUID().replace(/-/g, ''),
                progress: null,
                locale,
                downloadClaimedAt: null,
                downloadAttemptId: null,
              }
              shareImageJobs.set(jobId, job)

              const address = server.httpServer?.address()
              const port = typeof address === 'object' && address ? address.port : frontendPort
              const child = spawn(
                'uv',
                [
                  'run',
                  'python',
                  '-m',
                  'jiuwenswarm.channels.web.share_image_export',
                  '--base-url',
                  `http://127.0.0.1:${port}`,
                  '--job-id',
                  jobId,
                  '--output',
                  resultPath,
                  ...(body.allow_browser_render === true ? ['--allow-browser-render'] : []),
                ],
                {
                  cwd: sourceRepoRootDir,
                  env: { ...process.env, PYTHONUNBUFFERED: '1' },
                  stdio: ['ignore', 'pipe', 'pipe'],
                },
              )
              job.process = child
              job.state = 'running'
              job.phase = 'launching'
              let stdoutBuffer = ''
              let stderrTail = ''
              child.stdout?.on('data', (chunk: Buffer) => {
                stdoutBuffer += chunk.toString('utf-8')
                const lines = stdoutBuffer.split(/\r?\n/)
                stdoutBuffer = lines.pop() || ''
                for (const line of lines) {
                  try {
                    const event = JSON.parse(line) as { phase?: unknown; error?: unknown; filename?: unknown; renderer?: unknown }
                    if (event.renderer === 'server' || event.renderer === 'browser') job.renderer = event.renderer
                    if (event.renderer === 'browser') job.state = 'queued'
                    if (typeof event.phase === 'string') job.phase = event.phase
                    if (typeof event.phase === 'string' && /^rendering:\d+$/.test(event.phase)) {
                      job.phase = 'rendering'
                      job.progress = Number(event.phase.split(':')[1])
                    }
                    if (typeof event.error === 'string') job.error = event.error
                    if (typeof event.filename === 'string' && event.filename.trim()) {
                      const candidate = event.filename.trim()
                      const filename = path.basename(candidate)
                      const resultPath = path.resolve(job.directory, filename)
                      if (
                        candidate !== filename
                        || !/^[a-zA-Z0-9._-]+\.(?:png|zip)$/i.test(filename)
                        || path.dirname(resultPath) !== path.resolve(job.directory)
                      ) {
                        job.error = 'share_export_result_path_invalid'
                      } else {
                        job.filename = filename
                        job.resultPath = resultPath
                      }
                    }
                    job.updatedAt = Date.now()
                  } catch {
                    // The renderer protocol is newline-delimited JSON; non-JSON stdout is ignored.
                  }
                }
              })
              child.stderr?.on('data', (chunk: Buffer) => {
                stderrTail = `${stderrTail}${chunk.toString('utf-8')}`.slice(-4000)
              })
              child.on('error', (error) => {
                job.process = null
                job.state = 'failed'
                job.phase = 'failed'
                job.error = error.message
                job.updatedAt = Date.now()
              })
              child.on('close', (code) => {
                job.process = null
                job.updatedAt = Date.now()
                if (code === 0 && job.renderer === 'browser') return
                if (code === 0 && !job.error && fs.existsSync(job.resultPath)) {
                  job.state = 'completed'
                  job.phase = 'completed'
                  job.error = null
                } else {
                  job.state = 'failed'
                  job.phase = 'failed'
                  job.error = job.error || stderrTail.trim() || `share_export_renderer_exit_${code ?? 'unknown'}`
                }
              })

              writeJson(res, 202, {
                ...shareImageJobStatus(job),
                reused: false,
                client_token: job.clientToken,
              })
            } catch (error) {
              const message = error instanceof Error ? error.message : 'snapshot_failed'
              const status = message === 'history_not_found' ? 404 : 500
              writeJson(res, status, { error: message })
            }
          })
          return
        }

        const browserResult = requestUrl.pathname.match(/^\/share-api\/jobs\/([a-f0-9]{32})\/browser-result$/)
        if (browserResult && req.method === 'POST') {
          res.setHeader('Connection', 'close')
          const job = shareImageJobs.get(browserResult[1])
          if (!job) { writeJson(res, 404, { error: 'job_not_found' }); return }
          const token = String(req.headers['x-share-export-token'] || '')
          if (job.renderer !== 'browser' || !/^[a-f0-9]{32}$/.test(token)
            || !timingSafeEqual(Buffer.from(token), Buffer.from(job.clientToken))) {
            writeJson(res, 403, { error: 'share_export_client_not_authorized' }); return
          }
          if (job.state === 'completed' || job.state === 'failed') {
            writeJson(res, 409, { error: 'share_export_job_already_finished' }); return
          }
          if (job.uploadInProgress) {
            writeJson(res, 409, { error: 'share_export_upload_in_progress' }); return
          }
          const size = Number(req.headers['content-length'])
          const filename = requestUrl.searchParams.get('filename') || ''
          if (!Number.isSafeInteger(size) || size <= 0 || size > 1024 ** 3
            || !/^[A-Za-z0-9._-]+\.(?:png|zip)$/i.test(filename)) {
            writeJson(res, 400, { error: 'share_export_result_invalid' }); return
          }
          clearTimeout(requestTimers.get(req))
          requestTimers.delete(req)
          const result = path.join(job.directory, filename)
          const uploadId = randomUUID().replace(/-/g, '')
          const temporary = path.join(job.directory, `${uploadId}.partial`)
          const validatePath = path.join(job.directory, `${uploadId}${path.extname(filename)}`)
          job.uploadInProgress = true
          job.updatedAt = Date.now()
          void (async () => {
            const output = fs.createWriteStream(temporary)
            let received = 0
            const expire = () => req.destroy(new Error('share_export_upload_failed'))
            let idleTimer = setTimeout(expire, shareImageJobTtlMs)
            const onData = (chunk: Buffer) => {
              received += chunk.length
              job.updatedAt = Date.now()
              clearTimeout(idleTimer)
              idleTimer = setTimeout(expire, shareImageJobTtlMs)
              if (received > size || job.state === 'failed' || job.state === 'completed') {
                output.destroy(new Error('share_export_upload_incomplete'))
              }
            }
            const onEnd = () => clearTimeout(idleTimer)
            req.on('data', onData)
            req.once('end', onEnd)
            try {
              // pipeline closes the file before resolving or rejecting.
              // Keep ownership through validation so cleanup cannot delete it.
              await pipeline(req, output)
              if (received !== size) throw new Error('share_export_upload_incomplete')
              fs.renameSync(temporary, validatePath)
              await new Promise<void>((resolve, reject) => {
                const child = spawn('uv', ['run', 'python', '-m', 'jiuwenswarm.channels.web.share_image_export', '--validate-result', validatePath], {
                  cwd: sourceRepoRootDir, env: { ...process.env, PYTHONUNBUFFERED: '1' }, stdio: ['ignore', 'ignore', 'pipe'],
                })
                let error = ''
                child.stderr?.on('data', chunk => { error = `${error}${chunk}`.slice(-1000) })
                child.on('error', () => { error = 'share_export_upload_failed' })
                // Wait for close, including failed spawns, before releasing files.
                child.on('close', code => {
                  if (code === 0) resolve()
                  else reject(new Error(error || 'share_export_result_invalid'))
                })
              })
              if (job.state === 'failed' || job.state === 'completed') {
                throw new Error('share_export_job_already_finished')
              }
              fs.renameSync(validatePath, result)
              job.resultPath = result; job.filename = filename
              job.state = 'completed'; job.phase = 'completed'; job.progress = 100
              if (!res.destroyed) writeJson(res, 200, shareImageJobStatus(job))
            } catch (error) {
              if (!req.complete) req.destroy()
              if (job.state !== 'completed' && job.state !== 'failed') {
                job.state = 'failed'; job.phase = 'failed'; job.error = 'share_export_upload_failed'
              }
              if (!res.writableEnded && !res.destroyed) {
                writeJson(res, 400, { error: error instanceof Error ? error.message : 'share_export_upload_failed' })
              }
            } finally {
              clearTimeout(idleTimer)
              req.off('data', onData)
              req.off('end', onEnd)
              try {
                fs.rmSync(temporary, { force: true })
                fs.rmSync(validatePath, { force: true })
              } finally {
                job.uploadInProgress = false
                job.updatedAt = Date.now()
                if (shareImageServerClosed) fs.rmSync(job.directory, { recursive: true, force: true })
              }
            }
          })().catch(error => server.config.logger.error(String(error)))
          return
        }
        const browserUpdate = requestUrl.pathname.match(/^\/share-api\/jobs\/([a-f0-9]{32})\/browser$/)
        if (browserUpdate && req.method === 'POST') {
          const chunks: Buffer[] = []
          let size = 0
          req.on('data', (chunk: Buffer) => { size += chunk.length; if (size <= 64 * 1024) chunks.push(chunk) })
          req.on('end', () => {
            if (size > 64 * 1024) { writeJson(res, 413, { error: 'request_too_large' }); return }
            const job = shareImageJobs.get(browserUpdate[1])
            if (!job) { writeJson(res, 404, { error: 'job_not_found' }); return }
            try {
              const body = JSON.parse(Buffer.concat(chunks).toString('utf-8')) as Record<string, unknown>
              const token = typeof body.client_token === 'string' ? body.client_token : ''
              if (job.renderer !== 'browser' || !/^[a-f0-9]{32}$/.test(token)
                || !timingSafeEqual(Buffer.from(token), Buffer.from(job.clientToken))) {
                writeJson(res, 403, { error: 'share_export_client_not_authorized' }); return
              }
              const { state, phase, progress } = body
              if (body.claim_download === true) {
                if (job.state !== 'completed') {
                  writeJson(res, 400, { error: 'share_export_download_not_ready' }); return
                }
                const claimed = !['download_started', 'download_sent'].includes(job.phase) && (job.phase === 'download_failed' || job.downloadClaimedAt === null || Date.now() - job.downloadClaimedAt >= 60_000)
                if (claimed) { job.downloadClaimedAt = Date.now(); job.downloadAttemptId = randomUUID().replace(/-/g, ''); job.phase = 'completed' }
                writeJson(res, 200, { ...shareImageJobStatus(job), download_claimed: claimed,
                  ...(claimed ? { download_attempt_id: job.downloadAttemptId } : {}) }); return
              }
              if (!['running', 'failed'].includes(String(state))
                || !['loading_snapshot', 'rendering', 'saving', 'failed'].includes(String(phase))
                || (state === 'failed') !== (phase === 'failed')
                || (progress != null && (typeof progress !== 'number' || !Number.isInteger(progress) || progress < 0 || progress > 100))) {
                writeJson(res, 400, { error: 'share_export_client_state_invalid' }); return
              }
              if (['claim_id', 'expected_claim_id'].some(key => key in body
                && (typeof body[key] !== 'string' || !/^[a-f0-9]{32}$/.test(body[key] as string)))) {
                writeJson(res, 400, { error: 'share_export_client_state_invalid' }); return
              }
              if ('expected_claim_id' in body && job.state !== 'queued' && job.claimId !== body.expected_claim_id) {
                writeJson(res, 200, shareImageJobStatus(job)); return
              }
              if ('expected_state' in body) {
                if (body.expected_state !== 'queued') {
                  writeJson(res, 400, { error: 'share_export_client_state_invalid' }); return
                }
                if (job.state !== body.expected_state) {
                  writeJson(res, 200, shareImageJobStatus(job)); return
                }
              }
              if (body.claim === true) {
                if (state !== 'running' || phase !== 'loading_snapshot') {
                  writeJson(res, 400, { error: 'share_export_client_state_invalid' }); return
                }
                if (job.state !== 'queued') {
                  writeJson(res, 409, { error: 'share_export_browser_already_started' }); return
                }
                job.claimId = body.claim_id as string | undefined
              }
              if (job.state !== 'completed' && job.state !== 'failed') {
                job.state = state as DevShareImageJob['state']
                job.phase = String(phase)
                job.progress = typeof progress === 'number' ? progress : null
                job.error = state === 'failed' ? String(body.error || 'share_export_browser_failed').slice(0, 200) : null
                job.updatedAt = Date.now()
              }
              writeJson(res, 200, shareImageJobStatus(job))
            } catch { writeJson(res, 400, { error: 'invalid_json' }) }
          })
          return
        }
        const match = requestUrl.pathname.match(/^\/share-api\/jobs\/([a-f0-9]{32})(?:\/(snapshot|download))?$/)
        if (!match || (req.method !== 'GET' && req.method !== 'HEAD')) {
          writeJson(res, match ? 405 : 404, { error: match ? 'method_not_allowed' : 'job_not_found' })
          return
        }
        const job = shareImageJobs.get(match[1])
        if (!job) {
          writeJson(res, 404, { error: 'job_not_found' })
          return
        }
        const resource = match[2]
        if (!resource) {
          writeJson(res, 200, shareImageJobStatus(job))
          return
        }
        const filePath = resource === 'snapshot' ? job.snapshotPath : job.resultPath
        if (resource === 'download' && job.state !== 'completed') {
          writeJson(res, 409, { error: 'job_not_completed' })
          return
        }
        if (!fs.existsSync(filePath)) {
          writeJson(res, 404, { error: 'job_file_not_found' })
          return
        }
        const stat = fs.statSync(filePath)
        const downloadAttemptId = requestUrl.searchParams.get('download_attempt_id')
        if (resource === 'download' && job.renderer === 'browser' && req.method !== 'HEAD') {
          if (!downloadAttemptId || downloadAttemptId !== job.downloadAttemptId || ['download_started', 'download_sent'].includes(job.phase)) {
            writeJson(res, 409, { error: 'share_export_download_attempt_invalid' }); return
          }
          job.phase = 'download_started'; job.updatedAt = Date.now()
        }
        res.statusCode = 200
        res.setHeader(
          'content-type',
          resource === 'snapshot'
            ? 'application/json; charset=utf-8'
            : job.filename.toLowerCase().endsWith('.zip') ? 'application/zip' : 'image/png',
        )
        res.setHeader('content-length', String(stat.size))
        res.setHeader('cache-control', 'no-store')
        if (resource === 'download') {
          res.setHeader('content-disposition', `attachment; filename="${job.filename}"`)
        }
        if (req.method === 'HEAD') {
          res.end()
          return
        }
        const stream = fs.createReadStream(filePath)
        if (resource === 'download' && job.renderer === 'browser') {
          res.once('finish', () => {
            if (job.downloadAttemptId === downloadAttemptId && job.phase === 'download_started') { job.phase = 'download_sent'; job.updatedAt = Date.now() }
          })
          res.once('close', () => {
            if (!res.writableFinished && job.downloadAttemptId === downloadAttemptId && job.phase === 'download_started') {
              job.phase = 'download_failed'; job.downloadAttemptId = null; job.updatedAt = Date.now()
            }
            stream.destroy()
          })
        }
        stream.once('error', () => res.destroy())
        stream.pipe(res)
      })

      server.httpServer?.once('close', () => {
        shareImageServerClosed = true
        for (const job of shareImageJobs.values()) {
          job.process?.kill('SIGTERM')
          if (job.uploadInProgress) continue
          fs.rmSync(job.directory, { recursive: true, force: true })
        }
        shareImageJobs.clear()
      })

      server.middlewares.use('/share-api/snapshot', (req, res) => {
        const writeJson = (statusCode: number, payload: unknown) => {
          res.statusCode = statusCode
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify(payload))
        }

        if (req.method !== 'GET' && req.method !== 'HEAD') {
          writeJson(405, { error: 'method_not_allowed' })
          return
        }
        const url = new URL(req.url || '/share-api/snapshot', 'http://localhost')
        const sessionId = (url.searchParams.get('session_id') || '').trim()
        if (!sessionId) {
          writeJson(400, { error: 'missing_session_id' })
          return
        }

        const sessionDir = path.resolve(sessionsRootDir, sessionId)
        const relativeSessionPath = path.relative(sessionsRootDir, sessionDir)
        if (relativeSessionPath.startsWith('..') || path.isAbsolute(relativeSessionPath)) {
          writeJson(404, { error: 'history_not_found' })
          return
        }

        const jsonlHistoryPath = path.resolve(sessionDir, 'history.jsonl')
        const legacyHistoryPath = path.resolve(sessionDir, 'history.json')
        const historyPath = fs.existsSync(jsonlHistoryPath) ? jsonlHistoryPath : legacyHistoryPath
        if (!fs.existsSync(sessionDir) || !fs.existsSync(historyPath)) {
          writeJson(404, { error: 'history_not_found' })
          return
        }

        try {
          const historyText = fs.readFileSync(historyPath, 'utf-8')
          const historyRaw = historyPath.endsWith('.jsonl')
            ? historyText
                .split(/\r?\n/)
                .map((line) => line.trim())
                .filter(Boolean)
                .map((line) => JSON.parse(line) as unknown)
            : (JSON.parse(historyText) as unknown)
          if (!Array.isArray(historyRaw)) {
            writeJson(400, { error: 'invalid_history_shape' })
            return
          }

          let title = path.basename(sessionDir)
          const metadataPath = path.resolve(sessionDir, 'metadata.json')
          if (fs.existsSync(metadataPath)) {
            const metadata = JSON.parse(fs.readFileSync(metadataPath, 'utf-8')) as { title?: unknown }
            if (typeof metadata.title === 'string' && metadata.title.trim()) {
              title = metadata.title.trim()
            }
          }
          if (title === path.basename(sessionDir)) {
            for (const record of historyRaw) {
              if (!record || typeof record !== 'object') continue
              const item = record as { role?: unknown; content?: unknown }
              if (item.role === 'user' && typeof item.content === 'string' && item.content.trim()) {
                title = item.content.trim().replace(/\n/g, ' ').slice(0, 80)
                break
              }
            }
          }

          const now = new Date()
          const filename = `jiuwenswarm-share-${now.toISOString().replace(/[-:]/g, '').replace(/\..+$/, '').replace('T', '-')}.png`
          const snapshot = {
            session_id: sessionId,
            metadata: {
              title,
              exported_at: now.toISOString(),
              filename,
            },
            records: historyRaw,
          }

          writeJson(200, { filename, snapshot })
        } catch (error) {
          writeJson(500, { error: 'snapshot_failed', detail: (error as Error).message })
        }
      })

      server.middlewares.use('/file-api/ws-debug-config', (req, res) => {
        if (req.method === 'GET') {
          res.statusCode = 200
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ wsDisableCompress }))
          return
        }

        if (req.method !== 'POST') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed' }))
          return
        }

        let raw = ''
        req.on('data', (chunk) => {
          raw += chunk.toString()
        })
        req.on('end', () => {
          try {
            const payload = raw ? JSON.parse(raw) : {}
            if (typeof payload.wsDisableCompress !== 'boolean') {
              res.statusCode = 400
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ error: 'invalid_ws_disable_compress' }))
              return
            }
            wsDisableCompress = payload.wsDisableCompress
            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ ok: true, wsDisableCompress }))
          } catch {
            res.statusCode = 400
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: 'invalid_json' }))
          }
        })
      })

      server.middlewares.use('/file-api/rebuild-agent-data', (_req, res) => {
        if (_req.method !== 'POST') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed' }))
          return
        }

        try {
          const runResult = spawnSync(process.execPath, [generateAgentFoldersScriptPath], {
            encoding: 'utf-8',
          })
          if (runResult.status !== 0) {
            const output = `${runResult.stdout || ''}\n${runResult.stderr || ''}`.trim()
            res.statusCode = 500
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: 'rebuild_failed', detail: output || 'unknown_error' }))
            return
          }
          res.statusCode = 200
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ ok: true }))
        } catch (error) {
          res.statusCode = 500
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'rebuild_failed', detail: (error as Error).message }))
        }
      })

      server.middlewares.use('/file-api/list-markdown', (req, res) => {
        if (req.method !== 'GET') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed' }))
          return
        }
        const url = new URL(req.url || '/file-api/list-markdown', 'http://localhost')
        const dir = url.searchParams.get('dir')
        if (!dir) {
          res.statusCode = 400
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'missing_dir' }))
          return
        }
        try {
          const fullDirPath = resolveFileApiPath(projectRootDir, dir)
          if (!isPathUnderAllowedRoot(fullDirPath)) {
            res.statusCode = 403
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: 'forbidden_dir' }))
            return
          }
          if (!fs.existsSync(fullDirPath) || !fs.statSync(fullDirPath).isDirectory()) {
            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ files: [] }))
            return
          }
          const files = fs
            .readdirSync(fullDirPath, { withFileTypes: true })
            .filter((entry) => entry.isFile())
            .map((entry) => entry.name)
            .filter((name) => isMarkdownFile(name))
            .sort((a, b) => a.localeCompare(b))
            .map((name) => ({
              name,
              path: path.relative(projectRootDir, path.resolve(fullDirPath, name)),
            }))
          res.statusCode = 200
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ files }))
        } catch (error) {
          res.statusCode = 500
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: (error as Error).message }))
        }
      })

      server.middlewares.use('/file-api/list-files', (req, res) => {
        if (req.method !== 'GET') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed' }))
          return
        }
        const url = new URL(req.url || '/file-api/list-files', 'http://localhost')
        const dir = url.searchParams.get('dir')
        if (!dir) {
          res.statusCode = 400
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'missing_dir' }))
          return
        }
        try {
          const fullDirPath = resolveFileApiPath(projectRootDir, dir)
          if (!isPathUnderAllowedRoot(fullDirPath)) {
            res.statusCode = 403
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: 'forbidden_dir' }))
            return
          }
          if (!fs.existsSync(fullDirPath) || !fs.statSync(fullDirPath).isDirectory()) {
            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ files: [] }))
            return
          }
          const files = fs
            .readdirSync(fullDirPath, { withFileTypes: true })
            .sort((a, b) => {
              if (a.isDirectory() !== b.isDirectory()) return a.isDirectory() ? -1 : 1
              return a.name.localeCompare(b.name)
            })
            .map((entry) => {
              const absolutePath = path.resolve(fullDirPath, entry.name)
              if (entry.isDirectory()) {
                return {
                  name: entry.name,
                  path: path.relative(projectRootDir, absolutePath),
                  isMarkdown: false,
                  isDirectory: true,
                }
              }
              return {
                name: entry.name,
                path: path.relative(projectRootDir, absolutePath),
                isMarkdown: isMarkdownFile(absolutePath),
                isDirectory: false,
              }
            })
          res.statusCode = 200
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ files }))
        } catch (error) {
          res.statusCode = 500
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: (error as Error).message }))
        }
      })

      server.middlewares.use('/file-api/download', (req, res) => {
        if (req.method !== 'GET' && req.method !== 'HEAD') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed' }))
          return
        }

        const url = new URL(req.url || '/file-api/download', 'http://localhost')
        const token = url.searchParams.get('token') || ''
        const payload = validateFileDownloadToken(token)
        if (!payload) {
          res.statusCode = 403
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'invalid_or_expired_token' }))
          return
        }

        let stat: fs.Stats
        try {
          stat = fs.statSync(payload.path)
        } catch {
          res.statusCode = 404
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'file_not_found' }))
          return
        }
        if (!stat.isFile()) {
          res.statusCode = 404
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'file_not_found' }))
          return
        }

        const fileSize = stat.size
        let start = 0
        let end = Math.max(0, fileSize - 1)
        let partial = false
        const range = req.headers.range
        if (range) {
          if (!range.startsWith('bytes=') || range.includes(',') || fileSize === 0) {
            res.statusCode = 416
            res.setHeader('content-range', `bytes */${fileSize}`)
            res.end()
            return
          }
          const [startText, endText] = range.slice(6).split('-', 2)
          try {
            if (startText) {
              start = Number(startText)
              end = endText ? Number(endText) : end
            } else {
              const suffixLength = Number(endText)
              if (!Number.isInteger(suffixLength) || suffixLength <= 0) throw new Error('invalid_suffix')
              start = Math.max(0, fileSize - suffixLength)
            }
            if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || start >= fileSize || end < start) throw new Error('invalid_range')
            end = Math.min(end, fileSize - 1)
            partial = true
          } catch {
            res.statusCode = 416
            res.setHeader('content-range', `bytes */${fileSize}`)
            res.end()
            return
          }
        }

        const contentLength = fileSize === 0 ? 0 : end - start + 1
        const inline = ['1', 'true'].includes((url.searchParams.get('inline') || '').toLowerCase())
        const fileName = path.basename(payload.path)
        res.statusCode = partial ? 206 : 200
        res.setHeader('content-type', downloadContentType(payload.path))
        res.setHeader('content-length', String(contentLength))
        res.setHeader('accept-ranges', 'bytes')
        res.setHeader('content-disposition', `${inline ? 'inline' : 'attachment'}; filename*=UTF-8''${encodeURIComponent(fileName)}`)
        res.setHeader('cache-control', 'no-store')
        if (partial) res.setHeader('content-range', `bytes ${start}-${end}/${fileSize}`)
        if (req.method === 'HEAD') {
          res.end()
          return
        }
        const fileStream = fs.createReadStream(payload.path, fileSize === 0 ? undefined : { start, end })
        fileStream.once('error', (error) => {
          server.config.logger.error(`[file-api] Failed to read ${payload.path}: ${(error as Error).message}`)
          handleFileStreamError(res, error)
        })
        fileStream.pipe(res)
      })

      server.middlewares.use('/file-api/raw-file', (req, res) => {
        if (req.method !== 'GET' && req.method !== 'HEAD') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed' }))
          return
        }

        const url = new URL(req.url || '/file-api/raw-file', 'http://localhost')
        const filePath = url.searchParams.get('path')
        if (!filePath) {
          res.statusCode = 400
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: '缺少文件路径' }))
          return
        }

        try {
          const fullPath = resolveFileApiPath(projectRootDir, filePath)
          if (!isPathUnderAllowedRoot(fullPath)) {
            res.statusCode = 403
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: 'forbidden_path' }))
            return
          }
          if (!fs.existsSync(fullPath) || !fs.statSync(fullPath).isFile()) {
            res.statusCode = 404
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: '文件不存在', fullPath }))
            return
          }

          // Browsers cannot seek media (designer video preview) unless the
          // endpoint honors Range requests; answer 206/416 like app_web.
          const fileSize = fs.statSync(fullPath).size
          const rangeHeader = String(req.headers.range || '').trim()
          const byteRange = rangeHeader ? parseSingleByteRange(rangeHeader, fileSize) : null
          if (rangeHeader && byteRange === null) {
            res.statusCode = 416
            res.setHeader('content-range', `bytes */${fileSize}`)
            res.setHeader('content-length', '0')
            res.setHeader('accept-ranges', 'bytes')
            res.setHeader('cache-control', 'no-store')
            res.end()
            return
          }
          const [start, end] = byteRange ?? [0, Math.max(fileSize - 1, 0)]
          const contentLength = fileSize === 0 ? 0 : end - start + 1
          res.statusCode = byteRange ? 206 : 200
          res.setHeader('content-type', downloadContentType(fullPath))
          res.setHeader('content-length', String(contentLength))
          res.setHeader('accept-ranges', 'bytes')
          res.setHeader('cache-control', 'no-store')
          if (byteRange) {
            res.setHeader('content-range', `bytes ${start}-${end}/${fileSize}`)
          }
          if (req.method === 'HEAD' || contentLength === 0) {
            res.end()
            return
          }
          const fileStream = fs.createReadStream(fullPath, { start, end })
          fileStream.once('error', (error) => {
            server.config.logger.error(`[file-api] Failed to read ${fullPath}: ${(error as Error).message}`)
            handleFileStreamError(res, error)
          })
          fileStream.pipe(res)
        } catch (error) {
          res.statusCode = 500
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: (error as Error).message }))
        }
      })

      // 设计画布上传：开发态没有网关 /file-api/upload，落在用户工作区后给 raw-file 预览。
      server.middlewares.use('/file-api/upload', (req, res) => {
        if (req.method !== 'POST') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed', files: [], errors: [{ error: 'method_not_allowed' }] }))
          return
        }
        const contentType = req.headers['content-type'] || ''
        const chunks: Buffer[] = []
        req.on('data', (chunk: Buffer) => chunks.push(chunk))
        req.on('end', () => {
          try {
            const body = Buffer.concat(chunks)
            const requestTooLarge = body.length > DESIGNER_UPLOAD_REQUEST_MAX_BYTES
            const parts = !requestTooLarge && contentType.includes('multipart/form-data')
              ? parseMultipartFiles(contentType, body)
              : []
            const partLimit = (part: MultipartFilePart) => (
              part.mimeType.startsWith('video/') ? DESIGNER_VIDEO_UPLOAD_MAX_BYTES : DESIGNER_UPLOAD_MAX_BYTES
            )
            const tooLarge = requestTooLarge || parts.some((part) => part.data.length > partLimit(part))
            if (tooLarge) {
              res.statusCode = 413
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ error: 'file_too_large', files: [], errors: [{ error: 'file_too_large' }] }))
              return
            }
            if (parts.length === 0) {
              res.statusCode = 400
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ error: 'missing_file', files: [], errors: [{ error: 'missing_file' }] }))
              return
            }
            const uploadDir = path.join(workspaceRootDir, 'uploads', 'designer')
            fs.mkdirSync(uploadDir, { recursive: true })
            const files = parts.map((part) => {
              const safeName = path.basename(part.filename)
                .split('')
                .map((ch) => (ch < ' ' || '\\/:*?"<>|'.includes(ch) ? '_' : ch))
                .join('')
                .slice(0, 120) || 'upload.bin'
              const storedPath = path.join(uploadDir, `${randomUUID()}_${safeName}`)
              fs.writeFileSync(storedPath, part.data)
              return {
                path: storedPath,
                filename: path.basename(part.filename) || safeName,
                mime_type: part.mimeType,
                size: part.data.length,
              }
            })
            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ ok: true, files, errors: [] }))
          } catch (error) {
            res.statusCode = 500
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: (error as Error).message, files: [], errors: [{ error: (error as Error).message }] }))
          }
        })
      })

      // 技能上传：接收 multipart 文件，保存到临时目录，返回文件路径
      // 前端拿到路径后再通过 WebSocket 调用 skills.import_upload / skills.create_from_knowledge
      server.middlewares.use('/file-api/skills/upload-temp', (req, res) => {
        if (req.method !== 'POST') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed' }))
          return
        }

        const contentType = req.headers['content-type'] || ''
        const chunks: Buffer[] = []

        req.on('data', (chunk: Buffer) => chunks.push(chunk))
        req.on('end', () => {
          try {
            const body = Buffer.concat(chunks)
            const tmpDir = path.join(os.tmpdir(), 'jiuwenswarm_skill_upload')
            if (!fs.existsSync(tmpDir)) {
              fs.mkdirSync(tmpDir, { recursive: true })
            }

            let fileBuffer: Buffer | null = null
            let filename = 'upload.zip'

            if (contentType.includes('multipart/form-data')) {
              const boundaryMatch = contentType.match(/boundary=(?:"([^"]+)"|([^;]+))/)
              if (boundaryMatch) {
                const boundary = boundaryMatch[1] || boundaryMatch[2]
                const boundaryBuf = Buffer.from(`--${boundary}`)
                const parts: Buffer[] = []
                let start = body.indexOf(boundaryBuf) + boundaryBuf.length

                while (start < body.length) {
                  const nextBoundary = body.indexOf(boundaryBuf, start)
                  if (nextBoundary === -1) break
                  parts.push(body.slice(start, nextBoundary))
                  start = nextBoundary + boundaryBuf.length
                }

                for (const part of parts) {
                  const headerEnd = part.indexOf('\r\n\r\n')
                  if (headerEnd === -1) continue
                  const header = part.slice(0, headerEnd).toString('utf-8')
                  const content = part.slice(headerEnd + 4, part.length - 2)
                  const nameMatch = header.match(/name="([^"]+)"/)
                  const filenameMatch = header.match(/filename="([^"]+)"/)
                  if (nameMatch && nameMatch[1] === 'file') {
                    fileBuffer = content
                    if (filenameMatch) filename = filenameMatch[1]
                  }
                }
              }
            } else {
              fileBuffer = body
              const url = new URL(req.url || '/file-api/skills/upload-temp', 'http://localhost')
              const nameParam = url.searchParams.get('filename')
              if (nameParam) filename = nameParam
            }

            if (!fileBuffer) {
              res.statusCode = 400
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ error: 'no_file_found' }))
              return
            }

            const safeName = path.basename(filename).replace(/[^a-zA-Z0-9._-]/g, '_')
            const tempPath = path.join(tmpDir, `${Date.now()}_${safeName}`)
            fs.writeFileSync(tempPath, fileBuffer)

            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ path: tempPath }))
          } catch (error) {
            res.statusCode = 500
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: (error as Error).message }))
          }
        })
      })

      // 资产包上传：接收 multipart 文件，保存到临时目录，返回文件路径
      // （开发态替代 app_web.py 的 /file-api/assets/upload-temp，错误响应带契约码）。
      // 前端拿到路径后再通过 RPC 调用 assets.import。
      server.middlewares.use('/file-api/assets/upload-temp', (req, res) => {
        if (req.method !== 'POST') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ code: 'ASSET_INVALID_PACKAGE', message: 'method_not_allowed', error: 'method_not_allowed' }))
          return
        }

        const contentType = req.headers['content-type'] || ''
        const chunks: Buffer[] = []

        req.on('data', (chunk: Buffer) => chunks.push(chunk))
        req.on('end', () => {
          try {
            const body = Buffer.concat(chunks)
            let fileBuffer: Buffer | null = null
            let filename = 'upload.zip'

            if (contentType.includes('multipart/form-data')) {
              const parsed = readMultipartFileField(body, contentType)
              if (parsed) {
                fileBuffer = parsed.buffer
                filename = parsed.filename
              }
            } else {
              fileBuffer = body
              const url = new URL(req.url || '/file-api/assets/upload-temp', 'http://localhost')
              const nameParam = url.searchParams.get('filename')
              if (nameParam) filename = nameParam
            }

            if (!fileBuffer || fileBuffer.length === 0) {
              res.statusCode = 400
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ code: 'ASSET_INVALID_PACKAGE', message: '缺少 file 字段', error: '缺少 file 字段' }))
              return
            }

            // 与后端 staging.store_staged_package 同契约：必须落受控上传根
            // <数据根>/profile/agent/workspace/temp/asset_uploads/<uuid>/<原名>，
            // assets.import 只接受该根内路径，落 os.tmpdir 会被拒为 ASSET_UNSAFE_PATH。
            const baseName = path.basename(filename.replace(/\\/g, '/'))
            const rejectUpload = (status: number, code: string, message: string) => {
              res.statusCode = status
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ code, message, error: message }))
            }
            // 与后端 contract.is_illegal_filename 对齐：':' 与 Windows 保留名（含带扩展名形态）一并拒绝。
            if (!baseName || baseName === '.' || baseName === '..' || /[:\0]/.test(baseName)
              || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i.test(baseName)) {
              rejectUpload(400, 'ASSET_UNSAFE_PATH', '文件名非法')
              return
            }
            if (!baseName.toLowerCase().endsWith('.zip')) {
              rejectUpload(400, 'ASSET_INVALID_PACKAGE', '资产包仅支持 .zip 格式')
              return
            }
            // 上限随后端 safe_archive.ArchiveLimits.zip_bytes（默认 50MB），后端调整需同步。
            if (fileBuffer.length > 50 * 1024 * 1024) {
              rejectUpload(413, 'ASSET_LIMIT_EXCEEDED', '压缩包体积超限')
              return
            }
            // 前提：两端数据根一致——resolveProjectRootDir 优先 JIUWENSWARM_ROOT/PROJECT_ROOT，
            // 后端只读 JIUWENSWARM_DATA_DIR；单独把前者指到别处时导入仍会被后端拒。
            const uploadRoot = path.join(projectRootDir, 'profile', 'agent', 'workspace', 'temp', 'asset_uploads')
            // 对齐 store_staged_package 写前 TTL 回收（staging.prune_stale_entries：
            // lstat mtime 超 3600s，尽力而为，symlink 只删链接本身）。
            try {
              const cutoffMs = Date.now() - 3600 * 1000
              for (const entry of fs.readdirSync(uploadRoot, { withFileTypes: true })) {
                const child = path.join(uploadRoot, entry.name)
                try {
                  if (fs.lstatSync(child).mtimeMs > cutoffMs) continue
                  if (entry.isDirectory()) fs.rmSync(child, { recursive: true, force: true })
                  else fs.unlinkSync(child)
                } catch { /* 单条失败不阻塞本次上传 */ }
              }
            } catch { /* 上传根尚不存在则跳过 */ }
            const uploadDir = path.join(uploadRoot, randomUUID().replace(/-/g, ''))
            fs.mkdirSync(uploadDir, { recursive: true })
            const tempPath = path.join(uploadDir, baseName)
            fs.writeFileSync(tempPath, fileBuffer)

            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ path: tempPath }))
          } catch (error) {
            res.statusCode = 500
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ code: 'INTERNAL_ERROR', message: (error as Error).message, error: (error as Error).message }))
          }
        })
      })

      server.middlewares.use('/file-api/file-content', (req, res) => {
        if (req.method === 'GET') {
          const url = new URL(req.url || '/file-api/file-content', 'http://localhost')
          const filePath = url.searchParams.get('path')
          const requestedEncoding = url.searchParams.get('encoding') || 'utf-8'
          if (!filePath) {
            res.statusCode = 400
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: '缺少文件路径' }))
            return
          }

          try {
            const fullPath = resolveFileApiPath(projectRootDir, filePath)
            if (!isPathUnderAllowedRoot(fullPath)) {
              res.statusCode = 403
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ error: 'forbidden_path' }))
              return
            }
            if (!fs.existsSync(fullPath)) {
              if (filePath.replace(/\\/g, '/') === 'agent/workspace/agent-data.json') {
                try {
                  const runResult = spawnSync(process.execPath, [generateAgentFoldersScriptPath], {
                    encoding: 'utf-8',
                    env: { ...process.env, JIUWENSWARM_ROOT: projectRootDir },
                    cwd: path.dirname(path.dirname(generateAgentFoldersScriptPath)),
                  })
                  if (runResult.status === 0 && fs.existsSync(fullPath)) {
                    const { content, encoding } = decodeFileContent(fs.readFileSync(fullPath), requestedEncoding)
                    res.statusCode = 200
                    res.setHeader('content-type', 'text/plain; charset=utf-8')
                    res.setHeader('X-Original-Encoding', encoding)
                    res.end(content)
                    return
                  }
                } catch {
                  /* fall through to 404 */
                }
              }
              res.statusCode = 404
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ error: '文件不存在', fullPath }))
              return
            }

            const { content, encoding } = decodeFileContent(fs.readFileSync(fullPath), requestedEncoding)
            res.statusCode = 200
            res.setHeader('content-type', 'text/plain; charset=utf-8')
            res.setHeader('X-Original-Encoding', encoding)
            res.end(content)
          } catch (error) {
            res.statusCode = 500
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: (error as Error).message }))
          }
          return
        }

        if (req.method !== 'POST') {
          res.statusCode = 405
          res.setHeader('content-type', 'application/json; charset=utf-8')
          res.end(JSON.stringify({ error: 'method_not_allowed' }))
          return
        }

        let raw = ''
        req.on('data', (chunk) => {
          raw += chunk.toString()
        })
        req.on('end', () => {
          let payload: { path?: unknown; content?: unknown } = {}
          try {
            payload = raw ? JSON.parse(raw) : {}
          } catch {
            res.statusCode = 400
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: 'invalid_json' }))
            return
          }

          const requestPath = payload.path
          const requestContent = payload.content
          if (typeof requestPath !== 'string' || !requestPath.trim()) {
            res.statusCode = 400
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: '缺少文件路径' }))
            return
          }
          if (typeof requestContent !== 'string') {
            res.statusCode = 400
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: '缺少文件内容' }))
            return
          }

          const fullPath = path.resolve(projectRootDir, requestPath)
          if (!isPathUnderAllowedRoot(fullPath)) {
            res.statusCode = 403
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: 'forbidden_path' }))
            return
          }
          if (!isMarkdownFile(fullPath)) {
            res.statusCode = 400
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: '仅支持保存 Markdown 文件' }))
            return
          }
          if (!fs.existsSync(fullPath)) {
            res.statusCode = 404
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ error: '文件不存在' }))
            return
          }

          fs.writeFile(fullPath, requestContent, 'utf-8', (error) => {
            if (error) {
              res.statusCode = 500
              res.setHeader('content-type', 'application/json; charset=utf-8')
              res.end(JSON.stringify({ error: error.message }))
              return
            }

            res.statusCode = 200
            res.setHeader('content-type', 'application/json; charset=utf-8')
            res.end(JSON.stringify({ ok: true }))
          })
        })
      })
    },
  }
}

const serviceRequest = /^\/ws\/webui-service\/requests(?:\?|$)/;

/** Start app_web for the routes delegated by Vite, or reuse the launcher's Web server. */
function devWebAccess(): Plugin {
  let stop: (() => Promise<void>) | undefined
  let startupUrl: string | undefined;
  let exited = false;

  return {
    name: 'dev-web-access',
    apply: 'serve',
    async transformIndexHtml(html, { server }) {
      const marker = '<!-- workswarm-webui-startup -->';
      if (!startupUrl || exited || !html.includes(marker)) return;

      // The Web server resolves the current package assets. Never reuse a previous page's publication.
      try {
        const response = await fetch(startupUrl, { redirect: 'error', signal: AbortSignal.timeout(1500) });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const descriptor = await response.json();
        // An older external server can report a pending index as null. Only a conflict may block discovery.
        if (exited || (descriptor?.indexUrl === null && !descriptor.builtin_conflicts?.length)) return;
        const json = JSON.stringify(descriptor).replaceAll('<', '\\u003c');
        return html.replace(
          marker,
          () => `<script id="workswarm-webui-startup" type="application/json">${json}</script>`,
        );
      } catch (error) {
        // Leave discovery to main.tsx. A failed read cannot establish that there is no entry.
        server?.config.logger.warnOnce(`[dev-web-access] WebUI first paint unavailable: ${(error as Error).name}`);
      }
    },
    async configureServer(server) {
      const httpServer = server.httpServer
      if (!httpServer) return
      const webuiPrefix = '/webui/'
      const splashHint = /^\/extension-splash\/hint(?:\?|$)/
      const recovery = /^\/system-plugin-recovery(?:\/|\?|$)/
      const configured = process.env.WORKSWARM_WEB_ACCESS_PORT?.trim()
      let port: number | undefined

      if (configured) {
        port = Number(configured)
        if (!/^\d+$/.test(configured) || port < 1 || port > 65535) {
          await server.close()
          throw new Error('WORKSWARM_WEB_ACCESS_PORT must be a port between 1 and 65535')
        }
      } else {
        const webArgs = ['run', '--no-sync', 'python', '-m', 'jiuwenswarm.channels.web.app_web', '--vite']
        const child = spawn('uv', webArgs, {
          cwd: path.resolve(__dirname, '../../../..'),
          stdio: ['pipe', 'pipe', 'inherit'],
          windowsHide: true,
        })
        const closed = new Promise<void>((resolve) => child.once('close', () => resolve()))
        let stopping = false
        stop = () => {
          if (!stopping) {
            stopping = true
            // Closing stdin also retires Python if Vite itself is interrupted.
            child.stdin.end()
            const timeout = setTimeout(() => child.kill('SIGKILL'), 3000)
            void closed.then(() => clearTimeout(timeout))
          }
          return closed
        }
        const shutdown = () => { void stop?.() }
        httpServer.once('close', shutdown)
        httpServer.once('error', shutdown)
        httpServer.once('listening', () => httpServer.off('error', shutdown))

        const output = createInterface({ input: child.stdout })
        try {
          port = await new Promise<number>((resolve, reject) => {
            const timeout = setTimeout(() => reject(new Error('app_web startup timed out')), 15000)
            child.once('error', reject)
            child.once('exit', (code, signal) => {
              exited = true
              const error = new Error(`app_web exited (${signal ?? code})`)
              if (!stopping) {
                child.stdin.end()
                if (port) server.config.logger.error(error.message)
              }
              reject(error)
            })
            output.once('line', (line) => {
              clearTimeout(timeout)
              const boundPort = Number(line)
              if (!/^\d+$/.test(line) || boundPort < 1 || boundPort > 65535) {
                reject(new Error('Invalid app_web port'))
              } else {
                resolve(boundPort)
              }
            })
            void closed.then(() => clearTimeout(timeout))
          })
        } catch (error) {
          await server.close()
          throw error
        }
      }
      server.middlewares.use((req, res, next) => {
        const url = req.url ?? ''
        const isRecovery = recovery.test(url)
        const isServiceRequest = serviceRequest.test(url);
        if (isRecovery || isServiceRequest) {
          // Vite listens on all interfaces. Only the local browser may use these machine capabilities.
          const peer = req.socket.remoteAddress
          if (peer !== '127.0.0.1' && peer !== '::1' && peer !== '::ffff:127.0.0.1') {
            res.writeHead(403, { 'Cache-Control': 'no-store' })
            return res.end()
          }
        }
        // A dead child's port can be reused. Fail only these requests, outside Vite's HMR error pipeline.
        if (!exited || !(isRecovery || isServiceRequest || url.startsWith(webuiPrefix) || splashHint.test(url))) {
          return next();
        }
        res.writeHead(503, { 'Cache-Control': 'no-store' })
        res.end()
      })
      const resources = { target: `http://127.0.0.1:${port}` }
      startupUrl = resources.target + '/webui/current.json?view=first-paint';
      const proxy = server.config.server.proxy ??= {}
      proxy[webuiPrefix] = resources
      proxy[serviceRequest.source] = { ...resources, changeOrigin: false, xfwd: true };
      proxy[splashHint.source] = resources
      // Preserve the browser Host for Origin checks and mark the request as proxied to keep the token in Python.
      proxy[recovery.source] = { ...resources, changeOrigin: false, xfwd: true }
    },
    closeBundle() {
      return stop?.()
    },
  }
}

// https://vitejs.dev/config/
function portFromEnv(name: string, fallback: number): number {
  const value = Number.parseInt(process.env[name] ?? '', 10)
  return Number.isInteger(value) && value > 0 && value <= 65535 ? value : fallback
}

const frontendPort = portFromEnv('FRONTEND_PORT', 5173)
const webPort = portFromEnv('WEB_PORT', 19000)
const webTarget = `http://127.0.0.1:${webPort}`
// In Vite development, reuse the Python OAuth receiver instead of maintaining
// a second in-memory handoff implementation.
const hubOAuthBroker = process.env.JIUWENSWARM_HUB_OAUTH_BROKER_URL
// Reuse the production Portal proxy when the frontend runs separately under Vite.
const portalWebTarget = process.env.JIUWENSWARM_PORTAL_WEB_TARGET
const webuiResourcesDir = path.resolve(__dirname, '../../../resources/extensions_v2/webui')

export default defineConfig({
  // Both Web editions use root URLs; Electron loads relative local assets.
  base: process.env.ELECTRON === 'true' ? './' : '/',
  // Loopback OAuth callback base: the /mcp/oauth/callback route lives on the
  // WebChannel HTTP server (webPort), not on the frontend origin. Baking the
  // port in lets connectorApi.startOAuth pin the RFC 8252 loopback base even
  // when the page origin is the Vite dev server (localhost:5173) or a desktop
  // bundle, where window.location.origin would either fail the loopback
  // check or swallow the redirect into the SPA fallback.
  define: {
    __WEB_CHANNEL_PORT__: JSON.stringify(webPort),
  },
  plugins: [suppressWsProxySocketErrors(), devWsTrafficLogger(), devFileContentApi(), react(), svgr(), devWebAccess()],
  build: {
    rollupOptions: {
      // 双入口：主应用 + 下载气泡页（Electron 以独立 WebContentsView 悬浮加载）。
      input: {
        main: path.resolve(__dirname, 'index.html'),
        bubble: path.resolve(__dirname, 'bubble.html'),
      },
    },
  },
  optimizeDeps: {
    include: ['exceljs', 'jszip', 'saxes', 'ssf', 'onnxruntime-web/wasm'],
  },
  resolve: {
    dedupe: ['react', 'react-dom'],
    alias: {
      '@': path.resolve(__dirname, './src'),
      '@webui-resources': webuiResourcesDir,
      'virtual:login-auth-simulate-provider': path.resolve(__dirname, './src/auth/simulate/available.ts'),
      'lucide-react': path.resolve(__dirname, './node_modules/lucide-react'),
      react: path.resolve(__dirname, './node_modules/react'),
      'react-dom': path.resolve(__dirname, './node_modules/react-dom'),
      'react-i18next': path.resolve(__dirname, './node_modules/react-i18next'),
    },
  },
  server: {
    host: true,
    fs: {
      allow: [
        searchForWorkspaceRoot(__dirname),
        __dirname,
        webuiResourcesDir,
        // Full-duplex audio worklets live outside the web frontend root.
        path.resolve(__dirname, '../../../extensions/video_duplex/frontend'),
      ],
    },
    allowedHosts: ['127.0.0.1'],
    port: frontendPort,
    strictPort: true,
    proxy: {
      ...(portalWebTarget ? Object.fromEntries(['/portal', '/v1'].map((prefix) => [
        prefix, { target: portalWebTarget, changeOrigin: false, proxyTimeout: 310_000 },
      ])) : {}),
      // Gateway platform routes: package assets, file imports and one-time exports (Gateway S_06, S_10).
      ...Object.fromEntries(['/extension-assets', '/extension-uploads', '/extension-downloads'].map((prefix) => [
        prefix, { target: webTarget, changeOrigin: true },
      ])),
      ...(hubOAuthBroker ? {
        '/marketplace-oauth/hub': { target: hubOAuthBroker },
        '/oauth/hub': { target: hubOAuthBroker },
      } : {}),
      '/api': {
        target: webTarget,
        changeOrigin: true,
      },
      '/skillhub-api': {
        target: 'http://119.8.233.112:8080',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/skillhub-api/, '/api/v1'),
      },
      [`^(?!${serviceRequest.source})/ws`]: {
        target: webTarget, 
        ws: true,
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on('error', (err, _req, _res) => {
            const code = (err as ErrorWithCode).code
            if (code && WS_PROXY_IGNORABLE_CODES.has(code)) {
              return
            }
            console.error('[vite] ws proxy error:', err.message)
          })
        },
      },
    },
  },
})
