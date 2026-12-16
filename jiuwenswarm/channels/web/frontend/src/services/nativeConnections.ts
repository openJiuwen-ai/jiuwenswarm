import type { ModelEntry, ModelGroup, WebConnectionState, WebRequestOptions, WsEvent } from '../types';
import type {
  JsonValue, NativeErrorMapping, NativeModelImportOptions, NativeModelImportResult, NativeServiceDeclaration,
  NativeServicePhase, NativeServiceRequest, NativeServiceResponse, NativeWorkspaceConfiguration,
} from '../features/webuiExtensionsV2/extensionSdkTypes';
import { combineSignals } from '../features/webuiExtensionsV2/combineSignals';
import type { EntryServiceConfiguration } from '../features/webuiExtensionsV2/entryServices';
import { isJSONData } from '../features/webui/protocol/utils';
import { draftKey, entityServiceId, nativeModelIdPattern, parseEntityKey, remoteEntityKey, serviceIdPattern, type NativeWorkspaceOwner } from './serviceIdentity';
import { ExtensionWsInbox, type ExtensionWsSource } from '../features/webuiExtensionsV2/extensionWsMessages';
import { parseModelGroups } from '../features/settings/modules/models/modelGroupAdapters';

export interface NativePackage {
  readonly id: string;
  readonly version: string;
  readonly activation: string;
  readonly nativeServices?: Readonly<Record<string, NativeServiceDeclaration>>;
}

/** The credentials of one service connection, handed to the web server before anything is opened. */
export interface NativeConnectionRegistration {
  readonly serviceId: string;
  readonly workspaceConnectionId?: string;
  readonly host?: string;
  readonly accountId?: string;
  readonly auth: Readonly<Record<string, string>>;
}

/** Host facilities the connections need besides the WebSocket transports. */
export interface NativeConnectionHost {
  /** The origin and prefix serving the service tunnel, as an http(s) URL; empty for the page's own origin. */
  base: string;
  /** The browser's login session, sent with every connection request. */
  session(): string | null;
  /** Load a workspace file from the host itself. */
  localFetch(input: string, init?: RequestInit): Promise<Response>;
}

export interface ServiceHandshake {
  /** The identifier of the registered connection that the first frame opens. */
  connectionId: string;
  accountId: string;
  onFailure: (failure: ConnectionFailure) => void;
  sessionKey: (rawId: string) => string;
}

type UpstreamSource = NativeErrorMapping['source'];

export interface NativeServiceFailure {
  serviceId: string;
  origin: 'host' | 'upstream';
  source: 'host.connection' | 'host.request' | UpstreamSource;
  rawCode?: string | number;
  mappedCode?: string;
}

export interface NativeAuthRejection {
  serviceId: string;
  phase: NativeServicePhase;
  source: UpstreamSource;
  rawCode: string | number;
}

/** Only the tunnel sends this metadata, using the credentials bound to the upstream operation. */
export interface ConnectionFailure extends Omit<NativeServiceFailure, 'serviceId'> {
  authRevision?: number;
}

interface WorkspaceLifecycle {
  activate(owner: NativeWorkspaceOwner, defaultConnection: string): void;
  release(owner: NativeWorkspaceOwner): void;
}

type EventHandler = (event: WsEvent) => void;
type RoutedEventHandler = (event: WsEvent, sourceServiceId: string) => void;
type Unsubscribe = () => void;

/** Internal transport hook, available only for accepted frames from a physical WebSocket. */
export interface WsIngressObserver {
  accountSignal(): AbortSignal;
  capture(frame: WsEvent, socket: AbortSignal): void;
  /** Release a captured frame after the session event gate accepted it. */
  deliver(frame: WsEvent): void;
  accountChanged?(): void;
}

interface ConnectionTransport {
  setWsIngressObserver?(observer: WsIngressObserver): void;
  refreshWsOwnership?(): void;
  connect(): Promise<void>;
  ensureReady(): Promise<void>;
  disconnect(reason?: string): Promise<void>;
  getState(): WebConnectionState;
  onStateChange(handler: (state: WebConnectionState) => void): Unsubscribe;
  on(event: string, handler: EventHandler): Unsubscribe;
  request<T>(method: string, params?: Record<string, unknown>, options?: WebRequestOptions): Promise<T>;
  sendFireAndForget(method: string, params: Record<string, unknown>, options: { isStream: boolean; signal?: AbortSignal; onRequestId?: (requestId: string) => void }): Promise<void>;
  suspendSessionEvents(sessionId: string): Unsubscribe;
  discardSessionEvents(sessionId: string): void;
  isRecoveringExecution?(sessionId: string): boolean;
}

interface NativeModelEntry extends ModelEntry {
  /** ID of the corresponding saved local model, distinct from the service's own model_id. */
  readonly local_model_id?: string;
}

export interface ModelMenuSource {
  readonly id: string;
  readonly models: NativeModelEntry[];
  readonly modelGroups: ModelGroup[];
  readonly disabledReason?: 'differentLocation' | 'offline' | 'catalogFailed' | 'catalogPending';
}

export interface NativeServiceView {
  readonly packageId: string;
  readonly id: string;
  readonly transport: NativeServiceDeclaration['transport'];
  readonly models: NativeModelEntry[];
  readonly modelGroups: ModelGroup[];
  readonly defaultModel: string | null;
  readonly catalogFailed?: boolean;
  readonly catalogPending?: boolean;
  readonly state: WebConnectionState;
}

interface ServiceConnection {
  view: NativeServiceView;
  declared: NativeServiceDeclaration;
  /** Set for connections whose credentials the web server holds. */
  connectionId?: string;
  transport: ConnectionTransport;
  lifetime: AbortController;
  wsSource?: ExtensionWsSource;
  cleanups: Unsubscribe[];
  eventCleanups: Map<string, Unsubscribe>;
  catalogRevision: number;
  /** Increased whenever the entry replaces the credentials. */
  authRevision: number;
  /** The renewal in flight, shared by every request the service refused meanwhile. */
  renewal?: Promise<boolean>;
  /** The credentials were replaced since the socket last connected; a refusal now ends the round. */
  renewed: boolean;
  denied: boolean;
}

