export const DEFAULT_RESULT_SPEECH = '请查看任务卡片中的最新结果。';

import type { QwenOmniToolResultContext } from './realtimeTools.js';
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
  serverManagedTools?: boolean;
  supportsInterrupt?: boolean;
  supportsImageInput?: boolean;
  tickMs: number;
  frameIntervalMs: number;
  captureOptions?: AudioWorkletNodeOptions;
}

/** Provider wire format only; no task, card, or conversation lifecycle state. */
export abstract class OmniModelProtocol {
  abstract readonly name: string;
  abstract readonly capabilities: OmniCapabilities;
  abstract session(options: OmniSessionOptions, model: string | undefined, ready: boolean): Record<string, unknown> | null;
  abstract waitForReady(restore: boolean): boolean;
  abstract readyAck(type: string, restore: boolean): boolean;
  abstract audio(audio: string, video: boolean, frame: string | null, speaking?: boolean): OmniMediaBatch;
  abstract context(text: string): Record<string, unknown> | null;
  abstract toolOutput(callId: string, output: string): Record<string, unknown> | null;
  abstract response(operation?: boolean, speech?: string): Record<string, unknown> | null;
  abstract toolResult(callId: string, brief: RealtimeBrief, context: QwenOmniToolResultContext,
    language: string | undefined, includeOutput: boolean): Array<Record<string, unknown>>;
  abstract close(socket: WebSocket | null): void;

  handshake(event: Record<string, unknown>): string { return String(event.type || ''); }
  playback(_responseId: string, _playedMs: number, _cleared: boolean): Array<Record<string, unknown>> { return []; }

  normalizeEvents(event: Record<string, unknown>, _responseId: string | null): Array<Record<string, unknown>> {
    return [event];
  }
  video(_frame: string | null): Array<Record<string, unknown>> { return []; }
  mute(_muted: boolean): Array<Record<string, unknown>> { return []; }
  text(_text: string, _frame?: string | null): Array<Record<string, unknown>> { return []; }
  cancel(): Record<string, unknown> { return { type: 'response.cancel' }; }
}
