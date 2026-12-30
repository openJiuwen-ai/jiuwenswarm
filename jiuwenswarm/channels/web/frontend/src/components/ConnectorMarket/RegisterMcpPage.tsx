import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Minus, Plus } from 'lucide-react';
import { isEnterprise } from '../../edition';
import { detailCacheKey, useConnectorStore } from '../../stores/connectorStore';
import { Input } from '../ui/Input/Input';
import { FormPageLayout } from './FormPageLayout';
import { mergeHeadersForSubmit, splitEnvForEdit, splitHeadersForEdit, toEnvPlaceholder } from './mcpFormEnvRefs';

type RemoteTransport = 'streamable-http' | 'sse';
type McpConfigType = 'stdio' | RemoteTransport;

const CUSTOM_CONFIG_BASE_FIELDS = new Set([
  'name', 'transport', 'url', 'headers', 'auth_headers', 'timeout_s', 'enabled',
  'command', 'args', 'env',
]);

interface KeyValueRow {
  id: number;
  key: string;
  value: string;
}

let rowSeq = 0;
function newRow(): KeyValueRow {
  rowSeq += 1;
  return { id: rowSeq, key: '', value: '' };
}

function rowsFromArray(values: string[]): KeyValueRow[] {
  if (values.length === 0) return [newRow()];
  return values.map((v) => ({ ...newRow(), key: v }));
}

function rowsFromRecord(record: Record<string, string>): KeyValueRow[] {
  const entries = Object.entries(record);
  if (entries.length === 0) return [newRow()];
  return entries.map(([k, v]) => ({ ...newRow(), key: k, value: v }));
}

interface ParsedMcpConfig {
  name?: string;
  transport: McpConfigType;
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
  timeoutS?: number;
  customConfig?: Record<string, unknown>;
}

function normalizeRemoteTransport(raw: string): RemoteTransport {
  const value = raw.trim().toLowerCase();
  if (value === 'sse') return 'sse';
  return 'streamable-http';
}

function customConfigFromExtras(extras: Record<string, unknown> | undefined): string {
  if (!extras || Object.keys(extras).length === 0) return '';
  return JSON.stringify(extras, null, 2);
}

function parseCustomConfig(raw: string): { value?: Record<string, unknown>; error?: 'invalid' | 'reserved' } {
  const trimmed = raw.trim();
  if (!trimmed) return { value: {} };
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { error: 'invalid' };
    }
    const obj = parsed as Record<string, unknown>;
    const reserved = Object.keys(obj).filter((key) => CUSTOM_CONFIG_BASE_FIELDS.has(key));
    if (reserved.length > 0) return { error: 'reserved' };
    return { value: obj };
  } catch {
    return { error: 'invalid' };
  }
}