interface Workspace {
  owner: NativePackage;
  identity: NativeWorkspaceOwner;
  connections: Map<string, ServiceConnection>;
  /** Every identifier the web server issued for this workspace. */
  issued: string[];
  /** Supplied only when the entry configures workspace services and a selector. */
  visible?: readonly string[];
  modelImports: Map<string, Map<string, string>>;
  defaultConnection: string;
  lifetime: AbortController;
  lifecycle?: WorkspaceLifecycle;
  onFailed(failure: NativeServiceFailure, signal: AbortSignal): void | Promise<void>;
  onRejected(rejection: NativeAuthRejection, signal: AbortSignal): Promise<void>;
}

export interface PreparedWorkspace {
  readonly accountId: string;
  importModels(
    serviceId: string, signal: AbortSignal, options?: NativeModelImportOptions,
  ): Promise<NativeModelImportResult>;
  activate(): Unsubscribe;
  dispose(): void;
}

interface WorkspaceView {
  readonly services: readonly NativeServiceView[];
  readonly visible: readonly string[];
  readonly defaultConnection?: string;
}

interface NativeModelCatalog {
  models: unknown;
  active_model?: string;
  model_groups?: unknown;
}

const standalone: WorkspaceView = Object.freeze({ services: [], visible: [] });
const hostPattern = /^[a-zA-Z0-9][a-zA-Z0-9.-]*$|^[a-fA-F0-9:]+$/;
// Served beside the service tunnel, under the same path prefix.
const connectionsPath = '/ws/webui-service/connections';
// An extension's own request names its service, host and credentials in one body.
const requestsPath = '/ws/webui-service/requests';
const connectionIdPattern = /^[A-Za-z0-9_-]{43}$/;
// The web server marks a refusal it wrote itself; an upstream answer never carries it.
const serviceErrorHeader = 'X-WebUI-Service-Error';
const httpMethods = ['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'] as const;
const sessionFields = [
  'session_id', 'sessionId', 'product_session_id', 'previous_session_id', 'new_session_id', 'target_session_id', 'source_session_id',
  'parent_session_id', 'parentSessionId', 'fork_session_id', 'origin_session_id', 'from_session_id', 'to_session_id',
] as const;
const projectFields = ['project_id', 'projectId', 'source_project_id', 'target_project_id'] as const;
const identityRows = [
  'session', 'sessions', 'project', 'projects', 'results', 'message', 'subagent', 'runtime',
  'queued_session_messages', 'session_usage',
] as const;
const localOnlyEvents = new Set([
  'connection.ack', 'hello', 'config.changed', 'models.updated', 'client.operation', 'client.declarations',
  'task.global_running', 'cron.run.updated',
]);
function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/**
 * Whether a workspace connection carries exactly the credentials its service's bindings name, so that a
 * refusal can only come from the service and never from a key the entry left out.
 */
function covers(declared: NativeServiceDeclaration, auth: unknown): auth is Readonly<Record<string, string>> {
  if (!isAuth(auth)) return false;
  const named = [...new Set((declared.requestBindings ?? []).map((binding) => binding.auth))].sort();
  return JSON.stringify(Object.keys(auth).sort()) === JSON.stringify(named);
}

/** A response the web server wrote instead of the service's answer. */
function serviceFailure(response: Response): Error | undefined {
  const code = response.headers.get(serviceErrorHeader);
  return code ? serviceError(code) : undefined;
}

/** Classification supplied by the host for one rejected registered request. */
function hostRequestFailure(response: Response): ConnectionFailure | undefined {
  const rawCode = response.headers.get(serviceErrorHeader);
  if (!rawCode) return undefined;
  return { origin: 'host', rawCode, source: response.headers.get('X-WebUI-Service-Error-Source') === 'host.connection'
    ? 'host.connection' : 'host.request' };
}

/** The service's answer to one request, with its body as JSON or text. */
async function servicePayload(response: Response): Promise<NativeServiceResponse> {
  const failure = serviceFailure(response);
  if (failure) throw failure;
  const text = await response.text();
  if (!text) return { status: response.status, body: null };
  try {
    return { status: response.status, body: JSON.parse(text) as JsonValue };
  } catch {
    return { status: response.status, body: text };
  }
}

function qualify(serviceId: string, input: unknown): unknown {
  if (serviceId === 'local') return input;
  if (Array.isArray(input)) return input.map((item) => qualify(serviceId, item));
  if (!isRecord(input)) return input;
  const payload = { ...input };
  for (const field of [...sessionFields, ...projectFields]) {
    const raw = payload[field];
    if (typeof raw === 'string' && raw) payload[field] = remoteEntityKey(serviceId, raw);
  }
  for (const field of ['session_ids', 'project_ids']) {
    const raw = payload[field];
    if (Array.isArray(raw)) payload[field] = raw.map((value) => typeof value === 'string' && value
      ? remoteEntityKey(serviceId, value) : value);
  }
  for (const key of identityRows) {
    if (isRecord(payload[key]) || Array.isArray(payload[key])) payload[key] = qualify(serviceId, payload[key]);
  }
  return payload;
}

export function displayModelEntries(input: unknown): NativeModelEntry[] {
  if (!Array.isArray(input)) throw new TypeError('Invalid models.list response');
  return input.flatMap((model) => typeof model?.model_name === 'string' && model.model_name.trim() ? [{
    model_name: model.model_name,
    model_id: typeof model.model_id === 'string' ? model.model_id : undefined,
    model_provider: typeof model.model_provider === 'string' ? model.model_provider : '',
    api_base: '',
    api_key: '',
    alias: typeof model.alias === 'string' ? model.alias : undefined,
    is_default: typeof model.is_default === 'boolean' ? model.is_default : undefined,
    is_free: model.is_free === true,
    is_agentos: model.is_agentos === true,
    context_window_tokens: typeof model.context_window_tokens === 'number' ? model.context_window_tokens : undefined,
    max_tokens: typeof model.max_tokens === 'number' ? model.max_tokens : undefined,
    reasoning_level: typeof model.reasoning_level === 'string' ? model.reasoning_level : undefined,
    vendor_key: typeof model.vendor_key === 'string' ? model.vendor_key : undefined,
    plan: typeof model.plan === 'string' ? model.plan : undefined,
    ...(typeof model.origin_index === 'number' ? { origin_index: model.origin_index } : {}),
  }] : []);
}

