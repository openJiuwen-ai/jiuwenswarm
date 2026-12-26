import type { EventContinuation, EventForward, EventNext, HandlerLevel, WebUIEvent } from './extensionSdkTypes';

export type HandlerGenerator = AsyncGenerator<EventForward, unknown, unknown>;

/** The logical task a chain runs on, plus every handler already entered on this path. */
export interface TaskContext {
  readonly task: symbol;
  readonly ancestors: ReadonlySet<number>;
}

/** One handler invocation. Its handle is valid only while `active` and on `task`. */
export interface HandlerInvocation {
  readonly task: symbol;
  active: boolean;
}

export type Advance = (
  forward: WebUIEvent, destination: HandlerLevel | undefined, current: TaskContext,
) => Promise<unknown>;

interface Command {
  readonly invocation: HandlerInvocation;
  readonly execute: (context: TaskContext) => Promise<unknown>;
}

export class HandlerContractError extends TypeError {
  override readonly name = 'WebUIHandlerContractError';
}

export function isHandlerGenerator(value: unknown): value is HandlerGenerator {
  return value !== null && typeof value === 'object'
    && Symbol.asyncIterator in value && typeof value[Symbol.asyncIterator] === 'function'
    && 'next' in value && typeof value.next === 'function'
    && 'throw' in value && typeof value.throw === 'function'
    && 'return' in value && typeof value.return === 'function';
}

/**
 * Core's `EventNext` for generator handlers. JavaScript cannot observe `await`, so a handler
 * delegates with `yield* next(event)` and the bus drives the generator through this class.
 */
export class EventNextDriver {
  private readonly commands = new WeakMap<EventForward, Command | null>();
  private readonly drivenGenerators = new WeakSet<HandlerGenerator>();

  /** The handle of one invocation: `next(event)` and `next.to(event, level)`. */
  handle(invocation: HandlerInvocation, advance: Advance): EventNext {
    const step = (forward: WebUIEvent, destination?: HandlerLevel) =>
      this.create(invocation, (current) => advance(forward, destination, current));
    return Object.freeze(Object.assign((forward: WebUIEvent) => step(forward), { to: step }));
  }

  /** Bind one invocation to a chain step. The result is consumed with `yield*`; awaiting it is a contract error. */
  create(invocation: HandlerInvocation, execute: Command['execute']): EventContinuation<unknown> {
    const commands = this.commands;
    return Object.freeze({
      then() {
        if (!invocation.active) throw new HandlerContractError('WebUI EventNext is no longer active');
        throw new HandlerContractError('Use yield* for WebUI event continuations');
      },
      *[Symbol.iterator](): Generator<EventForward, unknown, unknown> {
        const instruction: EventForward = Object.freeze(Object.create(null));
        commands.set(instruction, { invocation, execute });
        try {
          return yield instruction;
        } finally {
          commands.set(instruction, null);
        }
      },
    });
  }

  /** Run one handler generator: execute each yielded continuation, then resume with its result or error. */
  async drive(
    iterator: HandlerGenerator, context: TaskContext, invocation: HandlerInvocation,
  ): Promise<unknown> {
    if (this.drivenGenerators.has(iterator)) {
      throw new HandlerContractError('WebUI event handlers must return a fresh generator');
    }
    this.drivenGenerators.add(iterator);
    let step = await iterator.next();
    while (true) {
      if (typeof step?.done !== 'boolean') throw new HandlerContractError('Invalid WebUI event iterator result');
      if (step.done) return step.value;
      const command = this.commands.get(step.value);
      if (!command) {
        invocation.active = false;
        const message = 'WebUI event handlers must yield a valid continuation with yield*';
        try {
          let closing = await iterator.return(null);
          while (!closing.done) closing = await iterator.return(null);
        } catch (cause) {
          throw new HandlerContractError(message, { cause });
        }
        throw new HandlerContractError(message);
      }
      this.commands.set(step.value, null);
      let result: unknown;
      try {
        if (!command.invocation.active) throw new Error('WebUI EventNext is no longer active');
        if (command.invocation.task !== context.task) {
          throw new Error('WebUI EventNext cannot be used from another task');
        }
        result = await command.execute(context);
      } catch (error) {
        step = await iterator.throw(error);
        continue;
      }
      step = await iterator.next(result);
    }
  }

  /** Whether `value` is a continuation that was yielded but not consumed. */
  isPending(value: unknown): boolean {
    return this.commands.has(value as EventForward);
  }
}
