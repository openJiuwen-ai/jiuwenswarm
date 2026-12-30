/**
 * 工作空间管理 API（Gateway ``/api/v1/workspace/*``）。
 * 列表/用量/删除/预览走 webRequest；下载为手写文件流。
 */

import { isEnterprise } from '../../edition';
import {
  getManagerAccessToken,
  hasManagerSessionCredentials,
  managerAuthenticatedFetch,
} from '../../auth/manager/authSession';
import i18n from '../../i18n';
import { webRequest } from '../../services/webClient';
import { buildRuntimeIdentityHeaders } from '../../services/runtimeScope';
import { NEW_CONVERSATION_ID } from '../../multi-session/state/newConversationLifecycle';
import { useChatStore } from '../../stores/chatStore';
import { getGatewayHttpBase } from '../../utils/env';
import { unwrapHttpUnary } from '../../services/webHttpClient';
import type {
  WorkspaceDeleteData,
  WorkspaceExpandCreateResult,
  WorkspacePreviewData,
  WorkspaceTreeData,
  WorkspaceUsageData,
} from './workspaceTypes';

/**
 * Skill 式会话绑定：始终带 ``session_id``，避免 Gateway 每次发明 ``webhttp_*``。
 * 优先显式参数 → chatStore → 稳定占位 ``new``（与 SkillPanel / App 一致）。
 */
export function resolveWorkspaceSessionId(explicit?: string | null): string {
  const fromArg = explicit?.trim();
  if (fromArg) return fromArg;
  const fromStore = useChatStore.getState().activeSessionId?.trim();
  if (fromStore) return fromStore;
  return NEW_CONVERSATION_ID;
}

