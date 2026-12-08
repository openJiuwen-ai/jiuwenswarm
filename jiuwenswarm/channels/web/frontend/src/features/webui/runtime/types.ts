/**
 * 挂载与实例管理层的公开类型。
 * Runtime 管理实例状态、revision、挂载所有权、当前帧校验与显示反馈，不依赖 React。
 * 连接下发的帧和页内插件提交的帧从同一个入口进入这张实例表，也随同一个消费者一起离开：
 * 一个位置的最后一个消费者退出时，这个位置上的实例全部移除，不分是哪一方渲染的。
 */

import type { WebUIAppearanceChange, WebUIAppearanceSnapshot } from '../appearance/appearance.ts';
import type { WebUICatalog } from '../catalog/types.ts';
import type { WebUIInteractionIntent, WebUIInteractionResult } from '../contracts/interaction.ts';
import type {
  WebUINormalizedNode,
  WebUINormalizedRenderFrame,
  WebUINormalizedTarget,
} from '../contracts/normalized.ts';
import type { WebUIPreferenceBinding, WebUIWireTarget } from '../contracts/wire.ts';
import type { WebUILimits } from '../protocol/limits.ts';
import type { WebUIProtocol } from '../protocol/process.ts';
import type { WebUIConnectionState, WebUIDispatchReceipt, WebUITransport } from '../transport/types.ts';
import type { WebUIComponentAction } from './createWebUIInstance.ts';

/** Instances added under chosen keys, kept for one application scope or one conversation, hidden ones included. */
export const WEBUI_PAGE_INSTANCE_LIMIT = 32;

/**
 * Why a frame a package of this page submitted was not registered: the slot shows no more instances, the
 * scope keeps no more instances the package added, or no host shows the slot of the target.
 */
export type WebUIPageRegisterFailure = 'SLOT_FULL' | 'INSTANCE_LIMIT' | 'TARGET_UNMOUNTED';

export class WebUIPageInstanceError extends Error {
  override readonly name = 'WebUIPageInstanceError';
  readonly code: WebUIPageRegisterFailure;

  constructor(code: WebUIPageRegisterFailure, message: string) {
    super(message);
    this.code = code;
  }
}

/**
 * A frame a package of this page submits. It names its instance the way the page layer addresses one,
 * and carries the content fields of the frame the service sends for one of its own instances.
 */
export type WebUIPageMessage =
  | {
      readonly kind: 'render';
      readonly target: WebUINormalizedTarget;
      /** The render tree as the package supplied it; the validation every frame passes checks it. */
      readonly root: unknown;
      readonly visibleWhen?: WebUIPreferenceBinding;
    }
  | { readonly kind: 'clear'; readonly target: WebUINormalizedTarget }
  | { readonly kind: 'error'; readonly target: WebUINormalizedTarget; readonly code: string; readonly message: string };

/** How the handlers of an instance rendered in this page are reached. */
export interface WebUIPageBinding {
  /** The runtime removes the record when this aborts, for example when its package is deactivated. */
  readonly signal: AbortSignal;
  /** Classes that scope the stylesheet of the view to whatever shows this record; absent without one. */
  readonly styleScopeClass?: string;
  readonly deliver: (
    action: WebUIComponentAction,
    frame: WebUINormalizedRenderFrame,
    isBindingCurrent: () => boolean,
  ) => Promise<WebUIInteractionResult>;
  /** The host closed a splash or presentation surface showing this instance. */
  readonly closed?: (reason: string, revision: number, presentationId: number) => void;
}

/** What the page layer adds to a frame it submits, beyond the fields of the frame itself. */
export interface WebUIPageSource {
  /**
   * Component rules the frame is checked against, and the events of its instance with; the frame passes
   * the validation of the protocol with this catalog.
   */
  readonly catalog: WebUICatalog;
  /** The registered page view has scoped styles, so its tree can name the corresponding classes. */
  readonly localViewStyles?: boolean;
  /**
   * The frame goes to the address a host gave to a mounted view, which is where the frame of the view itself
   * goes. Such a frame is shown while the view is shown, waits behind the frames of a full slot, and takes
   * no registration. A frame under an address the package chose is an instance it added.
   */
  readonly declared: boolean;
  /** The position of the frame is shown: a view of its slot is mounted, or a consumer shows the slot. */
  readonly shown: boolean;
  /** Binds the record the frame creates at `target`; the binding ends when the runtime removes the record. */
  attach(signal: AbortSignal, target: WebUINormalizedTarget): WebUIPageBinding;
  /** Rules of the page package that a render tree has to satisfy, after the validation every frame passes. */
  checkFrame?(tree: WebUINormalizedNode): void;
}