// 兼容业界通用的"mcpServers 包裹"格式，也兼容不带 mcpServers 包裹、直接 {name: {...}} 的写法。
// 企业自定义连接器不开放 stdio：allowStdio=false 时，stdio（仅有 command、无 url）忽略不回填。
function parseJsonPasteConfig(
  raw: string,
  { allowStdio }: { allowStdio: boolean },
): ParsedMcpConfig | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return null;
  }
  if (typeof parsed !== 'object' || parsed === null) return null;
  const root = parsed as Record<string, unknown>;
  const serversObj =
    typeof root.mcpServers === 'object' && root.mcpServers !== null
      ? (root.mcpServers as Record<string, unknown>)
      : root;
  const firstKey = Object.keys(serversObj)[0];
  if (!firstKey) return null;
  const cfgRaw = serversObj[firstKey];
  if (typeof cfgRaw !== 'object' || cfgRaw === null) return null;
  const cfg = cfgRaw as Record<string, unknown>;

  const rawType = typeof cfg.type === 'string'
    ? cfg.type.toLowerCase()
    : typeof cfg.transport === 'string'
      ? cfg.transport.toLowerCase()
      : '';
  const hasUrl = typeof cfg.url === 'string' && cfg.url.trim().length > 0;

  if (!allowStdio) {
    if (rawType === 'stdio' || (!hasUrl && typeof cfg.command === 'string')) {
      return null;
    }
    if (
      rawType
      && rawType !== 'sse'
      && rawType !== 'http'
      && rawType !== 'streamable-http'
      && rawType !== 'streamable_http'
    ) {
      return null;
    }
    if (!hasUrl) return null;
  }

  let transport: McpConfigType;
  if (allowStdio && (rawType === 'stdio' || (!hasUrl && typeof cfg.command === 'string'))) {
    // 单机版：保持原行为，远程统一按 streamable-http（含粘贴里的 sse/http）。
    transport = 'stdio';
  } else if (allowStdio) {
    transport = 'streamable-http';
  } else {
    // 企业版：远程可选 streamable-http / sse。
    transport = normalizeRemoteTransport(rawType || 'streamable-http');
  }

  const result: ParsedMcpConfig = { name: firstKey, transport };
  if (typeof cfg.command === 'string') result.command = cfg.command;
  if (Array.isArray(cfg.args)) result.args = cfg.args.map((a) => String(a));
  if (typeof cfg.env === 'object' && cfg.env !== null) {
    result.env = Object.fromEntries(Object.entries(cfg.env as Record<string, unknown>).map(([k, v]) => [k, String(v)]));
  }
  if (typeof cfg.url === 'string') result.url = cfg.url;
  if (typeof cfg.headers === 'object' && cfg.headers !== null) {
    result.headers = Object.fromEntries(
      Object.entries(cfg.headers as Record<string, unknown>).map(([k, v]) => [k, String(v)]),
    );
  }
  const timeoutRaw = cfg.timeout_s ?? cfg.timeout;
  if (typeof timeoutRaw === 'number' && Number.isFinite(timeoutRaw) && timeoutRaw > 0) {
    result.timeoutS = timeoutRaw;
  }
  const extras = Object.fromEntries(
    Object.entries(cfg).filter(([key]) => !CUSTOM_CONFIG_BASE_FIELDS.has(key) && key !== 'type' && key !== 'timeout'),
  );
  if (Object.keys(extras).length > 0) result.customConfig = extras;
  return result;
}

interface RegisterMcpPageProps {
  onBack: () => void;
  onRegistered: () => void;
  /**
   * 编辑已有自定义 MCP 时传入原名字——按 MCP 接口文档 §9"自定义 MCP 编辑流程"：name 只读，
   * 表单从 mcp.show(name) 回填，提交时仍调 mcp.register_custom(同名, 新配置)，后端按同名识别成
   * "编辑"（先 remove 旧 live 实例再用新配置注册），不是走一个独立的 update 接口。不传就是原有
   * 的"新建"流程。
   */
  editName?: string;
}

// 连接器名称同时作为自定义 MCP 的 server 标识（state.json 的 name / server_id_scope），
// 与技能名、定时任务名保持同一档 64 字符上限；超长名称会在卡片标题和 tooltip 里溢出。
const NAME_MAX_LENGTH = 64;

const JSON_EXAMPLE_STDIO = `// 示例:
// {
//   "mcpServers": {
//     "example-server": {
//       "command": "npx",
//       "args": [
//         "-y",
//         "mcp-server-example"
//       ]
//     }
//   }
// }`;

const JSON_EXAMPLE_HTTP = `// 示例:
// {
//   "mcpServers": {
//     "example-server": {
//       "type": "streamable-http",
//       "url": "https://mcp.example.com/mcp",
//       "headers": {
//         "Authorization": "Bearer xxx"
//       }
//     }
//   }
// }`;

