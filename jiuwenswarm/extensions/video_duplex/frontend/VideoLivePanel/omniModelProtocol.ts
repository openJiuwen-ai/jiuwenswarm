import { quietDuplexInputReason } from '../duplexNoticePolicy';
import { RealtimeConnection } from './realtimeConnection.js';
import type {
  ConnectionOperation, ModelProtocolResult, RealtimeErrorKind, ModelResultInput, ModelPort,
  ModelConnectionOptions, ModelConnectionCallbacks, ModelTransmission, ModelContextIntent, ModelReceiptIntent,
  OmniSessionOptions, ModelSessionOptions, OmniCapabilities,
} from './modelProtocolResult.js';
export type {
  ModelConnectionOptions, ModelConnectionCallbacks, ModelTransmission, ModelContextIntent, ModelReceiptIntent,
  OmniSessionOptions, ModelSessionOptions, OmniCapabilities,
} from './modelProtocolResult.js';
import { resample } from './audioProcessing.js';
import { duplexErrorDetail, readableError } from '../duplexErrorDetail';

export interface ModelShutdown {
  event: Record<string, unknown> | null;
  graceMs?: number;
  isAcknowledged?: (frame: unknown) => boolean;
}


export interface OmniMediaBatch {
  events: Array<Record<string, unknown>>;
  diagnostics: Array<{ event: string; details: Record<string, unknown> }>;
}

/** Own model communication and wire adaptation, never task or card lifecycle state. */
export abstract class OmniModelProtocol implements ModelPort {
  protected fallbackSpeech = '';
  private readonly connection = new RealtimeConnection();
  private cancelSocketStartup: (() => void) | null = null;
  private connectionGeneration = 0;
  private ready = false;
  private responseId: string | null = null;
  private requestSequence = 0;
  private transmissionError: string | undefined;
  private replyPacket: Record<string, unknown> | null = null;
  private recoveringReply = false;
  private replayingReply = false;
  private replyConflicts = 0;
  private replyRequestId: string | null = null;
  private readonly receiptRequests = new Map<string, string>();
  protected readonly supportsClientEventIds: boolean = false;
  private imageAttempted = false;
  private imageSent = false;
  private imageRejected = false;
  private lastImageUnsupported = false;
  private imageWasEnabledBeforeLastError = false;
  private videoPaused = false;
  private diagnostic:(event:string,details:Record<string,unknown>)=>void = () => {};

  get connected(): boolean { return this.connection.isOpen; }
  get hasSentImage(): boolean { return this.imageSent; }
  protected transmit(event: Record<string, unknown> | null): boolean {
    if (!event) return true;
    const reply = ['response.create', 'speech_text_buffer.commit', 'duplex.response'].includes(String(event.type));
    const item = event.item as Record<string, unknown> | undefined;
    const callId = item?.type === 'function_call_output' && typeof item.call_id === 'string' ? item.call_id : null;
    const eventId = this.supportsClientEventIds && (reply || callId) ? 'jw_realtime_' + ++this.requestSequence : '';
    const write = this.connection.sendFrame(JSON.stringify(eventId ? { ...event, event_id: eventId } : event));
    this.transmissionError = write.sent ? undefined : duplexErrorDetail(write.error || 'WebSocket send failed');
    if (!write.sent) return false;
    if (reply) {
      if (!this.replayingReply) {
        this.replyPacket = event;
        this.replyConflicts = 0;
        this.recoveringReply = false;
      }
      if (eventId) this.replyRequestId = eventId;
    }
    if (callId && eventId) {
      this.receiptRequests.set(eventId, callId);
      const oldest = this.receiptRequests.keys().next().value;
      if (this.receiptRequests.size > 64 && oldest) this.receiptRequests.delete(oldest);
    }
    return true;
  }
  close(): void {
    this.connectionGeneration++;
    this.ready = false;
    this.resetMedia();
    this.responseId = null;
    this.replyRequestId = null;
    this.replyPacket = null;
    this.recoveringReply = false;
    this.replyConflicts = 0;
    this.receiptRequests.clear();
    this.cancelSocketStartup?.();
    this.cancelSocketStartup = null;
    const shutdown = this.shutdown();
    if (shutdown.event) this.transmit(shutdown.event);
    this.connection.close(shutdown.graceMs, shutdown.isAcknowledged);
  }

