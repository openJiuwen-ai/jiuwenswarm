// 连接器配置页（RegisterMcpPage）提交/回填共用的 `${VAR}` 环境变量占位符纯函数。
//
// 存储契约（见后端 runtime/mcp/state_store.py 与 credential.py resolve_placeholders）：
// state.json 的 headers/env 值里以字面量 `${VAR}` 保存环境变量引用，连接时才从凭证存储/
// 环境替换成真实值。因此：
// - 提交侧：「来自环境变量的标头」「Bearer令牌环境变量」填的是裸变量名，必须包成 `${VAR}`
//   再落库——否则后端当成普通明文原样发送，环境变量引用完全失效（issue #7062/#7342）。
// - 回填侧：编辑时把存储的 headers/env 按占位符形态拆回对应输入区，而不是全部塞进
//   「标头」/「环境变量」（issue #7062 第 2 条）。
//
// 照抄 resolveDetailConnector.ts 的纯函数模式：无副作用、可单测、组件只做接线。

// 变量名字符集与后端 credential.py `_PLACEHOLDER_RE = r"\$\{(\w+)\}"` 对齐：Python 的 \w
// 是 Unicode 感知的（字母/数字/下划线，中文变量名同样可解析），JS 等价写法是 \p{L}\p{N}_
// 加 u 标志。两侧识别集合必须一致——否则含连字符/空格的变量名会被前端包成 `${MY-VAR}`
// 落库并识别为环境变量引用，而后端永不替换，连接时发送字面占位符。非法变量名不再包装，
// 按字面值存储/发送，行为与后端一致、用户可见可诊断。
const ENV_REF_RE = /^\$\{([\p{L}\p{N}_]+)\}$/u;
const BEARER_ENV_REF_RE = /^Bearer\s+\$\{([\p{L}\p{N}_]+)\}$/iu;
const ENV_NAME_RE = /^[\p{L}\p{N}_]+$/u;

/**
 * 裸环境变量名 → `${VAR}` 占位符；已是 `${VAR}` 形态原样返回（幂等）；空/全空白返回空串；
 * 非法变量名（后端无法解析的字符集）原样返回不包装。
 */
export function toEnvPlaceholder(value: string): string {
  const trimmed = String(value ?? '').trim();
  if (!trimmed) return '';
  if (ENV_REF_RE.test(trimmed)) return trimmed;
  if (!ENV_NAME_RE.test(trimmed)) return trimmed;
  return `\${${trimmed}}`;
}

/** 值恰好是 `${VAR}` 时返回变量名，否则返回 null。 */
export function envNameFromPlaceholderValue(value: string): string | null {
  const match = ENV_REF_RE.exec(String(value ?? '').trim());
  return match ? match[1] : null;
}

/** 值是 `Bearer ${VAR}`（大小写不敏感）时返回变量名，否则返回 null。 */
export function bearerEnvNameFromHeaderValue(value: string): string | null {
  const match = BEARER_ENV_REF_RE.exec(String(value ?? '').trim());
  return match ? match[1] : null;
}

export interface HeaderRowInput {
  key: string;
  value: string;
}

/**
 * 提交侧：把「标头」「来自环境变量的标头」「Bearer令牌环境变量」三路输入合并成存储 headers。
 * 普通标头行保持原样（不 trim，与既有行为一致）；环境变量两路包成 `${VAR}` 占位符。
 * 是 splitHeadersForEdit 的逆变换，保证 创建→编辑→保存 的往返稳定。
 */
export function mergeHeadersForSubmit(
  plainRows: HeaderRowInput[],
  fromEnvRows: HeaderRowInput[],
  bearerEnvKey: string,
): Record<string, string> {
  const out: Record<string, string> = {};
  for (const row of plainRows) {
    if (row.key) out[row.key] = row.value;
  }
  for (const row of fromEnvRows) {
    const ref = toEnvPlaceholder(row.value);
    if (row.key && ref) out[row.key] = ref;
  }
  const bearerRef = toEnvPlaceholder(bearerEnvKey);
  if (bearerRef) out.Authorization = `Bearer ${bearerRef}`;
  return out;
}

export interface SplitHeadersForEdit {
  /** Bearer 令牌环境变量的变量名（来自 `Authorization: Bearer ${VAR}`）；无则空串。 */
  bearerEnvKey: string;
  /** 来自环境变量的标头：标头名 → 裸变量名。 */
  fromEnv: Record<string, string>;
  /** 普通字面量标头（含 `***` 等无法识别的值），原样保留。 */
  plain: Record<string, string>;
}

/**
 * 回填侧：把存储的 headers 拆回表单三路输入（issue #7062：编辑重开时不再全部挤进「标头」）。
 * - `Authorization: Bearer ${VAR}` → Bearer令牌环境变量
 * - 值整体是 `${VAR}` → 来自环境变量的标头（存裸变量名）
 * - 其余 → 标头
 */
export function splitHeadersForEdit(headers: Record<string, string>): SplitHeadersForEdit {
  const out: SplitHeadersForEdit = { bearerEnvKey: '', fromEnv: {}, plain: {} };
  for (const [key, value] of Object.entries(headers ?? {})) {
    const raw = String(value ?? '');
    if (!out.bearerEnvKey && String(key).toLowerCase() === 'authorization') {
      const bearerName = bearerEnvNameFromHeaderValue(raw);
      if (bearerName) {
        out.bearerEnvKey = bearerName;
        continue;
      }
    }
    const envName = envNameFromPlaceholderValue(raw);
    if (envName) {
      out.fromEnv[key] = envName;
      continue;
    }
    out.plain[key] = raw;
  }
  return out;
}

export interface SplitEnvForEdit {
  /** 普通环境变量：名 → 值（`${OTHER}` 这类值引用他变量的保持原样）。 */
  direct: Record<string, string>;
  /** 环境变量传递：变量名列表（存储形态是 `NAME=${NAME}`，键与占位符同名）。 */
  passthrough: string[];
}

/**
 * 回填侧：把 stdio env 拆回「环境变量」与「环境变量传递」两路输入。
 * 提交时环境变量传递存成 `NAME=${NAME}`（见 RegisterMcpPage.handleSubmit），
 * 因此仅当值恰好是 `${键名}` 时判定为传递项，避免误吞用户手填的 `${OTHER}` 引用。
 * 非法变量名的传递 key 提交侧按字面值存储（不包装），回填时落「环境变量」直填区，
 * 可见可编辑、往返稳定（评审 NT-12229-R2-001）。
 */
export function splitEnvForEdit(env: Record<string, string>): SplitEnvForEdit {
  const out: SplitEnvForEdit = { direct: {}, passthrough: [] };
  for (const [key, value] of Object.entries(env ?? {})) {
    const raw = String(value ?? '');
    const envName = envNameFromPlaceholderValue(raw);
    if (envName && envName === key) {
      out.passthrough.push(key);
      continue;
    }
    out.direct[key] = raw;
  }
  return out;
}
