import type {
  EventContinuation, EventHandler, EventNext, HandlerLevel, ExtensionHandlerLevel, WebUIEvent, WebUIOps,
} from './extensionSdkTypes';
import {
  EventNextDriver, HandlerContractError, isHandlerGenerator, type HandlerInvocation, type TaskContext,
} from './extensionEventNext';
import { OPS_BUILD_EVENT, type EventDefinition } from './webuiEvents';
import { freezeJSON } from '../webui/protocol/utils';

export interface HandlerOwner {
  readonly packageId: string;
  readonly signal: AbortSignal;
}

export interface EventScope {
  readonly cancelOnUnmount?: boolean;
  readonly signal: AbortSignal;
  readonly ops: (owner: HandlerOwner | null, path: ReadonlySet<number>, task: EventTaskOps) => WebUIOps | null;
  readonly acceptOpsBuild?: (builder: unknown) => void;
  readonly publishedOwners?: () => ReadonlyMap<HandlerOwner, number>;
}

/** Bound by the bus to one invocation. This is used by the host Ops factory. */
export interface EventTaskOps {
  readonly signal?: AbortSignal;
  readonly isActive?: () => boolean;
  trigger(event: WebUIEvent, scope: EventScope): EventContinuation<unknown>;
}

type CoreHandler = (event: WebUIEvent, ops: WebUIOps | null, next: EventNext) => unknown;
type TargetHandler = (event: WebUIEvent, ops: WebUIOps | null) => unknown;

type Handler = {
  readonly id: number;
  readonly owner: HandlerOwner;
  readonly type: string;
  readonly level: ExtensionHandlerLevel;
} & (
  | { readonly handler: EventHandler; readonly pattern: Readonly<Record<string, unknown>> }
  | { readonly handler: TargetHandler; readonly target: string }
);

interface DefinedEvent {
  readonly definition: EventDefinition;
  readonly core: CoreHandler;
}

type DownstreamOutcome = { value: unknown } | { error: unknown };

const levels: Record<HandlerLevel, number> = { user: 0, builtin: 1, core: 2 };
// The shape core enforces in `register_event_type`.
const EVENT_TYPE_PATTERN = /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$/;
const getDOMExceptionName = Object.getOwnPropertyDescriptor(DOMException.prototype, 'name')!.get!;

function checkedBoolean(result: unknown, label: string): boolean {
  if (typeof result !== 'boolean') throw new TypeError(`WebUI ${label} must return a boolean`);
  return result;
}

function eventForHandler(event: WebUIEvent, definition: EventDefinition): WebUIEvent {
  return definition.freezeInput ? freezeJSON(structuredClone(event)) : event;
}

function isCancellation(error: unknown): boolean {
  try {
    // The native getter verifies the DOMException brand across browser realms.
    return getDOMExceptionName.call(error) === 'AbortError';
  } catch {
    return false;
  }
}

// These handlers have only revocable view access, so a stalled extension must not hold its package open.
function callUntilCancelled(signal: AbortSignal, call: () => unknown): Promise<unknown> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const cancel = () => reject(signal.reason);
    signal.addEventListener('abort', cancel, { once: true });
    const cleanup = () => signal.removeEventListener('abort', cancel);
    try {
      Promise.resolve(call()).then(resolve, reject).finally(cleanup);
    } catch (error) {
      cleanup();
      reject(error);
    }
  });
}

export class ExtensionEventBus {
  private readonly eventTypes = new Map<string, DefinedEvent>();
  private readonly handlers = new Map<number, Handler>();
  private readonly privateTargets = new Map<HandlerOwner, Map<string, number>>();
  private readonly running = new Map<HandlerOwner, number>();
  private readonly eventNext = new EventNextDriver();
  private sequence = 0;
  private opsReady = false;
  private building = false;

  constructor(
    private readonly onError: (owner: HandlerOwner, type: string, error: unknown) => void,
    private readonly onOwnerIdle: (owner: HandlerOwner) => void = () => undefined,
  ) {}

  isInUse(owner: HandlerOwner): boolean {
    return this.running.has(owner);
  }