function withWorkspaceSession(
  params: Record<string, unknown> = {},
  sessionId?: string | null,
): Record<string, unknown> {
  return { ...params, session_id: resolveWorkspaceSessionId(sessionId) };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function asEntryList(raw: unknown): WorkspaceTreeData {
  if (!isRecord(raw)) {
    return { relative_path: '', entries: [] };
  }
  const entriesRaw = Array.isArray(raw.entries) ? raw.entries : [];
  const entries: WorkspaceTreeData['entries'] = [];
  for (const item of entriesRaw) {
    if (!isRecord(item)) continue;
    if (typeof item.name !== 'string' || typeof item.relative_path !== 'string') continue;
    entries.push({
      name: item.name,
      relative_path: item.relative_path,
      is_dir: Boolean(item.is_dir),
      size_bytes: typeof item.size_bytes === 'number' ? item.size_bytes : null,
      mtime_ms: typeof item.mtime_ms === 'number' ? item.mtime_ms : 0,
      ctime_ms: typeof item.ctime_ms === 'number' ? item.ctime_ms : 0,
      zone: typeof item.zone === 'string' ? item.zone : 'other',
      deletable: Boolean(item.deletable),
      mime_hint: typeof item.mime_hint === 'string' ? item.mime_hint : null,
    });
  }
  const nextOffset = raw.next_offset;
  return {
    relative_path: typeof raw.relative_path === 'string' ? raw.relative_path : '',
    entries,
    offset: typeof raw.offset === 'number' ? raw.offset : undefined,
    limit: typeof raw.limit === 'number' ? raw.limit : undefined,
    has_more: typeof raw.has_more === 'boolean' ? raw.has_more : undefined,
    next_offset: typeof nextOffset === 'number' ? nextOffset : nextOffset === null ? null : undefined,
  };
}

export const DELETABLE_SESSION_PAGE_SIZE = 20;

export async function fetchWorkspaceTree(
  relativePath = '',
  sessionId?: string | null,
  options?: { deletableOnly?: boolean; offset?: number; limit?: number },
): Promise<WorkspaceTreeData> {
  const params: Record<string, unknown> = {};
  if (relativePath) {
    params.relative_path = relativePath;
  }
  if (options?.deletableOnly) {
    params.deletable_only = true;
    if (relativePath === 'agent/sessions') {
      params.offset = options.offset ?? 0;
      params.limit = options.limit ?? DELETABLE_SESSION_PAGE_SIZE;
    }
  }
  const payload = await webRequest<unknown>(
    'workspace.tree',
    withWorkspaceSession(params, sessionId),
    { timeoutMs: 60000 },
  );
  return asEntryList(payload);
}

export async function fetchWorkspaceUsage(
  sessionId?: string | null,
  options?: { forceRefresh?: boolean },
): Promise<WorkspaceUsageData> {
  const params: Record<string, unknown> = {};
  if (options?.forceRefresh) {
    params.force_refresh = true;
  }
  const payload = await webRequest<WorkspaceUsageData>(
    'workspace.usage',
    withWorkspaceSession(params, sessionId),
    // 强制刷新会跑 du，放宽超时。
    { timeoutMs: options?.forceRefresh ? 120000 : 60000 },
  );
  return {
    used_bytes: Number(payload?.used_bytes ?? 0),
    limit_bytes: Number(payload?.limit_bytes ?? 0),
    percent: Number(payload?.percent ?? 0),
    status: (payload?.status as WorkspaceUsageData['status']) || 'ok',
    user_id: payload?.user_id,
    group_id: payload?.group_id,
    bot_id: payload?.bot_id,
    source_policy_id: payload?.source_policy_id,
    unlimited: payload?.unlimited,
  };
}

export async function deleteWorkspaceEntries(
  relativePaths: string[],
  sessionId?: string | null,
): Promise<WorkspaceDeleteData> {
  const payload = await webRequest<WorkspaceDeleteData>(
    'workspace.entries.delete',
    withWorkspaceSession({ relative_paths: relativePaths }, sessionId),
    { timeoutMs: 120000 },
  );
  return {
    results: Array.isArray(payload?.results) ? payload.results : [],
  };
}

export async function previewWorkspaceFile(
  relativePath: string,
  maxBytes?: number,
  sessionId?: string | null,
): Promise<WorkspacePreviewData> {
  const params: Record<string, unknown> = { relative_path: relativePath };
  if (maxBytes != null) {
    params.max_bytes = maxBytes;
  }
  const payload = await webRequest<WorkspacePreviewData>(
    'workspace.preview',
    withWorkspaceSession(params, sessionId),
    { timeoutMs: 60000 },
  );
  return {
    relative_path: String(payload?.relative_path || relativePath),
    truncated: Boolean(payload?.truncated),
    content: payload?.content == null ? null : String(payload.content),
  };
}

interface ManagerEnvelope<T> {
  code: number;
  message?: string;
  data: T;
}

/** 与 manager ApprovalService.PENDING_WORKSPACE_EXPAND_EXISTS 对齐（后端稳定英文码）。 */
export const PENDING_WORKSPACE_EXPAND_EXISTS =
  'a pending workspace expansion request already exists';

/** 与 manager PendingWorkspaceExpandExistsError.code 对齐。 */
export const PENDING_WORKSPACE_EXPAND_EXISTS_CODE = 'pending_workspace_expand_exists';

export const WORKSPACE_EXPAND_ERROR_PENDING = 'PENDING_WORKSPACE_EXPAND_EXISTS';

export class WorkspaceExpandRequestError extends Error {
  readonly code: string;
  readonly orderNum?: string;

  constructor(code: string, message: string, orderNum?: string) {
    super(message);
    this.name = 'WorkspaceExpandRequestError';
    this.code = code;
    this.orderNum = orderNum?.trim() || undefined;
  }
}

type ManagerErrorDetail = {
  text: string;
  code?: string;
  orderNum?: string;
};

function extractManagerErrorDetail(body: unknown, fallback: string): ManagerErrorDetail {
  if (!body || typeof body !== 'object') return { text: fallback };
  const value = body as Record<string, unknown>;
  const detail = value.detail;
  if (typeof detail === 'string' && detail.trim()) {
    return { text: detail.trim() };
  }
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object' && 'msg' in item) {
          return String((item as { msg?: unknown }).msg || '');
        }
        return '';
      })
      .filter(Boolean);
    if (parts.length) return { text: parts.join('; ') };
  }
  if (detail && typeof detail === 'object') {
    const nested = detail as Record<string, unknown>;
    const message = String(nested.message || nested.detail || '').trim();
    const code = String(nested.code || '').trim() || undefined;
    const orderNum = String(nested.order_num || nested.orderNum || '').trim() || undefined;
    if (message || code || orderNum) {
      return {
        text: message || fallback,
        code,
        orderNum,
      };
    }
  }
  if (typeof value.message === 'string' && value.message.trim()) {
    return { text: value.message.trim() };
  }
  return { text: fallback };
}