export interface WebUIInstanceError {
  code: string;
  message: string;
}

export interface WebUIRenderFailure {
  revision: number;
  message: string;
}

export interface WebUIInstanceSnapshot {
  /** 实例键：sessionId|slotId|packageId|instanceKey。 */
  key: string;
  target: WebUINormalizedTarget;
  state: 'active' | 'error';
  revision: number;
  frame: WebUINormalizedRenderFrame | null;
  error: WebUIInstanceError | null;
  connected: boolean;
  /** 最近一次在 React 提交后确认显示的 revision，初值为 0。 */
  displayedRevision: number;
  /** 当前 revision 的渲染失败反馈；旧帧反馈不会写入新帧。 */
  renderFailure: WebUIRenderFailure | null;
  /** Monotonic local identity, including after clear and same-revision recreation. */
  localFrameId: number;
  /** Stable across replace; changes when an instance is cleared and recreated. */
  lifetimeId: number;
  displayedLocalFrameId: number | null;
  /**
   * Set for an instance a package renders in this page. `declared` goes to the address a host gave to a
   * mounted view, `chosen` to an address the package picked for an instance it added.
   */
  page?: 'declared' | 'chosen';
  /** The package rendering this instance in the page failed to handle an event of the current frame. */
  actionFailed?: boolean;
  /** Stylesheet scope of the page view that renders this instance, when the view declares one. */
  styleScopeClass?: string;
}

export interface WebUIScopeSnapshot {
  sessionId: string;
  slotId: string;
  mounted: boolean;
  connected: boolean;
  /** Service frames first, then page instances in order of first registration. */
  instanceKeys: readonly string[];
  closed?: boolean;
}

export interface WebUIMountOptions {
  scope?: WebUIWireTarget['scope'];
  /** Keep a consumer mounted without sending a ready notification. */
  notifyReady?: boolean;
  /** 指定实例级消费者；不传表示覆盖整个挂载区。 */
  instanceKey?: string;
  /** Limit this consumer to instances from one package. */
  packageId?: string;
  readyPayload?: Readonly<Record<string, unknown>>;
  readyOnce?: boolean;
  /**
   * Called right before a ready notification is sent; `onReadySettled` always follows. `packageId` names the
   * package a targeted ready goes to (after a package change), and is undefined for the consumer's own ready.
   */
  onReadyStart?: (packageId?: string) => void;
  onReadySettled?: (receipt: WebUIDispatchReceipt | null, packageId?: string) => void;
}

export interface WebUIMountHandle {
  readonly mountLeaseId: number;
  readonly sessionId: string;
  readonly slotId: string;
  readonly instanceKey?: string;
  /** 上报本消费者持有范围的就绪状态；重连时由 Runtime 按消费者重发。 */
  notifyReady(): Promise<void>;
  /** 只释放本消费者；同一范围的其他消费者继续有效。 */
  release(): void;
}

export interface WebUIInstanceDispatch extends WebUIInteractionIntent {
  instanceKey: string;
  /** 交互绑定到的帧 revision；与当前帧不一致时拒绝发送。 */
  frameRevision: number;
  localFrameId: number;
}

export interface WebUINodeBinding {
  emit(event: string, data: Record<string, unknown>): Promise<WebUIInteractionResult>;
  release(): void;
}

export interface WebUIRuntimeOptions {
  transport?: WebUITransport;
  catalog: WebUICatalog;
  /** 默认按 catalog 组装协议处理链；可注入替身。 */
  protocol?: WebUIProtocol;
  limits?: WebUILimits;
  /** Instances registered at a target per application scope or conversation; tests may lower it. */
  pageInstanceLimit?: number;
}