function filterModelCatalog<T>(payload: T, hidden: (model: Record<string, unknown>) => boolean): T {
  if (!isRecord(payload) || !Array.isArray(payload.models)) return payload;
  const removed = payload.models.filter((model) => isRecord(model) && hidden(model));
  if (removed.length === 0) return payload;
  const models = payload.models.filter((model) => !isRecord(model) || !hidden(model));
  const removedIds = new Set(removed.map((model) => model.model_id).filter((id) => typeof id === 'string' && id));
  // A selectable group must not let the service route to a hidden model.
  const groups = Array.isArray(payload.model_groups) ? payload.model_groups.filter((group) => (
    !isRecord(group) || !Array.isArray(group.routes)
    || !group.routes.some((route) => isRecord(route) && route.enabled !== false && removedIds.has(route.model_id))
  )) : undefined;
  const removedActive = removed.some((model) => model.model_name === payload.active_model)
    && !models.some((model) => isRecord(model) && model.model_name === payload.active_model);
  return {
    ...payload, models,
    ...(groups ? { model_groups: groups } : {}),
    ...(removedActive ? { active_model: '' } : {}),
  };
}

function serviceError(code: string): Error {
  return Object.assign(new Error(code), { code });
}

/** Whether a value may stand for credentials, as the web server accepts them: bounded and printable. */
function isAuth(value: unknown): value is Readonly<Record<string, string>> {
  return isRecord(value) && Object.values(value).every((secret) => typeof secret === 'string' && secret.length > 0
    && secret.length <= 8192 && !/[\u0000-\u001f\u007f]/.test(secret));
}

/** The web server's answer to a connection request; its refusal code becomes the rejection. */
async function connectionAnswer(response: Response): Promise<Record<string, unknown>> {
  const failure = serviceFailure(response);
  if (failure) throw failure;
  const payload: unknown = await response.json().catch(() => undefined);
  if (!response.ok || !isRecord(payload)) throw serviceError('NATIVE_SERVICE_DENIED');
  return payload;
}

function requestRoute(params?: Record<string, unknown>, explicitServiceId?: string) {
  let serviceId = explicitServiceId;
  const wire = { ...params };
  const decode = (value: unknown) => {
    if (typeof value !== 'string' || !value) return value;
    const entity = parseEntityKey(value);
    const target = entity.serviceId ?? 'local';
    if (serviceId !== undefined && target !== serviceId) throw serviceError('NATIVE_SERVICE_MISMATCH');
    serviceId = target;
    return entity.rawId;
  };
  for (const field of [...sessionFields, ...projectFields]) {
    if (Object.hasOwn(wire, field) && field !== 'previous_session_id') wire[field] = decode(wire[field]);
  }
  for (const field of ['session_ids', 'project_ids']) {
    if (Array.isArray(wire[field])) wire[field] = wire[field].map(decode);
  }
  if (typeof wire.previous_session_id === 'string' && wire.previous_session_id) {
    const previous = parseEntityKey(wire.previous_session_id);
    if ((previous.serviceId ?? 'local') === (serviceId ?? 'local')) wire.previous_session_id = previous.rawId;
    else {
      delete wire.previous_session_id;
      delete wire.previous_mode;
    }
  }
  return { serviceId, wire };
}

export class NativeConnections {
  private workspace?: Workspace;
  private snapshot: WorkspaceView = standalone;
  private readonly listeners = new Set<() => void>();
  private readonly eventListeners = new Map<string, Set<RoutedEventHandler>>();
  private readonly eventCleanups = new Map<string, Unsubscribe>();

  private localWsLifetime = new AbortController();
  private localWsSource?: ExtensionWsSource;
  /** Extension WebSocket inbox. Each registered source delivers messages from its own transport. */
  readonly extensionWs = new ExtensionWsInbox();

  constructor(
    private readonly local: ConnectionTransport,
    private readonly remote: (handshake: ServiceHandshake) => ConnectionTransport,
    private readonly host: NativeConnectionHost,
  ) {
    this.resetLocalWsSource();
    local.setWsIngressObserver?.({
      accountSignal: () => this.localWsLifetime.signal,
      capture: (frame, socket) => this.extensionWs.capture(this.localWsSource, frame, socket),
      deliver: (frame) => this.extensionWs.deliver(frame),
      accountChanged: () => {
        this.resetLocalWsSource(true);
        this.publish();
      },
    });
  }

  private resetLocalWsSource(retireSubscriptions = false, standalone = true): void {
    const previous = this.localWsSource;
    this.localWsLifetime.abort();
    this.localWsLifetime = new AbortController();
    const local = this.workspace?.connections.get('local');
    this.localWsSource = this.local.setWsIngressObserver && (!this.workspace || local?.transport === this.local)
      ? Object.freeze({ transport: 'local', serviceId: 'local', signal: this.localWsLifetime.signal })
      : undefined;
    // Sources and subscriptions belong to one account or workspace and are retired together.
    if (retireSubscriptions) this.extensionWs.resetAccount();
    // A workspace without a direct local transport drops the standalone source.
    if (!retireSubscriptions && previous && previous.serviceId !== this.localWsSource?.serviceId) {
      this.extensionWs.removeSource(previous.serviceId);
    }
    // A replacement workspace registers its own sources; remote-only workspaces leave extensions without one.
    if (standalone && this.localWsSource) this.extensionWs.setSource(this.localWsSource);
  }

