import { OmniMediaSequencer as QwenOmniMediaSequencer } from './omniMediaSequencer.js';
export { OmniMediaSequencer as QwenOmniMediaSequencer } from './omniMediaSequencer.js';
import { OmniModelProtocol, type ModelSessionOptions as QwenOmniSessionOptions } from './omniModelProtocol.js';
export type { ModelSessionOptions as QwenOmniSessionOptions, OmniMediaBatch as QwenOmniMediaBatch } from './omniModelProtocol.js';
export function createQwenOmniSessionUpdate(options: QwenOmniSessionOptions): Record<string, unknown> {
  return {
    type: 'session.update',
    session: {
      modalities: ['audio', 'text'],
      voice: options.voice || 'Tina',
      instructions: options.instructions,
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
    { type: 'response.create' },
  ];
}

export class QwenOmniProtocol extends OmniModelProtocol {
  readonly name = '千问';
  readonly capabilities = {
    supportsTextInput: true, clientControlsReplies: true, directSpeech: false,
    immediateAudio: false, tickMs: 200, frameIntervalMs: 1_000,
  };

  protected readonly supportsClientEventIds = true;

  constructor(private readonly media = new QwenOmniMediaSequencer()) { super(); }

  protected session(options: QwenOmniSessionOptions, _model: string | undefined, _ready: boolean) {
    return createQwenOmniSessionUpdate(options);
  }
  waitForReady(restore: boolean): boolean { return restore; }
  protected readyAck(type: string, restore: boolean): boolean {
    return restore ? type === 'session.updated' : type === 'session.created' || type === 'session.updated';
  }
  protected audio(audio: string, video: boolean, frame: string | null) {
    return this.media.createBatch(audio, video, frame);
  }
  protected resetMedia(): void { super.resetMedia(); this.media.reset(); }
  protected pauseVideo(): void { super.pauseVideo(); this.media.pauseVideo(); }
  protected resumeVideo(): void { super.resumeVideo(); this.media.resumeVideo(); }
  protected mediaSnapshot() { return this.media.snapshot(); }
  protected textInput(text: string) { return [this.context(text)]; }
  protected text(text: string) { return createQwenOmniTextTurnEvents(text); }
  protected context(text: string) {
    return { type: 'conversation.item.create', item: {
      type: 'message', role: 'user', content: [{type: 'input_text', text}],
    } };
  }
  protected toolOutput(callId: string, output: string) {
    return { type: 'conversation.item.create', item: { type: 'function_call_output', call_id: callId, output } };
  }
  protected response(_operation = false, _speech?: string, instructions?: string) {
    return { type: 'response.create', ...(instructions ? { response: { instructions } } : {}) };
  }
  protected shutdown() { return {event:{type:'session.finish'}}; }
}

export const providerId = 'qwen_omni';
export const createProtocol = () => new QwenOmniProtocol();