  registerEventType(name: string, definition: EventDefinition, core: CoreHandler): void {
    if (!EVENT_TYPE_PATTERN.test(name)) throw new Error(`Invalid WebUI event type: ${name}`);
    if ([core, definition.match, definition.input, definition.output].some((part) => typeof part !== 'function')) {
      throw new TypeError('WebUI event matcher, validators and core handler must be callable');
    }
    if (this.eventTypes.has(name)) throw new Error(`Duplicate WebUI event: ${name}`);
    this.eventTypes.set(name, { definition, core });
  }

  unregisterEventType(name: string): void {
    this.assertMutable(name);
    this.eventTypes.delete(name);
    for (const entry of this.handlers.values()) {
      if (entry.type === name) this.unregisterEventHandler(entry.id);
    }
  }

  registerEventHandler(
    owner: HandlerOwner, type: string, handler: EventHandler, matchPattern: Record<string, unknown>, level: ExtensionHandlerLevel,
  ): number {
    const defined = this.eventTypes.get(type);
    if (!defined || defined.definition.visibility) throw new Error(`Unknown WebUI event: ${type}`);
    if (typeof handler !== 'function') throw new TypeError('WebUI event handler must be callable');
    this.assertMutable(type);
    if (level !== 'user' && level !== 'builtin') throw new Error('Invalid WebUI handler level');
    const id = ++this.sequence;
    this.handlers.set(id, { id, owner, type, handler, level, pattern: freezeJSON(structuredClone(matchPattern)) });
    return id;
  }

  registerTarget(owner: HandlerOwner, type: string, target: string, handler: TargetHandler): number {
    if (this.eventTypes.get(type)?.definition.visibility !== 'private') throw new Error(`Unknown private WebUI event: ${type}`);
    if (typeof handler !== 'function') throw new TypeError('WebUI event handler must be callable');
    const targets = this.privateTargets.get(owner) ?? new Map();
    if (targets.has(target)) throw new Error(`Duplicate contribution handler: ${target}`);
    const id = ++this.sequence;
    targets.set(target, id);
    this.privateTargets.set(owner, targets);
    this.handlers.set(id, { id, owner, type, handler, level: 'user', target });
    return id;
  }

  hasTarget(owner: HandlerOwner, target: string): boolean {
    return this.privateTargets.get(owner)?.has(target) ?? false;
  }

  unregisterEventHandler(id: number): void {
    const record = this.handlers.get(id);
    if (record) this.assertMutable(record.type);
    if (record && 'target' in record) {
      const targets = this.privateTargets.get(record.owner);
      targets?.delete(record.target);
      if (!targets?.size) this.privateTargets.delete(record.owner);
    }
    this.handlers.delete(id);
  }

  async invokeTarget(owner: HandlerOwner, target: string, input: unknown, scope: EventScope): Promise<unknown> {
    const id = this.privateTargets.get(owner)?.get(target);
    const record = id === undefined ? undefined : this.handlers.get(id);
    if (!record) throw new Error(`WebUI contribution handler unavailable: ${target}`);
    owner.signal.throwIfAborted();
    return this.dispatch({ type: record.type, input }, scope, { task: Symbol(), ancestors: new Set() }, record);
  }

  async trigger(event: WebUIEvent, scope: EventScope, ancestors: ReadonlySet<number> = new Set()): Promise<unknown> {
    return this.triggerOnTask(event, scope, { task: Symbol(), ancestors });
  }

  private async triggerOnTask(event: WebUIEvent, scope: EventScope, context: TaskContext): Promise<unknown> {
    if (event.type !== OPS_BUILD_EVENT) return this.dispatch(event, scope, context);
    if (this.opsReady || this.building) throw new Error('WebUI Ops build already started');
    this.building = true;
    try {
      const builder = await this.dispatch(event, scope, context);
      scope.acceptOpsBuild?.(builder);
      this.opsReady = true;
      return builder;
    } finally {
      this.building = false;
    }
  }

  private assertMutable(type: string): void {
    if (type === OPS_BUILD_EVENT && this.opsReady) throw new Error('WebUI Ops have already been built');
  }

  /** Core `_match_handlers`: the snapshot is taken once per trigger, and forwards never match again. */
  private matchHandlers(
    type: string, event: WebUIEvent, definition: EventDefinition, scope: EventScope, context: TaskContext, target?: Handler,
  ): Handler[] {
    const candidates = target ? [target] : [...this.handlers.values()];
    const order = scope.publishedOwners?.();
    return candidates
      .filter((record) => {
        if (record.type !== type || context.ancestors.has(record.id) || record.owner.signal.aborted) return false;
        if (order && !order.has(record.owner)) return false;
        if (target) return record === target;
        if ('target' in record) return false;
        return checkedBoolean(definition.match(event, record.pattern), 'matcher');
      })
      .sort(
        (left, right) =>
          levels[left.level] - levels[right.level] ||
          (order?.get(left.owner) ?? 0) - (order?.get(right.owner) ?? 0) ||
          left.id - right.id,
      );
  }

