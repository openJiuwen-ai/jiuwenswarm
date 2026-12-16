import type { QuietInputReason } from '../duplexNoticePolicy';

export type RealtimeErrorKind = 'image_before_audio' | 'response_superseded' | 'response_conflict'
  | 'idle_timeout' | 'response_rejected' | 'receipt_rejected' | 'stale_request' | 'other';

export type ModelDiagnostic = { event: string; details: Record<string, unknown> };
export type ConnectionOperation = 'connect' | 'socket_error' | 'socket_closed' | 'parse_event';

/** Business results contain no native packet or encoded audio. Diagnostics remain opaque. */
export type ModelOutput = {
  kind: 'text' | 'transcript' | 'audio';
  done: boolean;
  text: string;
  itemId: string;
  pcm?: Int16Array;
};

export interface ModelConnectionOptions {
  url: string;
  model?: string;
  session: ModelSessionOptions;
}

export interface ModelConnectionCallbacks {
  onResult: (result: ModelProtocolResult) => void;
}

export interface ModelTransmission {
  status: 'sent' | 'not_sent' | 'partial' | 'deferred';
  detail?: string;
  sentPackets: number;
  /** Protocol admission only, never task completion. */
  awaitingAcknowledgement: boolean;
}

export interface OmniSessionOptions {
  voice?: string;
  tools?: Array<Record<string, unknown>>;
  inputRate: number;
  outputRate: number;
  replyLanguage?: string;
  restoreInstructions?: string;
  extraInstructions?: string;
  /** The client requests replies itself, so the provider must not create them automatically. */
  clientResponses?: boolean;
}

/** Complete instructions are assembled before entering a model adapter. */
export interface ModelSessionOptions {
  voice?: string;
  tools?: Array<Record<string, unknown>>;
  inputRate: number;
  outputRate: number;
  instructions: string;
  fallbackSpeech: string;
  restoring: boolean;
  clientResponses?: boolean;
}

export interface OmniCapabilities {
  supportsTextInput: boolean;
  clientControlsReplies: boolean;
  directSpeech: boolean;
  immediateAudio: boolean;
  sendSilence?: boolean;
  videoWithAudio?: boolean;
  preservesToolCalls?: boolean;
  supportsInterrupt?: boolean;
  supportsImageInput?: boolean;
  outputSampleRateFromEvent?: boolean;
  tickMs: number;
  frameIntervalMs: number;
  captureOptions?: AudioWorkletNodeOptions;
}


export type ModelToolCandidate = { name: string; callId: string; arguments: unknown };

export type ModelProtocolResult =
  | {kind:'ready'}
  | {kind:'connection_failure';detail:string;operation:ConnectionOperation}
  | {kind:'closed';startupRejected?:boolean}
  | {kind:'diagnostic';event:string;details:Record<string,unknown>}
  | {kind:'idle_timeout'}
  | { kind: 'audio_decode_failed'; responseId: string | null; detail: string }
  | { kind: 'reply_waiting' }
  | { kind: 'session_created' }
  | { kind: 'reply_started' | 'reply_cancelled'; responseId: string | null }
  | { kind: 'reply_ended'; responseId: string | null; status: string; failure?: string }
  | { kind: 'audio_ended'; responseId: string | null; endsDirectSpeech: boolean; output: ModelOutput }
  | { kind: 'message_item'; responseId: string | null; itemId: string }
  | { kind: 'output'; responseId: string | null; output: ModelOutput }
  | { kind: 'tool_candidate'; responseId: string | null; candidate: ModelToolCandidate; stage: string }
  | { kind: 'receipt_ack'; callId: string; itemId: string }
  | { kind: 'speech_activity'; active: boolean; inputId: string; stage: string }
  | { kind: 'transcript_started'; inputId: string }
  | { kind: 'transcript_delta'; text: string }
  | { kind: 'transcript_completed'; inputId: string; text: string }
  | { kind: 'transcript_failed'; inputId: string; stage: string; detail: string; quiet: QuietInputReason | null }
  | { kind: 'input_notice'; inputId: string; stage: string; detail: string; quiet: QuietInputReason }
  | { kind: 'image_rejected'; message: string; wasSupported: boolean }
  | { kind: 'model_failure'; responseId: string | null; reason: RealtimeErrorKind; callId: string;
      detail: string; diagnostic: Record<string, unknown> };

export type ReplyIntent = { kind: 'answer' | 'operation'; speech?: string };
export type ContextIntent = { context?: string; reply?: ReplyIntent };
export type ModelReplyIntent = ReplyIntent & { instructions?: string };
export type ModelContextIntent = { context?: string; reply?: ModelReplyIntent };
export type ReceiptIntent = {
  callId: string;
  delivery: 'inline' | 'defer' | 'queued' | 'output';
  validity?: 'current' | 'expired';
  reply?: ReplyIntent;
};
export type ModelReceiptIntent = Omit<ReceiptIntent, 'reply'> & { output: string; fallbackContext: string; reply?: ModelReplyIntent };

export type ModelResultInput = {callId:string; output:string; context:string; speech?:string; outputMode: 'include' | 'omit'};

/** Protocol entry can issue operations, never inspect or assemble wire packets. */
export interface ModelPort {
  readonly name:string;
  readonly connected:boolean;
  readonly supportsImageInput:boolean;
  readonly hasSentImage:boolean;
  readonly capabilities:Readonly<OmniCapabilities>;
  connect(options:ModelConnectionOptions, callbacks:ModelConnectionCallbacks):Promise<void>;
  close():void;
  configure(options:ModelSessionOptions,model?:string):ModelTransmission;
  replaceDefaultInstructions(defaults:string):string;
  waitForReady(restore:boolean):boolean;
  sendPlayback(responseId:string,playedMs:number,cleared:boolean):ModelTransmission;
  sendVideo(frame:string|null):ModelTransmission;
  sendMute(muted:boolean):ModelTransmission;
  sendAudio(pcm:Int16Array,video:boolean,frame:string|null,speaking:boolean):ModelTransmission;
  sendTextReply(text:string,frame?:string|null):ModelTransmission;
  sendContext(intent:ModelContextIntent):ModelTransmission;
  sendReceipt(intent:ModelReceiptIntent):ModelTransmission;
  interrupt():ModelTransmission;
  sendResult(input:ModelResultInput):ModelTransmission;
}
