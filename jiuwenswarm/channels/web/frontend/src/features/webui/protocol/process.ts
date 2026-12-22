/**
 * 协议处理链：消息检查 → 树校验/规范化 → 结构化结果。
 * 全部是纯函数：不读业务状态、不操作 DOM、不写实例状态。
 */

import { isPageOnlySlot, type WebUICatalog } from '../catalog/types.ts';
import { WEBUI_COMPONENT_SCHEMA_VERSION, type WebUIPreferenceBinding } from '../contracts/wire.ts';
import type {
  WebUINormalizedClearFrame,
  WebUINormalizedErrorFrame,
  WebUINormalizedRenderFrame,
  WebUINormalizedTarget,
} from '../contracts/normalized.ts';
import {
  protocolOk,
  protocolReject,
  protocolUnsupported,
  type WebUIProtocolResult,
} from '../contracts/results.ts';
import { DEFAULT_WEBUI_LIMITS, type WebUILimits } from './limits.ts';
import { normalizeSlotTree } from './normalizeTree.ts';
import { publishedWebUIAssetPackage } from '../../webuiExtensionsV2/packagePaths.ts';
import { freezeJSON, isJSONData, isRecord, jsonByteLength, readNonEmptyString, utf8ByteLength } from './utils.ts';

const MAX_OPEN_WHEN_ITEMS = 16;
const OPEN_WHEN_TOKEN_RE =
  /^(?:file|(?:tool\.call|tool\.done|subagent):(?:\*|[A-Za-z0-9_.:/-]+\*?)|mode:[A-Za-z0-9_-]+)$/;

export interface WebUIProtocol {
  readonly catalog: WebUICatalog;
  readonly limits: WebUILimits;
  processRenderFrame(input: unknown): WebUIProtocolResult<WebUINormalizedRenderFrame>;
  processClearFrame(input: unknown): WebUIProtocolResult<WebUINormalizedClearFrame>;
  processErrorFrame(input: unknown): WebUIProtocolResult<WebUINormalizedErrorFrame>;
}

export function createProtocolPipeline(
  catalog: WebUICatalog,
  limits: WebUILimits = DEFAULT_WEBUI_LIMITS,
  source: 'service' | 'page' = 'service',
): WebUIProtocol {
  return {
    catalog,
    limits,
    processRenderFrame: (input) => processRenderFrame(input, catalog, limits, source),
    processClearFrame: (input) => processClearFrame(input, catalog, limits, source),
    processErrorFrame: (input) => processErrorFrame(input, catalog, limits, source),
  };
}

export function processRenderFrame(
  input: unknown,
  catalog: WebUICatalog,
  limits: WebUILimits = DEFAULT_WEBUI_LIMITS,
  source: 'service' | 'page' = 'service',
): WebUIProtocolResult<WebUINormalizedRenderFrame> {
  if (!isRecord(input)) {
    return protocolReject('SCHEMA_ERROR', 'render frame must be an object');
  }
  const sizeFailure = checkFrameSize(input, limits);
  if (sizeFailure) {
    return sizeFailure;
  }

  const target = readTarget(input.target, catalog, limits, source);
  if (!target.ok) {
    return target;
  }
  const revision = readRevision(input.revision, 'revision');
  if (!revision.ok) {
    return revision;
  }

  if (typeof input.schema_version !== 'number') {
    return protocolReject('SCHEMA_ERROR', 'schema_version is required');
  }
  if (input.schema_version !== WEBUI_COMPONENT_SCHEMA_VERSION) {
    return protocolUnsupported(
      'UNSUPPORTED_SCHEMA_VERSION',
      `unsupported schema_version: ${input.schema_version}`,
    );
  }

  if (input.mode !== 'replace') {
    return protocolUnsupported('UNSUPPORTED_MODE', `unsupported mode: ${String(input.mode)}`);
  }
  if (!isJSONData(input)) return protocolReject('SCHEMA_ERROR', 'frame must contain only plain JSON data');

  const visibleWhen = input.visible_when;
  let visibility: WebUIPreferenceBinding | null = null;
  if (visibleWhen !== undefined) {
    visibility = readPreferenceBinding(visibleWhen);
    // The preference is stored under the trusted package of the target, so that identity is required.
    if (!visibility || !target.value.packageId) {
      return protocolReject('SCHEMA_ERROR', 'invalid visible_when preference binding');
    }
  }

  if (input.activation_generation !== undefined && (typeof input.activation_generation !== 'string'
    || !input.activation_generation.trim())) {
    return protocolReject('SCHEMA_ERROR', 'invalid activation_generation');
  }

  const openWhenRaw = input.open_when;
  let openWhen: readonly string[] | undefined;
  if (openWhenRaw !== undefined) {
    if (target.value.slotId !== 'conversation.panel.right' || !target.value.packageId) {
      return protocolReject('SCHEMA_ERROR', 'open_when is only allowed for conversation.panel.right');
    }
    if (!Array.isArray(openWhenRaw) || openWhenRaw.length < 1 || openWhenRaw.length > MAX_OPEN_WHEN_ITEMS) {
      return protocolReject('SCHEMA_ERROR', 'invalid open_when trigger list');
    }
    const normalizedTokens: string[] = [];
    for (const rawToken of openWhenRaw) {
      if (typeof rawToken !== 'string') {
        return protocolReject('SCHEMA_ERROR', 'invalid open_when token');
      }
      const token = rawToken.trim();
      if (
        !token ||
        utf8ByteLength(token) > 128 ||
        /[\uD800-\uDFFF]/u.test(token) ||
        !OPEN_WHEN_TOKEN_RE.test(token)
      ) {
        return protocolReject('SCHEMA_ERROR', 'invalid open_when token');
      }
      normalizedTokens.push(token);
    }
    openWhen = freezeJSON(normalizedTokens);
  }

  if (input.root === null || input.root === undefined) {
    return protocolReject('SCHEMA_ERROR', 'render tree is required');
  }
  const root: unknown = JSON.parse(JSON.stringify(input.root));
  const { result: tree } = normalizeSlotTree(root, catalog, limits, target.value.slotId, (node) => {
    if (
      catalog.getSlot(target.value.slotId)?.pageContext === 'conversationListItem' &&
      (Object.keys(node.events).length || (node.component === 'Image' && node.props.preview !== false))
    ) {
      return 'Conversation list decorations must be non-interactive';
    }
    if (node.component !== 'ApplicationSurface' || showsOwnPage(node.props.src, target.value.packageId)) {
      return undefined;
    }
    return 'ApplicationSurface must use its own package assets';
  });
  if (!tree.ok) return tree;

  return protocolOk({
    kind: 'render',
    ...(typeof input.activation_generation === 'string' ? { activationGeneration: input.activation_generation } : {}),
    target: target.value,
    revision: revision.value,
    schemaVersion: input.schema_version,
    tree: freezeJSON(tree.value.tree),
    nodeCount: tree.value.nodeCount,
    ...(visibility ? { visibleWhen: freezeJSON(visibility) } : {}),
    ...(openWhen !== undefined ? { openWhen } : {}),
  });
}