  protected connectionInfo(event: Record<string, unknown>, restore: boolean) {
    const type = this.handshake(event);
    const error = event.error as Record<string, unknown> | undefined;
    const kind = type === 'session.closed' ? 'closed'
      : ['session.queue_done', 'queue_done'].includes(type) ? 'queue_ready'
        : type === 'session.closing' ? 'closing'
          : type === 'session.updated' ? 'updated'
            : type === 'session.created' ? 'created' : type === 'error' ? 'error' : null;
    return { kind,
      startupError: type === 'error'
        ? duplexErrorDetail(event.error || event, { stage: 'session_start', event_id: event.event_id }) : '',
      upstreamClosed: type === 'error' && String(error?.code || '').endsWith('_gateway_upstream_closed'),
      closeReason: event.error || event.reason ? readableError(event.error || event.reason) : '',
      ready: this.readyAck(type, restore),
    };
  }

  connect(options: ModelConnectionOptions, sink: ModelConnectionCallbacks): Promise<void> {
    const callbacks = {
      onResult:sink.onResult,
      onReady:()=>sink.onResult({kind:'ready'}),
      onError:(detail:string,operation:ConnectionOperation='socket_error')=>sink.onResult({kind:'connection_failure',detail,operation}),
      onClosed:(startupRejected?:boolean)=>sink.onResult({kind:'closed',startupRejected}),
      onDiagnostic:(event:string,details:Record<string,unknown>)=>sink.onResult({kind:'diagnostic',event,details}),
      onIdleTimeout:()=>sink.onResult({kind:'idle_timeout'}),
    };
    this.close();
    this.fallbackSpeech = options.session.fallbackSpeech;
    this.diagnostic = callbacks.onDiagnostic;
    this.resetMedia();
    this.imageAttempted = this.imageRejected = false;
    this.imageSent = false;
    const emitResult = (event: Record<string, unknown>) => {
      const result = this.receiveResult(event);
      if (result) callbacks.onResult(result);
    };
    return new Promise((resolve, reject) => {
      const url = new URL(options.url);
      const generation = this.connectionGeneration;
      let initSent = false;
      let settled = false;
      let lastServiceError = '';
      const initTimeout = window.setTimeout(() => {
        if (this.connectionGeneration === generation && !this.ready)
          failStartup('Realtime 会话初始化超时，远端未确认模型就绪');
      }, 30_000);
      const resolveOnce = () => {
        if (settled) return;
        settled = true;
        resolve();
      };
      const rejectOnce = (error: Error) => {
        if (settled) return;
        settled = true;
        reject(error);
      };
      const failStartup = (message: string, operation: 'connect' | 'socket_closed' = 'connect') => {
        const startupRejected = !settled;
        if (startupRejected) rejectOnce(new Error(message));
        else callbacks.onError(message, operation);
        this.close();
        callbacks.onClosed(startupRejected);
      };
      this.cancelSocketStartup = () => {
        window.clearTimeout(initTimeout);
        rejectOnce(new Error('Realtime startup cancelled'));
      };
      const sendInit = () => {
        if (this.connectionGeneration !== generation || initSent) return;
        initSent = this.transmit(this.session(options.session, options.model, this.ready));
        if (!initSent) failStartup(this.transmissionError || 'Realtime 会话初始化发送失败');
      };
      try {
        this.connection.connect(url.toString(), {
          onOpen: () => {
            if (this.connectionGeneration !== generation) return;
            callbacks.onDiagnostic('realtime_websocket_open', { url: url.origin + url.pathname });
            void sendInit();
            // Match the official client: microphone upload begins as soon as the
            // native duplex socket is open instead of waiting for session.created.
            if (!this.waitForReady(Boolean(options.session.restoring))) resolveOnce();
          },
          onFrame: data => {
            if (this.connectionGeneration !== generation) return;
            if (typeof data !== 'string') return;
            try {
              const event = JSON.parse(data) as Record<string, unknown>;
              if(event.type==='error') callbacks.onDiagnostic('realtime_provider_error_frame',{raw_event:data});
              const inputStage = event.type === 'error' ? 'provider'
                : event.type === 'conversation.item.input_audio_transcription.failed' ? 'transcription' : null;
              if (inputStage && quietDuplexInputReason(event.error || event, inputStage)) {
                if (this.ready) emitResult(event);
                return;
              }
              const connection = this.connectionInfo(event, Boolean(options.session.restoring));
              if (lastServiceError && connection.upstreamClosed) return;
              if (connection.kind === 'closed') {
                const closeReason = (connection.closeReason || lastServiceError || '远端已结束会话，未提供具体原因');
                callbacks.onDiagnostic('realtime_websocket_error', {
                  url: url.origin + url.pathname,
                  message: closeReason,
                });
                const message = `${this.ready ? 'Realtime 会话已结束' : 'Realtime 会话初始化失败'}：${closeReason}`;
                if (!this.ready) failStartup(message, 'socket_closed');
                else {
                  callbacks.onError(message, 'socket_closed');
                  this.close();
                  callbacks.onClosed();
                }
                return;
              }
              if (connection.kind === 'queue_ready') {
                void sendInit();
                return;
              }
              if (connection.kind === 'closing' && this.ready) {
                callbacks.onIdleTimeout();
                return;
              }
              if (connection.kind === 'updated' && this.ready) return; // Instruction refresh, not startup.
              if (connection.kind === 'updated' || connection.kind === 'created') {
                if (!connection.ready) return;
                if (!this.ready) {
                  this.ready = true;
                  window.clearTimeout(initTimeout);
                  this.cancelSocketStartup = null;
                  resolveOnce();
                  callbacks.onReady();
                  callbacks.onDiagnostic('realtime_session_ready', {});
                }
              }
              if (connection.kind === 'error' && !this.ready) {
                failStartup(connection.startupError);
                return;
              }
              if (this.connectionGeneration !== generation) return;
              if (this.waitForReady(Boolean(options.session.restoring)) && !this.ready) return;
              for (const normalized of this.normalizeEvents(event, this.responseId)) {
                if (this.connectionGeneration !== generation) return;
                this.observeEvent(normalized);
                const type = String(normalized.type || '');
                const response = normalized.response as Record<string, unknown> | undefined;
                const id = String(normalized.response_id || response?.id || '') || null;
                if (type === 'response.created') {
                  this.replyRequestId = null;
                  this.responseId = id;
                  lastServiceError = '';
                }
                // Only an actionable error for the current reply can explain a later disconnect.
                if (!id || id === this.responseId) {
                  if (type === 'error' && !this.lastImageUnsupported && this.classifyError(normalized).kind === 'other') {
                    lastServiceError = duplexErrorDetail(normalized.error || normalized, { stage: type, event_id: normalized.event_id });
                  } else if (type === 'response.done' && response?.status === 'failed') {
                    const details = response.status_details as Record<string, unknown> | undefined;
                    const cause = details?.error || details;
                    if (cause && !quietDuplexInputReason(cause, 'response')) {
                      lastServiceError = duplexErrorDetail(cause, { stage: type, response_id: id });
                    }
                  } else if (type === 'response.done' && response?.status === 'completed') {
                    lastServiceError = '';
                  }
                }
                const rejected = type === 'error' ? this.classifyError(normalized) : null;
                const endsResponse = type === 'response.done' || type === 'response.cancelled'
                  || (this.capabilities.directSpeech && type === 'response.output_audio.done');
                if (endsResponse && (!id || id === this.responseId)) {
                  this.responseId = null;
                  this.replyRequestId = null;
                }
                const item = normalized.item as Record<string, unknown> | undefined;
                if (type === 'conversation.item.created' && item?.type === 'function_call_output') {
                  for (const [request, callId] of this.receiptRequests) {
                    if (callId === item.call_id) this.receiptRequests.delete(request);
                  }
                }
                emitResult(normalized);
                if (rejected?.kind === 'receipt_rejected') this.receiptRequests.delete(rejected.requestId);
                if (rejected?.kind === 'response_rejected' && this.replyRequestId === rejected.requestId)
                  this.replyRequestId = null;
              }
            } catch (error) {
              const message = duplexErrorDetail(error, { stage: 'event_parse_or_handle', event_chars: data.length });
              callbacks.onDiagnostic('realtime_event_processing_failed', { message, error_type: error instanceof Error ? error.name : 'UnknownError' });
              callbacks.onError(`Realtime 事件解析或处理失败：${message}`, 'parse_event');
            }
          },
          onError: () => {
            if (this.connectionGeneration !== generation) return;
            callbacks.onDiagnostic('realtime_websocket_error', {
              url: url.origin + url.pathname,
            });
            const message = lastServiceError || `Realtime 网络连接异常，浏览器未提供具体原因 [stage=${this.ready ? 'session_active' : 'session_start'}, readyState=${this.connection.readyState}]，请检查网络或模型服务。`;
            if (this.ready) callbacks.onError(message);
            else failStartup(message);
          },
          onClose: ({ code, reason }) => {
            if (this.connectionGeneration !== generation) return;
            callbacks.onDiagnostic('realtime_websocket_closed', {
              code,
              message: reason,
            });
            if (!this.ready) {
              const closeReason = reason || (code === 1000 ? '远端在初始化阶段主动关闭' : '关闭代码 ' + code);
              failStartup('Realtime 会话初始化失败：' + closeReason, 'socket_closed');
              return;
            }
            callbacks.onError(lastServiceError || `语音连接已断开（${code}：${reason || '服务端未提供具体原因，请检查网络或模型服务。'}），麦克风已停止，请重新开启 Full-duplex。后台任务继续执行。`, 'socket_closed');
            // Release media on remote disconnect as well. Conversation-owned work continues outside this session.
            this.close();
            callbacks.onClosed();
          },
        });
      } catch (error) {
        failStartup(duplexErrorDetail(error));
      }
    });
  }