function looksLikePendingExpandExists(text: string, code?: string): boolean {
  const normalizedCode = String(code || '').toLowerCase();
  if (
    normalizedCode === PENDING_WORKSPACE_EXPAND_EXISTS_CODE ||
    normalizedCode === WORKSPACE_EXPAND_ERROR_PENDING.toLowerCase()
  ) {
    return true;
  }
  const normalized = text.toLowerCase();
  return (
    normalized.includes(PENDING_WORKSPACE_EXPAND_EXISTS) ||
    normalized.includes('pending workspace expansion') ||
    normalized.includes(WORKSPACE_EXPAND_ERROR_PENDING.toLowerCase()) ||
    normalized.includes(PENDING_WORKSPACE_EXPAND_EXISTS_CODE)
  );
}

export function isPendingWorkspaceExpandExistsError(error: unknown): boolean {
  if (error instanceof WorkspaceExpandRequestError) {
    return error.code === WORKSPACE_EXPAND_ERROR_PENDING;
  }
  const message = error instanceof Error ? error.message : String(error || '');
  return looksLikePendingExpandExists(message);
}

function pendingExpandExistsMessage(orderNum?: string): string {
  if (orderNum) {
    return i18n.t('agent.quota.expandPendingExistsWithOrder', { orderNum });
  }
  return i18n.t('agent.quota.expandPendingExists');
}

/** 按当前页面语言解析扩容提交错误文案。 */
export function resolveWorkspaceExpandSubmitError(
  error: unknown,
  translate: (key: string, options?: Record<string, unknown>) => string = (key, options) =>
    i18n.t(key, options),
): string {
  if (isPendingWorkspaceExpandExistsError(error)) {
    const orderNum =
      error instanceof WorkspaceExpandRequestError ? error.orderNum : undefined;
    if (orderNum) {
      return translate('agent.quota.expandPendingExistsWithOrder', { orderNum });
    }
    return translate('agent.quota.expandPendingExists');
  }
  if (error instanceof Error && error.message.trim()) return error.message;
  return translate('agent.quota.expandFailed');
}

class ManagerRequestError extends Error {
  readonly detail: ManagerErrorDetail;
  readonly status: number;

  constructor(status: number, detail: ManagerErrorDetail) {
    super(detail.text);
    this.name = 'ManagerRequestError';
    this.status = status;
    this.detail = detail;
  }
}

async function managerJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await managerAuthenticatedFetch(path, {
    ...init,
    headers: {
      Accept: 'application/json',
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      ...Object.fromEntries(new Headers(init.headers).entries()),
    },
  });
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    // keep null
  }
  if (!response.ok) {
    throw new ManagerRequestError(
      response.status,
      extractManagerErrorDetail(body, `HTTP ${response.status}`),
    );
  }
  const envelope = body as ManagerEnvelope<T>;
  if (!envelope || envelope.code !== 200) {
    throw new ManagerRequestError(
      response.status,
      extractManagerErrorDetail(body, envelope?.message || 'manager request failed'),
    );
  }
  return envelope.data;
}

export async function createWorkspaceExpandRequest(input: {
  clusterId: string;
  groupId: string;
  botId: string;
  requestedLimitBytes: number;
  reason: string;
  usedBytes?: number;
  approverId: string;
}): Promise<WorkspaceExpandCreateResult> {
  try {
    const payload = await managerJson<WorkspaceExpandCreateResult>(
      '/manager-api/v1/user-console/workspace/expand-requests',
      {
        method: 'POST',
        body: JSON.stringify({
          cluster_id: input.clusterId,
          group_id: input.groupId,
          bot_id: input.botId,
          requested_limit_bytes: input.requestedLimitBytes,
          reason: input.reason,
          used_bytes: input.usedBytes,
          approver_id: input.approverId,
        }),
      },
    );
    return {
      order_num: String(payload?.order_num || ''),
      status: String(payload?.status || 'pending'),
    };
  } catch (error) {
    if (error instanceof ManagerRequestError) {
      const { text, code, orderNum } = error.detail;
      if (looksLikePendingExpandExists(text, code)) {
        throw new WorkspaceExpandRequestError(
          WORKSPACE_EXPAND_ERROR_PENDING,
          pendingExpandExistsMessage(orderNum),
          orderNum,
        );
      }
      throw error;
    }
    if (isPendingWorkspaceExpandExistsError(error)) {
      const orderNum =
        error instanceof WorkspaceExpandRequestError ? error.orderNum : undefined;
      throw new WorkspaceExpandRequestError(
        WORKSPACE_EXPAND_ERROR_PENDING,
        pendingExpandExistsMessage(orderNum),
        orderNum,
      );
    }
    throw error;
  }
}

