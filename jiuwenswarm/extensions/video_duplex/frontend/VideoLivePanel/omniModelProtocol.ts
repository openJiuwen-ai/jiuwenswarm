export const DEFAULT_RESULT_SPEECH = '请查看任务卡片中的最新结果。';

import type { QwenOmniToolResultContext } from './qwenOmniTools.js';
import type { RealtimeBrief } from './types.js';

export interface OmniSessionOptions {
  voice?: string;
  tools?: Array<Record<string, unknown>>;
  inputRate: number;
  outputRate: number;
  replyLanguage?: string;
  restoreInstructions?: string;
  extraInstructions?: string;
  /** The client creates replies itself (an approval card is open), so the provider must not. */
  clientResponses?: boolean;
}

export interface OmniMediaBatch {
  events: Array<Record<string, unknown>>;
  diagnostics: Array<{ event: string; details: Record<string, unknown> }>;
}

export interface OmniCapabilities {
  supportsTextInput: boolean;
  clientControlsReplies: boolean;
  directSpeech: boolean;
  immediateAudio: boolean;
  tickMs: number;
  frameIntervalMs: number;
  captureOptions?: AudioWorkletNodeOptions;
}

/** Provider wire format only; no task, card, or conversation lifecycle state. */
export abstract class OmniModelProtocol {
  abstract readonly name: string;
  abstract readonly capabilities: OmniCapabilities;
  abstract session(options: OmniSessionOptions, model: string | undefined, ready: boolean): Record<string, unknown>;
  abstract waitForReady(restore: boolean): boolean;
  abstract readyAck(type: string, restore: boolean): boolean;
  abstract audio(audio: string, video: boolean, frame: string | null): OmniMediaBatch;
  abstract context(text: string): Record<string, unknown>;
  abstract toolOutput(callId: string, output: string): Record<string, unknown>;
  abstract response(operation?: boolean, speech?: string): Record<string, unknown>;
  abstract toolResult(callId: string, brief: RealtimeBrief, context: QwenOmniToolResultContext,
    language: string | undefined, includeOutput: boolean): Array<Record<string, unknown>>;
  abstract close(socket: WebSocket | null): void;

  normalizeEvents(event: Record<string, unknown>, _responseId: string | null): Array<Record<string, unknown>> {
    return [event];
  }
  video(_frame: string | null): Array<Record<string, unknown>> { return []; }
  mute(_muted: boolean): Array<Record<string, unknown>> { return []; }
  text(_text: string): Array<Record<string, unknown>> { return []; }
  cancel(): Record<string, unknown> { return { type: 'response.cancel' }; }
}
