import { OmniModelProtocol, type OmniMediaBatch, type ModelSessionOptions } from './omniModelProtocol.js';

type Event = Record<string, unknown>;

/** Provider wire adaptation; business execution uses the shared session and task RPC. */
export class VllmOmniDuplexProtocol extends OmniModelProtocol {
  readonly name = 'vLLM-Omni';
  readonly capabilities = {
    supportsTextInput: false, supportsImageInput: false, supportsInterrupt: false,
    sendSilence: true, videoWithAudio: true, preservesToolCalls: true,
    outputSampleRateFromEvent: true, clientControlsReplies: false, directSpeech: false,
    immediateAudio: true, tickMs: 40, frameIntervalMs: 1000,
    captureOptions: { processorOptions: { chunkMs: 40 } },
  };
  private generation = '';
  private calls = new Map<string, string>();
  private resultContinuation = false;
  private turnBased = false;
  private speaking = false;
  private preRoll: Event[] = [];
  private ack = false;
  private truncate = false;
  private audible = new Set<string>();

  protected session(options: ModelSessionOptions) {
    return { type: 'duplex.configure', instructions: options.instructions };
  }
  waitForReady() { return true; }
  protected readyAck(type: string) { return type === 'session.updated'; }
  protected handshake(event: Event): string {
    if (event.type !== 'duplex.ready') return String(event.type || '');
    const session = event.session as { capabilities: Event; generation?: string };
    this.generation = session.generation || this.generation;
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
  protected audio(audio: string, video: boolean, frame: string | null, speaking = false): OmniMediaBatch {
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
  protected text(text: string, frame?: string | null) {
    return this.capabilities.supportsTextInput ? [{ type: 'duplex.user_text', text,
      ...(frame ? { video_frames: ['data:image/jpeg;base64,' + frame] } : {}) }] : [];
  }
  protected normalizeEvents(event: Event): Event[] {
    const type = String(event.type || '');
    if (type === 'response.function_call_arguments.done') return [];
    if (type === 'response.output_item.done' && (event.item as Event | undefined)?.type === 'function_call') {
      const item = event.item as Event;
      if (typeof item.call_id !== 'string' || !item.call_id) return [];
      const callId = `${this.generation}:${item.call_id}`;
      this.calls.set(callId, item.call_id);
      return [{ ...event, type: 'response.function_call_arguments.done', call_id: callId,
        name: item.name, arguments: typeof item.arguments === 'string' ? item.arguments : JSON.stringify(item.arguments) }];
    }
    if (type === 'duplex.function_call.settled') {
      const settled = event.event as Event | undefined;
      const wireId = String(settled?.call_id || event.call_id || '');
      this.calls.delete(`${this.generation}:${wireId}`);
    }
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
  protected playback(responseId: string, playedMs: number, cleared: boolean): Event[] {
    if (!this.audible.delete(responseId) || !this.ack || !Number.isFinite(playedMs)) return [];
    return [{ type: 'playback.ack', response_id: responseId, played_ms: playedMs,
      committed_ms: playedMs, ...(cleared && this.truncate ? { truncate: true } : {}) }];
  }
  protected context(text: string) { return { type: 'duplex.context', text }; }
  protected toolOutput(callId: string, output: string) {
    const call = this.calls.get(callId);
    this.resultContinuation = Boolean(call);
    if (!call) return this.context('Tool operation receipt: ' + output);
    this.calls.delete(callId);
    return { type: 'duplex.tool_output', call_id: call, output };
  }
  protected response(operation = false) {
    const managed = operation && this.resultContinuation;
    this.resultContinuation = false;
    return { type: 'duplex.response', operation: managed };
  }
  protected resultPackets(input:import('./modelProtocolResult.js').ModelResultInput) {
    const call=this.calls.get(input.callId);
    if(call) {
      this.calls.delete(input.callId);
      return [{type:'duplex.tool_output',call_id:call,output:input.output}];
    }
    return [this.context(input.context),this.response()];
  }
  protected awaitsAcknowledgement(event: Event): boolean { return event.type === 'duplex.tool_output'; }
  protected shutdown() {
    this.calls.clear();
    this.resultContinuation = false;
    this.audible.clear();
    this.preRoll = [];
    this.speaking = false;
    return {event:{type:'duplex.stop'}};
  }
}

export const providerId = 'vllm_omni_ws';
export const createProtocol = () => new VllmOmniDuplexProtocol();