  readonly getSnapshot = () => this.snapshot;

  readonly subscribe = (listener: () => void): Unsubscribe => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  private publish(): void {
    const workspace = this.workspace;
    const services = workspace?.visible ? {
      services: [...workspace.connections.values()].map((connection) => connection.view),
      visible: workspace.visible, defaultConnection: workspace.defaultConnection,
    } : standalone;
    this.snapshot = services;
    this.listeners.forEach((listener) => listener());
  }

  async prepare(
    owner: NativePackage, configuration: EntryServiceConfiguration, signal: AbortSignal,
    onFailed: Workspace['onFailed'], onRejected: Workspace['onRejected'], lifecycle?: WorkspaceLifecycle,
  ): Promise<PreparedWorkspace> {
    if (!isRecord(configuration) || typeof configuration.accountId !== 'string' || !configuration.accountId.trim()
      || configuration.accountId.length > 512) throw new TypeError('Invalid entry account');
    const accountOnly = Object.keys(configuration).every((key) => key === 'accountId');
    if (!accountOnly && !owner.nativeServices) {
      throw new TypeError('Undeclared entry services');
    }
    if (Object.keys(configuration).some((key) => !['accountId', 'local', 'remote', 'visible', 'defaultConnection'].includes(key))) {
      throw new TypeError('Invalid native workspace');
    }
    const input: NativeWorkspaceConfiguration = accountOnly
      ? { accountId: configuration.accountId, remote: [], visible: ['local'], defaultConnection: 'local', local: undefined }
      : configuration as NativeWorkspaceConfiguration;
    const declarations: Readonly<Record<string, NativeServiceDeclaration>> = accountOnly
      ? { local: owner.nativeServices?.local ?? { transport: 'local' } }
      : owner.nativeServices!;
    if (!Array.isArray(input.remote) || !Array.isArray(input.visible)
      || (input.local !== undefined && !isRecord(input.local))) throw new TypeError('Invalid native workspace');
    signal.throwIfAborted();
    const local = Object.hasOwn(declarations, 'local') ? declarations.local : undefined;
    if (input.local && (!local || !covers(local, input.local.auth))) throw new TypeError('Invalid native local binding');
    const requests: NativeConnectionRegistration[] = [];
    const ids = new Set<string>();
    if (local) {
      ids.add('local');
      if (local.requestBindings?.length) {
        if (!covers(local, input.local?.auth)) throw new TypeError('Invalid native workspace');
        requests.push({ serviceId: 'local', auth: input.local!.auth });
      }
    }
    for (const service of input.remote) {
      const declared = service && Object.hasOwn(declarations, service.id) ? declarations[service.id] : undefined;
      if (!service || typeof service.id !== 'string' || !serviceIdPattern.test(service.id) || service.id === 'local'
        || !declared?.transport || typeof service.host !== 'string' || service.host.length > 253 || !hostPattern.test(service.host)
        || !covers(declared, service.auth) || typeof service.accountId !== 'string' || !service.accountId
        || service.accountId.length > 512) throw new TypeError('Invalid native service binding');
      if (ids.has(service.id)) throw new TypeError('Duplicate native service');
      ids.add(service.id);
      requests.push({
        serviceId: service.id, host: service.host.toLowerCase().replace(/\.$/, ''), accountId: service.accountId, auth: service.auth,
      });
    }
    if (!input.visible.includes(input.defaultConnection) || new Set(input.visible).size !== input.visible.length
      || input.visible.some((id) => !ids.has(id))) throw new TypeError('Invalid native workspace visibility');
    if (local && !local.requestBindings?.length && requests.length && input.visible.includes('local')) {
      requests.unshift({ serviceId: 'local', auth: {} });
    }

    const workspace: Workspace = {
      owner, identity: { packageId: owner.id, accountId: input.accountId, services: [...ids].map((id) => {
        const binding = requests.find((request) => request.serviceId === id);
        const declared = declarations[id];
        const host = binding?.host;
        const endpoint = host && `${declared.transport}://${host.includes(':') ? `[${host}]` : host}:${declared.port ?? 19000}`;
        return { id, accountId: binding?.accountId ?? input.accountId, endpoint };
      }) },
      connections: new Map(), issued: [], visible: accountOnly ? undefined : [...input.visible], defaultConnection: input.defaultConnection,
      modelImports: new Map(),
      lifetime: new AbortController(), onFailed, onRejected, lifecycle,
    };
    const dispose = () => {
      signal.removeEventListener('abort', dispose);
      this.close(workspace);
    };
    signal.addEventListener('abort', dispose, { once: true });
    if (requests.length) {
      globalThis.addEventListener?.('pagehide', (event) => {
        if (!event.persisted) this.close(workspace, 'unload');
      }, { signal: workspace.lifetime.signal });
    }
    try {
      const issued = new Map<string, string>();
      for (const request of requests) {
        signal.throwIfAborted();
        const workspaceConnectionId = request.serviceId === 'local' ? undefined : issued.get('local');
        const connectionId = await this.register(owner, { ...request, workspaceConnectionId });
        if (workspace.lifetime.signal.aborted) {
          await this.revoke(connectionId);
          throw serviceError('NATIVE_SERVICE_CONTEXT_CHANGED');
        }
        issued.set(request.serviceId, connectionId);
        workspace.issued.push(connectionId);
      }
      for (const id of ids) {
        const declared = declarations[id];
        const connectionId = id === 'local' && !local?.requestBindings?.length ? undefined : issued.get(id);
        const transport = connectionId ? this.remote({
          connectionId, accountId: input.accountId,
          onFailure: (failure) => {
            if (this.workspace !== workspace) return;
            void this.handleSocketFailure(workspace, connection, failure).catch(() => undefined);
          },
          sessionKey: (rawId) => id === 'local' ? rawId : remoteEntityKey(id, rawId),
        }) : this.local;
        const lifetime = new AbortController();
        const connection: ServiceConnection = {
          view: { packageId: id === 'local' ? 'workswarm.builtin' : owner.id, id, transport: declared.transport,
            models: [], modelGroups: [], defaultModel: null, catalogPending: true, state: 'idle' },
          declared, connectionId, transport, lifetime, cleanups: [], eventCleanups: new Map(),
          catalogRevision: 0, authRevision: 0, renewed: false, denied: false,
        };
        if (transport !== this.local && transport.setWsIngressObserver) {
          const source = Object.freeze({ transport: declared.transport, serviceId: id, signal: lifetime.signal });
          connection.wsSource = source;
          transport.setWsIngressObserver({
            accountSignal: () => lifetime.signal,
            capture: (frame, socket) => {
              if (this.workspace === workspace && transport.getState() === 'ready') this.extensionWs.capture(source, frame, socket);
            },
            deliver: (frame) => this.extensionWs.deliver(frame),
          });
        }
        workspace.connections.set(id, connection);
      }
      signal.throwIfAborted();
      return {
        accountId: workspace.identity.accountId,
        importModels: (serviceId, signal, options) => this.importModels(workspace, serviceId, signal, options),
        activate: () => {
          if (workspace.lifetime.signal.aborted || signal.aborted) throw serviceError('NATIVE_SERVICE_CONTEXT_CHANGED');
          signal.removeEventListener('abort', dispose);
          this.activate(workspace);
          return dispose;
        },
        dispose,
      };
    } catch (error) {
      dispose();
      throw error;
    }
  }

