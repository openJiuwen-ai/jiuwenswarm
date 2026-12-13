import { OmniModelProtocol, type OmniMediaBatch } from './omniModelProtocol.js';

type Event = Record<string, unknown>;

/** Browser side of the managed duplex socket. The gateway owns upstream tool calls. */
export class VllmOmniDuplexProtocol extends OmniModelProtocol {
  readonly name = 'vLLM-Omni';
  readonly capabilities = {
    supportsTextInput: false, supportsImageInput: false, supportsInterrupt: false,
    serverManagedTools: true, clientControlsReplies: false, directSpeech: false,
    immediateAudio: true, tickMs: 40, frameIntervalMs: 1000,
    captureOptions: { processorOptions: { chunkMs: 40 } },
  };
  private turnBased = false;
  private speaking = false;
  private preRoll: Event[] = [];
  private ack = false;
  private truncate = false;
  private audible = new Set<string>();

  session() { return null; }
  waitForReady() { return true; }
  readyAck(type: string) { return type === 'session.updated'; }
  handshake(event: Event): string {
    if (event.type !== 'duplex.ready') return String(event.type || '');
    const session = event.session as { capabilities: Event };
    const caps = session.capabilities;
    this.turnBased = caps.supports_turn_commit_only === true;
    this.capabilities.supportsTextInput = caps.supports_text_only_turn === true;
    this.capabilities.supportsImageInput = caps.supports_image_input === true ||
      (Array.isArray(caps.optional_input_modalities) && caps.optional_input_modalities.includes('video'));
    this.capabilities.supportsInterrupt = caps.supports_barge_in === true;
    this.ack = caps.supports_playback_ack !== false;
    this.truncate = caps.supports_audio_truncate === true;
    return 'session.updated';
  }
  audio(audio: string, video: boolean, frame: string | null, speaking = false): OmniMediaBatch {
    const chunk = { type: 'input_audio_buffer.append', format: 'pcm16', sample_rate_hz: 16000,
      audio, is_speech: speaking, ...(video && frame ? { video_frames: ['data:image/jpeg;base64,' + frame] } : {}) };
    let events: Event[] = [];
    if (!this.turnBased) events = [chunk];
    else if (speaking) {
      events = [...this.preRoll, chunk];
      this.preRoll = [];
      this.speaking = true;
    } else if (this.speaking) {
      this.speaking = false;
      events = [chunk, { type: 'input_audio_buffer.commit', final: true }];
    } else {
      this.preRoll.push(chunk);
      if (this.preRoll.length > 8) this.preRoll.shift();
    }
    return { events, diagnostics: [] };
  }
  text(text: string, frame?: string | null) {
    return this.capabilities.supportsTextInput ? [{ type: 'duplex.user_text', text,
      ...(frame ? { video_frames: ['data:image/jpeg;base64,' + frame] } : {}) }] : [];
  }
  normalizeEvents(event: Event): Event[] {
    const type = String(event.type || '');
    if (type === 'response.function_call_arguments.done') return [];
    if (type === 'response.output_audio.delta' && typeof event.response_id === 'string') {
      this.audible.add(event.response_id);
    }
    if (type === 'output_audio_buffer.cleared') return [{ ...event, type: 'response.cancelled' }];
    if (type === 'response.done' && (event.response as Event | undefined)?.status === 'cancelled') {
      return [{ ...event, type: 'response.cancelled' }];
    }
    if (type.startsWith('response.output_text.')) return [{ ...event, type: type.replace('output_text', 'text') }];
    return [event];
  }
  playback(responseId: string, playedMs: number, cleared: boolean): Event[] {
    if (!this.audible.delete(responseId) || !this.ack || !Number.isFinite(playedMs)) return [];
    return [{ type: 'playback.ack', response_id: responseId, played_ms: playedMs,
      committed_ms: playedMs, ...(cleared && this.truncate ? { truncate: true } : {}) }];
  }
  context() { return null; }
  toolOutput() { return null; }
  response() { return null; }
  toolResult() { return []; }
  close(socket: WebSocket | null) {
    this.audible.clear();
    this.preRoll = [];
    this.speaking = false;
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'duplex.stop' }));
    socket?.close(1000, 'client stop');
  }
}

export const providerId = 'vllm_omni_ws';
export const createProtocol = () => new VllmOmniDuplexProtocol();
