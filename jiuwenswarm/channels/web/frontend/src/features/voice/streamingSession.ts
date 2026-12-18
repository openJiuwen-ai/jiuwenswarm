import { BrowserPcmCapture, type PcmCapture } from './pcmCapture';

type Payload = Record<string, unknown>;
type InputMethod = 'voice.input.append' | 'voice.input.pause' | 'voice.input.resume';
const INPUT_RETRY_DELAYS_MS = [50, 150, 300];

function isRetryableInputError(error: unknown): boolean {
  return typeof error === 'object' && error !== null && 'code' in error && error.code === 'VOICE_INPUT_RETRY';
}

export interface VoiceTransport {
  request<T = unknown>(method: string, params?: Payload, options?: { timeoutMs?: number }): Promise<T>;
  on(event: string, handler: (event: { payload: Payload }) => void): () => void;
  onStateChange(handler: (state: string) => void): () => void;
}
export type VoiceStreamingState = 'idle' | 'starting' | 'listening' | 'paused' | 'failed';

export class VoiceStreamingSession {
  private media: MediaStream | null = null;
  private capture: PcmCapture | null = null;
  private streamId: string | null = null;
  private readonly startupId = crypto.randomUUID();
  private disposed = false;
  private listening = false;
  private resuming = false;
  private requested = false;
  private sequence = 0;
  private pendingSamples = 0;
  private lastUtterance = 0;
  private pendingDeliveries = 0;
  private inputTail = Promise.resolve();
  private deliveryTail = Promise.resolve();
  private off: Array<() => void> = [];

  constructor(
    private transport: VoiceTransport,
    readonly sessionId: string,
    private callbacks: {
      state: (state: VoiceStreamingState) => void;
      transcript: (text: string) => Promise<void>;
      error: (code: string) => void;
      ended: () => void;
    },
  ) {}

