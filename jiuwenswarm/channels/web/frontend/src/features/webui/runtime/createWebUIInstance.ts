import type { WebUICatalog } from '../catalog/types.ts';
import type { WebUIInteractionResult } from '../contracts/interaction.ts';
import { findNormalizedNode, type WebUINormalizedErrorFrame, type WebUINormalizedRenderFrame } from '../contracts/normalized.ts';
import type { WebUIComponentEvent } from '../contracts/wire.ts';
import { checkPropValue } from '../protocol/checkPropValue.ts';
import { formFields } from '../protocol/formStructure.ts';
import { DEFAULT_WEBUI_LIMITS, type WebUILimits } from '../protocol/limits.ts';
import { freezeJSON, isJSONData, isRecord, jsonByteLength } from '../protocol/utils.ts';
import type { WebUIInstanceDispatch, WebUIInstanceSnapshot, WebUINodeBinding } from './types.ts';

export interface WebUIComponentAction {
  readonly type: WebUIComponentEvent;
  readonly actionId: string;
  readonly args: Record<string, unknown>;
  readonly data: Record<string, unknown>;
  readonly nodeKey: string;
}

interface NodeLease {
  frameId: number;
  nodeKey: string;
  mounted: () => boolean;
}

let frameSequence = 0;
let leaseSequence = 0;

