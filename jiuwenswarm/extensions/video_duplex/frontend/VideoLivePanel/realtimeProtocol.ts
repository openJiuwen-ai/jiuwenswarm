export { DEFAULT_RESULT_SPEECH } from './taskPrompts.js';
export type { ModelTransmission } from './modelProtocolResult.js';
import type { OmniSessionOptions, ModelTransmission, ContextIntent, ReceiptIntent, ModelConnectionOptions, ModelSessionOptions } from './modelProtocolResult.js';
import { pendingApprovalInstructions, pendingFormInstructions, pendingCardTurnNotice, taskQuestionNotice, taskCancellationNotice, spokenAnswerReceiptNotice, type ApprovalInteraction } from './taskPrompts.js';
import type { RealtimeToolResultContext } from './realtimeTools.js';
import type { RealtimeBrief } from './types.js';
import type { ModelProtocolResult, ModelPort, ModelOutput, ConnectionOperation } from './modelProtocolResult.js';
import { inspectToolCall, type RealtimeFunctionCall } from './realtimeTools.js';
import { DEFAULT_REALTIME_INSTRUCTIONS, realtimeInstructions } from './realtimeInstructions.js';
import { DEFAULT_RESULT_SPEECH, TASK_OPERATION_INSTRUCTIONS, lateOperationReceiptNotice, taskResultNotice } from './taskPrompts.js';
import { getWsBase } from '../../../../channels/web/frontend/src/utils/env.js';