  private async notifyFailure(workspace: Workspace, connection: ServiceConnection, failure: ConnectionFailure): Promise<void> {
    if (workspace !== this.workspace || connection.lifetime.signal.aborted) return;
    if (failure.origin === 'host' && failure.source === 'host.connection' && !connection.denied) {
      connection.denied = true;
      void connection.transport.disconnect('Service registration expired');
    }
    const { origin, source, rawCode, mappedCode } = failure;
    const report = { serviceId: connection.view.id, origin, source,
      ...(rawCode !== undefined ? { rawCode } : {}), ...(mappedCode !== undefined ? { mappedCode } : {}) };
    try { await workspace.onFailed(report, connection.lifetime.signal); } catch { /* The original operation still completes. */ }
  }

  private async recover(workspace: Workspace, connection: ServiceConnection, failure: ConnectionFailure,
    phase: NativeServicePhase): Promise<boolean> {
    const { rawCode, source, authRevision } = failure;
    if (failure.origin !== 'upstream' || failure.mappedCode !== 'authRejected' || rawCode === undefined
      || source === 'host.connection' || source === 'host.request' || authRevision === undefined
      || !Number.isSafeInteger(authRevision) || authRevision < 0 || connection.denied
      || this.workspace !== workspace || connection.lifetime.signal.aborted) return false;
    if (authRevision === connection.authRevision && !connection.renewal) {
      const renewal = Promise.resolve().then(async () => {
        if (this.workspace !== workspace || connection.denied || connection.lifetime.signal.aborted) return false;
        await workspace.onRejected({ serviceId: connection.view.id, source, rawCode, phase }, connection.lifetime.signal);
        return connection.authRevision > authRevision;
      }).catch(() => false).finally(() => {
        if (connection.renewal === renewal) connection.renewal = undefined;
      });
      connection.renewal = renewal;
    }
    if (authRevision >= connection.authRevision) await connection.renewal;
    return this.workspace === workspace && !connection.lifetime.signal.aborted && !connection.denied
      && connection.authRevision > authRevision;
  }

  private async handleSocketFailure(workspace: Workspace, connection: ServiceConnection, failure: ConnectionFailure): Promise<void> {
    void this.notifyFailure(workspace, connection, failure);
    if (!connection.renewed && await this.recover(workspace, connection, failure, 'ws') && !connection.renewed) {
      connection.renewed = true;
      await connection.transport.connect();
    }
  }

  private activate(workspace: Workspace): void {
    if (this.workspace) this.close(this.workspace, 'replace');
    this.workspace = workspace;
    workspace.lifecycle?.activate(workspace.identity, workspace.defaultConnection);
    this.resetLocalWsSource();
    this.local.refreshWsOwnership?.();
    for (const connection of workspace.connections.values()) {
      if (connection.wsSource) this.extensionWs.setSource(connection.wsSource);
      const status = (state: WebConnectionState) => {
        if (this.workspace !== workspace) return;
        if (state !== 'ready') {
          connection.catalogRevision += 1;
          connection.view = { ...connection.view, catalogPending: true };
          if (connection.view.state === 'ready' && workspace.modelImports.has(connection.view.id)) {
            // Reapply imported-model IDs when the remote catalog is loaded again.
            const models = connection.view.models.map((model) => ({ ...model, local_model_id: undefined }));
            connection.view = { ...connection.view, models };
          }
        }
        connection.view = { ...connection.view, state };
        this.publish();
        if (state === 'ready' && workspace.visible) {
          void this.loadModels(connection.view.id).catch(() => undefined);
        }
      };
      connection.cleanups.push(connection.transport.onStateChange(status));
      if (workspace.visible) {
        connection.cleanups.push(connection.transport.on('models.updated', () => {
          void this.loadModels(connection.view.id).catch(() => undefined);
        }));
      }
      status(connection.transport.getState());
      if (connection.transport !== this.local) {
        for (const event of this.eventListeners.keys()) this.attachRemoteEvent(connection, event);
        void connection.transport.connect().catch(() => undefined);
      }
    }
    this.publish();
  }

