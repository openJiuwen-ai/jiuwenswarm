import { FRAME_MAX_BASE64_BYTES } from './frameEncoding.js';
import type { OmniMediaBatch } from './omniModelProtocol.js';

export interface OmniMediaSnapshot {
  audioAppendSequence: number;
  imageAppendSequence: number;
  hasDeferredImage: boolean;
}

export class OmniMediaSequencer {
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

  createBatch(audio: string, includeVideo: boolean, frame: string | null): OmniMediaBatch {
    const events: Array<Record<string, unknown>> = [
      {
        type: 'input_audio_buffer.append',
        audio,
      },
    ];
    const diagnostics: OmniMediaBatch['diagnostics'] = [];
    this.audioAppendSequence += 1;
    if (!includeVideo || this.videoPaused) return { events, diagnostics };

    const deferredFrame = this.deferredVideoFrame;
    this.deferredVideoFrame = null;
    if (frame && frame.length > FRAME_MAX_BASE64_BYTES) {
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

  snapshot(): OmniMediaSnapshot {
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
