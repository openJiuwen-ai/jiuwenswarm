import type { JiuwenDiveBridge } from '../../types/electron';
import type { SpeechDetection } from '../../utils/speechDetection/sileroVad';
import { transcribeTaskAudio } from '../taskAsr/useTaskAsr';
import { BrowserPcmCapture } from '../voice/pcmCapture';

const SAMPLE_RATE = 16_000;
const FRAME = 512; // One Silero v5 decision per 32 ms of mono PCM.
const PRE_ROLL = 64 * FRAME;
const MAX_IPC_SAMPLES = 16_384;
const MAX_WAIT_MS = 20_000;

export type JiuwenDiveStatus = 'starting' | 'listening' | 'hearing' | 'partial' | 'transcribing' | 'running' | 'question';
export type JiuwenDiveError = 'setup' | 'microphone' | 'detection' | 'transcription' | 'backlog' | 'tooLong'
  | 'offline' | 'busy' | 'rejected' | 'interrupted' | 'uncertain' | 'model' | 'speechModel' | 'permissions' | 'blocked';

function wav(samples: Int16Array): Blob {
  const buffer = new ArrayBuffer(44 + samples.byteLength);
  const view = new DataView(buffer);
  const label = (at: number, text: string) =>
    new Uint8Array(buffer, at, text.length).set(new TextEncoder().encode(text));
  label(0, 'RIFF');
  view.setUint32(4, buffer.byteLength - 8, true);
  label(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, SAMPLE_RATE, true);
  view.setUint32(28, SAMPLE_RATE * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  label(36, 'data');
  view.setUint32(40, samples.byteLength, true);
  samples.forEach((sample, i) => view.setInt16(44 + i * 2, sample, true));
  return new Blob([buffer], { type: 'audio/wav' });
}

/** The worker is asynchronous. Cut at the detected frame, not at the newest microphone packet. */
class Utterance {
  private samples = new Int16Array(30 * SAMPLE_RATE + PRE_ROLL);
  private offset = 0;
  private length = 0;
  private sent = 0;

  append(pcm: Int16Array) {
    if (this.length + pcm.length > this.samples.length) return false;
    this.samples.set(pcm, this.length);
    this.length += pcm.length;
    return true;
  }

  detect(state: SpeechDetection['state'], stream: boolean) {
    if (this.offset + FRAME > this.length) return false;
    this.offset += FRAME;
    if (state === 'ended') {
      if (!this.samples.subarray(0, this.offset).some(value => value !== 0)) return false;
      const chunk = this.samples.slice(this.sent, this.offset);
      this.discard(this.offset);
      this.sent = 0;
      return chunk;
    }
    if (stream && (state === 'started' || state === 'active') && this.offset - this.sent >= 6 * FRAME) {
      const chunk = this.samples.slice(this.sent, this.offset);
      this.sent = this.offset;
      return chunk;
    }
    // Confirmation may lag the first syllable by over a second. Keep two
    // seconds even for long noisy candidates, without discarding newer PCM.
    if ((state === 'idle' || state === 'candidate') && this.offset > PRE_ROLL) {
      this.discard(this.offset - PRE_ROLL);
    }
  }

  private discard(count: number) {
    this.samples.copyWithin(0, count, this.length);
    this.offset -= count;
    this.length -= count;
  }
}

export class JiuwenDiveSession {
  readonly id = crypto.randomUUID();
  private readonly controller = new AbortController();
  private readonly speech = new Utterance();
  private stream?: MediaStream;
  private capture?: BrowserPcmCapture;
  private vad?: { stop(): void };
  private unsubscribe?: () => void;
  private streaming = false;
  private running?: number;
  private revision = 0;
  private pending = 0;
  private earlier: { text: string; at: number }[] = [];
  private question?: string;
  private possibleStop = false;
  private voicedFrames = 0;
  private quietFrames = 0;
  private processing = Promise.resolve();

  constructor(
    private bridge: JiuwenDiveBridge,
    private status: (state: JiuwenDiveStatus, command?: string) => void,
    private ended: (error?: JiuwenDiveError) => void,
  ) {}

  async start() {
    const { signal } = this.controller;
    let failure: JiuwenDiveError = 'offline';
    try {
      this.unsubscribe = this.bridge.onInterrupted(id => {
        if (this.id === id) void this.stop();
      });
      const result = await this.bridge.start(this.id);
      if (signal.aborted) return;
      if (result !== 'ready' && result !== 'streaming') {
        return this.stop(result === 'cancelled' ? undefined : result);
      }
      this.streaming = result === 'streaming';

      failure = 'detection';
      const { SileroVad } = await import('../../utils/speechDetection/sileroVad');
      if (signal.aborted) return;
      const vad = new SileroVad(
        detection => this.detect(detection),
        () => void this.stop('detection'),
        event => {
          // A dropped packet would invalidate all subsequent utterance boundaries.
          if (event === 'qwen_vad_resync') void this.stop('detection');
        },
      );
      this.vad = vad;
      await vad.start();
      if (signal.aborted) return;
      failure = 'microphone';
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      if (signal.aborted) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      this.stream = stream;
      const lost = () => void this.stop('microphone');
      const tracks = stream.getAudioTracks();
      if (!tracks.length || tracks.some(track => track.readyState === 'ended')) return lost();
      tracks.forEach(track => { track.onended = lost; });
      this.capture = new BrowserPcmCapture(stream, pcm => {
        if (!this.speech.append(pcm)) return void this.stop('tooLong');
        vad.push(pcm);
      }, lost);
      await this.capture.start();
      if (!signal.aborted) this.status('listening');
    } catch {
      await this.stop(failure);
    }
  }

  private beginSpeech() {
    ++this.revision;
    this.status('hearing');
    if (this.running === undefined) return;
    // Pause once, immediately. Keep the existing audio queue intact if more
    // speech arrives before the interrupted action has acknowledged the pause.
    this.running = undefined;
    this.processing = Promise.all([this.processing, this.bridge.pause(this.id)]).then(([, ok]) => {
      if (!ok) return this.stop('interrupted');
    }).catch(() => this.stop('uncertain'));
  }

  private detect({ state, probability, level, speechMs }: SpeechDetection) {
    const { signal } = this.controller;
    if (signal.aborted) return;
    let stopOnly = false;
    if (state === 'candidate' || state === 'idle') {
      // One-word stops may never reach the normal eight-frame speech gate.
      // Allow these to interrupt, but never send them to the action planner.
      const voiced = probability >= 0.45 && level >= 80;
      this.voicedFrames = voiced ? this.voicedFrames + 1 : 0;
      const briefSpeech = (speechMs >= 64 && this.voicedFrames >= 4) || (speechMs >= 32 && this.voicedFrames >= 5);
      if (!this.possibleStop && briefSpeech) {
        this.possibleStop = true;
        this.beginSpeech();
      }
      if (this.possibleStop) {
        this.quietFrames = voiced ? 0 : this.quietFrames + 1;
        if (this.quietFrames >= 20) {
          state = 'ended';
          stopOnly = true;
        }
      }
    }
    if (state === 'started' && !this.possibleStop) this.beginSpeech();
    if (state === 'started' || state === 'ended') {
      this.possibleStop = false;
      this.voicedFrames = 0;
      this.quietFrames = 0;
    }
    const chunk = this.speech.detect(state, this.streaming);
    if (chunk === false) return void this.stop('detection');
    if (!chunk) return;
    const final = state === 'ended';
    if (!this.revision) return void this.stop('detection');
    const revision = this.revision;
    const at = performance.now();
    if (++this.pending > (this.streaming ? 12 : 3)) return void this.stop('backlog');
    this.processing = this.processing.then(async () => {
      if (signal.aborted) return;
      if (performance.now() - at > MAX_WAIT_MS) return this.stop('backlog');
      if (final && !this.streaming && revision === this.revision) this.status('transcribing');
      let text: string | null = '';
      if (this.streaming) {
        for (let i = 0; i < chunk.length; i += MAX_IPC_SAMPLES) {
          const part = chunk.length <= MAX_IPC_SAMPLES ? chunk : chunk.slice(i, i + MAX_IPC_SAMPLES);
          const last = final && i + part.length === chunk.length;
          text = await this.bridge.audio(this.id, part, last);
          if (signal.aborted) return;
          if (text === null) return this.stop('transcription');
          if (!last && text && revision === this.revision && !stopOnly) this.status('partial', text);
        }
      } else {
        text = await transcribeTaskAudio(wav(chunk), signal);
      }
      this.pending--;
      if (signal.aborted) return;
      if (!final) return;
      if (!text && !this.streaming) return this.stop('setup');
      if (performance.now() - (this.earlier[0]?.at ?? at) > MAX_WAIT_MS) return this.stop('backlog');
      if (text && (stopOnly || revision !== this.revision)) {
        // Even an older transcript can be a stop. Ask only the worker's stop
        // detector before waiting for the next utterance to complete.
        const result = await this.bridge.run(this.id, text, true);
        if (signal.aborted) return;
        if (result === 'voiceStop') return this.stop();
        if (result !== 'superseded') return this.stop('uncertain');
      }
      if (stopOnly || !text) {
        this.earlier = [];
        if (revision === this.revision) this.listen();
        return;
      }
      if (revision !== this.revision) {
        // Only combine complete, unsubmitted phrases from uninterrupted speech.
        this.earlier.push({ text, at });
        if (this.earlier.length >= 3) return this.stop('backlog');
        return;
      }
      const command = [...this.earlier.map(item => item.text), text].join('\n');
      this.earlier = [];
      void this.act(command, revision);
    }).catch(() => this.stop('transcription'));
  }

  private listen() {
    if (this.question) this.status('question', this.question);
    else this.status('listening');
  }

  private async act(command: string, revision: number) {
    this.running = revision;
    this.question = undefined;
    this.status('running', command);
    try {
      const result = await this.bridge.run(this.id, command);
      if (this.controller.signal.aborted) return;
      if (result === 'voiceStop') return this.stop();
      if (typeof result === 'object') {
        if (revision === this.revision) {
          this.question = result.question;
          this.listen();
        }
        return;
      }
      if (result !== 'done' && result !== 'superseded') return this.stop(result);
      if (revision === this.revision) this.listen();
    } catch {
      return this.stop('uncertain');
    } finally {
      if (this.running === revision) this.running = undefined;
    }
  }

  async stop(error?: JiuwenDiveError) {
    if (this.controller.signal.aborted) return;
    this.controller.abort();
    this.earlier = [];
    this.unsubscribe?.();
    this.capture?.stop();
    this.stream?.getTracks().forEach(track => {
      track.onended = null;
      track.stop();
    });
    this.vad?.stop();
    const result = await this.bridge.stop(this.id).catch(() => 'uncertain');
    this.ended(result === 'uncertain' ? 'uncertain' : error);
  }
}
