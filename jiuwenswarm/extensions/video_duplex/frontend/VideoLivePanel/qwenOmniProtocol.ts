import { realtimeToolInstructions } from './taskPrompts.js';
import { normalizeReplyLanguage, speakLanguageInstruction } from './replyLanguage.js';
import { FRAME_MAX_BASE64_BYTES } from './frameEncoding.js';
import { OmniModelProtocol, type OmniSessionOptions as QwenOmniSessionOptions,
  type OmniMediaBatch as QwenOmniMediaBatch } from './omniModelProtocol.js';
export type { OmniSessionOptions as QwenOmniSessionOptions, OmniMediaBatch as QwenOmniMediaBatch } from './omniModelProtocol.js';
import {
  createQwenOmniBriefOutputEvent,
  createQwenOmniResponseEvent,
  createQwenOmniToolFollowupEvent,
  createQwenOmniOperationResponseEvent,
  createQwenOmniToolOutputEvent,
  parseQwenOmniFunctionCall,
} from './qwenOmniTools.js';
import type { RealtimeBrief } from './types.js';
import type { QwenOmniToolResultContext } from './qwenOmniTools.js';

export type { QwenOmniFunctionCall } from './qwenOmniTools.js';
export { parseQwenOmniFunctionCall };

const QWEN_MAX_BASE64_IMAGE_BYTES = FRAME_MAX_BASE64_BYTES;
const REALTIME_SESSION_INSTRUCTIONS = [
  '你是九问实时视觉助手。',
  '只有本次回答前确实收到当前共享屏幕、摄像头或视频的新图像，才能说明现在看到了什么。没有新图像时，明确说当前没有收到画面、无法确认现在的画面；不要声称正在接收画面。',
  '聊天记录、任务结果、用户语音和旧画面不能证明当前画面内容。不要根据它们猜测当前显示的对象；有新图像时也不得把已经消失的物体当成仍在画面中。',
  '只把实际收到的当前画面、当前可辨语音、用户明确提供的信息和九问工具结果作为事实依据。画面模糊、文字不完整、对象无法确认时，明确说明无法确认或请用户调整画面，不得猜测品牌、文字、人物、数量或状态。',
  '当你无法仅凭当前音视频和会话直接完成用户要求时，必须调用九问工具交给 Core Agent 处理，不得直接以无法联网、无法访问文件、无法计算、无法操作或能力不足为由拒绝。',
  '收到九问工具结果后，只回答结果正文能够直接支持的内容。结果表示材料不足、存在冲突或无法确认时，必须保留该不确定性，不得自行补齐结论。',
];

export interface QwenOmniMediaSnapshot {
  audioAppendSequence: number;
  imageAppendSequence: number;
  hasDeferredImage: boolean;
}

export function realtimeInstructions(options: QwenOmniSessionOptions, voiceCards: boolean): string {
  return [
    'Streaming Omni Conversation.',
    ...REALTIME_SESSION_INSTRUCTIONS,
    realtimeToolInstructions(voiceCards),
    speakLanguageInstruction(normalizeReplyLanguage(options.replyLanguage)),
    options.restoreInstructions,
    options.extraInstructions,
  ].filter(Boolean).join('\n');
}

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

export class QwenOmniMediaSequencer {
  private audioAppendSequence = 0;
  private imageAppendSequence = 0;
  private deferredVideoFrame: string | null = null;
  private videoPaused = false;

  pauseVideo(): void {
    this.deferredVideoFrame = null;
    this.videoPaused = true;
  }

  resumeVideo(): void {
    this.videoPaused = false;
  }

  createBatch(audio: string, includeVideo: boolean, frame: string | null): QwenOmniMediaBatch {
    const events: Array<Record<string, unknown>> = [
      {
        type: 'input_audio_buffer.append',
        audio,
      },
    ];
    const diagnostics: QwenOmniMediaBatch['diagnostics'] = [];
    this.audioAppendSequence += 1;
    if (!includeVideo || this.videoPaused) return { events, diagnostics };

    const deferredFrame = this.deferredVideoFrame;
    this.deferredVideoFrame = null;
    if (frame && frame.length > QWEN_MAX_BASE64_IMAGE_BYTES) {
      diagnostics.push({
        event: 'realtime_video_frame_dropped',
        details: { reason: 'qwen_image_too_large', base64_bytes: frame.length },
      });
    } else if (frame) {
      this.deferredVideoFrame = frame;
    }

    // DashScope requires an established audio segment before a video frame.
    // Holding each frame until the next audio flush prevents a first-frame race.
    if (!deferredFrame) {
      if (this.audioAppendSequence === 1 && this.deferredVideoFrame) {
        diagnostics.push({
          event: 'qwen_first_image_deferred',
          details: { audio_append_sequence: this.audioAppendSequence },
        });
      }
      return { events, diagnostics };
    }

    events.push({ type: 'input_image_buffer.append', image: deferredFrame });
    this.imageAppendSequence += 1;
    return { events, diagnostics };
  }

  snapshot(): QwenOmniMediaSnapshot {
    return {
      audioAppendSequence: this.audioAppendSequence,
      imageAppendSequence: this.imageAppendSequence,
      hasDeferredImage: Boolean(this.deferredVideoFrame),
    };
  }

  reset(): void {
    this.audioAppendSequence = 0;
    this.imageAppendSequence = 0;
    this.deferredVideoFrame = null;
    this.videoPaused = false;
  }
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
