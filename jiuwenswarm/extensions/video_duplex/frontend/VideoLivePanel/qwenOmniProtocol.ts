import { realtimeInstructions } from './realtimeInstructions.js';
export { realtimeInstructions } from './realtimeInstructions.js';
import { OmniMediaSequencer as QwenOmniMediaSequencer } from './omniMediaSequencer.js';
export { OmniMediaSequencer as QwenOmniMediaSequencer } from './omniMediaSequencer.js';
import { OmniModelProtocol, type OmniSessionOptions as QwenOmniSessionOptions } from './omniModelProtocol.js';
export type { OmniSessionOptions as QwenOmniSessionOptions, OmniMediaBatch as QwenOmniMediaBatch } from './omniModelProtocol.js';
import {
  createQwenOmniBriefOutputEvent,
  createQwenOmniResponseEvent,
  createQwenOmniToolFollowupEvent,
  createQwenOmniOperationResponseEvent,
  createQwenOmniToolOutputEvent,
  parseQwenOmniFunctionCall,
} from './realtimeTools.js';
import type { RealtimeBrief } from './types.js';
import type { QwenOmniToolResultContext } from './realtimeTools.js';

export type { QwenOmniFunctionCall } from './realtimeTools.js';
export { parseQwenOmniFunctionCall };

export function createQwenOmniSessionUpdate(options: QwenOmniSessionOptions): Record<string, unknown> {
  return {
    type: 'session.update',
    session: {
      modalities: ['audio', 'text'],
      voice: options.voice || 'Tina',
      instructions: realtimeInstructions(options, true),
      audio: {
        input: { format: { type: 'pcm', sample_rate: options.inputRate } },
        output: { format: { type: 'pcm', sample_rate: options.outputRate } },
      },
      turn_detection: {
        type: 'semantic_vad',
        threshold: 0.5,
        silence_duration_ms: 800,
        create_response: !options.clientResponses,
      },
      enable_input_audio_transcription: true,
      tools: options.tools || [],
    },
  };
}

export function createQwenOmniTextTurnEvents(text: string): Array<Record<string, unknown>> {
  return [
    {
      type: 'conversation.item.create',
      item: {
        type: 'message',
        role: 'user',
        content: [{ type: 'input_text', text }],
      },
    },
    createQwenOmniResponseEvent(),
  ];
}

export function createQwenOmniToolResultEvents(
  callId: string,
  brief: RealtimeBrief,
  context?: QwenOmniToolResultContext,
  replyLanguage?: string,
): Array<Record<string, unknown>> {
  return [
    createQwenOmniBriefOutputEvent(callId, brief, context),
    createQwenOmniToolFollowupEvent(brief, context, replyLanguage),
    createQwenOmniResponseEvent(),
  ];
}

export function createQwenOmniCancelResponseEvent(): Record<string, unknown> {
  return { type: 'response.cancel' };
}

export function createQwenOmniFinishSessionEvent(): Record<string, unknown> {
  return { type: 'session.finish' };
}

export class QwenOmniProtocol extends OmniModelProtocol {
  readonly name = '千问';
  readonly capabilities = {
    supportsTextInput: true, clientControlsReplies: true, directSpeech: false,
    immediateAudio: false, tickMs: 200, frameIntervalMs: 1_000,
  };

  constructor(private readonly media: QwenOmniMediaSequencer) { super(); }

  session(options: QwenOmniSessionOptions, _model: string | undefined, _ready: boolean) {
    return createQwenOmniSessionUpdate(options);
  }
  waitForReady(restore: boolean): boolean { return restore; }
  readyAck(type: string, restore: boolean): boolean {
    return restore ? type === 'session.updated' : type === 'session.created' || type === 'session.updated';
  }
  audio(audio: string, video: boolean, frame: string | null) {
    return this.media.createBatch(audio, video, frame);
  }
  text(text: string) { return createQwenOmniTextTurnEvents(text); }
  context(text: string) {
    return { type: 'conversation.item.create', item: {
      type: 'message', role: 'user', content: [{type: 'input_text', text}],
    } };
  }
  toolOutput(callId: string, output: string) { return createQwenOmniToolOutputEvent(callId, output); }
  response(operation = false, _speech?: string) {
    return operation ? createQwenOmniOperationResponseEvent() : createQwenOmniResponseEvent();
  }
  toolResult(callId: string, brief: RealtimeBrief, context: QwenOmniToolResultContext,
    language: string | undefined, includeOutput: boolean) {
    const events = createQwenOmniToolResultEvents(callId, brief, context, language);
    return includeOutput ? events : events.slice(1);
  }
  close(socket: WebSocket | null): void {
    if (!socket) return;
    if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({type: 'session.finish'}));
    socket.close(1000, 'client stop');
  }
}

export const providerId = 'qwen_omni';
export const createProtocol = (media: QwenOmniMediaSequencer) => new QwenOmniProtocol(media);
