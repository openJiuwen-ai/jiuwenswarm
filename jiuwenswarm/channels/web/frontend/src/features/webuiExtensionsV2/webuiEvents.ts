import type { WebUIEvent, WebUIEvents } from './extensionSdkTypes';
import { readPreferenceBinding } from '../webui/protocol/process';
import { isJSONData, isRecord, validDeclaredInstanceKey } from '../webui/protocol/utils';

export interface EventDefinition {
  visibility?: 'private' | 'host';
  freezeInput?: boolean;
  cancelOnUnload?: boolean;
  input(event: WebUIEvent): boolean;
  output(result: unknown): boolean;
  match(event: WebUIEvent, pattern: Readonly<Record<string, unknown>>): boolean;
  canForward?(original: WebUIEvent, forwarded: WebUIEvent): boolean;
}

export const OPS_BUILD_EVENT = 'ops.build';
/** Carries one event frame of the Web Client to the session event handler a view registered for its name. */
export const WS_FRAME_EVENT = 'view.ws.frame';

interface ExtensionSubscription {
  pattern(value: unknown): boolean;
}

const nonempty = (value: unknown): value is string => typeof value === 'string' && value.length > 0 && value.length <= 200;

export const publicEvents: Readonly<Record<keyof WebUIEvents, EventDefinition & { subscription: ExtensionSubscription }>> = {
  'extension.message': {
    freezeInput: true,
    input: ({ input }) => isRecord(input) && nonempty(input.sourcePackageId) && nonempty(input.name)
      && Object.hasOwn(input, 'payload') && isJSONData(input.payload),
    output: isJSONData,
    match: ({ input }, pattern) => isRecord(input) && input.sourcePackageId === pattern.sourcePackageId && input.name === pattern.name,
    canForward: (original, forwarded) => isRecord(original.input) && isRecord(forwarded.input)
      && original.input.sourcePackageId === forwarded.input.sourcePackageId && original.input.name === forwarded.input.name,
    subscription: {
      pattern: (value) => isRecord(value) && Object.keys(value).length === 2 && nonempty(value.sourcePackageId) && nonempty(value.name),
    },
  },
};

const RENDER_FIELDS = ['root', 'mode', 'target', 'visibleWhen'];

/** A render address names one declared view of the calling package and one of its instance keys. */
const isRenderTarget = (value: unknown): boolean => isRecord(value) && Object.keys(value).length === 2
  && nonempty(value.viewId) && validDeclaredInstanceKey(value.instanceKey);

/** An optional field may be absent; an explicit `undefined` counts as absent, as for service frames. */
const optionalField = (input: Record<string, unknown>, field: string, valid: (value: unknown) => boolean): boolean =>
  input[field] === undefined || valid(input[field]);

export const renderEvent: EventDefinition = {
  input: ({ input }) => isRecord(input) && Object.keys(input).every((key) => RENDER_FIELDS.includes(key))
    && (input.mode === 'clear'
      // Clearing takes an address and nothing else: no frame and no visibility condition.
      ? !Object.hasOwn(input, 'root') && !Object.hasOwn(input, 'visibleWhen') && optionalField(input, 'target', isRenderTarget)
      : Object.hasOwn(input, 'root') && isRecord(input.root)
        && (input.mode === undefined || input.mode === 'replace')
        && optionalField(input, 'target', isRenderTarget)
        // The same binding rule as `visible_when` on a service frame.
        && optionalField(input, 'visibleWhen', (value) => readPreferenceBinding(value) !== null)),
  output: (value) => value === null,
  match: () => false,
};

export const contributionUnavailable = Object.freeze({ ok: false as const });
export const privateEvents = {
  'ui.ready': directedEvent(({ input }) => isRecord(input) && nonempty(input.viewId), (result) => result === undefined),
  'ui.closed': directedEvent(({ input }) => isRecord(input) && nonempty(input.viewId) && nonempty(input.reason),
    (result) => result === undefined),
  // The handler works on a frozen copy of the frame, and a slow one never keeps its package from being replaced.
  [WS_FRAME_EVENT]: {
    ...directedEvent(
      ({ input }) =>
        isRecord(input) && input.type === 'event' && typeof input.event === 'string' && isRecord(input.payload),
      (result) => result === undefined,
    ),
    cancelOnUnload: true,
  },
};

function directedEvent(input: EventDefinition['input'], output: EventDefinition['output']): EventDefinition {
  return { visibility: 'private', freezeInput: true, input, output, match: () => false };
}

export const componentEvent = directedEvent(
  ({ input }) => isRecord(input) && nonempty(input.actionId) && isRecord(input.data) && isRecord(input.args),
  (result) => result === undefined,
);
