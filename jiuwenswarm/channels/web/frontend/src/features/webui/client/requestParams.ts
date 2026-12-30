import type { JsonValue, RequestParamPath } from '../../webuiExtensionsV2/extensionSdkTypes';
import { isJSONData, isRecord, jsonByteLength } from '../protocol/utils';
import { pathsOverlap, validBindingPath } from './bindingPath';

type Params = Record<string, unknown>;
interface Binding {
  owner: AbortSignal;
  sessionId?: string;
  method: string;
  path: string[];
  value: JsonValue;
  release(): void;
}

// Includes optional platform fields even when the native caller omits them.
const RESERVED = new Set(
  `type id method params is_stream request_context headers authorization auth token api_key auth_session
  request_id channel channel_id channel_context session_id user_id group_id bot_id agent_id agent_template_id runtime_template_id
  session_context tenant_id access_token credentials _jiuwenswarm_cross_session
  project_id asset_id team_id team_name name path target target_request_id target_team_id runtime_resume
  metadata trusted_chat_params __jiuwenswarm_chat_params__ ui_language mode work_mode model model_name
  model_id model_params model_selection moa_model_enabled provider api_base project_dir cwd workspace_dir trusted_dirs
  query content message input_mode input_origin assistance_origin answers source interrupt_id intent
  enable_streaming chat_surface attach_only is_supplement supplement_input original_request
  expected_execution_id media_items attachments files skills plugin_names mcp mcp_servers preset_mcp_applied run cron
  attach_goal automation log_as_user runtime_mode event payload package_id activation_generation locale
  agent_template_name agent_group_name execution_settings supports_user_interaction eternal_conversation_enabled
  plan_entry_source plan_approval_kind plan_content plan_language approval_schema evolution_meta activate_response
  group_members team enable_swarmflow swarmflow_budget team_dispatch_mode team_bootstrap_mode team_leader_harness
  team_enable_hitt topic_starter prompt_suggestion skip_a2ui app_role wait_for_result`.split(/\s+/),
);
const MAX_BYTES = 16 * 1024;
const UNPAIRED_SURROGATE = /[\uD800-\uDFFF]/u;
let bindings = new Set<Binding>();

function target(method: string, path: RequestParamPath): string[] {
  const parts = typeof path === 'string' ? path.split('.') : Array.isArray(path) ? [...path] : [];
  if (
    typeof method !== 'string' ||
    !/^[\w-]+(?:\.[\w-]+)*$/.test(method) ||
    !parts.length ||
    !validBindingPath(parts) ||
    parts.some((part) => part.trim() !== part || /[\x00-\x1f\x7f]/.test(part) || UNPAIRED_SURROGATE.test(part)) ||
    RESERVED.has(parts[0]) ||
    // The shared PATCH route selects session.pin by the presence of either field, even when false.
    (method === 'session.rename' && (parts[0] === 'pin' || parts[0] === 'pinned')) ||
    (method === 'chat.send' && parts[0] === 'extension_params' && parts.length === 1)
  ) {
    throw new TypeError('Invalid WebUI request parameter target');
  }
  return parts;
}

function plain(value: unknown): value is Params {
  return isRecord(value) && [Object.prototype, null].includes(Object.getPrototypeOf(value));
}

// Bound traversal before serialization, including repeated references. Read each property only once.
function snapshotValue(input: JsonValue, depth: number): JsonValue {
  let budget = MAX_BYTES;
  function copy(value: JsonValue, level: number): JsonValue {
    budget -= 1;
    if (budget < 0 || level > 8) throw new TypeError('Invalid WebUI request parameter value');
    if (Array.isArray(value)) return Array.from(value, (item) => copy(item, level + 1));
    if (value !== null && typeof value === 'object') {
      if (!plain(value)) throw new TypeError('Expected a JSON object');
      return Object.fromEntries(
        Object.entries(value).map(([key, item]) => {
          if (UNPAIRED_SURROGATE.test(key)) throw new TypeError('Invalid JSON key');
          return [key, copy(item, level + 1)];
        }),
      );
    }
    if (typeof value === 'string') {
      budget -= value.length;
      if (budget < 0) throw new RangeError('WebUI request parameters too large');
      if (UNPAIRED_SURROGATE.test(value)) throw new TypeError('Invalid JSON string');
    }
    return value;
  }
  const result = copy(input, depth);
  if (!isJSONData(result, depth, 8)) throw new TypeError('Invalid WebUI request parameter value');
  return result;
}