  /** Retry model response creation only. Never replay inputs or tool outputs. */
  protected receiveResult(event: Record<string, unknown>): ModelProtocolResult | null {
    const result = this.describeResult(event);
    if (!result) return null;
    if (result.kind === 'model_failure') {
      if (['image_before_audio', 'stale_request'].includes(result.reason)) {
        this.diagnostic('realtime_error', result.diagnostic);
        return null;
      }
      if (result.reason === 'response_conflict') {
        this.diagnostic('realtime_error', result.diagnostic);
        if (++this.replyConflicts > 3) return {
          kind: 'connection_failure', operation: 'socket_closed',
          detail: result.detail + '；结果播报响应冲突，已停止重试。请查看任务结果。',
        };
        this.recoveringReply = Boolean(this.replyPacket);
        return { kind: 'reply_waiting' };
      }
    }
    if (this.recoveringReply && (result.kind === 'reply_ended' || result.kind === 'reply_cancelled')) {
      this.recoveringReply = false;
      this.replayingReply = true;
      const sent = this.replyPacket && this.transmit(this.replyPacket);
      this.replayingReply = false;
      return sent ? { kind: 'reply_waiting' } : {
        kind: 'connection_failure', operation: 'socket_closed', detail: this.transmissionError || 'Realtime 响应重试未发送，请重新连接。',
      };
    }
    if (result.kind === 'reply_started') {
      this.responseId = result.responseId;
      this.recoveringReply = false;
      this.replyConflicts = 0;
    }
    return result;
  }