  private close(workspace: Workspace, reason: 'release' | 'replace' | 'unload' = 'release'): void {
    if (workspace.lifetime.signal.aborted) return;
    workspace.lifetime.abort();
    const active = this.workspace === workspace;
    if (active) {
      this.workspace = undefined;
      this.resetLocalWsSource(true, reason === 'release');
    }
    for (const connection of workspace.connections.values()) {
      connection.lifetime.abort();
      for (const cleanup of connection.cleanups) cleanup();
      for (const cleanup of connection.eventCleanups.values()) cleanup();
      if (connection.transport !== this.local || (active && !(reason === 'replace' && this.local.refreshWsOwnership))) {
        void connection.transport.disconnect('Workspace released');
      }
    }
    // The web server forgets the credentials with the connection; keepalive serves a page that is unloading.
    for (const connectionId of workspace.issued) void this.revoke(connectionId);
    if (active && reason !== 'unload') {
      workspace.lifecycle?.release(workspace.identity);
      // A remote-only workspace can leave the standalone management socket open.
      if (reason === 'release') this.local.refreshWsOwnership?.();
      this.publish();
    }
  }

  private send(method: string, path: string, body?: unknown, init: { keepalive?: boolean; signal?: AbortSignal } = {}): Promise<Response> {
    const headers = new Headers({ 'Content-Type': 'application/json' });
    const session = this.host.session();
    if (session) headers.set('X-Auth-Session', session);
    return fetch(`${this.host.base}${path}`, {
      method, headers, keepalive: init.keepalive, signal: init.signal,
      ...(method === 'GET' || method === 'HEAD' || body === undefined ? {} : { body: JSON.stringify(body) }),
    });
  }

  /** Register a connection's credentials; the web server answers with the identifier that stands for them. */
  private async register(owner: NativePackage, service: NativeConnectionRegistration): Promise<string> {
    const payload = await connectionAnswer(await this.send('POST', connectionsPath, {
      packageId: owner.id, version: owner.version, activation: owner.activation, ...service,
    }));
    if (payload.authRevision !== 0 || typeof payload.connectionId !== 'string' || !connectionIdPattern.test(payload.connectionId)) {
      throw serviceError('NATIVE_SERVICE_DENIED');
    }
    return payload.connectionId;
  }

  private async revoke(connectionId: string): Promise<void> {
    await this.send('DELETE', `${connectionsPath}/${connectionId}`, undefined, { keepalive: true }).catch(() => undefined);
  }

  private async importModels(
    workspace: Workspace, serviceId: string, signal: AbortSignal, options: NativeModelImportOptions = {},
  ): Promise<NativeModelImportResult> {
    const lifetime = combineSignals(workspace.lifetime.signal, signal);
    lifetime.throwIfAborted();
    if (this.workspace === workspace || serviceId === 'local' || !workspace.visible?.includes('local')
      || !workspace.visible.includes(serviceId)) throw serviceError('NATIVE_SERVICE_CONTEXT_CHANGED');
    const connectionId = workspace.connections.get(serviceId)?.connectionId;
    if (!connectionId) throw serviceError('NATIVE_SERVICE_UNKNOWN');
    const answer = await connectionAnswer(await this.send(
      'POST', `${connectionsPath}/${connectionId}/models/import`, options, { signal: lifetime },
    ));
    lifetime.throwIfAborted();
    if (!Array.isArray(answer.imports) || typeof answer.failed !== 'number'
      || !Number.isSafeInteger(answer.failed) || answer.failed < 0) throw serviceError('NATIVE_SERVICE_DENIED');
    const imports = new Map<string, string>();
    for (const entry of answer.imports) {
      if (!isRecord(entry) || typeof entry.modelId !== 'string' || !entry.modelId
        || typeof entry.localModelId !== 'string' || !nativeModelIdPattern.test(entry.localModelId)
        || imports.has(entry.modelId)) throw serviceError('NATIVE_SERVICE_DENIED');
      imports.set(entry.modelId, entry.localModelId);
    }
    workspace.modelImports.set(serviceId, imports);
    return { imported: imports.size, failed: answer.failed };
  }

  /** Replace the credentials of one of an entry's connections; the service sees them on its next request. */
  async updateServiceAuth(owner: NativePackage, serviceId: string, auth: Readonly<Record<string, string>>,
    signal?: AbortSignal): Promise<void> {
    signal?.throwIfAborted();
    const workspace = this.workspace;
    const connection = workspace?.connections.get(serviceId);
    if (!workspace || !connection?.connectionId || connection.denied || workspace.owner.id !== owner.id
      || workspace.owner.version !== owner.version || workspace.owner.activation !== owner.activation) {
      throw serviceError('NATIVE_SERVICE_CONTEXT_CHANGED');
    }
    if (!covers(connection.declared, auth)) throw new TypeError('Invalid service credentials');
    const lifetime = connection.lifetime.signal;
    const bound = signal ? combineSignals(signal, lifetime) : lifetime;
    const response = await this.send('PUT', `${connectionsPath}/${connection.connectionId}`, { auth }, { signal: bound });
    bound.throwIfAborted();
    const failure = hostRequestFailure(response);
    if (failure) void this.notifyFailure(workspace, connection, failure);
    const answer = await connectionAnswer(response);
    bound.throwIfAborted();
    if (typeof answer.authRevision !== 'number' || !Number.isSafeInteger(answer.authRevision) || answer.authRevision < 1) {
      throw serviceError('NATIVE_SERVICE_DENIED');
    }
    connection.authRevision = Math.max(connection.authRevision, answer.authRevision);
  }