// Copy only the ancestors of a new key. Never replace a native leaf or traverse an array.
function add(params: Params, path: string[], value: JsonValue): void {
  let parent = params;
  for (const key of path.slice(0, -1)) {
    const previous = Object.hasOwn(parent, key) ? parent[key] : {};
    if (!plain(previous)) return;
    const next = { ...previous };
    parent[key] = next;
    parent = next;
  }
  const last = path[path.length - 1];
  if (!Object.hasOwn(parent, last)) parent[last] = value;
}

function checkSize(entries: Binding[], next: Binding): void {
  const sessions = next.sessionId ? [next.sessionId] : new Set(entries.map((entry) => entry.sessionId));
  for (const session of sessions) {
    const extra = {};
    for (const entry of entries) {
      if (!entry.sessionId || entry.sessionId === session) add(extra, entry.path, entry.value);
    }
    if (jsonByteLength(extra) > MAX_BYTES) throw new RangeError('WebUI request parameters too large');
  }
}

/** The owner is the actual activation. A new handler of that activation can update its exact target. */
export function pageRequestParams(owner: AbortSignal, lifetime: AbortSignal, sessionId?: string) {
  const context = bindings;
  function write(method: string, input: RequestParamPath, update?: { value: JsonValue }) {
    const path = target(method, input);
    const snapshot = update ? snapshotValue(update.value, path.length - 1) : null;
    if (update && method === 'chat.send' && path[0] === 'extension_params' && path.length === 2 && !plain(snapshot)) {
      throw new TypeError('Expected a chat parameter namespace object');
    }
    lifetime.throwIfAborted();
    if (context !== bindings) throw new DOMException('WebUI request context changed', 'AbortError');
    const entries = [...context].filter(
      (entry) => entry.method === method && (!sessionId || !entry.sessionId || entry.sessionId === sessionId),
    );
    const existing = entries.find((entry) => pathsOverlap(entry.path, path));
    if (
      existing &&
      (existing.owner !== owner || existing.sessionId !== sessionId || existing.path.length !== path.length)
    ) {
      throw new Error('BINDING_CONFLICT');
    }
    if (!update) {
      existing?.release();
      return;
    }
    const next: Binding = {
      owner,
      sessionId,
      method,
      path,
      value: snapshot,
      release() {
        lifetime.removeEventListener('abort', next.release);
        context.delete(next);
      },
    };
    checkSize([...entries.filter((entry) => entry !== existing), next], next);
    existing?.release();
    context.add(next);
    lifetime.addEventListener('abort', next.release, { once: true });
  }

  return {
    set: (method: string, path: RequestParamPath, value: JsonValue) => write(method, path, { value }),
    delete: (method: string, path: RequestParamPath) => write(method, path),
  };
}

export function clearRequestParams(): void {
  for (const entry of bindings) entry.release();
  bindings = new Set();
}

/** Keep the originating context across readiness waits, but read its live values only at dispatch. */
export function requestParamBinder(method: string) {
  const context = bindings;
  return (params?: Params): Params | undefined => {
    if (!context.size) return params;
    if (method === 'chat.send' && params && isChatControl(params)) return params;
    let result: Params | undefined;
    for (const entry of context) {
      if (entry.method !== method || (entry.sessionId && entry.sessionId !== params?.session_id)) continue;
      result ??= { ...params };
      add(result, entry.path, entry.value);
    }
    // The native payload may already occupy part of the server's namespace budget.
    if (
      method === 'chat.send' &&
      result &&
      params?.extension_params &&
      jsonByteLength(result.extension_params) > MAX_BYTES
    ) {
      result.extension_params = params.extension_params;
    }
    return result ?? params;
  };
}

// These native operations share the chat.send method without submitting a new user message.
function isChatControl(params: Params): boolean {
  return Boolean(
    params.attach_only ||
    params.answers ||
    params.activate_response ||
    params.attach_goal ||
    params.is_supplement ||
    params.source ||
    (params.query === '' && !params.content && !params.message),
  );
}
