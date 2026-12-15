import { realtimeInstructions } from './realtimeInstructions.js';
import type { OmniSessionOptions as QwenOmniSessionOptions } from './omniModelProtocol.js';
import { DEFAULT_RESULT_SPEECH, OmniModelProtocol } from './omniModelProtocol.js';
import type { QwenOmniToolResultContext } from './realtimeTools.js';
import { taskResultNotice } from './taskPrompts.js';
import type { RealtimeBrief } from './types.js';

export const DOUBAO_AUDIO_CHUNK_MS = 20;
export const DOUBAO_FRAME_INTERVAL_MS = 500;

export function createDoubaoSession(options: QwenOmniSessionOptions, model: string) {
  return {
    type: 'session.create',
    session: {
      model,
      instructions: realtimeInstructions(options, true),
      audio: {
        input: { format: { type: 'pcm', rate: options.inputRate } },
        output: { format: { type: 'pcm_s16le', rate: options.outputRate }, voice: options.voice },
      },
      tools: (options.tools || []).map(tool => tool.function
        ? {type: 'function', ...(tool.function as Record<string, unknown>)} : tool),
    },
    extension: { video: { frame_format: 'JPEG', frame_rate: 2 } },
  };
}

export function createDoubaoToolOutput(callId: string, output: string) {
  return {
    type: 'conversation.item.create',
    items: [{ role: 'tool', call_id: callId, content: [{ type: 'input_text', text: output }] }],
  };
}

export function normalizeDoubaoEvents(event: Record<string, unknown>, activeResponseId: string | null) {
  const type = String(event.type || '');
  // Seed creates the response with a question ID; the audio's response ID arrives later.
  // Use the question ID for both text and playback throughout the turn.
  const callId = type === 'response.function_call_arguments.done'
    ? (Array.isArray(event.items) ? event.items.find(item => item?.call_id)?.call_id : event.call_id) : null;
  // Tool-only replies can omit both response IDs. This ID is local bookkeeping;
  // the native call_id remains the only identity sent back with the tool result.
  const responseId = event.question_id || activeResponseId || event.response_id
    || (callId ? `doubao-call:${callId}` : null);
  const beginsResponse = type === 'response.output_audio.started' || type.startsWith('response.output_text.')
    || type === 'response.function_call_arguments.done';
  const started = beginsResponse && responseId && responseId !== activeResponseId
    ? [{type: 'response.created', response: {id: responseId}}] : [];
  if (type === 'response.function_call_arguments.done') {
    const calls = Array.isArray(event.items) ? event.items : [event];
    return [...started, ...calls.filter(item => item && typeof item === 'object')
      .map(item => ({ ...item, type, response_id: responseId }) as Record<string, unknown>)];
  }
  // Seed ASR is display-only; never infer provider playback states from it.
  if (type === 'conversation.item.input_audio_transcription.completed') {
    return [{ ...event, transcript: event.transcript || event.text }];
  }
  if (!type.startsWith('response.')) return [event];
  const normalized = {
    ...event,
    type: type.replace(/^response\.output_text\./, 'response.text.')
      .replace(/^response\.canceled$/, 'response.cancelled'),
    response_id: responseId,
  };
  if (type === 'response.output_audio.started' || type.startsWith('response.output_text.')) {
    // Seed sends media without an output-item event. Declare it as assistant output for the shared player.
    return [...started, { type: 'response.output_item.added', response_id: responseId, item: { type: 'message' } }, normalized];
  }
  return [normalized];
}


/** Seed accepts complete QA pairs for silent context updates; this starts no model turn. */
export function createDoubaoContext(text: string) {
  return {
    type: 'conversation.item.create',
    items: [
      { type: 'message', role: 'user', content: [{ type: 'input_text', text }] },
      { type: 'message', role: 'assistant', content: [{ type: 'input_text',
        text: 'Jiuwen background received. This is context only, not a new user request or proof of task completion.',
      }] },
    ],
  };
}

export class DoubaoOmniProtocol extends OmniModelProtocol {
  readonly name = '豆包';
  readonly capabilities = {
    supportsTextInput: false, clientControlsReplies: false, directSpeech: true,
    immediateAudio: true, tickMs: DOUBAO_FRAME_INTERVAL_MS, frameIntervalMs: DOUBAO_FRAME_INTERVAL_MS,
    captureOptions: {processorOptions: {chunkMs: DOUBAO_AUDIO_CHUNK_MS}},
  };

  session(options: QwenOmniSessionOptions, model: string | undefined, ready: boolean) {
    return { ...createDoubaoSession(options, model || '1.3.0.0'),
      type: ready ? 'session.update' : 'session.create' };
  }
  waitForReady(_restore: boolean): boolean { return true; }
  readyAck(type: string, _restore: boolean): boolean { return type === 'session.created'; }
  normalizeEvents(event: Record<string, unknown>, responseId: string | null) {
    return normalizeDoubaoEvents(event, responseId);
  }
  audio(audio: string, _video: boolean, _frame: string | null) {
    return {events: [{type: 'input_audio_buffer.append', audio}], diagnostics: []};
  }
  video(frame: string | null) {
    return frame ? [{type: 'input_image_buffer.append', image: frame}] : [];
  }
  mute(muted: boolean) {
    return [{type: muted ? 'input_audio_mute.commit' : 'input_audio_unmute.commit'}];
  }
  context(text: string) { return createDoubaoContext(text); }
  toolOutput(callId: string, output: string) { return createDoubaoToolOutput(callId, output); }
  response(_operation = false, speech?: string) {
    return {type: 'speech_text_buffer.commit', text: speech || DEFAULT_RESULT_SPEECH};
  }
  toolResult(_callId: string, brief: RealtimeBrief, context: QwenOmniToolResultContext,
    language: string | undefined, _includeOutput: boolean) {
    return [this.context(taskResultNotice(brief, context.question, language, context.jobId)),
      this.response(false, brief.summary)];
  }
  close(socket: WebSocket | null): void {
    if (!socket) return;
    if (socket.readyState !== WebSocket.OPEN) {
      socket.close(1000, 'client stop');
      return;
    }
    // Transport cleanup only; this does not limit task or card lifetimes.
    const timer = window.setTimeout(() => socket.close(1000, 'client stop'), 2_000);
    socket.onmessage = ({data}) => {
      try {
        if (JSON.parse(String(data)).type !== 'session.closed') return;
        window.clearTimeout(timer);
        socket.close(1000, 'client stop');
      } catch { /* Ignore unrelated events after local stop. */ }
    };
    socket.onclose = () => window.clearTimeout(timer);
    socket.send(JSON.stringify({type: 'session.close'}));
  }
}

export const providerId = 'doubao';
export const createProtocol = () => new DoubaoOmniProtocol();