export interface WebUIRuntime {
  /** Whether this host is wired to a service-domain WebUI transport. */
  readonly hasTransport: boolean;
  /** 显式启动：订阅接入层；重复调用不重复订阅。已销毁的 Runtime 不可复用。 */
  start(): void;
  dispose(): void;
  getCatalog(): WebUICatalog;
  /** 调试/测试用全局版本；业务订阅请使用范围或实例订阅。 */
  subscribe(listener: () => void): () => void;
  getVersion(): number;
  subscribeInstance(instanceKey: string, listener: () => void): () => void;
  getInstanceVersion(instanceKey: string): number;
  getInstance(instanceKey: string): WebUIInstanceSnapshot | undefined;
  subscribeScope(sessionId: string, slotId: string, listener: () => void): () => void;
  getScopeVersion(sessionId: string, slotId: string): number;
  getScopeSnapshot(sessionId: string, slotId: string): WebUIScopeSnapshot;
  /** Instance keys the consumers of a session scope select, in mount order. */
  listMountedInstanceKeys(sessionId: string, slotId: string): readonly string[];
  mountSlot(sessionId: string, slotId: string, options?: WebUIMountOptions): WebUIMountHandle;
  dispatchIntent(request: WebUIInstanceDispatch): Promise<WebUIInteractionResult>;
  bindNode(instanceKey: string, localFrameId: number, nodeKey: string, mountLeaseId?: number): WebUINodeBinding;
  /** Bind a node of an instance rendered in this page; it follows the record, not a slot consumer. */
  bindPageNode(instanceKey: string, localFrameId: number, nodeKey: string, mounted: () => boolean): WebUINodeBinding;
  /**
   * Submit the frame of a package of this page through the inlet every frame of the table passes through.
   * A frame is refused, and throws, when it is not valid or when no host shows the position it goes to.
   * An instance the package added also needs a free display place in its slot and a free registration.
   */
  submitPageFrame(message: WebUIPageMessage, source: WebUIPageSource): void;
  /** Instances a package added under addresses of its own choice, for one application scope (`sessionId` empty) or one conversation. */
  listPageInstances(sessionId: string): readonly WebUIInstanceSnapshot[];
  /**
   * Display places taken in a slot: shown frames of every source, the frames of views and the instances
   * packages added alike.
   */
  countOccupiedPlaces(sessionId: string, slotId: string): number;
  /** The most instances a page package may add for each application scope or conversation. */
  readonly pageInstanceLimit: number;
  /** Report that the host closed the page instance showing the given frame revision. */
  reportPageClosed(instanceKey: string, reason: string, revision: number, presentationId: number): void;
  /**
   * Report that the ready notification of the view at `target` failed. The frame the view drew until
   * then leaves, and an error-only record takes its place until the view draws again.
   */
  reportPageStartupFailure(target: WebUINormalizedTarget, source: WebUIPageSource): void;
  /** Report that the package of a page instance failed to handle a component event of its current frame. */
  reportPageActionFailure(instanceKey: string): void;
  /** React 提交后确认显示；revision 与 localFrameId 都必须匹配当前实例。返回 false 表示该帧已被替换或已失败。 */
  reportDisplayed(instanceKey: string, revision: number, localFrameId: number): boolean;
  /** 渲染失败反馈；revision 与 localFrameId 都必须匹配当前实例。返回 false 表示反馈未写入当前帧。 */
  reportRenderFailure(instanceKey: string, revision: number, message: string, localFrameId: number): boolean;
  clearSession(sessionId: string): void;
  /** Arm a one-time reset for a successful restore recorded by the local sidecar. */
  confirmSystemPluginRestore(recordId: string, restoredAt: number): void;
  resetRequestContext(): void;
  refreshContributions(): Promise<void>;
  /** Re-send ui.ready to a single package mounted in a specific session/slot scope. */
  refreshPackage(sessionId: string, slotId: string, packageId: string): Promise<void>;
  getConnectionState(): WebUIConnectionState;
  /** Current appearance snapshot of the Gateway connection (S_08); null when none was received. */
  getAppearance(): WebUIAppearanceSnapshot | null;
  setLocalAppearance(key: string, packageId: string, order: number, change: WebUIAppearanceChange | null): void;
  /**
   * Keep accepted snapshots back until the returned release is called, then publish the latest one.
   * Used while appearance providers answer a ready, so their submissions show at once.
   */
  holdAppearance(): () => void;
  /** Report a host lifecycle close of the exact render revision; null when stale or not sent. */
  notifyClosed(instanceKey: string, reason: string, expectedRevision?: number, presentationId?: number): Promise<WebUIDispatchReceipt | null>;
  subscribeAppearance(listener: () => void): () => void;
}