  /**
   * One request to the HTTP target a service declares. It is not a workspace connection: the web server
   * reads the host and the credentials for this request alone and keeps nothing.
   */
  async serviceRequest(owner: NativePackage, serviceId: string, request: NativeServiceRequest): Promise<NativeServiceResponse> {
    if (!owner.nativeServices?.[serviceId]?.http || !isRecord(request) || typeof request.host !== 'string'
      || request.host.length > 253 || !hostPattern.test(request.host)
      || !httpMethods.includes(request.method as (typeof httpMethods)[number])
      || typeof request.path !== 'string' || !/^\/[^#]*$/.test(request.path)
      || (request.body !== undefined && !isJSONData(request.body))) {
      throw new TypeError('Invalid native service request');
    }
    request.signal?.throwIfAborted();
    const response = await this.send('POST', requestsPath, {
      packageId: owner.id, version: owner.version, activation: owner.activation, serviceId,
      host: request.host.toLowerCase().replace(/\.$/, ''), auth: request.auth,
      method: request.method, path: request.path,
      // A JSON value is the body the service receives; no field means no body.
      ...(request.body === undefined ? {} : { body: request.body }),
    }, { signal: request.signal });
    return servicePayload(response);
  }

  /** Resolve the same service for file, stream and ordinary requests before sending any traffic. */
  private connectionFor(serviceId?: string): ServiceConnection | undefined {
    if (serviceId === undefined || (!this.workspace && serviceId === 'local')) return undefined;
    const connection = this.workspace?.connections.get(serviceId);
    if (!connection) throw serviceError('NATIVE_SERVICE_UNKNOWN');
    if (connection.denied || connection.lifetime.signal.aborted) throw serviceError('NATIVE_SERVICE_CONTEXT_CHANGED');
    return connection;
  }

  async fileRequest(sessionKey: string, path: string, init?: RequestInit): Promise<Response> {
    const workspace = this.workspace;
    const connection = this.connectionFor(entityServiceId(sessionKey));
    if (!connection || !workspace) return this.host.localFetch(path, init);
    const signal = init?.signal ? combineSignals(init.signal, connection.lifetime.signal) : connection.lifetime.signal;
    const options = { ...init, signal };
    if (connection.declared.transport === 'local') return this.host.localFetch(path, options);
    if (!connection.declared.http) throw serviceError('NATIVE_SERVICE_HTTP_UNDECLARED');
    for (let attempt = 0; ; attempt += 1) {
      signal.throwIfAborted();
      const response = await this.forward(connection.connectionId!, path, options);
      signal.throwIfAborted();
      const denied = hostRequestFailure(response);
      if (!denied && response.status < 400) return response;
      const revision = response.headers.get('X-WebUI-Service-Auth-Revision');
      const failure: ConnectionFailure = denied ?? {
        origin: 'upstream', source: 'http.status', rawCode: response.status,
        mappedCode: response.headers.get('X-WebUI-Service-Mapped-Code') ?? undefined,
        authRevision: revision !== null && /^(0|[1-9][0-9]*)$/.test(revision) ? Number(revision) : undefined,
      };
      void this.notifyFailure(workspace, connection, failure);
      if (attempt || signal.aborted || !await this.recover(workspace, connection, failure, 'http')) return response;
    }
  }

  private forward(connectionId: string, path: string, init?: RequestInit): Promise<Response> {
    const headers = new Headers(init?.headers);
    const session = this.host.session();
    if (session) headers.set('X-Auth-Session', session);
    return fetch(`${this.host.base}${connectionsPath}/${connectionId}/http${path}`, { ...init, headers });
  }

  async retryConnection(serviceId: string): Promise<void> {
    if (!this.workspace?.visible?.includes(serviceId)) throw serviceError('NATIVE_SERVICE_UNKNOWN');
    const connection = this.connectionFor(serviceId)!;
    await connection.transport.ensureReady();
  }

  async loadModels(serviceId: string): Promise<void> {
    const workspace = this.workspace;
    const connection = workspace?.connections.get(serviceId);
    if (!workspace || !connection || connection.view.state !== 'ready') return;
    const revision = ++connection.catalogRevision;
    if (!connection.view.catalogPending) {
      connection.view = { ...connection.view, catalogPending: true };
      this.publish();
    }
    try {
      const reply = await this.request<NativeModelCatalog>('models.list', {}, undefined, serviceId);
      if (connection.catalogRevision !== revision || this.workspace !== workspace) return;
      const imports = workspace.modelImports.get(serviceId);
      const models = displayModelEntries(reply.models).map((model) => {
        const localModelId = model.model_id && imports?.get(model.model_id);
        return localModelId ? { ...model, local_model_id: localModelId } : model;
      });
      const active = models.find((model) => model.model_name === reply.active_model)
        ?? models.find((model) => model.is_default !== false) ?? models[0];
      const modelGroups = parseModelGroups(reply.model_groups);
      connection.view = {
        ...connection.view, models, modelGroups, defaultModel: active?.model_name ?? null,
        catalogPending: false, catalogFailed: false,
      };
      this.publish();
    } catch (error) {
      if (connection.catalogRevision === revision && this.workspace === workspace) {
        connection.view = { ...connection.view, catalogPending: false, catalogFailed: true };
        this.publish();
      }
      throw error;
    }
  }

  serviceFor(key: string | null | undefined): NativeServiceView | undefined {
    const id = entityServiceId(key);
    return id && this.workspace?.visible ? this.workspace.connections.get(id)?.view : undefined;
  }

  modelMenuSources(key: string | null | undefined): ModelMenuSource[] {
    const workspace = this.workspace;
    const location = entityServiceId(key);
    if (!workspace || !location || !workspace.visible?.includes(location)) return [];
    return workspace.visible.map((id) => {
      const connection = workspace.connections.get(id)!;
      const allowed = id === location || (location === 'local' && Boolean(workspace.modelImports.get(id)?.size));
      return {
        id, models: connection.view.models, modelGroups: connection.view.modelGroups,
        disabledReason: connection.denied || connection.view.state !== 'ready' ? 'offline'
          : connection.view.catalogPending ? 'catalogPending'
          : connection.view.catalogFailed ? 'catalogFailed'
          : !allowed ? 'differentLocation' : undefined,
      };
    });
  }

  localInferenceModel(key: string | null | undefined, id: string): ModelEntry | undefined {
    if (entityServiceId(key) !== 'local') return;
    for (const source of this.modelMenuSources(key)) {
      if (source.disabledReason || source.id === 'local') continue;
      const model = source.models.find((entry) => entry.local_model_id === id);
      if (model) return model;
    }
  }

  newConversationService(currentKey?: string): string | undefined {
    const current = entityServiceId(currentKey);
    if (current && this.workspace?.visible?.includes(current)) return current;
    return this.snapshot.defaultConnection;
  }

  defaultDraft(serviceId = this.snapshot.defaultConnection): string {
    return draftKey(serviceId);
  }

  isCurrent(key: string): boolean {
    try {
      const id = entityServiceId(key);
      return !!id && (this.workspace ? this.workspace.connections.has(id) : id === 'local');
    } catch { return false; }
  }

  private readyConnection(serviceId?: string): ServiceConnection | undefined {
    const connection = this.connectionFor(serviceId);
    if (connection && this.workspace?.visible && connection.view.state !== 'ready') throw serviceError('NATIVE_SERVICE_UNAVAILABLE');
    return connection;
  }

  /** Send a stream request without a response through the service that owns the addressed session. */
  async sendStream(method: string, params: Record<string, unknown>, onRequestId?: (requestId: string) => void): Promise<void> {
    const { serviceId, wire } = requestRoute(params);
    const connection = this.readyConnection(serviceId);
    const transport = connection?.transport ?? this.local;
    await transport.sendFireAndForget(method, wire, { isStream: true, signal: connection?.lifetime.signal, onRequestId });
  }

  async request<T>(
    method: string, params?: Record<string, unknown>, options?: WebRequestOptions, explicitServiceId?: string,
  ): Promise<T> {
    const { serviceId, wire } = requestRoute(params, explicitServiceId);
    const workspace = this.workspace;
    const filterCatalog = (payload: T, local: boolean) => method === 'models.list'
      ? filterModelCatalog(payload, (model) => local && model.imported_model === true)
      : payload;
    const connection = this.readyConnection(serviceId);
    if (!connection) {
      const pending = this.local.request<T>(method, params ? wire : params, options);
      if (method !== 'models.list') return pending;
      const result = await pending;
      if (this.workspace !== workspace) throw serviceError('NATIVE_SERVICE_CONTEXT_CHANGED');
      return filterCatalog(result, true);
    }
    const signal = options?.signal ? combineSignals(options.signal, connection.lifetime.signal) : connection.lifetime.signal;
    signal.throwIfAborted();
    const stream = connection.transport !== this.local && (method === 'history.get' || method === 'chat.send');
    const result = await connection.transport.request<T>(method, wire, { ...options, signal, ...(stream ? { isStream: true } : {}) });
    if (this.workspace?.connections.get(connection.view.id) !== connection || connection.lifetime.signal.aborted) {
      throw serviceError('NATIVE_SERVICE_CONTEXT_CHANGED');
    }
    // A hello can precede an immediate rejection of the first RPC on the replacement socket.
    // A successful request proves the new credentials worked and completes this recovery.
    connection.renewed = false;
    const routed = qualify(connection.view.id, filterCatalog(result, connection.view.id === 'local'));
    if (method === 'prompt_suggestion.get' && isRecord(routed) && Array.isArray(routed.suggestions)) {
      routed.suggestions = qualify(connection.view.id, routed.suggestions);
    }
    return routed as T;
  }

  on<T = Record<string, unknown>>(
    event: string,
    handler: (event: Omit<WsEvent, 'payload'> & { payload: T }) => void,
    sourceServiceId?: string,
  ): Unsubscribe {
    let listeners = this.eventListeners.get(event);
    if (!listeners) {
      this.eventListeners.set(event, listeners = new Set());
      this.eventCleanups.set(event, this.local.on(event, (frame) => {
        const local = [...(this.workspace?.connections.values() ?? [])].find((entry) => entry.transport === this.local);
        if (this.workspace && !local && !localOnlyEvents.has(event)) return;
        this.emit(event, frame, local);
      }));
      for (const connection of this.workspace?.connections.values() ?? []) this.attachRemoteEvent(connection, event);
    }
    const receive = handler as EventHandler;
    const callback: RoutedEventHandler = sourceServiceId === undefined ? receive : (frame, source) => {
      if (source === sourceServiceId) receive(frame);
    };
    listeners.add(callback);
    return () => {
      if (!listeners.delete(callback) || listeners.size) return;
      this.eventListeners.delete(event);
      this.eventCleanups.get(event)?.();
      this.eventCleanups.delete(event);
      for (const connection of this.workspace?.connections.values() ?? []) {
        connection.eventCleanups.get(event)?.();
        connection.eventCleanups.delete(event);
      }
    };
  }

  private attachRemoteEvent(connection: ServiceConnection, event: string): void {
    if (connection.transport === this.local || localOnlyEvents.has(event) || event.startsWith('webui.')) return;
    connection.eventCleanups.set(event, connection.transport.on(event, (frame) => {
      if (!connection.lifetime.signal.aborted) this.emit(event, frame, connection);
    }));
  }

  private emit(event: string, frame: WsEvent, connection?: ServiceConnection): void {
    const listeners = this.eventListeners.get(event);
    if (!listeners?.size) return;
    const mapped = connection ? { ...frame, payload: qualify(connection.view.id, frame.payload) as WsEvent['payload'] } : frame;
    listeners.forEach((listener) => listener(mapped, connection?.view.id ?? 'local'));
  }

  suspendSessionEvents(key: string): Unsubscribe {
    const { serviceId = 'local', rawId } = parseEntityKey(key);
    const transport = this.workspace ? this.workspace.connections.get(serviceId)?.transport : serviceId === 'local' ? this.local : undefined;
    return transport?.suspendSessionEvents(rawId) ?? (() => {});
  }

  discardSessionEvents(key: string): void {
    const { serviceId = 'local', rawId } = parseEntityKey(key);
    const transport = this.workspace ? this.workspace.connections.get(serviceId)?.transport : serviceId === 'local' ? this.local : undefined;
    transport?.discardSessionEvents(rawId);
  }

  isRecoveringExecution(key: string): boolean {
    const { serviceId = 'local', rawId } = parseEntityKey(key);
    const transport = this.workspace ? this.workspace.connections.get(serviceId)?.transport : serviceId === 'local' ? this.local : undefined;
    return transport?.isRecoveringExecution?.(rawId) ?? false;
  }
}