  private async dispatch(
    event: WebUIEvent, scope: EventScope, context: TaskContext, target?: Handler,
  ): Promise<unknown> {
    const defined = this.eventTypes.get(event.type);
    if (!defined || (defined.definition.visibility === 'private') !== Boolean(target)) {
      throw new Error(`Unknown WebUI event: ${event.type}`);
    }
    const { definition, core } = defined;
    const original = eventForHandler(event, definition);
    if (!checkedBoolean(definition.input(original), 'input validator')) throw new Error(`Invalid input for WebUI event: ${event.type}`);
    if (event.type !== OPS_BUILD_EVENT && !this.opsReady) throw new Error('WebUI Ops have not been built');
    scope.signal.throwIfAborted();
    const selected = this.matchHandlers(event.type, original, definition, scope, context, target);

    // Core `EventNext._validate`: the checks every hop shares before it advances.
    const validateAdvance = (
      forward: WebUIEvent, destination: HandlerLevel | undefined, level: HandlerLevel, owner?: HandlerOwner,
    ) => {
      scope.signal.throwIfAborted();
      owner?.signal.throwIfAborted();
      if (!forward || forward.type !== event.type) throw new Error('WebUI EventNext cannot change the event type');
      if (destination !== undefined && (!Object.hasOwn(levels, destination) || levels[destination] <= levels[level])) {
        throw new Error('Invalid WebUI EventNext level');
      }
    };

    // Core `_create_core_terminal`: the tail of the chain. `next` is validated and then answers null.
    const coreTerminal = async (candidate: WebUIEvent, parent: TaskContext): Promise<unknown> => {
      const invocation: HandlerInvocation = { task: parent.task, active: true };
      const next = this.eventNext.handle(invocation, async (forward, destination) => {
        validateAdvance(forward, destination, 'core');
        return null;
      });
      const ops = event.type === OPS_BUILD_EVENT ? null : scope.ops(null, parent.ancestors, {
        trigger: (nested, nestedScope) => this.eventNext.create(invocation,
          (current) => this.triggerOnTask(nested, nestedScope, current)),
      });
      let result: unknown;
      let failure: { error: unknown } | undefined;
      try {
        const outcome = core(candidate, ops, next);
        result = isHandlerGenerator(outcome) ? await this.eventNext.drive(outcome, parent, invocation) : await outcome;
        if (isHandlerGenerator(result) || this.eventNext.isPending(result)) {
          throw new HandlerContractError('WebUI event handler returned a continuation as its result');
        }
      } catch (error) {
        failure = { error };
      } finally {
        invocation.active = false;
      }
      scope.signal.throwIfAborted();
      if (failure) throw failure.error;
      if (!checkedBoolean(definition.output(result), 'output validator')) {
        throw new Error(`Invalid output for WebUI event: ${event.type}`);
      }
      return result;
    };

    // Core `_create_handler_adapter`: one matched handler or private target, with `forward` and `skip_handler`.
    const runHandler = async (
      record: Handler, index: number, candidate: WebUIEvent, parent: TaskContext,
    ): Promise<unknown> => {
      const owner = record.owner;
      const entered: TaskContext = { ...parent, ancestors: new Set([...parent.ancestors, record.id]) };
      const invocation: HandlerInvocation = { task: parent.task, active: true };
      // Invocation-local facts. An undefined outcome means downstream has not run yet.
      let downstream: DownstreamOutcome | undefined;
      let validatorFailure: { error: unknown } | undefined;
      let invalidForward: Error | undefined;

      const advance = async (
        forward: WebUIEvent, destination: HandlerLevel | undefined, current: TaskContext,
      ) => {
        validateAdvance(forward, destination, record.level, owner);
        let valid: boolean;
        try {
          valid = checkedBoolean(definition.input(forward), 'input validator')
            && (!definition.canForward || checkedBoolean(definition.canForward(original, forward), 'forward validator'));
        } catch (error) {
          validatorFailure = { error };
          throw error;
        }
        if (!valid) {
          invalidForward = new Error(`Invalid forwarded input for WebUI event: ${event.type}`);
          throw invalidForward;
        }
        let nextIndex = index + 1;
        if (destination) {
          while (nextIndex < selected.length && levels[selected[nextIndex].level] < levels[destination]) nextIndex += 1;
        }
        try {
          const value = await run(nextIndex, eventForHandler(forward, definition), current);
          downstream = { value };
          return value;
        } catch (error) {
          downstream = { error };
          throw error;
        }
      };
      const next = this.eventNext.handle(invocation, advance);
      const scoped = definition.cancelOnUnload || scope.cancelOnUnmount;
      const lifetime = scoped ? new AbortController() : undefined;
      const ops = event.type === OPS_BUILD_EVENT ? null : scope.ops(owner, entered.ancestors, {
        signal: lifetime?.signal,
        isActive: () => invocation.active,
        trigger: (nested, nestedScope) => this.eventNext.create(invocation,
          (current) => this.triggerOnTask(nested, nestedScope, current)),
      });
      const holdsPackage = !scoped;
      if (holdsPackage) this.running.set(owner, (this.running.get(owner) ?? 0) + 1);
      // Core `skip_handler`: drop the failed handler and reuse the latest downstream outcome.
      const skipHandler = async (error: unknown): Promise<unknown> => {
        if (!downstream || !('error' in downstream) || downstream.error !== error) {
          this.onError(owner, event.type, error);
        }
        if (target) throw error;
        if (downstream) {
          if ('error' in downstream) throw downstream.error;
          return downstream.value;
        }
        return run(index + 1, candidate, entered);
      };
      try {
        let result: unknown;
        let handlerFailure: { error: unknown } | undefined;
        try {
          if ('target' in record) {
            if (lifetime) {
              result = await callUntilCancelled(scope.signal, async () => {
                try {
                  const outcome = record.handler(candidate, ops);
                  // Synchronous handlers lose write access before their first queued microtask.
                  if (outcome !== undefined) return await outcome;
                } finally {
                  lifetime.abort();
                }
              });
            } else {
              const outcome = record.handler(candidate, ops);
              // Revoke access even for invalid synchronous results, without releasing the package early.
              const pending = outcome !== null && (typeof outcome === 'object' || typeof outcome === 'function')
                && 'then' in outcome && typeof outcome.then === 'function';
              if (!pending) invocation.active = false;
              result = await outcome;
            }
          } else {
            const outcome = record.handler(candidate, ops, next);
            result = isHandlerGenerator(outcome) ? await this.eventNext.drive(outcome, entered, invocation) : await outcome;
            if (isHandlerGenerator(result) || this.eventNext.isPending(result)) {
              throw new HandlerContractError('WebUI event handler returned a continuation as its result');
            }
          }
        } catch (error) {
          handlerFailure = { error };
        } finally {
          invocation.active = false;
        }
        scope.signal.throwIfAborted();
        owner.signal.throwIfAborted();
        if (handlerFailure && isCancellation(handlerFailure.error)) throw handlerFailure.error;
        // A handler cannot swallow a failure of the event definition itself.
        if (validatorFailure) throw validatorFailure.error;
        if (handlerFailure?.error instanceof HandlerContractError) {
          this.onError(owner, event.type, handlerFailure.error);
          throw handlerFailure.error;
        }
        if (handlerFailure || invalidForward) return await skipHandler(handlerFailure ? handlerFailure.error : invalidForward);
        if (!checkedBoolean(definition.output(result), 'output validator')) {
          return await skipHandler(new Error(`Invalid output for WebUI event: ${event.type}`));
        }
        return result;
      } finally {
        if (holdsPackage) {
          const remaining = this.running.get(owner)! - 1;
          if (remaining) this.running.set(owner, remaining);
          else {
            this.running.delete(owner);
            this.onOwnerIdle(owner);
          }
        }
      }
    };

    const run = async (index: number, candidate: WebUIEvent, parent: TaskContext): Promise<unknown> => {
      scope.signal.throwIfAborted();
      const record = selected[index];
      if (record?.owner.signal.aborted) return run(index + 1, candidate, parent);
      return record ? runHandler(record, index, candidate, parent) : coreTerminal(candidate, parent);
    };
    return run(0, original, context);
  }
}