export function createWebUIInstance({
  key, catalog, page, styleScopeClass, deliver, limits = DEFAULT_WEBUI_LIMITS,
}: {
  key: string;
  catalog: WebUICatalog;
  /** Set when a package in this page renders the instance: `declared` at the key its view declares, `chosen` at a key the package picked. */
  page?: WebUIInstanceSnapshot['page'];
  /** Stylesheet scope of the page view that renders the instance; the host that shows it applies the class. */
  styleScopeClass?: string;
  limits?: WebUILimits;
  deliver: (
    action: WebUIComponentAction, frame: WebUINormalizedRenderFrame, isBindingCurrent: () => boolean,
  ) => Promise<WebUIInteractionResult>;
}) {
  let snapshot: WebUIInstanceSnapshot | undefined;
  const leases = new Map<number, NodeLease>();
  const listeners = new Set<() => void>();
  const notify = () => listeners.forEach((listener) => listener());

  function replace(frame: WebUINormalizedRenderFrame, connected: boolean): void {
    const localFrameId = ++frameSequence;
    leases.clear();
    snapshot = {
      key, target: frame.target, state: 'active', revision: frame.revision, frame, error: null, connected,
      displayedRevision: snapshot?.displayedRevision ?? 0, renderFailure: null,
      localFrameId, lifetimeId: snapshot?.lifetimeId ?? localFrameId, displayedLocalFrameId: null,
      ...(page ? { page } : {}),
      ...(styleScopeClass ? { styleScopeClass } : {}),
    };
    notify();
  }

  function setError(frame: WebUINormalizedErrorFrame, connected: boolean): void {
    const error = { code: frame.code, message: frame.message };
    if (snapshot) snapshot = { ...snapshot, target: frame.target, connected, error };
    else {
      const localFrameId = ++frameSequence;
      snapshot = {
        key, target: frame.target, state: 'error', revision: frame.revision, frame: null, error, connected,
        displayedRevision: 0, renderFailure: null, localFrameId, lifetimeId: localFrameId, displayedLocalFrameId: null,
        ...(page ? { page } : {}),
        ...(styleScopeClass ? { styleScopeClass } : {}),
      };
    }
    notify();
  }

  function clear(): void {
    leases.clear();
    if (!snapshot) return;
    snapshot = undefined;
    notify();
  }

  async function dispatch(request: WebUIInstanceDispatch): Promise<WebUIInteractionResult> {
    const current = snapshot;
    const frame = current?.frame;
    if (!frame || frame.revision !== request.frameRevision || request.instanceKey !== key) return { status: 'inactive' };
    if (!current.connected) return { status: 'disconnected' };
    const lease = leases.get(request.nodeLeaseId);
    const isBindingCurrent = () => !!lease && leases.get(request.nodeLeaseId) === lease && lease.mounted()
      && lease.frameId === snapshot?.localFrameId && snapshot.connected
      && snapshot.displayedLocalFrameId === lease.frameId && !snapshot.renderFailure;
    if (!lease || lease.nodeKey !== request.nodeKey || lease.frameId !== request.localFrameId || !isBindingCurrent()) {
      return { status: 'inactive' };
    }

    const node = findNormalizedNode(frame.tree, request.nodeKey);
    if (!node || node.props.disabled === true || node.props.loading === true) return { status: 'inactive' };
    const type = request.event as WebUIComponentEvent;
    if (node.component === 'Input' && node.props.readOnly === true && type !== 'ui.click') return { status: 'inactive' };
    const rule = catalog.getComponent(node.component);
    const dataRule = rule?.events;
    if (!dataRule || !Object.hasOwn(dataRule, type) || !Object.hasOwn(node.events, type)) return { status: 'invalid_action' };
    const action = node.events[type];
    const data = request.data;
    if (!isRecord(data) || !isJSONData(data) || checkPropValue(dataRule[type], data, limits)
      || rule?.validateEvent?.(type, data, node.props) || jsonByteLength(data) > limits.maxFrameBytes) {
      return { status: 'invalid_action' };
    }
    const form = node.component === 'Button' && typeof node.props.form === 'string' ? node.props.form : undefined;
    const fields = form === undefined ? undefined : formFields(frame.tree, form);
    if (fields && (Object.keys(data).length !== fields.length
      || fields.some((name) => !Object.hasOwn(data, name) || typeof data[name] !== 'string'))) {
      return { status: 'invalid_action' };
    }

    try {
      return await deliver({
        type, actionId: action.id, args: action.args, data: freezeJSON(JSON.parse(JSON.stringify(data))),
        nodeKey: request.nodeKey,
      }, frame, isBindingCurrent);
    } catch (error) {
      return { status: 'failed', error: error instanceof Error ? error.message : String(error) };
    }
  }

  function bindNode(
    localFrameId: number, nodeKey: string, mounted: () => boolean, send = dispatch,
  ): WebUINodeBinding {
    const nodeLeaseId = ++leaseSequence;
    const frameRevision = snapshot?.frame?.revision ?? -1;
    if (snapshot?.localFrameId === localFrameId && snapshot.connected && mounted()) {
      leases.set(nodeLeaseId, { frameId: localFrameId, nodeKey, mounted });
    }
    return {
      emit: (event, data) => send({
        instanceKey: key, localFrameId, frameRevision, nodeKey, nodeLeaseId, event, data,
      }),
      release: () => { leases.delete(nodeLeaseId); },
    };
  }

  function reportDisplayed(revision: number, localFrameId: number): boolean {
    if (snapshot?.frame?.revision !== revision || snapshot.localFrameId !== localFrameId || snapshot.renderFailure) return false;
    if (snapshot.displayedLocalFrameId !== localFrameId) {
      snapshot = { ...snapshot, displayedRevision: revision, displayedLocalFrameId: localFrameId };
      if (page) notify();
    }
    return true;
  }

  function reportRenderFailure(revision: number, message: string, localFrameId: number): boolean {
    if (snapshot?.frame?.revision !== revision || snapshot.localFrameId !== localFrameId) return false;
    leases.clear();
    snapshot = { ...snapshot, renderFailure: { revision, message } };
    notify();
    return true;
  }

  /** Remember or forget that the package failed to handle an event of the current frame. */
  function setActionFailed(failed: boolean): void {
    if (!snapshot || snapshot.actionFailed === failed) return;
    snapshot = { ...snapshot, actionFailed: failed };
    notify();
  }

  return {
    getSnapshot: () => snapshot,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    replace, setError, clear, dispatch, bindNode, reportDisplayed, reportRenderFailure, setActionFailed,
    setConnected(connected: boolean) {
      if (!connected) leases.clear();
      if (snapshot && snapshot.connected !== connected) snapshot = { ...snapshot, connected };
    },
    invalidateBindings: () => leases.clear(),
    releaseInactiveBindings() {
      for (const [id, lease] of leases) {
        if (!lease.mounted()) leases.delete(id);
      }
    },
  };
}

export type WebUIInstance = ReturnType<typeof createWebUIInstance>;