export function resolveRealtimeUrl(configuredUrl: string): string {
  if (/^wss?:\/\//i.test(configuredUrl)) return configuredUrl;
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const browserBase = getWsBase() || `${protocol}//${window.location.host}`;
  const base = new URL(browserBase);
  return new URL(configuredUrl, `${base.protocol}//${base.host}`).toString();
}

export type RealtimeProvider = 'qwen_omni' | 'doubao' | 'vllm_omni_ws';

interface ProviderModule {
  providerId: RealtimeProvider;
  createProtocol: () => ModelPort;
}

// Vite includes only installed adapters; neither model is a mandatory import.
const adapters = import.meta.glob<ProviderModule>(
  ['./qwenOmniProtocol.ts', './doubaoRealtimeProtocol.ts', './vllmOmniDuplexProtocol.ts'], { eager: true },
);
export const availableRealtimeProviders = Object.values(adapters).map(adapter => adapter.providerId);

function createOmniModelProtocol(provider: RealtimeProvider = 'qwen_omni'): ModelPort {
  const adapter = Object.values(adapters).find(candidate => candidate.providerId === provider);
  if (!adapter) throw new Error(`Realtime provider is not installed: ${provider}`);
  return adapter.createProtocol();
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

export interface CardContext {
  approvals: Array<Record<string, unknown>>;
  forms: Array<Record<string, unknown>>;
}
export interface RealtimeSessionOptions extends OmniSessionOptions { cards?: CardContext }
export type RealtimeContextIntent = Omit<ContextIntent, 'context'> & {
  context?: string | ({ kind: 'cards'; said: string; beforeCard: boolean } & CardContext)
    | { kind: 'question'; jobId: string; interaction: ApprovalInteraction }
    | { kind: 'cancellation'; jobId: string }
    | { kind: 'answer_receipt'; answer: string; output: unknown; form: boolean };
};
export type RealtimeToolCall = Omit<RealtimeFunctionCall, 'arguments'> & { parameters: Record<string, unknown> };

/** Session events are an independent contract, not a projection of provider events. */
export type RealtimeEvent =
  | { kind: 'ready' | 'session_created' | 'idle_timeout' | 'reply_waiting' }
  | { kind: 'closed'; startupRejected?: boolean }
  | { kind: 'diagnostic'; event: string; details: Record<string, unknown> }
  | { kind: 'connection_failure'; detail: string; operation: ConnectionOperation }
  | { kind: 'audio_decode_failed'; responseId: string | null; detail: string }
  | { kind: 'reply_started' | 'reply_cancelled' | 'reply_preempted'; responseId: string | null }
  | { kind: 'reply_ended'; responseId: string | null; status: string; failure?: string }
  | { kind: 'audio_ended'; responseId: string | null; endsDirectSpeech: boolean; output: ModelOutput }
  | { kind: 'message_item'; responseId: string | null; itemId: string }
  | { kind: 'output'; responseId: string | null; output: ModelOutput }
  | { kind: 'receipt_ack'; callId: string; itemId: string }
  | { kind: 'speech_activity'; active: boolean; inputId: string; stage: string }
  | { kind: 'transcript_started'; inputId: string }
  | { kind: 'transcript_delta'; text: string }
  | { kind: 'transcript_completed'; inputId: string; text: string }
  | { kind: 'transcript_failed'; inputId: string; stage: string; detail: string; quiet: import('../duplexNoticePolicy').QuietInputReason | null }
  | { kind: 'input_notice'; inputId: string; stage: string; detail: string; quiet: import('../duplexNoticePolicy').QuietInputReason }
  | { kind: 'image_rejected'; message: string; wasSupported: boolean }
  | { kind: 'operation_failed'; responseId: string | null; operation: 'reply' | 'receipt' | 'unknown';
      callId: string; detail: string; diagnostic: Record<string, unknown> }
  | { kind: 'tool_call'; responseId: string | null; call: RealtimeToolCall; available: boolean }
  | { kind: 'invalid_tool'; reason: string; correctable: boolean; responseId: string | null; name: string; callId: string; detail: string };
export type RealtimeConnectionOptions = Omit<ModelConnectionOptions, 'session'> & { session: RealtimeSessionOptions };
export type RealtimeCallbacks = { onEvent: (event: RealtimeEvent) => void };

/** Shared protocol entry point; task/card state remains in the shared session. */
export class RealtimeProtocol implements RealtimeSessionProtocol {
  private readonly model: ModelPort;
  private tools?:Array<Record<string,unknown>>;
  private sessionOptions: RealtimeSessionOptions | null = null;
  private sessionModel?: string;
  private imagePromptUpdateAttempted = false;
  get connected(): boolean { return this.model.connected; }
  connect(options: RealtimeConnectionOptions, callbacks: RealtimeCallbacks): Promise<void> {
    this.restoring=Boolean(options.session.restoreInstructions);
    this.tools=options.session.tools;
    this.sessionOptions = options.session;
    this.sessionModel = options.model;
    this.imagePromptUpdateAttempted = false;
    return this.model.connect({ ...options, url: resolveRealtimeUrl(options.url), session: this.prepareSession(options.session, false) }, {
      onResult: result => {
        const event = this.sessionEvent(result, this.tools);
        if (event) callbacks.onEvent(event);
      },
    });
  }
  private prepareSession(options: RealtimeSessionOptions, hasReceivedImage = this.model.hasSentImage): ModelSessionOptions {
    return {
      voice: options.voice, tools: options.tools, inputRate: options.inputRate, outputRate: options.outputRate,
      fallbackSpeech: DEFAULT_RESULT_SPEECH,
      clientResponses: options.clientResponses, restoring: Boolean(options.restoreInstructions),
      instructions: realtimeInstructions({ ...options, extraInstructions: [options.extraInstructions,
        options.cards && pendingApprovalInstructions(options.cards.approvals),
        options.cards && pendingFormInstructions(options.cards.forms)].filter(Boolean).join('\n') }, true,
        this.model.replaceDefaultInstructions(DEFAULT_REALTIME_INSTRUCTIONS.join('\n')), hasReceivedImage),
    };
  }
  private syncImageInstructions(): ModelTransmission | null {
    if (!this.model.hasSentImage || this.imagePromptUpdateAttempted || !this.sessionOptions) return null;
    const result = this.model.configure(this.prepareSession(this.sessionOptions, true), this.sessionModel);
    if (result.status === 'sent') this.imagePromptUpdateAttempted = true;
    return result;
  }
  private sessionEvent(result: ModelProtocolResult, tools?: Array<Record<string, unknown>> ): RealtimeEvent | null {
    switch (result.kind) {
      case 'model_failure':
        if (['image_before_audio', 'stale_request'].includes(result.reason)) return null;
        if (result.reason === 'idle_timeout') return { kind: 'idle_timeout' };
        if (result.reason === 'response_conflict') return { kind: 'reply_waiting' };
        if (result.reason === 'response_superseded') return { kind: 'reply_preempted', responseId: result.responseId };
        return { kind: 'operation_failed', responseId: result.responseId, callId: result.callId,
          operation: result.reason === 'receipt_rejected' ? 'receipt' : result.reason === 'response_rejected' ? 'reply' : 'unknown',
          detail: result.detail, diagnostic: result.diagnostic };
      case 'ready': case 'closed': case 'diagnostic': case 'connection_failure': case 'idle_timeout':
      case 'audio_decode_failed': case 'reply_waiting': case 'session_created': case 'reply_started':
      case 'reply_cancelled': case 'reply_ended': case 'audio_ended': case 'message_item': case 'output':
      case 'receipt_ack': case 'speech_activity': case 'transcript_started': case 'transcript_delta':
      case 'transcript_completed': case 'transcript_failed': case 'input_notice': case 'image_rejected':
        return result;
      case 'tool_candidate': break;
      default: { const unhandled: never = result; return unhandled; }
    }
    const candidate = normalizeCardAnswers({ type: 'response.function_call_arguments.done', ...result.candidate,
      call_id: result.candidate.callId });
    const { name, callId } = result.candidate;
    const call = inspectToolCall(name, callId, candidate.arguments);
    const available = !tools || tools.some(tool =>
      (tool.function as { name?: string } | undefined)?.name === name.trim() || tool.name === name.trim());
    if (!('reason' in call)) {
      const { arguments: argumentsText, ...identity } = call;
      return { kind: 'tool_call', responseId: result.responseId,
        call: { ...identity, parameters: JSON.parse(argumentsText) as Record<string, unknown> },
        available };
    }
    return { kind: 'invalid_tool', responseId: result.responseId, name: name.trim(), callId: callId.trim(), reason: call.reason,
      correctable: available && call.reason !== 'unknown_tool' && call.reason !== 'invalid_call_id',
      detail: `${this.name}返回了无效的工具调用：工具名或参数不符合约定，未提交此调用`
        + ` [stage=${result.stage}, reason=${call.reason}, name=${name}, call_id=${callId}, response_id=${result.responseId || ''}]` };
  }
  configure(options: RealtimeSessionOptions, model?: string): ModelTransmission {
    this.sessionOptions = options;
    this.sessionModel = model;
    const accepted=this.model.configure(this.prepareSession(options), model);
    if(accepted.status === 'sent') this.tools=options.tools;
    return accepted;
  }
  sendPlayback(responseId: string, playedMs: number, cleared: boolean): ModelTransmission {
    return this.model.sendPlayback(responseId, playedMs, cleared);
  }
  sendVideo(frame: string | null): ModelTransmission {
    const result = this.model.sendVideo(frame);
    return this.syncImageInstructions() || result;
  }
  sendMute(muted: boolean): ModelTransmission { return this.model.sendMute(muted); }
  sendTextReply(text: string, frame?: string | null): ModelTransmission {
    const result = this.model.sendTextReply(text, frame);
    return this.syncImageInstructions() || result;
  }
  sendContext(intent: RealtimeContextIntent): ModelTransmission {
    const source = intent.context;
    const context = typeof source === 'string' || !source ? source
      : source.kind === 'question' ? taskQuestionNotice(source)
        : source.kind === 'cancellation' ? `Background context only; do not announce: ${taskCancellationNotice(source.jobId)}`
          : source.kind === 'answer_receipt' ? spokenAnswerReceiptNotice(source.answer, source.output, source.form)
        : [source.approvals.length ? pendingCardTurnNotice(source.approvals, source.said, source.beforeCard) : '',
          pendingFormInstructions(source.forms, source.said, source.beforeCard)].filter(Boolean).join('\n');
    return this.model.sendContext({ context, reply: this.prepareReply(intent.reply) });
  }
  private prepareReply(reply?: import('./modelProtocolResult.js').ReplyIntent) {
    return reply && { ...reply, speech: reply.speech || DEFAULT_RESULT_SPEECH,
      instructions: reply.kind === 'operation' ? TASK_OPERATION_INSTRUCTIONS : undefined };
  }
  sendReceipt(intent: ReceiptIntent & { output: unknown }): ModelTransmission {
    return this.model.sendReceipt({ ...intent, reply: this.prepareReply(intent.reply), output: JSON.stringify(intent.output),
      fallbackContext: lateOperationReceiptNotice(intent.output) });
  }
  interrupt(): ModelTransmission { return this.model.interrupt(); }
  announceResult(intent: ResultAnnouncement): ModelTransmission {
    const { callId, brief, context, language, outputMode } = intent;
    return this.model.sendResult({ callId, outputMode, speech: brief.summary,
      context: taskResultNotice(brief, context.question, language, context.jobId),
      output: JSON.stringify({ ...brief, task_context: { job_id: context.jobId, turn_id: context.turnId,
        original_question: context.question.slice(0, 1_000) } }),
    });
  }
  sendAudio(pcm: Int16Array, video: boolean, frame: string | null, speaking: boolean) {
    const result = this.model.sendAudio(pcm, video, frame, speaking);
    return this.syncImageInstructions() || result;
  }

  constructor(provider: RealtimeProvider = 'qwen_omni', private restoring=false) {
    this.model = createOmniModelProtocol(provider);
  }

  get policy():SessionPolicy {
    const capabilities=this.model.capabilities;
    return {
      input:{image:this.model.supportsImageInput,text:capabilities.supportsTextInput,
        interrupt:capabilities.supportsInterrupt !== false},
      capture:{immediate:capabilities.immediateAudio,intervalMs:capabilities.tickMs,
        requiresReady:this.model.waitForReady(this.restoring),
        silence:capabilities.sendSilence===true,videoWithAudio:capabilities.videoWithAudio===true,
        workletOptions:capabilities.captureOptions},
      reply:{clientRequested:capabilities.clientControlsReplies,verbatim:capabilities.directSpeech},
    };
  }
  static frameIntervalMs(provider?: RealtimeProvider): number {
    return createOmniModelProtocol(provider).capabilities.frameIntervalMs;
  }
  private get name(): string { return this.model.name; }

  close(): void { this.model.close(); }
}

export type { ModelOutput } from './modelProtocolResult.js';

export interface SessionPolicy {
  readonly input:Readonly<{image:boolean;text:boolean;interrupt:boolean}>;
  readonly capture:Readonly<{immediate:boolean;intervalMs:number;requiresReady:boolean;
    silence:boolean;videoWithAudio:boolean;workletOptions:AudioWorkletNodeOptions|undefined}>;
  readonly reply:Readonly<{clientRequested:boolean;verbatim:boolean}>;
}

/** Session intentions and unified events; no native model event or packet builders. */
export interface RealtimeSessionProtocol {
  readonly connected:boolean;
  readonly policy:SessionPolicy;
  connect(options:RealtimeConnectionOptions,callbacks:RealtimeCallbacks):Promise<void>;
  close():void;
  configure(options:RealtimeSessionOptions,model?:string):ModelTransmission;
  sendPlayback(responseId:string,playedMs:number,cleared:boolean):ModelTransmission;
  sendVideo(frame:string|null):ModelTransmission;
  sendMute(muted:boolean):ModelTransmission;
  sendAudio(pcm:Int16Array,video:boolean,frame:string|null,speaking:boolean):ModelTransmission;
  sendTextReply(text:string,frame?:string|null):ModelTransmission;
  sendContext(intent:RealtimeContextIntent):ModelTransmission;
  sendReceipt(intent:ReceiptIntent & {output:unknown}):ModelTransmission;
  announceResult(intent:ResultAnnouncement):ModelTransmission;
  interrupt():ModelTransmission;
}

export interface ResultAnnouncement {
  callId: string;
  brief: RealtimeBrief;
  context: RealtimeToolResultContext;
  language?: string;
  outputMode: 'include' | 'omit';
}
