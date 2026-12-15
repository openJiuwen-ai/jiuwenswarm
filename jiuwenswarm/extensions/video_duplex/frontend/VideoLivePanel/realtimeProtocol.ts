export { DEFAULT_RESULT_SPEECH } from './omniModelProtocol.js';
import { OmniMediaSequencer } from './omniMediaSequencer.js';
import type { OmniSessionOptions } from './omniModelProtocol.js';
import type { OmniModelProtocol } from './omniModelProtocol.js';
import type { QwenOmniToolResultContext } from './realtimeTools.js';
import type { RealtimeBrief } from './types.js';

export type RealtimeProvider = 'qwen_omni' | 'doubao' | 'vllm_omni_ws';

interface ProviderModule {
  providerId: RealtimeProvider;
  createProtocol: (media: OmniMediaSequencer) => OmniModelProtocol;
}

// Vite includes only installed adapters; neither model is a mandatory import.
const adapters = import.meta.glob<ProviderModule>(
  ['./qwenOmniProtocol.ts', './doubaoRealtimeProtocol.ts', './vllmOmniDuplexProtocol.ts'], { eager: true },
);
export const availableRealtimeProviders = Object.values(adapters).map(adapter => adapter.providerId);

export function createOmniModelProtocol(provider: RealtimeProvider = 'qwen_omni',
  media = new OmniMediaSequencer()): OmniModelProtocol {
  const adapter = Object.values(adapters).find(candidate => candidate.providerId === provider);
  if (!adapter) throw new Error(`Realtime provider is not installed: ${provider}`);
  return adapter.createProtocol(media);
}

function normalizeCardAnswers(call: Record<string, unknown>): Record<string, unknown> {
  if (call.type !== 'response.function_call_arguments.done') return call;
  if (!['jiuwen_form_answer', 'jiuwen_task_answer'].includes(String(call.name))) return call;
  try {
    const args = typeof call.arguments === 'string' ? JSON.parse(call.arguments) : call.arguments;
    if (!args || typeof args !== 'object' || Array.isArray(args) || typeof args.answers !== 'string') return call;
    // Models can encode an array parameter as JSON text. Decode it once, then let
    // the shared validator and original card submission validate its contents.
    const answers: unknown = JSON.parse(args.answers);
    if (Array.isArray(answers)) return { ...call, arguments: JSON.stringify({ ...args, answers }) };
  } catch {
    // Leave malformed arguments unchanged for the normal rejection path.
  }
  return call;
}

/** Shared protocol entry point; task/card state remains in the shared session. */
export class RealtimeProtocol {
  private readonly model: OmniModelProtocol;
  private imageAttempted = false;
  private imageRejected = false;
  readonly media = new OmniMediaSequencer();

  constructor(provider: RealtimeProvider = 'qwen_omni') {
    this.model = createOmniModelProtocol(provider, this.media);
  }

  get supportsImageInput(): boolean { return !this.imageRejected && this.model.capabilities.supportsImageInput !== false; }

  rejectUnsupportedImage(event: Record<string, unknown>): boolean {
    if (!this.imageAttempted) return false;
    const error = event.error && typeof event.error === 'object' ? event.error : event;
    const detail = typeof event.error === 'string' ? event.error : JSON.stringify(error);
    // Input validation, quota and authentication errors do not establish model capabilities.
    if (/format|encoding|base64|mime|resolution|dimensions|size|too.large|unauthor|forbidden|quota|rate.limit|401|403|429|格式|编码|尺寸|大小|分辨率|鉴权|权限|限流|额度/i.test(detail)) return false;
    const image = /image|video|vision|visual|图像|图片|视频|视觉/i.test(detail);
    const unsupported = /not.support|unsupported|doesn['’]t.support|not.enabled|unknown.event|不支持|不具备/i.test(detail);
    if (!image || !unsupported) return false;
    this.imageRejected = true;
    this.media.pauseVideo();
    return true;
  }

  get serverManagedTools(): boolean { return this.model.capabilities.serverManagedTools === true; }
  get supportsInterrupt(): boolean { return this.model.capabilities.supportsInterrupt !== false; }
  handshake(event: Record<string, unknown>) { return this.model.handshake(event); }
  playback(responseId: string, playedMs: number, cleared: boolean) {
    return this.model.playback(responseId, playedMs, cleared);
  }
  get supportsTextInput(): boolean { return this.model.capabilities.supportsTextInput; }
  get clientControlsReplies(): boolean { return this.model.capabilities.clientControlsReplies; }
  get directSpeech(): boolean { return this.model.capabilities.directSpeech; }
  get immediateAudio(): boolean { return this.model.capabilities.immediateAudio; }
  get captureOptions(): AudioWorkletNodeOptions | undefined { return this.model.capabilities.captureOptions; }
  get tickMs(): number { return this.model.capabilities.tickMs; }
  static frameIntervalMs(provider?: RealtimeProvider): number {
    return createOmniModelProtocol(provider).capabilities.frameIntervalMs;
  }
  get name(): string { return this.model.name; }

  session(options: OmniSessionOptions, model: string | undefined, ready: boolean) {
    return this.model.session(options, model, ready);
  }
  waitForReady(restore: boolean): boolean { return this.model.waitForReady(restore); }
  readyAck(type: string, restore: boolean): boolean { return this.model.readyAck(type, restore); }

  normalize(event: Record<string, unknown>, responseId: string | null): Array<Record<string, unknown>> {
    return this.model.normalizeEvents(event, responseId).map(normalizeCardAnswers);
  }

  audio(audio: string, video: boolean, frame: string | null, speaking = false) {
    const batch = this.model.audio(audio, video && this.supportsImageInput, frame, speaking);
    this.trackImageInput(batch.events);
    return batch;
  }
  video(frame: string | null): Array<Record<string, unknown>> {
    if (!this.supportsImageInput) return [];
    const events = this.model.video(frame);
    this.trackImageInput(events);
    return events;
  }
  mute(muted: boolean) { return this.model.mute(muted); }
  text(text: string, frame?: string | null) {
    const events = this.model.text(text, this.supportsImageInput ? frame : null);
    this.trackImageInput(events);
    return events;
  }
  private trackImageInput(events: Array<Record<string, unknown>>) {
    if (events.some(event => event.type === 'input_image_buffer.append' ||
      (Array.isArray(event.video_frames) && event.video_frames.length > 0))) this.imageAttempted = true;
  }
  context(text: string) { return this.model.context(text); }
  toolOutput(callId: string, output: string) { return this.model.toolOutput(callId, output); }

  toolAvailable(name: string, tools?: Array<Record<string, unknown>>): boolean {
    return !tools || tools.some(tool => (tool.function as {name?: string} | undefined)?.name === name
      || tool.name === name);
  }

  response(operation = false, speech?: string) { return this.model.response(operation, speech); }
  toolResult(callId: string, brief: RealtimeBrief, context: QwenOmniToolResultContext,
    language: string | undefined, includeOutput: boolean) {
    return this.model.toolResult(callId, brief, context, language, includeOutput);
  }
  cancel() { return this.model.cancel(); }
  close(socket: WebSocket | null): void { this.model.close(socket); }
}
