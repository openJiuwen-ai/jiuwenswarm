/**
 * 组件渲染层接口：适配器只接收节点、子内容、必要渲染上下文和 emit。
 * 适配器不获取 Runtime、通信客户端或完整实例快照；emit 返回统一结果。
 */

import type { ComponentType, CSSProperties, ReactNode } from 'react';
import type { WebUIInteractionResult } from '../contracts/interaction.ts';
import type { WebUINormalizedNode } from '../contracts/normalized.ts';
import type { WebUINodeBinding } from '../runtime/types.ts';
import type { WebUIComponentStateStore } from './componentState.ts';

/** Trusted host presentation; these values never come from the plugin wire schema. */
export interface WebUIComponentStyle {
  className?: string;
  style?: CSSProperties;
  /** Box/Button may use an unstyled native element instead of library defaults. */
  unstyled?: boolean;
  activeClassName?: string;
  icon?: ReactNode;
  iconClassName?: string;
  labelClassName?: string;
  hideLabel?: boolean;
}

export type WebUIStyleOverrides = Readonly<Record<string, WebUIComponentStyle>>;

/** 渲染上下文：只包含适配器真正需要的稳定信息。 */
export interface WebUIAdapterContext {
  instanceKey: string;
  /** Trusted frame scope, supplied by the instance view rather than plugin props. */
  sessionId?: string;
  packageId?: string;
  /** Host-granted iframe messaging capability, never supplied by node props. */
  messageBridge?: boolean;
  /** Trusted server render revision; standalone component previews have no lifecycle target. */
  renderRevision?: number;
  /** Identity of the accepted frame, even when a reconnect restarts wire revisions. */
  renderFrameId?: number;
  connected: boolean;
  /** Optional state port; each component owns the values it chooses to retain. */
  componentState?: WebUIComponentStateStore;
  styles?: WebUIStyleOverrides;
  styleScope?: string;
  selected?: boolean;
  /** Explicit navigation to an existing right-panel instance owned by this package and session. */
  openPanel?: (instanceKey: string) => void;
  onPresentationClosed?: (reason: string, revision: number, presentationId: number) => void;
}

export interface WebUIAdapterProps {
  fieldControl?: {
    value?: unknown;
    checked?: boolean;
    onChange?: (value: unknown) => void;
    onBlur?: () => void;
    id?: string;
    'aria-invalid'?: boolean | 'true' | 'false';
    'aria-describedby'?: string;
    'aria-required'?: boolean | 'true' | 'false';
  };
  node: WebUINormalizedNode;
  context: WebUIAdapterContext;
  children: ReactNode;
  /** Host styles take precedence over component defaults. */
  hostStyle?: WebUIComponentStyle;
  emit: (event: string, data: Record<string, unknown>) => Promise<WebUIInteractionResult>;
  contentGroups: Readonly<Record<string, ReactNode>>;
}

/** Pass the attributes injected by Form.Item without overriding a control's own value or change handler. */
export function fieldAttributes(control: WebUIAdapterProps['fieldControl']) {
  const { value: _value, checked: _checked, onChange: _onChange, ...attributes } = control ?? {};
  return attributes;
}

export type WebUINodeBinder = (nodeKey: string) => WebUINodeBinding;

export type WebUIComponentAdapter = ComponentType<WebUIAdapterProps>;

export interface WebUIRendererRegistry {
  get(component: string): WebUIComponentAdapter | undefined;
  has(component: string): boolean;
  list(): readonly string[];
}

/** 注册表只读：宿主组装时一次创建，不在运行期做全局注册。 */
export function createRendererRegistry(
  adapters: Readonly<Record<string, WebUIComponentAdapter>>,
): WebUIRendererRegistry {
  const entries = new Map<string, WebUIComponentAdapter>(Object.entries(adapters));
  return {
    get: (component) => entries.get(component),
    has: (component) => entries.has(component),
    list: () => [...entries.keys()],
  };
}