/**
 * The one rule for an instance visibility binding. Service frames carry it as `visible_when`; a render
 * from a page package passes the same structure as `visibleWhen`. Null when the value is not a binding.
 */
export function readPreferenceBinding(value: unknown): WebUIPreferenceBinding | null {
  if (
    !isRecord(value) ||
    Object.keys(value).length !== 2 ||
    typeof value.key !== 'string' ||
    !value.key.trim() ||
    utf8ByteLength(value.key) > 128 ||
    /[\uD800-\uDFFF]/u.test(value.key) ||
    typeof value.default !== 'boolean'
  ) {
    return null;
  }
  return { key: value.key, default: value.default };
}

export function processClearFrame(
  input: unknown,
  catalog: WebUICatalog,
  limits: WebUILimits = DEFAULT_WEBUI_LIMITS,
  source: 'service' | 'page' = 'service',
): WebUIProtocolResult<WebUINormalizedClearFrame> {
  if (!isRecord(input)) {
    return protocolReject('SCHEMA_ERROR', 'clear frame must be an object');
  }
  if (Object.prototype.hasOwnProperty.call(input, 'visible_when')) {
    return protocolReject('SCHEMA_ERROR', 'clear frame must not include visible_when');
  }
  if (Object.prototype.hasOwnProperty.call(input, 'open_when')) {
    return protocolReject('SCHEMA_ERROR', 'clear frame must not include open_when');
  }
  const sizeFailure = checkFrameSize(input, limits);
  if (sizeFailure) {
    return sizeFailure;
  }
  const target = readTarget(input.target, catalog, limits, source);
  if (!target.ok) {
    return target;
  }
  const revision = readRevision(input.revision, 'revision');
  if (!revision.ok) {
    return revision;
  }
  if (input.reason !== undefined && typeof input.reason !== 'string') {
    return protocolReject('SCHEMA_ERROR', 'reason must be a string');
  }
  return protocolOk({
    kind: 'clear',
    target: target.value,
    revision: revision.value,
    reason: typeof input.reason === 'string' ? input.reason : '',
  });
}