  /** Translate normalized provider frames before notifying the shared protocol. */
  protected describeResult(event: Record<string, unknown>): ModelProtocolResult | null {
    const stage = String(event.type || '');
    const response = event.response as Record<string, unknown> | undefined;
    const responseId = String(event.response_id || response?.id || '') || null;
    const itemId = String(event.item_id || '');
    const item = event.item as Record<string, unknown> | undefined;
    switch (stage) {
      case 'session.created': return { kind: 'session_created' };
      case 'response.created': return { kind: 'reply_started', responseId };
      case 'audio.cancelled':
      case 'response.audio.cancelled':
      case 'response.cancelled': return { kind: 'reply_cancelled', responseId };
      case 'response.done': {
        const status = String(response?.status || '');
        const details = response?.status_details as Record<string, unknown> | undefined;
        const cause = details?.error || details;
        const failure = status === 'failed' && !quietDuplexInputReason(cause, 'response')
          ? duplexErrorDetail(cause || 'Realtime 模型响应失败，服务端未提供具体原因', { stage, response_id: responseId })
          : undefined;
        return { kind: 'reply_ended', responseId, status, failure };
      }
      case 'conversation.item.created':
        return item?.type === 'function_call_output'
          ? { kind: 'receipt_ack', callId: String(item.call_id || ''), itemId: String(item.id || '') } : null;
      case 'response.output_item.added':
        return item?.type === 'message' ? { kind: 'message_item', responseId, itemId: String(item.id || '') } : null;
      case 'response.function_call_arguments.done':
        return { kind: 'tool_candidate', responseId, stage, candidate: {
          name: String(event.name || ''), callId: String(event.call_id || ''), arguments: event.arguments,
        } };
      case 'input_audio_buffer.speech_started':
      case 'input_audio_buffer.speech_stopped':
        return { kind: 'speech_activity', active: stage === 'input_audio_buffer.speech_started', inputId: itemId, stage };
      case 'conversation.item.input_audio_transcription.started':
        return { kind: 'transcript_started', inputId: itemId };
      case 'conversation.item.input_audio_transcription.delta':
        return { kind: 'transcript_delta', text: String(event.delta || event.text || '') + String(event.stash || '') };
      case 'conversation.item.input_audio_transcription.completed':
        return { kind: 'transcript_completed', inputId: itemId, text: String(event.transcript || '') };
      case 'conversation.item.input_audio_transcription.failed': {
        const quiet = quietDuplexInputReason(event.error || event, 'transcription');
        return { kind: 'transcript_failed', inputId: itemId || String(event.input_item_id || ''), stage, quiet,
          detail: quiet ? duplexErrorDetail(event.error || event)
            : duplexErrorDetail(event.error || '语音识别失败，请重试。', { stage }) };
      }
      case 'error': {
        const quiet = quietDuplexInputReason(event.error || event, 'provider');
        if (quiet) return { kind: 'input_notice', quiet, stage, inputId: itemId || String(event.input_item_id || ''),
          detail: duplexErrorDetail(event.error || event) };
        const { kind: reason, message, record, callId, requestId } = this.classifyError(event);
        if (this.lastImageUnsupported) {
          return { kind: 'image_rejected', message, wasSupported: this.imageWasEnabledBeforeLastError };
        }
        const media = this.mediaSnapshot();
        return { kind: 'model_failure', responseId, reason, callId,
          detail: duplexErrorDetail(event.error || message, {
            stage, event_id: event.event_id, request_id: requestId, response_id: responseId, call_id: callId,
          }),
          diagnostic: { code: String(record.code || event.code || 'unknown'), error_type: String(record.type || ''),
            message, audio_append_sequence: media.audioAppendSequence, image_append_sequence: media.imageAppendSequence,
            has_deferred_image: media.hasDeferredImage },
        };
      }
    }
    if (!/^response\.(?:text\.(?:delta|done)|(?:output_)?audio(?:_transcript)?\.(?:delta|done))$/.test(stage)) return null;
    const kind = stage.startsWith('response.text.') ? 'text' : stage.includes('audio_transcript') ? 'transcript' : 'audio';
    const done = stage.endsWith('.done');
    const text = kind === 'text' ? String((done ? event.text : event.delta) || '')
      : kind === 'transcript' ? String((done ? event.transcript : event.delta) || '') : '';
    let pcm: Int16Array | undefined;
    try {
      if (kind === 'audio' && !done) pcm = this.decodeAudio(event);
    } catch (error) {
      return { kind: 'audio_decode_failed', responseId,
        detail: duplexErrorDetail(error, { stage: 'audio_decode', response_id: responseId }) };
    }
    const output = { kind, done, text, itemId,
      pcm } as const;
    return kind === 'audio' && done ? { kind: 'audio_ended', responseId, output,
      endsDirectSpeech: stage === 'response.output_audio.done' && this.capabilities.directSpeech }
      : { kind: 'output', responseId, output };
  }