  async start(): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('unsupported');
    const media = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    if (this.disposed) {
      media.getTracks().forEach((track) => track.stop());
      return;
    }
    this.media = media;
    try {
      media.getAudioTracks().forEach((track) => {
        track.onended = () => this.fail('microphoneEnded');
      });
      this.off.push(
        this.transport.onStateChange((state) => {
          if (state !== 'ready') this.fail('disconnected');
        }),
      );
      this.off.push(
        this.transport.on('voice.input.transcript', ({ payload }) => {
          if (!this.accept(payload)) return;
          const text = typeof payload.transcript === 'string' ? payload.transcript.trim() : '';
          if (!text) return;
          if (this.pendingDeliveries >= 7) return this.fail('deliveryBacklog');
          this.pendingDeliveries++;
          this.deliveryTail = this.deliveryTail
            .then(async () => {
              if (!this.disposed) await this.callbacks.transcript(text);
            })
            .catch(() => {
              if (!this.disposed) this.callbacks.error('deliveryFailed');
            })
            .finally(() => {
              this.pendingDeliveries--;
            });
        }),
      );
      this.off.push(
        this.transport.on('voice.input.error', ({ payload }) => {
          if (this.accept(payload)) {
            this.callbacks.error(payload.code === 'ASR_NOT_CONFIGURED' ? 'asrNotConfigured' : 'transcriptionFailed');
          }
        }),
      );
      this.requested = true;
      const result = await this.transport.request<{ ready?: boolean; stream_id?: string }>(
        'voice.input.start',
        {
          ...this.identity(),
        },
        { timeoutMs: 60000 },
      );
      if (this.disposed) return;
      if (!result.ready || !result.stream_id) throw new Error('inputStreamFailed');
      this.streamId = result.stream_id;
      this.capture = new BrowserPcmCapture(
        media,
        (pcm) => this.sendPcm(pcm),
        () => this.fail('recordingFailed'),
      );
      this.listening = true;
      await this.capture.start();
      if (!this.disposed) this.callbacks.state('listening');
    } catch (error) {
      if (!this.disposed) this.cleanupFailedStart(media);
      throw error;
    }
  }

  private cleanupFailedStart(media: MediaStream): void {
    this.listening = false;
    this.capture?.stop();
    this.capture = null;
    this.off.splice(0).forEach((off) => off());
    media.getTracks().forEach((track) => {
      track.onended = null;
      track.stop();
    });
    if (this.media === media) this.media = null;
    if (this.requested) void this.transport.request('voice.input.stop', this.identity()).catch(() => {});
    this.streamId = null;
  }

  private identity(): Payload {
    return { session_id: this.sessionId, startup_id: this.startupId, stream_id: this.streamId };
  }

  private accept(payload: Payload): boolean {
    if (this.disposed || !this.streamId || payload.session_id !== this.sessionId || payload.stream_id !== this.streamId)
      return false;
    const id = payload.utterance_id;
    if (typeof id !== 'number' || !Number.isSafeInteger(id) || id <= this.lastUtterance) return false;
    this.lastUtterance = id;
    return true;
  }

  private sendPcm(pcm: Int16Array): void {
    if (this.disposed || !this.listening || !this.streamId || !pcm.length) return;
    if (pcm.length > 3200 || this.pendingSamples + pcm.length > 32000) return this.fail('inputStreamFailed');
    this.pendingSamples += pcm.length;
    const bytes = new Uint8Array(pcm.length * 2),
      view = new DataView(bytes.buffer);
    pcm.forEach((sample, index) => view.setInt16(index * 2, sample, true));
    const method = 'voice.input.append';
    const params = {
      ...this.identity(),
      sequence: this.sequence++,
      audio_base64: btoa(String.fromCharCode(...bytes)),
    };
    // Keep the first requests pipelined. Handle retries in sequence order.
    const request = this.requestInput(method, params);
    this.inputTail = this.inputTail
      .then(() => this.completeInput(method, params, request))
      .catch(() => {
        if (!this.disposed) this.fail('inputStreamFailed');
      })
      .finally(() => {
        this.pendingSamples -= pcm.length;
      });
  }

  private async requestInput(method: InputMethod, params: Payload): Promise<{ error: unknown } | undefined> {
    try {
      const options = method === 'voice.input.append' ? { timeoutMs: 10000 } : undefined;
      const result = await this.transport.request<{ accepted?: boolean }>(method, params, options);
      if (!result.accepted) throw new Error('inputStreamFailed');
      return undefined;
    } catch (error) {
      return { error };
    }
  }

  private async completeInput(
    method: InputMethod,
    params: Payload,
    request = this.requestInput(method, params),
  ): Promise<void> {
    let failure = await request;
    for (const delay of INPUT_RETRY_DELAYS_MS) {
      if (!failure || this.disposed) return;
      if (!isRetryableInputError(failure.error)) throw failure.error;
      await new Promise<void>((resolve) => setTimeout(resolve, delay));
      if (this.disposed) return;
      failure = await this.requestInput(method, params);
    }
    if (failure) throw failure.error;
  }

  setListening(listening: boolean): void {
    if (this.disposed || !this.streamId || this.resuming || this.listening === listening) return;
    this.listening = false;
    this.resuming = true;
    this.inputTail = this.inputTail
      .then(async () => {
        if (this.disposed) return;
        await this.completeInput(listening ? 'voice.input.resume' : 'voice.input.pause', this.identity());
        if (this.disposed) return;
        this.listening = listening;
        this.callbacks.state(listening ? 'listening' : 'paused');
      })
      .catch(() => {
        if (!this.disposed) this.fail('inputStreamFailed');
      })
      .finally(() => {
        this.resuming = false;
      });
  }

  private fail(code: string): void {
    this.callbacks.error(code);
    this.stop();
  }

  stop(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.listening = false;
    this.capture?.stop();
    this.off.splice(0).forEach((off) => off());
    this.media?.getTracks().forEach((track) => {
      track.onended = null;
      track.stop();
    });
    if (this.requested) void this.transport.request('voice.input.stop', this.identity()).catch(() => {});
    this.callbacks.ended();
  }
}
