/**
 * 规范化内部模型：协议层的输出，供挂载与实例管理层使用。
 * 与 wire 的差异：目标字段改为驼峰；节点补齐默认值并生成路径 key；events 补齐动作参数。
 */

import type { WebUIPreferenceBinding } from './wire.ts';
import type { WebUISlotScope } from '../catalog/types.ts';

export interface WebUINormalizedTarget {
  /** Runtime address: the chat id, the draft key, or empty for an application instance. */
  sessionId: string;
  slotId: string;
  packageId: string;
  instanceKey: string;
  scope?: WebUISlotScope;
  /** Set for an instance rendered by a package running in this page; absent for service frames. */
  source?: 'page';
  /**
   * The declared view a page instance was rendered for. Two views of one package may use the same
   * instance key in one slot; the view keeps their instances apart.
   */
  viewId?: string;
}

export interface WebUINormalizedAction {
  id: string;
  args: Record<string, unknown>;
}

export interface WebUINormalizedNode {
  /** 实例内唯一的路径 key，例如根节点 "0"、第一个子节点 "0.0"。 */
  key: string;
  component: string;
  /** Resolved path of the associated Form for a Button, local to this tree. */
  formKey?: string;
  props: Readonly<Record<string, unknown>>;
  children: readonly WebUINormalizedNode[];
  events: Readonly<Record<string, WebUINormalizedAction>>;
  contentGroups?: Readonly<Record<string, readonly WebUINormalizedNode[]>>;
}

export interface WebUINormalizedRenderFrame {
  kind: 'render';
  /** Host-supplied lifetime of a Gateway client package, independent of resource URLs. */
  activationGeneration?: string;
  target: WebUINormalizedTarget;
  revision: number;
  schemaVersion: number;
  tree: WebUINormalizedNode;
  nodeCount: number;
  visibleWhen?: WebUIPreferenceBinding;
  openWhen?: readonly string[];
}

export interface WebUINormalizedClearFrame {
  kind: 'clear';
  target: WebUINormalizedTarget;
  revision: number;
  reason: string;
}

export interface WebUINormalizedErrorFrame {
  kind: 'error';
  target: WebUINormalizedTarget;
  revision: number;
  code: string;
  message: string;
  /** Frontend i18n key for the message; message stays the fallback when the key cannot be translated. */
  detailKey?: string;
  detailParams?: Record<string, string | number | boolean>;
}

export type WebUINormalizedFrame =
  | WebUINormalizedRenderFrame
  | WebUINormalizedClearFrame
  | WebUINormalizedErrorFrame;

/**
 * 实例键：会话 × 槽位 × 包 × 实例，与后端 RenderTarget.key 的语义一致。
 * 页内实例另带 page: 前缀和所属的声明视图，同名时也不与服务端帧或另一视图的实例共用一条记录。
 */
export function webUIInstanceKey(target: WebUINormalizedTarget): string {
  const key = [target.sessionId, target.slotId, target.packageId, target.instanceKey].join('|');
  return target.source === 'page' ? `page:${key}|${target.viewId ?? ''}` : key;
}

/** 槽位挂载键：会话 × 槽位。 */
export function webUISlotKey(sessionId: string, slotId: string): string {
  return `${sessionId}|${slotId}`;
}

/** 在规范化树里按路径 key 查找节点。 */
export function findNormalizedNode(tree: WebUINormalizedNode, key: string): WebUINormalizedNode | null {
  if (tree.key === key) {
    return tree;
  }
  for (const child of [...tree.children, ...Object.values(tree.contentGroups ?? {}).flat()]) {
    const found = findNormalizedNode(child, key);
    if (found) {
      return found;
    }
  }
  return null;
}
