/**
 * 一个挂载区的显示选择：槽位宿主和入口弹层共用，保证「弹层是否打开」与「宿主实际显示哪一条」
 * 是同一个结论。这里只做纯计算，不订阅、不渲染。
 */

import { readInstanceVisibility } from '../client/preferences.ts';
import type { WebUICatalog, WebUISlotRule } from '../catalog/types.ts';
import type { WebUINormalizedTarget } from '../contracts/normalized.ts';
import type { WebUIInstanceSnapshot, WebUIRuntime } from '../runtime/types.ts';

export interface SlotInstanceFilter {
  /** 只保留这个实例键；省略表示不过滤。 */
  instanceKey?: string;
  /** 只保留这个包；省略表示不过滤。 */
  packageId?: string;
  /** Host-local display cap. It does not change the slot registration budget. */
  maxVisible?: number;
}

export interface SlotSelection {
  /** 这个消费者可能显示的全部实例，按实例表顺序：服务端帧在前，页内实例按首次登记顺序。 */
  matching: WebUIInstanceSnapshot[];
  /** 名额规则之后真正显示的实例。 */
  shown: WebUIInstanceSnapshot[];
}

export interface SlotClassification {
  /** Instances visible under client preferences (including error-only records) and within slot capacity, in table order. */
  visible: WebUIInstanceSnapshot[];
  /** Instances hidden by client preferences, in table order. */
  hidden: WebUIInstanceSnapshot[];
  /** Instances whose preference visibility lookup threw an error, in table order. */
  invalid: WebUIInstanceSnapshot[];
  /** Visible and visibility-error instances together in table order, bounded by slot display/capacity rules. */
  shown: WebUIInstanceSnapshot[];
}

/**
 * 按实例表顺序取出一个挂载区的实例，并套用该槽位的规则：
 * - 被客户端偏好隐藏的实例不显示，也不占名额；偏好读不出来时按显示处理，交给错误边界呈现。
 * - 单实例槽位先在服务端帧之间取最新的一帧；没有服务端帧时，取实例表里最先登记的页内实例，
 *   之后绘制的页内帧不抢占它。
 * - 有显示上限的槽位按顺序截断，只有报错、没有画面的记录排在最后。
 * - 目录里没有的槽位不是合法的显示位置，不显示任何实例。
 */
export function selectSlotInstances(
  runtime: WebUIRuntime,
  sessionId: string,
  slotId: string,
  filter: SlotInstanceFilter = {},
): SlotSelection {
  return selectShownInstances(runtime.getCatalog(), runtime.getScopeSnapshot(sessionId, slotId).instanceKeys,
    (key) => runtime.getInstance(key), slotId, filter);
}

/**
 * Classify instances of a mounted slot into visible, preference-hidden, and visibility-error buckets.
 * Unlike `selectSlotInstances`, preference lookup errors are separated into `invalid` so declarative
 * hosts can skip broken entries without breaking the entire container.
 */
export function classifySlotInstances(
  runtime: WebUIRuntime,
  sessionId: string,
  slotId: string,
  filter: SlotInstanceFilter = {},
): SlotClassification {
  return classifyShownInstances(
    runtime.getCatalog(),
    runtime.getScopeSnapshot(sessionId, slotId).instanceKeys,
    (key) => runtime.getInstance(key),
    slotId,
    filter,
  );
}

/**
 * The same classification for instances of a scope given by their keys in table order.
 */
export function classifyShownInstances(
  catalog: WebUICatalog,
  instanceKeys: readonly string[],
  getInstance: (key: string) => WebUIInstanceSnapshot | undefined,
  slotId: string,
  filter: SlotInstanceFilter = {},
): SlotClassification {
  const rule = catalog.getSlot(slotId);
  if (!rule) {
    return { visible: [], hidden: [], invalid: [], shown: [] };
  }
  const visibleCandidates: WebUIInstanceSnapshot[] = [];
  const shownCandidates: WebUIInstanceSnapshot[] = [];
  const hidden: WebUIInstanceSnapshot[] = [];
  const invalid: WebUIInstanceSnapshot[] = [];
  for (const key of instanceKeys) {
    const instance = getInstance(key);
    if (!instance || !selected(instance.target, filter)) continue;
    if (!instance.frame) {
      visibleCandidates.push(instance);
      shownCandidates.push(instance);
      continue;
    }
    try {
      if (readInstanceVisibility(instance.frame)) {
        visibleCandidates.push(instance);
        shownCandidates.push(instance);
      } else {
        hidden.push(instance);
      }
    } catch {
      invalid.push(instance);
      shownCandidates.push(instance);
    }
  }
  return {
    visible: withinCapacity(visibleCandidates, rule, filter.maxVisible),
    hidden,
    invalid,
    shown: withinCapacity(shownCandidates, rule, filter.maxVisible),
  };
}

/**
 * The same selection for the instances of a scope given by their keys in table order. The runtime uses it
 * to count the places a slot shows; it has no React in it, so the layer below React can share it.
 */
export function selectShownInstances(
  catalog: WebUICatalog,
  instanceKeys: readonly string[],
  getInstance: (key: string) => WebUIInstanceSnapshot | undefined,
  slotId: string,
  filter: SlotInstanceFilter = {},
): SlotSelection {
  const rule = catalog.getSlot(slotId);
  // A slot outside the catalog is no legal place to show anything, as for the slot host.
  if (!rule) {
    return { matching: [], shown: [] };
  }
  const matching: WebUIInstanceSnapshot[] = [];
  for (const key of instanceKeys) {
    // A record without a frame is an error-only one; the capacity rules below keep it after the frames.
    const instance = getInstance(key);
    if (!instance) continue;
    if (instance.frame) {
      try {
        if (!readInstanceVisibility(instance.frame)) continue;
      } catch {
        /* Let the instance error boundary present a storage read failure. */
      }
    }
    if (selected(instance.target, filter)) matching.push(instance);
  }
  return { matching, shown: withinCapacity(matching, rule, filter.maxVisible) };
}

function selected(target: WebUINormalizedTarget, filter: SlotInstanceFilter): boolean {
  return (filter.instanceKey === undefined || target.instanceKey === filter.instanceKey)
    && (filter.packageId === undefined || target.packageId === filter.packageId);
}

function withinCapacity(
  matching: readonly WebUIInstanceSnapshot[],
  rule: WebUISlotRule,
  maxVisibleOverride?: number,
): WebUIInstanceSnapshot[] {
  if (rule.display === 'single') {
    // Service frames come first and the latest of them wins. Without a service frame, the page
    // instance registered first keeps the place: a page frame drawn later does not take it over.
    const service = matching.filter((instance) => instance.target.source !== 'page');
    return service.length > 0
      ? [...service].sort((left, right) => right.localFrameId - left.localFrameId).slice(0, 1)
      : matching.slice(0, 1);
  }
  const maxVisible = maxVisibleOverride ?? rule.maxVisible;
  if (maxVisible !== undefined && matching.length > maxVisible) {
    // Error-only records do not consume capacity reserved for delivered frames.
    const active = matching.filter((instance) => instance.frame);
    const errors = matching.filter((instance) => !instance.frame);
    return [...active, ...errors].slice(0, maxVisible);
  }
  return [...matching];
}