function nextRequestId(): string {
  return `req_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
}

function parseFilenameFromDisposition(header: string | null): string | null {
  if (!header) return null;
  const star = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (star?.[1]) {
    try {
      return decodeURIComponent(star[1].trim());
    } catch {
      return star[1].trim();
    }
  }
  const plain = /filename="([^"]+)"/i.exec(header) || /filename=([^;]+)/i.exec(header);
  return plain?.[1]?.trim() || null;
}

async function authenticatedFetch(input: RequestInfo | URL, init: RequestInit): Promise<Response> {
  if (isEnterprise() && hasManagerSessionCredentials()) {
    const headers = new Headers(init.headers);
    const authorization = headers.get('Authorization');
    const managerAccessToken = getManagerAccessToken();
    if (
      authorization &&
      authorization !== (managerAccessToken ? `Bearer ${managerAccessToken}` : null)
    ) {
      return fetch(input, init);
    }
    return managerAuthenticatedFetch(input, init);
  }
  return fetch(input, init);
}

/** 触发浏览器下载；失败时抛出带 message 的 Error。 */
export async function downloadWorkspaceEntry(
  relativePath: string,
  sessionId?: string | null,
): Promise<void> {
  const requestId = nextRequestId();
  const base = getGatewayHttpBase().replace(/\/+$/, '');
  const url = `${base}/workspace/download?relative_path=${encodeURIComponent(relativePath)}`;
  const response = await authenticatedFetch(url, {
    method: 'GET',
    headers: {
      ...buildRuntimeIdentityHeaders(requestId, withWorkspaceSession({}, sessionId)),
      Accept: '*/*',
    },
  });

  // 成功下载会带 Content-Disposition: attachment；.json 文件的 Content-Type
  // 也是 application/json，不能仅凭 content-type 当成错误信封（否则会报 invalid http envelope）。
  const contentType = (response.headers.get('content-type') || '').toLowerCase();
  const disposition = response.headers.get('content-disposition') || '';
  const isAttachment = /(?:^|;)\s*attachment\b/i.test(disposition);
  if (!response.ok || (contentType.includes('application/json') && !isAttachment)) {
    const text = await response.text();
    let message = `download failed (${response.status})`;
    try {
      const unwrapped = unwrapHttpUnary(JSON.parse(text) as unknown, response.status);
      if (!unwrapped.ok) {
        message = unwrapped.message;
      }
    } catch {
      if (text.trim()) message = text.slice(0, 200);
    }
    throw new Error(message);
  }

  const blob = await response.blob();
  const filename =
    parseFilenameFromDisposition(disposition) ||
    relativePath.split('/').pop() ||
    'download.bin';
  const objectUrl = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.rel = 'noopener';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

export function formatBytes(bytes: number | null | undefined): string {
  // 目录大小未知时后端返回 null；Number(null) 是 0，必须与真正的 0 字节区分开。
  if (bytes == null) return '—';
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return '—';
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  const displayDigits = (value: number): number => (value >= 100 ? 0 : value >= 10 ? 1 : 2);
  let value = n / 1024;
  let unit = 0;
  // 按取整后的数值判断进位：1023.999K 会显示成 1024K，取整后进一级才是 1M。
  while (unit < units.length - 1 && Number(value.toFixed(displayDigits(value))) >= 1024) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(displayDigits(value))} ${units[unit]}`;
}

export function formatPercent(percent: number): string {
  if (!Number.isFinite(percent)) return '0%';
  return `${Math.min(999, Math.max(0, percent)).toFixed(percent >= 10 ? 0 : 1)}%`;
}