  get supportsImageInput(): boolean { return !this.imageRejected && this.capabilities.supportsImageInput !== false; }

  protected observeEvent(event: Record<string, unknown>): void {
    const type = String(event.type || '');
    this.lastImageUnsupported = false;
    this.imageWasEnabledBeforeLastError = false;
    if (type === 'input_audio_buffer.speech_started') {
      this.recoveringReply = false;
      this.replyPacket = null;
      this.resumeVideo();
    }
    if (type === 'input_audio_buffer.speech_stopped') this.pauseVideo();
    if (type === 'error') {
      this.imageWasEnabledBeforeLastError = this.supportsImageInput;
      if (this.classifyError(event).kind === 'image_before_audio') this.pauseVideo();
      else this.lastImageUnsupported = this.rejectUnsupportedImage(event);
    }
  }

  protected rejectUnsupportedImage(event: Record<string, unknown>): boolean {
    if (!this.imageAttempted) return false;
    const error = event.error && typeof event.error === 'object' ? event.error : event;
    const detail = typeof event.error === 'string' ? event.error : JSON.stringify(error);
    // Input validation, quota and authentication errors do not establish model capabilities.
    if (/format|encoding|base64|mime|resolution|dimensions|size|too.large|unauthor|forbidden|quota|rate.limit|401|403|429|格式|编码|尺寸|大小|分辨率|鉴权|权限|限流|额度/i.test(detail)) return false;
    const image = /image|video|vision|visual|图像|图片|视频|视觉/i.test(detail);
    const unsupported = /not.support|unsupported|doesn['’]t.support|not.enabled|unknown.event|不支持|不具备/i.test(detail);
    if (!image || !unsupported) return false;
    this.imageRejected = true;
    this.pauseVideo();
    return true;
  }

  /** Classify wire errors without retrying, reconnecting or changing response state. */
  protected classifyError(event: Record<string, unknown>) {
    const error = event.error;
    const record = error && typeof error === 'object' ? error as Record<string, unknown> : {};
    const message = readableError(error || event);
    const requestId = typeof record.event_id === 'string' ? record.event_id : '';
    const callId = this.receiptRequests.get(requestId) || String(record.call_id || event.call_id || '');
    const rejectsReply = /response[._ ]creat|creat\w*\s+(?:a\s+)?response|speech_text_buffer\.commit|duplex\.response/i
      .test([record.code, record.param, message].join(' '));
    const staleRequest = requestId.startsWith('jw_realtime_') && requestId !== this.replyRequestId
      && !this.receiptRequests.has(requestId);
    const kind: RealtimeErrorKind = staleRequest ? 'stale_request'
      : /^Error append image before append audio\.?$/i.test(message) ? 'image_before_audio'
      : message === 'Response request cancelled by new input' ? 'response_superseded'
        : message.includes('Conversation already has an active response') ? 'response_conflict'
          : record.code === 'response_idle_timeout' ? 'idle_timeout'
            : callId ? 'receipt_rejected'
              : requestId && requestId === this.replyRequestId ? 'response_rejected'
                : rejectsReply ? 'response_rejected' : 'other';
    return { kind, message, record, requestId, callId };
  }

  private audioPayload(event: Record<string, unknown>): string { return String(event.delta || event.audio || ''); }

  private encodeAudio(pcm: Int16Array): string {
    const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
    let binary = '';
    for (let offset = 0; offset < bytes.length; offset += 0x8000) {
      binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
    }
    return btoa(binary);
  }

  protected decodeAudio(event: Record<string, unknown>): Int16Array {
    const binary = atob(this.audioPayload(event));
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
    const pcm = new Int16Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 2));
    const rate = Number(event.sample_rate_hz);
    return this.capabilities.outputSampleRateFromEvent && Number.isFinite(rate) && rate > 0 ? resample(pcm, rate, 24_000) : pcm;
  }

  protected audioPcm(pcm: Int16Array, video: boolean, frame: string | null, speaking = false) {
    const batch = this.audio(this.encodeAudio(pcm), video && this.supportsImageInput && !this.videoPaused, this.videoPaused ? null : frame, speaking);
    // Manual-turn adapters may retain audio pre-roll captured before video was paused.
    // Remove images from that buffered batch too, while preserving its audio.
    if (this.videoPaused || !this.supportsImageInput) {
      batch.events = batch.events.filter(event => event.type !== 'input_image_buffer.append').map(event => {
        if (!('video_frames' in event)) return event;
        const { video_frames: _frames, ...audio } = event;
        return audio;
      });
    }
    this.trackImageInput(batch.events);
    return batch;
  }
  protected videoInput(frame: string | null): Array<Record<string, unknown>> {
    if (!this.supportsImageInput || this.videoPaused) return [];
    const events = this.video(frame);
    this.trackImageInput(events);
    return events;
  }
  protected textEvents(text: string, frame?: string | null) {
    const events = this.text(text, this.supportsImageInput && !this.videoPaused ? frame : null);
    this.trackImageInput(events);
    return events;
  }
  private trackImageInput(events: Array<Record<string, unknown>>) {
    if (events.some(event => event.type === 'input_image_buffer.append' ||
      (Array.isArray(event.video_frames) && event.video_frames.length > 0))) this.imageAttempted = true;
  }
  sendPlayback(responseId: string, playedMs: number, cleared: boolean): ModelTransmission {
    return this.sendSequence(this.playback(responseId, playedMs, cleared));
  }
  sendVideo(frame: string | null): ModelTransmission { return this.sendSequence(this.videoInput(frame)); }
  sendMute(muted: boolean): ModelTransmission { return this.sendSequence(this.mute(muted)); }
  sendAudio(pcm: Int16Array, video: boolean, frame: string | null, speaking: boolean): ModelTransmission {
    const batch = this.audioPcm(pcm, video, frame, speaking);
    for (const diagnostic of batch.diagnostics) this.diagnostic(diagnostic.event, diagnostic.details);
    return this.sendSequence(batch.events);
  }

  /** Complete model operations; callers never assemble native packet sequences. */
  replaceDefaultInstructions(defaults: string): string { return defaults; }
  configure(options: ModelSessionOptions, model?: string): ModelTransmission {
    const result = this.sendSequence([this.session(options, model, this.ready)]);
    if (result.status === 'sent') this.fallbackSpeech = options.fallbackSpeech;
    return result;
  }
  protected sendSequence(events: Array<Record<string, unknown> | null>): ModelTransmission {
    let sentPackets = 0;
    let awaitingAcknowledgement = false;
    for (const event of events) {
      if (!event) continue;
      if (!this.transmit(event)) {
        return { status: sentPackets ? 'partial' : 'not_sent', sentPackets, awaitingAcknowledgement, detail: this.transmissionError };
      }
      sentPackets++;
      if (event.type === 'input_image_buffer.append'
        || (Array.isArray(event.video_frames) && event.video_frames.length > 0)) this.imageSent = true;
      awaitingAcknowledgement ||= this.awaitsAcknowledgement(event);
    }
    return { status: 'sent', sentPackets, awaitingAcknowledgement };
  }
  sendTextReply(text: string, frame?: string | null): ModelTransmission {
    const events = this.textInput(text, this.supportsImageInput && !this.videoPaused ? frame : null);
    this.trackImageInput(events);
    return this.sendSequence([...events, this.response()]);
  }
  sendContext(intent: ModelContextIntent): ModelTransmission {
    return this.sendSequence([
      ...(intent.context ? [this.context(intent.context)] : []),
      ...(intent.reply ? [this.response(intent.reply.kind === 'operation', intent.reply.speech, intent.reply.instructions)] : []),
    ]);
  }
  sendReceipt(intent: ModelReceiptIntent): ModelTransmission {
    if (!this.connected) return { status: 'not_sent', sentPackets: 0, awaitingAcknowledgement: false,
      detail: 'WebSocket is not open' };
    if (intent.delivery === 'defer' || (intent.delivery === 'inline' && !this.capabilities.directSpeech)) {
      return { status: 'deferred', sentPackets: 0, awaitingAcknowledgement: false };
    }
    const contextOnly = intent.delivery === 'queued' && (this.capabilities.directSpeech
      || (intent.validity === 'expired' && !this.capabilities.preservesToolCalls));
    const output = contextOnly ? this.context(intent.fallbackContext) : this.toolOutput(intent.callId, intent.output);
    const result = this.sendSequence([output,
      ...(intent.reply ? [this.response(intent.reply.kind === 'operation', intent.reply.speech, intent.reply.instructions)] : []),
    ]);
    if (result.status === 'sent' && contextOnly) this.diagnostic('realtime_late_tool_output_rerouted', { call_id: intent.callId });
    return result;
  }
  interrupt(): ModelTransmission {
    this.recoveringReply = false;
    this.replyPacket = null;
    return this.sendSequence([this.responseId ? this.cancel() : null]);
  }
  sendResult(input:ModelResultInput):ModelTransmission {
    if(!this.connected) return {status:'not_sent',sentPackets:0,awaitingAcknowledgement:false};
    return this.sendSequence(this.resultPackets(input));
  }
  protected resultPackets(input:ModelResultInput):Array<Record<string,unknown>|null> {
    return [...(input.outputMode === 'include' ? [this.toolOutput(input.callId,input.output)] : []),
      this.context(input.context),this.response(false,input.speech)];
  }
  protected awaitsAcknowledgement(_event: Record<string, unknown>): boolean { return false; }

  abstract readonly name: string;
  abstract readonly capabilities: OmniCapabilities;
  protected abstract session(options: ModelSessionOptions, model: string | undefined, ready: boolean): Record<string, unknown> | null;
  abstract waitForReady(restore: boolean): boolean;
  protected abstract readyAck(type: string, restore: boolean): boolean;
  protected abstract audio(audio: string, video: boolean, frame: string | null, speaking?: boolean): OmniMediaBatch;
  protected abstract context(text: string): Record<string, unknown> | null;
  protected abstract toolOutput(callId: string, output: string): Record<string, unknown> | null;
  protected abstract response(operation?: boolean, speech?: string, instructions?: string): Record<string, unknown> | null;
  protected abstract shutdown(): ModelShutdown;

  protected handshake(event: Record<string, unknown>): string { return String(event.type || ''); }
  protected playback(_responseId: string, _playedMs: number, _cleared: boolean): Array<Record<string, unknown>> { return []; }

  protected normalizeEvents(event: Record<string, unknown>, _responseId: string | null): Array<Record<string, unknown>> {
    return [event];
  }
  protected video(_frame: string | null): Array<Record<string, unknown>> { return []; }
  protected mute(_muted: boolean): Array<Record<string, unknown>> { return []; }
  protected resetMedia(): void { this.videoPaused = false; }
  protected pauseVideo(): void { this.videoPaused = true; }
  protected resumeVideo(): void { this.videoPaused = false; }
  protected mediaSnapshot() { return { audioAppendSequence: 0, imageAppendSequence: 0, hasDeferredImage: false }; }
  /** Input packets only; reply creation is a separate protocol operation. */
  protected textInput(text: string, frame?: string | null): Array<Record<string, unknown>> { return this.text(text, frame); }
  protected text(_text: string, _frame?: string | null): Array<Record<string, unknown>> { return []; }
  protected cancel(): Record<string, unknown> | null {
    return this.capabilities.supportsInterrupt === false ? null : { type: 'response.cancel' };
  }
}