export function processErrorFrame(
  input: unknown,
  catalog: WebUICatalog,
  limits: WebUILimits = DEFAULT_WEBUI_LIMITS,
  source: 'service' | 'page' = 'service',
): WebUIProtocolResult<WebUINormalizedErrorFrame> {
  if (!isRecord(input)) {
    return protocolReject('SCHEMA_ERROR', 'error frame must be an object');
  }
  const sizeFailure = checkFrameSize(input, limits);
  if (sizeFailure) {
    return sizeFailure;
  }
  const target = readTarget(input.target, catalog, limits, source);
  if (!target.ok) {
    return target;
  }

  let revision = 0;
  if (input.revision !== undefined) {
    const parsedRevision = readRevision(input.revision, 'revision');
    if (!parsedRevision.ok) {
      return parsedRevision;
    }
    revision = parsedRevision.value;
  }

  const code = readNonEmptyString(input.code);
  if (!code) {
    return protocolReject('SCHEMA_ERROR', 'error code is required');
  }
  if (input.message !== undefined && typeof input.message !== 'string') {
    return protocolReject('SCHEMA_ERROR', 'error message must be a string');
  }
  // Optional translation hint. A malformed hint is dropped rather than failing the frame,
  // so the fallback message is still shown.
  const detailKey = readNonEmptyString(input.detail_key);
  const detailParams: Record<string, string | number | boolean> = {};
  if (detailKey && isRecord(input.detail_params)) {
    for (const [name, value] of Object.entries(input.detail_params)) {
      if (typeof value === 'string' || typeof value === 'boolean'
        || (typeof value === 'number' && Number.isFinite(value))) {
        detailParams[name] = value;
      }
    }
  }
  return protocolOk({
    kind: 'error',
    target: target.value,
    revision,
    code,
    message: typeof input.message === 'string' ? input.message : '',
    ...(detailKey ? { detailKey, detailParams } : {}),
  });
}

/**
 * Whether an ApplicationSurface shows a page published for the package of its frame. The service publishes
 * the pages of a package under a path of its own, and a package that runs in this page publishes its pages
 * with itself. A frame never shows a page of another package, whichever side it comes from.
 */
function showsOwnPage(src: unknown, packageId: string): boolean {
  if (typeof src !== 'string' || !packageId) return false;
  const path = src.split(/[?#]/, 1)[0];
  return path.startsWith(`/extension-assets/${packageId}/`) || publishedWebUIAssetPackage(path) === packageId;
}

function checkFrameSize(
  input: Record<string, unknown>,
  limits: WebUILimits,
): WebUIProtocolResult<never> | null {
  if (jsonByteLength(input) > limits.maxFrameBytes) {
    return protocolReject('FRAME_TOO_LARGE', `frame exceeds ${limits.maxFrameBytes} bytes`);
  }
  return null;
}

function readTarget(
  raw: unknown,
  catalog: WebUICatalog,
  limits: WebUILimits,
  source: 'service' | 'page',
): WebUIProtocolResult<WebUINormalizedTarget> {
  if (!isRecord(raw)) {
    return protocolReject('SCHEMA_ERROR', 'target is required');
  }
  if (typeof raw.slot_id !== 'string') {
    return protocolReject('SCHEMA_ERROR', 'target.slot_id is required');
  }
  const slot = catalog.getSlot(raw.slot_id);
  if (!slot) {
    return protocolReject('SCHEMA_ERROR', `slot is not allowed: ${raw.slot_id}`);
  }
  if (raw.application_id !== undefined) {
    return protocolReject('SCHEMA_ERROR', 'application targets are not supported');
  }
  const expectedScope = slot.scopes.find((scope) => scope === (raw.scope ?? slot.scopes[0]));
  if (!expectedScope || (source !== 'page' && isPageOnlySlot(slot, expectedScope))) {
    return protocolReject('SCHEMA_ERROR', `target.scope does not match slot ${raw.slot_id}`);
  }
  if (expectedScope !== 'session' && raw.session_id !== undefined && raw.session_id !== '') {
    return protocolReject('SCHEMA_ERROR', `${expectedScope} slot target must not include session_id`);
  }
  const address = expectedScope === 'session' ? raw.session_id : '';
  if (typeof address !== 'string' || (expectedScope === 'session' && !address.trim())) {
    return protocolReject('SCHEMA_ERROR', `${expectedScope} target requires an address`);
  }
  if (typeof raw.package_id !== 'string' || typeof raw.instance_key !== 'string') {
    return protocolReject('SCHEMA_ERROR', 'target.package_id and target.instance_key are required');
  }
  for (const [name, value] of [
    ['package_id', raw.package_id],
    ['instance_key', raw.instance_key],
  ] as const) {
    if (utf8ByteLength(value) > limits.maxTargetStringBytes) {
      return protocolReject('SCHEMA_ERROR', `target.${name} is too long`);
    }
  }
  return protocolOk({
    sessionId: address,
    slotId: raw.slot_id,
    packageId: raw.package_id,
    instanceKey: raw.instance_key,
    ...(expectedScope !== 'session' ? { scope: expectedScope } : {}),
  });
}

function readRevision(raw: unknown, field: string): WebUIProtocolResult<number> {
  if (typeof raw !== 'number' || !Number.isInteger(raw) || raw < 0) {
    return protocolReject('SCHEMA_ERROR', `${field} must be a non-negative integer`);
  }
  return protocolOk(raw);
}