export function RegisterMcpPage({ onBack, onRegistered, editName }: RegisterMcpPageProps) {
  const { t } = useTranslation();
  // 企业自定义连接器不开放 stdio；单机版保留 stdio + 远程。
  const httpOnly = isEnterprise();
  const registerCustom = useConnectorStore((s) => s.registerCustom);
  const detail = useConnectorStore((s) =>
    editName ? s.detailCache[detailCacheKey(editName)] : undefined,
  );
  const loadDetail = useConnectorStore((s) => s.loadDetail);
  const [type, setType] = useState<McpConfigType>(httpOnly ? 'streamable-http' : 'stdio');
  const [name, setName] = useState('');
  const [command, setCommand] = useState('');
  const [url, setUrl] = useState('');
  const [timeoutS, setTimeoutS] = useState('');
  const [customConfig, setCustomConfig] = useState('');
  const [bearerEnvKey, setBearerEnvKey] = useState('');
  const [args, setArgs] = useState<KeyValueRow[]>([newRow()]);
  const [env, setEnv] = useState<KeyValueRow[]>([newRow()]);
  const [envPassthrough, setEnvPassthrough] = useState<KeyValueRow[]>([newRow()]);
  const [httpHeaders, setHttpHeaders] = useState<KeyValueRow[]>([newRow()]);
  const [httpHeadersFromEnv, setHttpHeadersFromEnv] = useState<KeyValueRow[]>([newRow()]);
  const [jsonPaste, setJsonPaste] = useState('');
  const [creating, setCreating] = useState(false);
  const [backfilled, setBackfilled] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<{
    name?: boolean;
    command?: boolean;
    url?: boolean;
    timeout?: boolean;
    customConfig?: 'invalid' | 'reserved';
  }>({});

  const clearFieldError = (key: keyof typeof fieldErrors) =>
    setFieldErrors((prev) => (prev[key] ? { ...prev, [key]: undefined } : prev));

  useEffect(() => {
    if (!editName) return;
    void loadDetail(editName, { refresh: true, sourceId: undefined });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editName]);

  useEffect(() => {
    if (!editName || !detail || backfilled) return;
    setName(detail.name);
    if (httpOnly) {
      setType(normalizeRemoteTransport(detail.transport || 'streamable-http'));
      if (detail.timeoutS != null && detail.timeoutS > 0) setTimeoutS(String(detail.timeoutS));
      const extras: Record<string, unknown> = {};
      if (detail.dynamicTokenUrl) extras.dynamic_token_url = detail.dynamicTokenUrl;
      if (typeof detail.sslVerify === 'boolean') extras.ssl_verify = detail.sslVerify;
      if (typeof detail.serverTlsVerify === 'boolean') extras.server_tls_verify = detail.serverTlsVerify;
      if (Object.keys(extras).length > 0) setCustomConfig(customConfigFromExtras(extras));
    } else if (detail.transport === 'streamable-http' || detail.transport === 'sse') {
      // 单机版用户面保持原交互：远程一律按 streamable-http 展示。
      setType('streamable-http');
    } else {
      setType('stdio');
      if (detail.command) setCommand(detail.command);
      if (detail.args) setArgs(rowsFromArray(detail.args));
      if (detail.env) {
        // #7062：环境变量传递存的 `NAME=${NAME}` 拆回「环境变量传递」，
        // 普通环境变量（含 ${OTHER} 这类值引用）留在「环境变量」。
        const { direct, passthrough } = splitEnvForEdit(detail.env);
        setEnv(rowsFromRecord(direct));
        if (passthrough.length > 0) setEnvPassthrough(rowsFromArray(passthrough));
      }
    }
    if (detail.url) setUrl(detail.url);
    if (detail.headers) {
      if (httpOnly) {
        setHttpHeaders(rowsFromRecord(detail.headers));
      } else {
        // #7062：编辑回填时把存储 headers 拆回「Bearer令牌环境变量 / 标头 / 来自环境变量的
        // 标头」三路输入，而不是全部挤进「标头」（环境变量引用的存储形态是字面量
        // `${VAR}` 占位符，见 mcpFormEnvRefs.ts；企业版只有单一「请求头」，维持原样）。
        const split = splitHeadersForEdit(detail.headers);
        setHttpHeaders(rowsFromRecord(split.plain));
        if (Object.keys(split.fromEnv).length > 0) setHttpHeadersFromEnv(rowsFromRecord(split.fromEnv));
        if (split.bearerEnvKey) setBearerEnvKey(split.bearerEnvKey);
      }
    }
    setBackfilled(true);
  }, [editName, detail, backfilled, httpOnly]);

  function handleJsonPasteChange(value: string) {
    setJsonPaste(value);
    const parsed = parseJsonPasteConfig(value, { allowStdio: !httpOnly });
    if (!parsed) return;
    if (parsed.name) setName(parsed.name.slice(0, NAME_MAX_LENGTH));
    if (httpOnly) {
      setType(parsed.transport === 'stdio' ? 'streamable-http' : parsed.transport);
      if (parsed.timeoutS !== undefined) setTimeoutS(String(parsed.timeoutS));
      if (parsed.customConfig !== undefined) setCustomConfig(customConfigFromExtras(parsed.customConfig));
    } else {
      setType(parsed.transport === 'stdio' ? 'stdio' : 'streamable-http');
      if (parsed.command !== undefined) setCommand(parsed.command);
      if (parsed.args !== undefined) setArgs(rowsFromArray(parsed.args));
      if (parsed.env !== undefined) {
        const { direct, passthrough } = splitEnvForEdit(parsed.env);
        setEnv(rowsFromRecord(direct));
        // 与 headers 三路的整体覆盖语义一致：粘贴的 JSON 带 env 时，「环境变量传递」
        // 也无条件覆盖（无传递项则重置为一行空行），不残留用户此前手填的行。
        setEnvPassthrough(rowsFromArray(passthrough));
      }
    }
    if (parsed.url !== undefined) setUrl(parsed.url);
    if (parsed.headers !== undefined) {
      if (httpOnly) {
        setHttpHeaders(rowsFromRecord(parsed.headers));
      } else {
        // 与编辑回填同一套拆分：粘贴 JSON 里的 ${VAR} / Bearer ${VAR} 落进对应输入区，
        // 粘贴内容视为三路输入的整体覆盖。
        const split = splitHeadersForEdit(parsed.headers);
        setHttpHeaders(rowsFromRecord(split.plain));
        setHttpHeadersFromEnv(rowsFromRecord(split.fromEnv));
        setBearerEnvKey(split.bearerEnvKey);
      }
    }
  }

  async function handleSubmit() {
    if (creating) return;
    const effectiveType: McpConfigType = httpOnly
      ? (type === 'stdio' ? 'streamable-http' : type)
      : (type === 'sse' ? 'streamable-http' : type);
    const parsedCustom = httpOnly ? parseCustomConfig(customConfig) : { value: {} as Record<string, unknown> };
    const nextErrors = {
      name: !name.trim(),
      command: effectiveType === 'stdio' && !command.trim(),
      url: effectiveType !== 'stdio' && !url.trim(),
      timeout: httpOnly && Boolean(timeoutS.trim()) && (!(Number(timeoutS.trim()) > 0)),
      customConfig: httpOnly ? parsedCustom.error : undefined,
    };
    if (
      nextErrors.name
      || nextErrors.command
      || nextErrors.url
      || nextErrors.timeout
      || nextErrors.customConfig
    ) {
      setFieldErrors(nextErrors);
      return;
    }
    setFieldErrors({});

    const stdioEnv: Record<string, string> = Object.fromEntries(env.filter((r) => r.key).map((r) => [r.key, r.value]));
    // 与标头链路口径一致（评审 NT-12229-R2-001）：传递 key 同样过 toEnvPlaceholder——
    // 合法变量名照旧存 `NAME=${NAME}`；非法名（如 MY-VAR）不再盲目包装（后端 \w+
    // 占位符正则匹配不上、永不替换），按字面值存储，用户可见可诊断。
    for (const row of envPassthrough) {
      if (row.key) stdioEnv[row.key] = toEnvPlaceholder(row.key);
    }

    // #7062/#7342：环境变量引用必须以字面量 `${VAR}` 存储——后端 resolve_placeholders 连接时
    // 只替换这一形态。旧实现存了裸变量名（Bearer 令牌还被 JS 模板字符串拼成了 "Bearer VAR"），
    // 既会被当成明文原样发送，编辑回填时也无法与普通标头区分。
    const httpHeaderMap: Record<string, string> = httpOnly
      ? Object.fromEntries(httpHeaders.filter((r) => r.key).map((r) => [r.key, r.value]))
      : mergeHeadersForSubmit(httpHeaders, httpHeadersFromEnv, bearerEnvKey);

    const registerParams: Parameters<typeof registerCustom>[0] = {
      name,
      transport: effectiveType,
      command: effectiveType === 'stdio' ? command : undefined,
      args: effectiveType === 'stdio' ? args.map((r) => r.key).filter(Boolean) : undefined,
      env: effectiveType === 'stdio' ? stdioEnv : undefined,
      url: effectiveType !== 'stdio' ? url : undefined,
      headers:
        effectiveType !== 'stdio' && Object.keys(httpHeaderMap).length > 0
          ? httpHeaderMap
          : undefined,
    };
    // 企业版才下发扩展字段；单机版省略这些 key，后端不改动既有可选字段。
    if (httpOnly) {
      const extras = parsedCustom.value ?? {};
      const dynamicTokenUrl = typeof extras.dynamic_token_url === 'string'
        ? extras.dynamic_token_url.trim()
        : '';
      registerParams.timeoutS = timeoutS.trim() ? Number(timeoutS.trim()) : null;
      registerParams.dynamicTokenUrl = dynamicTokenUrl || null;
      registerParams.sslVerify = typeof extras.ssl_verify === 'boolean' ? extras.ssl_verify : null;
      registerParams.serverTlsVerify = typeof extras.server_tls_verify === 'boolean' ? extras.server_tls_verify : null;
    }

    setCreating(true);
    // 编辑模式传入场景标识，成功 Toast 区分"已创建"/"已保存"（#8214）。
    await registerCustom(registerParams, { isEdit: Boolean(editName) });
    setCreating(false);
    onRegistered();
  }

  const showStdioFields = !httpOnly && type === 'stdio';
  // 单机版保持原条件：仅 streamable-http 时展示远程字段（勿用 type !== 'stdio'，避免误伤界面）。
  const showHttpFields = httpOnly || type === 'streamable-http';

  return (
    <FormPageLayout
      onBack={onBack}
      title={t(editName ? 'connectorMarket.registerMcp.editTitle' : 'connectorMarket.registerMcp.title')}
      testId="connector-market-register-mcp-page"
      contentClassName="page-shell max-w-5xl"
      onConfirm={handleSubmit}
      cancelLabel={t('connectorMarket.common.cancel')}
      confirmLabel={
        creating
          ? t(editName ? 'connectorMarket.registerMcp.saving' : 'connectorMarket.registerMcp.creating')
          : t('connectorMarket.common.confirm')
      }
      confirmLoading={creating}
    >
      <Field
        label={t('connectorMarket.registerMcp.name')}
        error={fieldErrors.name ? t('connectorMarket.create.fieldRequired') : undefined}
      >
        <Input
          value={name}
          onChange={(nextName) => {
            setName(nextName);
            clearFieldError('name');
          }}
          readOnly={!!editName}
          disabled={!!editName}
          invalid={fieldErrors.name}
          maxLength={NAME_MAX_LENGTH}
          showCounter={!editName}
          counterTestId="connector-market-register-mcp-name-counter"
          data-testid="connector-market-register-mcp-name"
        />
      </Field>

      {httpOnly ? (
        <Field label={t('connectorMarket.registerMcp.type')}>
          <div className="flex flex-wrap gap-[2px]">
            {(
              [
                { key: 'streamable-http' as const, label: t('connectorMarket.registerMcp.typeHttp') },
                { key: 'sse' as const, label: t('connectorMarket.registerMcp.typeSse') },
              ]
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => setType(opt.key)}
                aria-pressed={type === opt.key}
                data-testid="connector-market-register-mcp-type"
                data-variant={opt.key}
                className={`rounded-[6px] px-6 py-[5px] text-[14px] leading-[22px] ${type === opt.key ? 'bg-[color:var(--color-chat-accent)] text-text-inverse' : 'bg-bg-muted text-text-weak'}`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </Field>
      ) : (
        <Field label={t('connectorMarket.registerMcp.type')}>
          <div className="flex gap-[2px]">
            {(
              [
                { key: 'stdio' as const, label: t('connectorMarket.registerMcp.typeStdio') },
                { key: 'streamable-http' as const, label: t('connectorMarket.registerMcp.typeHttp') },
              ]
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => setType(opt.key)}
                aria-pressed={type === opt.key}
                data-testid="connector-market-register-mcp-type"
                data-variant={opt.key}
                className={`rounded-[6px] px-6 py-[5px] text-[14px] leading-[22px] ${type === opt.key ? 'bg-[color:var(--color-chat-accent)] text-text-inverse' : 'bg-bg-muted text-text-weak'}`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </Field>
      )}

      {showStdioFields ? (
        <>
          <Field
            label={t('connectorMarket.registerMcp.command')}
            error={fieldErrors.command ? t('connectorMarket.create.fieldRequired') : undefined}
          >
            <Input
              value={command}
              onChange={(nextCommand) => {
                setCommand(nextCommand);
                clearFieldError('command');
              }}
              placeholder="dev-mcp serve-sqlite"
              invalid={fieldErrors.command}
              data-testid="connector-market-register-mcp-command"
            />
          </Field>
          <KeyValueField
            label={t('connectorMarket.registerMcp.args')}
            optional
            single
            rows={args}
            onChange={setArgs}
            placeholderKey={t('connectorMarket.registerMcp.pleaseInput')}
            keyTestId="connector-market-register-mcp-args-key"
          />
          <KeyValueField
            label={t('connectorMarket.registerMcp.env')}
            optional
            rows={env}
            onChange={setEnv}
            placeholderKey={t('connectorMarket.registerMcp.key')}
            placeholderValue={t('connectorMarket.registerMcp.value')}
            keyTestId="connector-market-register-mcp-env-key"
            valueTestId="connector-market-register-mcp-env-value"
          />
          <KeyValueField
            label={t('connectorMarket.registerMcp.envPassthrough')}
            optional
            hint={t('connectorMarket.registerMcp.envPassthroughHint')}
            single
            rows={envPassthrough}
            onChange={setEnvPassthrough}
            placeholderKey={t('connectorMarket.registerMcp.envPassthroughPlaceholder')}
            keyTestId="connector-market-register-mcp-env-passthrough-key"
          />
        </>
      ) : null}

      {showHttpFields ? (
        <>
          <Field label="URL" error={fieldErrors.url ? t('connectorMarket.create.fieldRequired') : undefined}>
            <Input
              value={url}
              onChange={(nextUrl) => {
                setUrl(nextUrl);
                clearFieldError('url');
              }}
              placeholder="https://mcp.example.com/mcp"
              invalid={fieldErrors.url}
              data-testid="connector-market-register-mcp-url"
            />
          </Field>
          {httpOnly ? (
            <KeyValueField
              label={t('connectorMarket.registerMcp.headersRequest')}
              hint={t('connectorMarket.registerMcp.headersHint')}
              rows={httpHeaders}
              onChange={setHttpHeaders}
              placeholderKey={t('connectorMarket.registerMcp.key')}
              placeholderValue={t('connectorMarket.registerMcp.value')}
              keyTestId="connector-market-register-mcp-headers-key"
              valueTestId="connector-market-register-mcp-headers-value"
            />
          ) : (
            <>
              <Field
                label={t('connectorMarket.registerMcp.bearerTokenEnvKey')}
                optional
                hint={t('connectorMarket.registerMcp.bearerTokenEnvKeyHint')}
              >
                <Input
                  value={bearerEnvKey}
                  onChange={setBearerEnvKey}
                  placeholder="MCP_BEARER_TOKEN"
                  data-testid="connector-market-register-mcp-bearer-key"
                />
              </Field>
              <KeyValueField
                label={t('connectorMarket.registerMcp.headers')}
                optional
                rows={httpHeaders}
                onChange={setHttpHeaders}
                placeholderKey={t('connectorMarket.registerMcp.key')}
                placeholderValue={t('connectorMarket.registerMcp.value')}
                keyTestId="connector-market-register-mcp-headers-key"
                valueTestId="connector-market-register-mcp-headers-value"
              />
              <KeyValueField
                label={t('connectorMarket.registerMcp.headersFromEnv')}
                optional
                rows={httpHeadersFromEnv}
                onChange={setHttpHeadersFromEnv}
                placeholderKey={t('connectorMarket.registerMcp.key')}
                placeholderValue={t('connectorMarket.registerMcp.headersFromEnvValuePlaceholder')}
                keyTestId="connector-market-register-mcp-headers-from-env-key"
                valueTestId="connector-market-register-mcp-headers-from-env-value"
              />
            </>
          )}
          {httpOnly ? (
            <Field
              label={t('connectorMarket.registerMcp.timeoutS')}
              error={fieldErrors.timeout ? t('connectorMarket.registerMcp.timeoutInvalid') : undefined}
            >
              <Input
                value={timeoutS}
                onChange={(nextTimeout) => {
                  setTimeoutS(nextTimeout);
                  clearFieldError('timeout');
                }}
                placeholder={t('connectorMarket.registerMcp.timeoutSHint')}
                invalid={fieldErrors.timeout}
                data-testid="connector-market-register-mcp-timeout"
              />
            </Field>
          ) : null}
          {httpOnly ? (
            <div className="mb-4">
              <label className="mb-1.5 block text-[13px] font-medium text-text">
                {t('connectorMarket.registerMcp.customConfig')}
              </label>
              <p className="mb-2 text-[12px] leading-[18px] text-text-muted">
                {t('connectorMarket.registerMcp.customConfigHint')}
              </p>
              <textarea
                value={customConfig}
                onChange={(event) => {
                  setCustomConfig(event.target.value);
                  clearFieldError('customConfig');
                }}
                rows={5}
                className="w-full resize-none rounded-[8px] border border-border bg-connector-json-paste-surface px-3 py-2 font-mono text-[12px] leading-5 text-text-muted outline-none focus:border-border-hover"
                data-testid="connector-market-register-mcp-custom-config"
              />
              {fieldErrors.customConfig === 'invalid' ? (
                <p className="mt-1 text-[11px] leading-4 text-danger">
                  {t('connectorMarket.registerMcp.customConfigInvalid')}
                </p>
              ) : null}
              {fieldErrors.customConfig === 'reserved' ? (
                <p className="mt-1 text-[11px] leading-4 text-danger">
                  {t('connectorMarket.registerMcp.customConfigReserved')}
                </p>
              ) : null}
            </div>
          ) : null}
        </>
      ) : null}

      <div className="mb-6">
        <label className="mb-1 block text-[13px] font-medium text-text">
          {t('connectorMarket.registerMcp.addJson')}
          <OptionalSuffix />
        </label>
        <p className="mb-2 text-[12px] leading-[18px] text-text-muted">
          {t(
            httpOnly
              ? 'connectorMarket.registerMcp.addJsonHintHttpOnly'
              : 'connectorMarket.registerMcp.addJsonHint',
          )}
        </p>
        <textarea
          value={jsonPaste}
          onChange={(event) => handleJsonPasteChange(event.target.value)}
          placeholder={httpOnly ? JSON_EXAMPLE_HTTP : JSON_EXAMPLE_STDIO}
          rows={10}
          className="w-full resize-none rounded-[8px] border border-border bg-connector-json-paste-surface px-3 py-2 font-mono text-[12px] leading-5 text-text-muted outline-none focus:border-border-hover"
          data-testid="connector-market-register-mcp-json"
        />
      </div>
    </FormPageLayout>
  );
}

// #7062：非必填字段在 label 后追加统一的"（可选）"标识（企业版 hint 已带"可选。"前缀的字段
// 不重复挂，见各调用点）。样式继承 label 本身——与专家管理等表单把"（可选）"直接写进
// label 文案的既有观感保持一致，不做减淡处理。
function OptionalSuffix() {
  const { t } = useTranslation();
  return <span className="ml-0.5">{t('connectorMarket.registerMcp.optional')}</span>;
}

function Field({
  label,
  optional,
  hint,
  error,
  children,
}: {
  label: string;
  optional?: boolean;
  hint?: string;
  error?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="mb-4">
      <label className="mb-1.5 block text-[13px] font-medium text-text">
        {label}
        {optional ? <OptionalSuffix /> : null}
      </label>
      {hint ? <p className="mb-2 text-[12px] leading-[18px] text-text-muted">{hint}</p> : null}
      {children}
      {error && <p className="mt-1 text-[11px] leading-4 text-danger">{error}</p>}
    </div>
  );
}

function KeyValueField({
  label,
  hint,
  optional,
  rows,
  onChange,
  single,
  placeholderKey,
  placeholderValue,
  keyTestId,
  valueTestId,
}: {
  label: string;
  hint?: string;
  optional?: boolean;
  rows: KeyValueRow[];
  onChange: (rows: KeyValueRow[]) => void;
  single?: boolean;
  placeholderKey: string;
  placeholderValue?: string;
  keyTestId?: string;
  valueTestId?: string;
}) {
  const { t } = useTranslation();
  return (
    <div className="mb-4">
      <label className="mb-1.5 block text-[13px] font-medium text-text">
        {label}
        {optional ? <OptionalSuffix /> : null}
      </label>
      {hint ? <p className="mb-2 text-[12px] leading-[18px] text-text-muted">{hint}</p> : null}
      <div className="flex flex-col gap-2">
        {rows.map((row) => (
          <div key={row.id} className="flex items-center gap-2">
            <Input
              value={row.key}
              onChange={(nextKey) => onChange(rows.map((r) => (r.id === row.id ? { ...r, key: nextKey } : r)))}
              placeholder={placeholderKey}
              rootClassName="min-w-0 flex-1"
              data-testid={keyTestId}
              data-variant={row.id}
            />
            {!single && (
              <Input
                value={row.value}
                onChange={(nextValue) =>
                  onChange(rows.map((r) => (r.id === row.id ? { ...r, value: nextValue } : r)))
                }
                placeholder={placeholderValue}
                rootClassName="min-w-0 flex-1"
                data-testid={valueTestId}
                data-variant={row.id}
              />
            )}
            <button
              type="button"
              disabled={rows.length <= 1}
              onClick={() => onChange(rows.filter((r) => r.id !== row.id))}
              aria-label={t('connectorMarket.registerMcp.removeRow')}
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded border border-border text-text-muted hover:border-border-hover disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:border-border"
              data-testid={keyTestId ? `${keyTestId}-remove-btn-${row.id}` : undefined}
            >
              <Minus size={13} />
            </button>
            <button
              type="button"
              onClick={() => onChange([...rows, newRow()])}
              aria-label={t('connectorMarket.registerMcp.addRow')}
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded border border-border text-text-muted hover:border-border-hover"
              data-testid={keyTestId ? `${keyTestId}-add-btn-${row.id}` : undefined}
            >
              <Plus size={13} />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
