import { resample } from './audioProcessing.js';
import type { QuietInputReason } from '../duplexNoticePolicy';
import type { ModelOutput } from './realtimeProtocol.js';
import { DuplexFailureState, ApplicationFailureError, type DuplexFailure, type DuplexDomain } from '../duplexFailure';
import { duplexErrorDetail } from '../duplexErrorDetail';
import { availableRealtimeProviders, DEFAULT_RESULT_SPEECH, RealtimeProtocol, type ModelTransmission, type RealtimeSessionProtocol, type RealtimeEvent, type RealtimeToolCall, type RealtimeContextIntent } from './realtimeProtocol.js';
import {
  APPROVAL_SOURCES,
  needsReceiptResponse,
  receiptSpeech,
  taskQuestionSpeech,
  type ApprovalInteraction,
  approvalCardHeader,
  spokenCardAnswer,
  spokenFormAnswer,
} from './taskPrompts.js';
import { attachDuplexAudioMeter } from '../duplexAudioMeter';
import type { RealtimeBrief } from './types.js';
import type { SileroVad, SpeechDetection } from '../../../../channels/web/frontend/src/utils/speechDetection/sileroVad';

export interface RealtimeDuplexConfig {
  provider?: import('./realtimeProtocol.js').RealtimeProvider;
  model?: string;
  restoreInstructions?: string;
  url: string;
  voice?: string;
  tools?: Array<Record<string, unknown>>;
  replyLanguage?: string;
}

export interface RealtimeToolResult {
  jobId: string;
  turnId?: string;
  question: string;
  brief: RealtimeBrief;
  callId?: string;
}

export interface RealtimeDuplexCallbacks {
  getVideoFrame: () => string | null;
  onAssistantText: (text: string, final: boolean, toolJobId?: string, responseId?: string) => void;
  onUserText: (text: string, final: boolean) => void;
  onState: (state: 'connecting' | 'listening' | 'speaking' | 'closed') => void;
  onFailure: (failure: DuplexFailure) => void;
  onIdleTimeout?: () => void;
  onImageInputUnsupported?: (reason: string) => void;
  onDiagnostic?: (event: Record<string, unknown>) => void;
  onToolResultDispatched?: (jobId: string) => void;
  onFunctionCall?: (call: RealtimeToolCall) => void;
}

export function createRealtimeDuplexSession(
  config: RealtimeDuplexConfig,
  callbacks: RealtimeDuplexCallbacks,
  onUnsupportedBrowser?: () => void,
): RealtimeDuplexSession {
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) {
    onUnsupportedBrowser?.();
    const state = new DuplexFailureState();
    state.transition('playback', 'initializing');
    throw new ApplicationFailureError(state.failure('playback', 'initialize_playback', '当前浏览器不支持 Full-duplex 音频。', undefined, 'unsupported'));
  }
  if (!config.url) {
    const state = new DuplexFailureState();
    state.transition('connection', 'configuring');
    throw new ApplicationFailureError(state.failure('connection', 'configure_connection', '请配置 Full-duplex WebSocket 地址', undefined, 'configuration'));
  }
  return new RealtimeDuplexSession(config, callbacks);
}

const INPUT_RATE = 16_000;
const OUTPUT_RATE = 24_000;
const USER_TURN_SILENCE_MS = 1_200;
const REALTIME_CLIENT_BUILD = 'qwen-silero-recovery-v2';
const INITIAL_PLAYBACK_BUFFER_MS = 400;

export class RealtimeDuplexSession {
  private readonly failureState = new DuplexFailureState(undefined, failure => this.callbacks.onFailure(failure));
  getDiagnosticState(domain: DuplexDomain): string { return this.failureState.current(domain); }
  private reportError(error: unknown, domain: DuplexDomain = 'response', operation = 'provider_event', to?: string, correlation?: string): void {
    const failure = this.failureState.failure(domain, operation, error, to, undefined,
      correlation || ((domain === 'response' || domain === 'playback') ? this.responseId || undefined : undefined));
    this.emitDiagnostic('realtime_failure', { ...failure });
    this.callbacks.onFailure(failure);
  }

  private quietInput(event: {stage:string; inputId:string; detail:string}, reason: QuietInputReason, transcription = false): void {
    this.emitDiagnostic('realtime_input_notice_suppressed', {
      reason, source: event.stage, input_id:event.inputId, detail:event.detail,
    });
    if (!this.sessionReady || reason === 'cancel_no_active') return;
    const inputId = event.inputId;
    if (inputId && this.latestInputId && inputId !== this.latestInputId) return;
    if (!transcription && this.userActivityActive) return;
    this.providerSpeechActive = false;
    this.awaitingProviderResponse = false;
    this.cardTurn = false;
    this.speechReplyPendingAt = null;
    this.flushPendingTranscriptText();
    this.failureState.transition('input', 'capturing');
    if (!this.responseActive && !this.assistantPlaying) this.callbacks.onState('listening');
    this.dispatchQueuedToolResult();
  }

  private microphone: MediaStream | null = null;
  private captureContext: AudioContext | null = null;
  private playbackContext: AudioContext | null = null;
  private captureNode: AudioWorkletNode | null = null;
  private playbackNode: AudioWorkletNode | null = null;
  private playbackGain: GainNode | null = null;
  private detachMeters: Array<() => void> = [];
  private microphoneMuted = false;
  private speakerMuted = false;
  private pending: Int16Array[] = [];
  private pendingSamples = 0;
  private sendTimer: number | null = null;
  private sessionReady = false;
  private notificationSpeechText: string | null = null;
  private notificationSpeechResponseId: string | null = null;
  private cardAnswers = new Map<string, unknown>();
  private cardAnswerKeys = new Map<string, string>();
  private pendingTranscripts = new Map<string, {
    anonymous: boolean;
    replies: Map<string, { text: string; final: boolean }>;
  }>();
  private get transcriptPending(): boolean { return this.pendingTranscripts.has(this.latestInputId); }
  private responseId: string | null = null;
  private pendingOperations: Array<{ callId: string; output: unknown; callEpoch: number | null }> = [];
  private pendingQuestions: Array<{ jobId: string; interaction: ApprovalInteraction }> = [];
  // Open approval cards (job:interaction -> header), kept in the session instructions.
  // Card identity and option labels, so the model can answer by voice in one call.
  private pendingApprovals = new Map<string, Record<string, unknown>>();
  private cardOpenedEpochs = new Map<string, number>();
  private pendingForms = new Map<string, Record<string, unknown>>();
  // While a card is open the provider does not answer speech by itself; the client adds the card's
  // status after the user's audio and then requests the reply, so the status is the last thing read.
  private cardTurn = false;
  private spokenCardCalls = new Map<string, string>();
  // The provider's automatic reply to the user's latest speech without a card: when that speech
  // ended (until the reply is created), then the reply's ID while it plays.
  private speechReplyPendingAt: number | null = null;
  private speechReplyId: string | null = null;
  // That reply when a card opened just before it: cancelled, then re-requested after the card's status.
  private staleReply: 'pending' | 'cancelling' | null = null;
  private pendingToolResults: RealtimeToolResult[] = [];
  private toolResultWaitKey = '';
  private acceptedToolResultIds = new Set<string>();
  private acceptedFunctionCallIds = new Set<string>();
  private pendingToolResponseJobId: string | null = null;
  private pendingReplyReceiptId: string | undefined;
  private responseToolJobIds = new Map<string, string>();
  private assistantPlaying = false;
  private responseActive = false;
  private pendingResponseInterrupt = false;
  private providerSpeechActive = false;
  private awaitingProviderResponse = false;
  private inputEpoch = 0;
  private toolAttempts = 0;
  private correction?: { name: string; card: Record<string, unknown> | null; source: string; input: string; callId: string; detail: string; reason: string;
    phase: 'pending' | 'requested' | 'finished'; replyId?: string; superseded?: boolean };
  private toolFailures = new Map<string, number>();
  private toolCalls = new Map<string, { epoch: number; signature: string; target: string; responseId?: string }>();
  private rejectedToolCalls = new Set<string>();
  private pendingTextTurns: Array<{ text: string; failed: boolean }> = [];
  private pendingNotices: Array<{ context: RealtimeContextIntent['context']; speech?: string; backgroundOnly: boolean }> = [];
  private latestInputId = '';
  private inputTexts = new Map<string, string>();
  private responseInputs = new Map<string, string>();
  private pendingInputToolCalls = new Map<string, RealtimeToolCall[]>();
  private playbackOperation: Promise<void> = Promise.resolve();
  private playbackGeneration = 0;
  private queuedDrainResponseId: string | null = null;
  private vad: SileroVad | null = null;
  private lifecycle = 0;
  private rejectedCandidateMs = 0;
  private interruptedResponseIds = new Set<string>();
  private lastSpeechDetectionAt = 0;
  private lastSpeechLevel = 0;
  private userSpeechMs = 0;
  private userSilenceMs = 0;
  private userActivityActive = false;
  private turnHasUserActivity = false;
  private heldOutput = new Map<string, {
    text: string;
    transcript: string;
    textItemId?: string;
    transcriptItemId?: string;
    streamedText?: string;
    audio: ModelOutput[];
  }>();
  private messageOutputItems = new Map<string, Set<string>>();
  private finishedOutputResponses = new Set<string>();
  private activeUserTurnId: string | null = null;
  private turnSequence = 0;
  private readonly protocol: RealtimeSessionProtocol;

  constructor(
    private readonly config: RealtimeDuplexConfig,
    private readonly callbacks: RealtimeDuplexCallbacks,
  ) {
    this.protocol = new RealtimeProtocol(config.provider,Boolean(config.restoreInstructions));
  }

  get supportsImageInput(): boolean {
    return this.protocol.policy.input.image;
  }

  get supportsTextInput(): boolean {
    return this.protocol.policy.input.text;
  }

  private async startVad(lifecycle: number): Promise<void> {
    this.emitDiagnostic('realtime_vad_loading', { model: 'silero-v5' });
    const { SileroVad } = await import('../../../../channels/web/frontend/src/utils/speechDetection/sileroVad');
    if (lifecycle !== this.lifecycle) return;
    const vad = new SileroVad(
      (detection) => this.handleSpeechDetection(detection),
      (message) => {
        this.userActivityActive = false;
        this.turnHasUserActivity = false;
        this.activeUserTurnId = null;
        this.emitDiagnostic('realtime_vad_error', { message });
        this.reportError(`本地人声检测暂不可用：${message}。`, 'input', 'vad_error');
      },
      (event, details) => {
        if (event === 'qwen_vad_resync') {
          this.userActivityActive = false;
          this.turnHasUserActivity = false;
          this.activeUserTurnId = null;
        }
        this.emitDiagnostic(event, details);
      },
    );
    this.vad = vad;
    try {
      await vad.start();
    } catch (error) {
      vad.stop();
      this.emitDiagnostic('realtime_vad_error', { message: String(error) });
      throw error;
    }
    if (lifecycle !== this.lifecycle) return;
    this.emitDiagnostic('realtime_vad_ready', { model: 'silero-v5' });
  }

  async start(): Promise<void> {
    const lifecycle = ++this.lifecycle;
    let startupDomain: DuplexDomain = 'input';
    let startupOperation = 'load_vad';
    try {
    this.failureState.transition('connection', 'connecting');
    this.callbacks.onState('connecting');
    this.failureState.transition('response', 'idle');
    this.failureState.transition('input', 'vad_loading');
    await this.startVad(lifecycle);
    if (lifecycle !== this.lifecycle) return;
    startupDomain = 'playback';
    startupOperation = 'initialize_playback';
    this.failureState.transition('playback', 'initializing');
    this.playbackContext = new AudioContext({ sampleRate: OUTPUT_RATE });
    await this.playbackContext.audioWorklet.addModule(new URL('./duplex-playback.js', import.meta.url));
    if (lifecycle !== this.lifecycle) return;
    this.playbackNode = new AudioWorkletNode(this.playbackContext, 'jiuwen-duplex-playback');
    this.playbackNode.port.onmessage = ({ data }) => {
      if ((data.type === 'cleared' || data.type === 'drained') && data.responseId) {
        if (!this.checkTransport(this.protocol.sendPlayback(data.responseId, data.playedMs, data.type === 'cleared'))) return;
      }
      if (data.type === 'cleared') {
        this.playbackGeneration += 1;
        this.playbackOperation = Promise.resolve();
        this.queuedDrainResponseId = null;
        this.assistantPlaying = false;
        this.failureState.settle('playback', 'idle');
        return;
      }
      if (data.type !== 'drained') return;
      if (this.queuedDrainResponseId === data.responseId) this.queuedDrainResponseId = null;
      this.assistantPlaying = false;
      this.failureState.transition('playback', 'idle', data.responseId || this.responseId || undefined);
      if (!this.responseActive) this.callbacks.onState('listening');
    };
    this.playbackGain = this.playbackContext.createGain();
    this.playbackGain.gain.value = this.speakerMuted ? 0 : 1;
    this.playbackNode.connect(this.playbackGain).connect(this.playbackContext.destination);
    this.detachMeters.push(attachDuplexAudioMeter('output', this.playbackContext, this.playbackNode));
    await this.playbackContext.resume();
    if (lifecycle !== this.lifecycle) return;
    this.failureState.transition('playback', 'idle');

    startupDomain = 'input';
    startupOperation = 'request_microphone';
    this.failureState.transition('input', 'permission');
    this.emitDiagnostic('realtime_microphone_request_started', {});
    const microphone = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    if (lifecycle !== this.lifecycle) {
      microphone.getTracks().forEach((track) => track.stop());
      return;
    }
    startupOperation = 'initialize_capture';
    this.failureState.transition('input', 'initializing');
    this.microphone = microphone;
    this.emitDiagnostic('realtime_microphone_ready', {});
    this.captureContext = new AudioContext({ sampleRate: INPUT_RATE });
    await this.captureContext.audioWorklet.addModule(new URL('/worklets/pcm-capture.js', import.meta.url));
    if (lifecycle !== this.lifecycle) return;
    const source = this.captureContext.createMediaStreamSource(this.microphone);
    this.detachMeters.push(attachDuplexAudioMeter('input', this.captureContext, source));
    this.captureNode = new AudioWorkletNode(this.captureContext, 'jiuwen-pcm-capture', this.protocol.policy.capture.workletOptions);
    this.captureNode.port.onmessage = ({ data }) => {
      const input = new Int16Array(data);
      if (this.microphoneMuted) input.fill(0);
      const pcm = resample(input, this.captureContext?.sampleRate || INPUT_RATE, INPUT_RATE);
      this.vad?.push(pcm);
      if (!this.sessionReady && this.protocol.policy.capture.requiresReady) return;
      if (this.protocol.policy.capture.immediate) {
        if (!this.microphoneMuted || this.protocol.policy.capture.silence) {
          this.sendAudio(pcm, this.protocol.policy.capture.videoWithAudio);
        }
        return;
      }
      this.pending.push(pcm);
      this.pendingSamples += pcm.length;
      const maxPending = INPUT_RATE * 2;
      while (this.pendingSamples > maxPending && this.pending.length > 1) {
        this.pendingSamples -= this.pending.shift()?.length || 0;
      }
    };
    const silent = this.captureContext.createGain();
    silent.gain.value = 0;
    source.connect(this.captureNode);
    this.captureNode.connect(silent).connect(this.captureContext.destination);
    await this.captureContext.resume();
    if (lifecycle !== this.lifecycle) return;
    this.failureState.transition('input', 'capturing');

    startupDomain = 'connection';
    startupOperation = 'connect';
    this.emitDiagnostic('realtime_websocket_connecting', {
      url: this.config.url.split('?')[0],
    });
    await this.connectModel(true);
    if (lifecycle !== this.lifecycle) return;
    this.sendTimer = window.setInterval(() => {
      if (this.protocol.policy.capture.immediate) {
        this.checkTransport(this.protocol.sendVideo(this.callbacks.getVideoFrame()));
      } else this.flush();
    }, this.protocol.policy.capture.intervalMs);
    } catch (error) {
      if (lifecycle !== this.lifecycle) return;
      const failure = this.failureState.failure(startupDomain, startupOperation, error);
      // The start caller reports the captured failure and owns the UI close transition.
      this.releaseSession();
      throw new ApplicationFailureError(failure);
    }
  }

  setMicrophoneMuted(muted: boolean): void {
    const changed = muted !== this.microphoneMuted;
    this.microphoneMuted = muted;
    this.microphone?.getAudioTracks().forEach((track) => { track.enabled = !muted; });
    if (changed && this.sessionReady) this.checkTransport(this.protocol.sendMute(muted));
    if (muted) this.pending.forEach((chunk) => chunk.fill(0));
  }

  setSpeakerMuted(muted: boolean): void {
    this.speakerMuted = muted;
    if (this.playbackGain) this.playbackGain.gain.value = muted ? 0 : 1;
  }

  stop(): void {
    this.releaseSession();
    this.callbacks.onState('closed');
  }

  private releaseSession(): void {
    this.failureState.settle('connection', 'closed');
    this.failureState.settle('input', 'stopped');
    this.failureState.settle('playback', 'stopped');
    this.failureState.settle('response', 'stopped');
    this.lifecycle += 1;
    this.vad?.stop();
    this.vad = null;
    if (this.sendTimer !== null) window.clearInterval(this.sendTimer);
    this.sendTimer = null;
    this.protocol.close();
    this.detachMeters.forEach((detach) => detach());
    this.detachMeters = [];
    this.microphone?.getTracks().forEach((track) => track.stop());
    this.microphone = null;
    void this.captureContext?.close();
    void this.playbackContext?.close();
    this.captureContext = null;
    this.playbackContext = null;
    this.pending = [];
    this.pendingSamples = 0;
    this.pendingToolResults = [];
    this.pendingOperations = [];
    this.pendingQuestions = [];
    this.pendingApprovals.clear();
    this.pendingForms.clear();
    this.cardOpenedEpochs.clear();
    this.cardTurn = false;
    this.spokenCardCalls.clear();
    this.cardAnswers.clear();
    this.cardAnswerKeys.clear();
    this.speechReplyPendingAt = null;
    this.speechReplyId = null;
    this.staleReply = null;
    this.toolResultWaitKey = '';
    this.acceptedToolResultIds.clear();
    this.acceptedFunctionCallIds.clear();
    this.pendingToolResponseJobId = null;
    this.pendingReplyReceiptId = undefined;
    this.responseToolJobIds.clear();
    this.sessionReady = false;
    this.clearNotificationSpeech();
    this.responseActive = false;
    this.pendingResponseInterrupt = false;
    this.providerSpeechActive = false;
    this.awaitingProviderResponse = false;
    this.pendingTextTurns = [];
    this.pendingNotices = [];
    this.latestInputId = '';
    this.inputTexts.clear();
    this.pendingInputToolCalls.clear();
    this.toolCalls.clear();
    this.correction = undefined;
    this.resetToolBudget();
    this.activeUserTurnId = null;
    this.userSpeechMs = 0;
    this.userSilenceMs = 0;
    this.userActivityActive = false;
    this.turnHasUserActivity = false;
    this.interruptedResponseIds.clear();
    for (const responseId of this.heldOutput.keys()) this.closeStreamedText(responseId);
    this.pendingTranscripts.clear();
    this.responseInputs.clear();
    this.heldOutput.clear();
    this.messageOutputItems.clear();
    this.finishedOutputResponses.clear();
    this.playbackGeneration += 1;
    this.playbackOperation = Promise.resolve();
    this.queuedDrainResponseId = null;
  }

  async sendTextTurn(text: string, isFresh: () => boolean = () => true): Promise<boolean> {
    if (!this.supportsTextInput) return false;
    const normalized = text.trim();
    if (!normalized || !isFresh()) return false;
    this.resetToolBudget();
    const turn = { text: normalized, failed: false };
    this.pendingTextTurns.push(turn);
    this.dispatchQueuedToolResult();
    return !turn.failed;
  }

  cancelToolTask(jobId: string, callId: string): void {
    this.pendingQuestions = this.pendingQuestions.filter(item => item.jobId !== jobId);
    this.closeApprovals(jobId);
    this.pendingToolResults = this.pendingToolResults.filter((item) => item.jobId !== jobId);
    if (this.acceptedToolResultIds.has(jobId)) return;
    this.acceptedToolResultIds.add(jobId);
    this.pendingNotices.push({ context: { kind: 'cancellation', jobId }, backgroundOnly: true });
    this.dispatchQueuedToolResult();
  }

  enqueueOperationResult(callId: string, output: unknown): void {
    const key = `operation:${callId}`;
    if (this.acceptedToolResultIds.has(key)) return;
    this.acceptedToolResultIds.add(key);
    const cardKey = this.cardAnswerKeys.get(callId);
    if (cardKey) {
      this.cardAnswerKeys.delete(callId);
      const receipt = output as {state?: string; error?: unknown; success?: boolean; ok?: boolean} | null;
      if (receipt?.error || receipt?.success === false || receipt?.ok === false
          || ['rejected', 'failed', 'incomplete'].includes(String(receipt?.state))) this.cardAnswers.delete(cardKey);
      else this.cardAnswers.set(cardKey, output);
    }
    const spokenAnswer = this.spokenCardCalls.get(callId);
    if (spokenAnswer !== undefined) {
      // The realtime model never issued this call, so its receipt goes back as a notice, not a function output.
      this.spokenCardCalls.delete(callId);
      const form = callId.startsWith('voice-form:');
      this.pendingNotices.push({ context: { kind: 'answer_receipt', answer: spokenAnswer, output, form },
        speech: receiptSpeech(output), backgroundOnly: !form && !needsReceiptResponse(output) });
      this.dispatchQueuedToolResult();
      return;
    }
    const call = this.toolCalls.get(callId);
    this.toolCalls.delete(callId);
    const receipt = output as { state?: string; error?: string } | null;
    const retryable = receipt?.state === 'rejected' && (output as { retryable?: boolean } | null)?.retryable === true;
    if (retryable) this.toolAttempts = Math.max(0, this.toolAttempts - 1);
    if (call?.epoch === this.inputEpoch && receipt?.state === 'rejected' && !retryable) {
      this.toolFailures.set(call.target, (this.toolFailures.get(call.target) || 0) + 1);
      this.rejectedToolCalls.add(call.signature);
    }
    const useCurrentReply = call !== undefined && call.epoch === this.inputEpoch && this.responseActive
      && call.responseId !== undefined && call.responseId === this.responseId
      && !this.interruptedResponseIds.has(call.responseId);
    const delivery = this.protocol.sendReceipt({ callId, output, delivery: useCurrentReply ? 'inline' : 'defer' });
    if (delivery.status === 'sent') return;
    if (delivery.status !== 'deferred') {
      this.reportTransmissionFailure(delivery, callId);
      return;
    }
    this.pendingOperations.push({ callId, output, callEpoch: call?.epoch ?? null });
    this.dispatchQueuedToolResult();
  }

  enqueueQuestion(
    jobId: string,
    interaction: ApprovalInteraction,
  ): void {
    const interactionId = interaction.id || interaction.request_id;
    if (interaction.state !== 'pending') {
      this.pendingQuestions = this.pendingQuestions.filter(item => item.jobId !== jobId
        || (!jobId && (item.interaction.id || item.interaction.request_id) !== interactionId));
      this.closeApprovals(jobId, interactionId);
      return;
    }
    if (interaction.source === 'permission_interrupt') this.closeApprovals(jobId, interactionId);
    const key = `question:${jobId}:${interactionId}`;
    if (interaction.source === 'ask_user_interrupt' && !this.pendingForms.has(key)) {
      this.cardOpenedEpochs.set(key, this.inputEpoch);
      this.pendingForms.set(key, { job_id: jobId, interaction_id: interactionId, questions: interaction.questions || [] });
      this.syncApprovalInstructions();
      if (this.protocol.policy.reply.clientRequested) this.redirectSpeechReply();
    }
    if (interaction.source && APPROVAL_SOURCES.has(interaction.source) && !this.pendingApprovals.has(key)) {
      this.cardOpenedEpochs.set(key, this.inputEpoch);
      this.pendingApprovals.set(key, approvalCardHeader(jobId, interaction));
      this.syncApprovalInstructions();
      if (this.protocol.policy.reply.clientRequested) this.redirectSpeechReply();
    }
    if (this.acceptedToolResultIds.has(key)) return;
    this.acceptedToolResultIds.add(key);
    this.pendingQuestions.push({ jobId, interaction });
    this.dispatchQueuedToolResult();
  }

  private closeApprovals(jobId: string, interactionId?: string): void {
    // Chat cards share an empty job ID; only the named interaction may close.
    let changed = false;
    for (const cards of [this.pendingApprovals, this.pendingForms]) {
      for (const [key, card] of cards) {
        if (jobId ? card.job_id === jobId : Boolean(interactionId) && key === `question::${interactionId}`) {
          cards.delete(key);
          this.cardOpenedEpochs.delete(key);
          changed = true;
        }
      }
    }
    if (changed) this.syncApprovalInstructions();
  }

  private get hasVoiceCards(): boolean {
    return this.pendingApprovals.size + this.pendingForms.size > 0;
  }

  private cardContext() {
    return { approvals: [...this.pendingApprovals.values()], forms: [...this.pendingForms.values()] };
  }

  private sessionOptions() {
    const options = {
      voice: this.config.voice,
      tools: this.config.tools,
      replyLanguage: this.config.replyLanguage,
      restoreInstructions: this.config.restoreInstructions,
      cards: this.cardContext(),
      clientResponses: this.hasVoiceCards,
      inputRate: INPUT_RATE,
      outputRate: OUTPUT_RATE,
    };
    return options;
  }

  // A card that opens while the provider answers speech finished just before it: that
  // reply was formed without the card ("已收到您的确认…继续执行"), so it is cancelled and
  // re-requested after the card's status. Notices and tool results are never speech replies.
  private redirectSpeechReply(): void {
    if (this.staleReply || this.cardTurn) return;
    if (this.speechReplyPendingAt !== null && performance.now() - this.speechReplyPendingAt < 8_000) {
      this.staleReply = 'pending';
    } else if (this.responseActive && this.speechReplyId && this.speechReplyId === this.responseId) {
      this.cancelStaleReply();
    }
  }

  private cancelStaleReply(): void {
    this.staleReply = 'cancelling';
    this.interruptResponse(this.activeUserTurnId || 'card-turn', 0, 0, 0);
  }

  private reissueStaleReply(): void {
    if (this.staleReply !== 'cancelling') return;
    this.staleReply = null;
    // That speech came before the card, so it is answered but never taken as the card's answer.
    if (!this.sendCardReply('', true)) return;
    this.emitDiagnostic('realtime_card_turn_reissued', { pending: this.pendingApprovals.size + this.pendingForms.size });
  }

  private replyForCardTurn(said: string): void {
    if (!this.cardTurn) return;
    this.cardTurn = false;
    const spoken = said && !this.pendingForms.size ? spokenCardAnswer(said, [...this.pendingApprovals.values()]) : null;
    const form = said && !this.pendingApprovals.size ? spokenFormAnswer(said, [...this.pendingForms.values()]) : null;
    if (spoken) {
      const callId = `voice-card:${spoken.interaction_id}:${this.newTurnId('answer')}`;
      this.spokenCardCalls.set(callId, spoken.answers[0]);
      this.emitDiagnostic('realtime_card_spoken_answer', { interaction_id: spoken.interaction_id, answer: spoken.answers[0] });
      this.forwardFunctionCall({
        name: 'jiuwen_task_answer', callId, parameters: { ...spoken }, task: 'jiuwen_task_answer',
        inputId: this.latestInputId, originalInstruction: said,
      });
    }
    if (form) {
      const callId = `voice-form:${this.newTurnId('answer')}`;
      this.spokenCardCalls.set(callId, form.answers[0]);
      this.emitDiagnostic('realtime_form_spoken_answer', { pending: this.pendingForms.size });
      this.forwardFunctionCall({
        name: 'jiuwen_form_answer', callId, parameters: { ...form }, task: 'jiuwen_form_answer',
        inputId: this.latestInputId, originalInstruction: said,
      });
    }
    if (!said || spoken || form) {
      // Noise, or an answer already submitted: the receipt notice speaks for it.
      this.awaitingProviderResponse = false;
      this.dispatchQueuedToolResult();
      return;
    }
    // Only client-driven replies can be redirected while a card changes.
    if (!this.protocol.policy.reply.clientRequested) return;
    if (!this.sendCardReply(said)) return;
    this.emitDiagnostic('realtime_card_turn_replied', { pending: this.pendingApprovals.size + this.pendingForms.size });
  }

  private sendCardReply(said: string, reissue = false): boolean {
    // Hold notices until this reply starts. If the card closed, still answer the speech.
    this.responseId = null;
    this.awaitingProviderResponse = true;
    this.failureState.transition('response', 'awaiting');
    const result = this.hasVoiceCards
      ? this.protocol.sendContext({ context: { kind: 'cards', ...this.cardContext(), said, beforeCard: reissue }, reply: { kind: 'answer' } })
      : this.protocol.sendContext({ reply: { kind: 'answer' } });
    if (result.status === 'sent') return true;
    this.finishRejectedResponse();
    this.reportTransmissionFailure(result, undefined, true);
    return false;
  }

  private syncApprovalInstructions(): void {
    // Before the session is ready, the initial session.update already carries them.
    if (!this.protocol.connected || !this.sessionReady) return;
    const result = this.protocol.configure(this.sessionOptions(), this.config.model);
    if (!this.checkTransport(result)) return;
    this.emitDiagnostic('realtime_approval_instructions_synced', {
      pending: this.pendingApprovals.size, pending_forms: this.pendingForms.size,
    });
  }

  enqueueToolResult(toolResult: RealtimeToolResult): boolean {
    this.pendingQuestions = this.pendingQuestions.filter(item => item.jobId !== toolResult.jobId);
    this.closeApprovals(toolResult.jobId);
    const jobId = toolResult.jobId.trim();
    const question = toolResult.question.trim();
    const summary = toolResult.brief.summary.trim().slice(0, 1600);
    const callId = toolResult.callId?.trim();
    if (!jobId || !question || !summary || this.acceptedToolResultIds.has(jobId)) return false;

    this.acceptedToolResultIds.add(jobId);
    this.pendingToolResults.push({
      jobId,
      ...(toolResult.turnId?.trim() ? { turnId: toolResult.turnId.trim() } : {}),
      question,
      brief: { ...toolResult.brief, summary },
      ...(callId ? { callId } : {}),
    });
    this.emitDiagnostic('search_result_queued', {
      job_id: jobId,
      question,
      result_kind: toolResult.brief.result_kind,
      brief_chars: summary.length,
    });
    this.dispatchQueuedToolResult();
    // Keep job IDs for the entire live session so delayed polls cannot replay an old result.
    return true;
  }

  private emitDiagnostic(event: string, details: Record<string, unknown>): void {
    this.callbacks.onDiagnostic?.({
      event: event.replace(/^qwen_/, 'realtime_'),
      client_time: new Date().toISOString(),
      client_build: REALTIME_CLIENT_BUILD,
      ...details,
    });
  }

  private resetToolBudget(): void {
    this.inputEpoch += 1;
    this.cardAnswers.clear();
    this.cardAnswerKeys.clear();
    this.toolAttempts = 0;
    // The retry may not have a response ID yet. Keep its guard until the reply ends.
    if (this.correction?.phase === 'requested') this.correction.superseded = true;
    else this.correction = undefined;
    this.toolFailures.clear();
    this.rejectedToolCalls.clear();
  }

  private requestResponse(operation = false, speech?: string): void {
    this.sendResponse(() => this.protocol.sendContext({ reply: { kind: operation ? 'operation' : 'answer', speech } }), operation, speech);
  }

  private finishRejectedResponse(): void {
    this.finishCorrection(this.responseId || '', 'failed');
    this.responseActive = false;
    this.awaitingProviderResponse = false;
    this.pendingResponseInterrupt = false;
    this.pendingToolResponseJobId = null;
    this.pendingReplyReceiptId = undefined;
    this.clearNotificationSpeech();
    if (!this.assistantPlaying) this.callbacks.onState('listening');
    this.resumeAfterFailure();
  }

  private resumeAfterFailure(): void {
    const lifecycle = this.lifecycle;
    queueMicrotask(() => {
      if (this.lifecycle === lifecycle) this.dispatchQueuedToolResult();
    });
  }

  // null means a non-card operation. undefined means there is no safe retry target.
  private correctionTarget(name: string): Record<string, unknown> | null | undefined {
    const cards = name === 'jiuwen_form_answer' ? this.pendingForms
      : name === 'jiuwen_task_answer' ? this.pendingApprovals : null;
    if (!cards) {
      if (this.hasVoiceCards || (name !== 'jiuwen_delegate' && name !== 'jiuwen_queue_manage')) return;
      return null;
    }
    if (this.pendingForms.size + this.pendingApprovals.size !== 1 || !cards.size || this.cardAnswers.size) return;
    const [key, card] = cards.entries().next().value!;
    if (this.inputEpoch > (this.cardOpenedEpochs.get(key) ?? this.inputEpoch)) return card;
  }

  private matchesCorrection(call: RealtimeToolCall): boolean {
    const fix = this.correction;
    if (!fix || call.name !== fix.name || this.correctionTarget(call.name) !== fix.card) return false;
    if (!fix.card) {
      const field = call.name === 'jiuwen_delegate' ? 'task' : 'instruction';
      return Object.keys(call.parameters).length === 1 && call.parameters[field] === this.inputTexts.get(fix.input);
    }
    const { answers, job_id, interaction_id } = call.parameters;
    if (!Array.isArray(answers) || !Array.isArray(fix.card.questions)
        || answers.length !== fix.card.questions.length) return false;
    if (call.name === 'jiuwen_form_answer') return true;
    if ((job_id !== undefined || interaction_id !== undefined)
        && (job_id !== fix.card.job_id || interaction_id !== fix.card.interaction_id)) return false;
    // A regenerated approval must agree with the user's explicit choice.
    const said = this.inputTexts.get(fix.input) || '';
    const choice = spokenCardAnswer(said, [fix.card]);
    const options = fix.card.questions[0]?.options;
    return answers.length === 1 && (answers[0] === choice?.answers[0]
      || (Array.isArray(options) && options.includes(answers[0]) && said === answers[0]));
  }

  private rejectTool(event: Extract<RealtimeEvent, {kind: 'invalid_tool'}>): void {
    const { name, callId, reason, responseId, detail } = event;
    this.emitDiagnostic('realtime_tool_call_invalid', { name, call_id: callId, reason, response_id: responseId });
    if (callId && this.acceptedFunctionCallIds.has(callId)) return;
    const input = responseId && this.responseInputs.get(responseId);
    const card = this.correctionTarget(name);
    if (event.correctable && this.protocol.policy.reply.clientRequested && !this.correction
        && responseId && responseId === this.responseId && this.responseActive
        && input && input === this.latestInputId && this.inputTexts.has(input)
        && !this.toolAttempts && card !== undefined && !this.pendingInputToolCalls.size) {
      // Wait for the whole response: a sibling call may still submit the task.
      this.correction = { name, card, source: responseId, input, callId, detail, reason, phase: 'pending' };
      return;
    }
    const fix = this.correction;
    if (fix?.callId === callId) return;
    if (fix && !fix.superseded && (fix.phase === 'requested' || fix.source === responseId)) {
      const pending = fix.phase === 'pending';
      fix.phase = 'finished';
      if (pending) this.rejectInvalidCall(fix.callId, fix.reason, fix.detail, fix.source);
    }
    this.rejectInvalidCall(callId, reason, fix?.superseded ? '' : detail, responseId);
  }

  private rejectInvalidCall(callId: string, reason: string, detail: string, responseId: string | null): void {
    if (callId) this.sendToolOutput(callId, { state: 'rejected', retryable: false, error: reason });
    if (detail) this.reportError(detail, 'task', 'execute_task', undefined, responseId || undefined);
  }

  private finishCorrection(responseId: string, status: string): void {
    const fix = this.correction;
    if (!fix || fix.phase === 'finished') return;
    if (fix.phase === 'requested') {
      if (responseId === fix.source || (fix.replyId && responseId !== fix.replyId)) return;
      if (fix.superseded) {
        this.correction = undefined;
        return;
      }
      fix.phase = 'finished';
      if (!this.toolAttempts && status === 'completed') this.reportError(fix.detail, 'task', 'execute_task');
      return;
    }
    if (fix.source !== responseId) return;
    fix.phase = 'finished';
    if (this.interruptedResponseIds.has(responseId) || fix.input !== this.latestInputId) return;
    const rejected = { state: 'rejected', error: fix.reason };
    if (status !== 'completed' || this.toolAttempts || this.pendingTextTurns.length || this.correctionTarget(fix.name) !== fix.card
        || this.providerSpeechActive || this.userActivityActive || this.pendingInputToolCalls.size) {
      this.sendToolOutput(fix.callId, { ...rejected, retryable: false });
      if (!this.toolAttempts && status === 'completed') this.reportError(fix.detail, 'task', 'execute_task');
      return;
    }
    fix.phase = 'requested';
    this.emitDiagnostic('realtime_tool_correction_requested', { name: fix.name, call_id: fix.callId, response_id: responseId, reason: fix.reason });
    const zh = this.config.replyLanguage === 'zh-CN';
    const field = fix.name === 'jiuwen_delegate' ? 'task' : 'instruction';
    const format = fix.card
      ? (zh ? '仅用 answers 数组按顺序提交明确回答，不猜测或扩大授权。'
        : 'Use only answers in question order as an array of explicit answers. Never guess or expand consent.')
      : (zh ? '逐字复制 required_arguments 中的参数。' : 'Copy required_arguments exactly as the arguments.');
    const instruction = zh
      ? '调用尚未提交。只纠正一次 ' + fix.name + '，使用新调用 ID 和有效 JSON。' + format
        + '保留原意，不调用其他工具，收到回执之前不要声称成功。'
      : 'This call was not submitted. Correct only ' + fix.name + ' once using a new call ID and valid JSON. '
        + format + ' Preserve the original request. Do not call other tools or claim success before the receipt.';
    const output = {
      ...rejected, retryable: true, instruction,
      ...(!fix.card && { required_arguments: { [field]: this.inputTexts.get(fix.input) } }),
    };
    if (!this.sendResponse(() => this.protocol.sendReceipt({ callId: fix.callId, output,
      delivery: 'output', reply: { kind: 'answer' } }), false, undefined, fix.callId)) fix.phase = 'finished';
  }

  private sendToolOutput(callId: string, output: unknown): void {
    const result = this.protocol.sendReceipt({ callId, output, delivery: 'output' });
    if (result.status !== 'sent') this.reportTransmissionFailure(result, callId);
  }

  private reportTransmissionFailure(result: ModelTransmission, callId?: string, endsResponse = false): void {
    const transmission = result;
    this.emitDiagnostic('realtime_transmission_failed', { ...transmission, call_id: callId });
    this.reportError(duplexErrorDetail(result.detail || (callId ? 'Realtime 工具回执发送未完成' : 'Realtime 消息发送未完成'),
      { status: transmission.status, call_id: callId }), 'response', callId ? 'send_tool_receipt' : 'send_response',
      endsResponse ? 'idle' : undefined, callId);
  }

  private sendResponse(send: () => ModelTransmission, operation = false, speech?: string, callId?: string): boolean {
    this.failureState.transition('response', 'awaiting');
    this.responseActive = true;
    // A late response.done for the preceding response must not free this reservation.
    this.responseId = null;
    this.pendingReplyReceiptId = callId;
    if (this.protocol.policy.reply.verbatim) this.notificationSpeechText = speech || DEFAULT_RESULT_SPEECH;
    const result = send();
    if (result.status === 'sent') return true;
    this.finishRejectedResponse();
    this.reportTransmissionFailure(result, callId, true);
    return false;
  }

  static frameIntervalMs(provider: RealtimeDuplexConfig['provider']): number | null {
    return provider && availableRealtimeProviders.includes(provider) ? RealtimeProtocol.frameIntervalMs(provider) : null;
  }

  private connectModel(startupOwnsFailure = false): Promise<void> {
    return this.protocol.connect({
      url: this.config.url, model: this.config.model, session: this.sessionOptions(),
    }, {
      onEvent: event => {
        if(event.kind==='closed' && event.startupRejected && startupOwnsFailure) return;
        this.handleEvent(event);
      },
    });
  }

  private flush(): void {
    if (this.pendingSamples === 0) return;
    const outgoing = new Int16Array(this.pendingSamples);
    let written = 0;
    while (written < outgoing.length && this.pending.length > 0) {
      const chunk = this.pending[0];
      const count = Math.min(chunk.length, outgoing.length - written);
      outgoing.set(chunk.subarray(0, count), written);
      written += count;
      this.pendingSamples -= count;
      if (count === chunk.length) this.pending.shift();
      else this.pending[0] = chunk.slice(count);
    }
    this.dispatchQueuedToolResult();
    this.sendAudio(outgoing, true);
    this.releaseFinishedUserTurn();
  }

  private releaseFinishedUserTurn(): void {
    if (!this.turnHasUserActivity || this.userActivityActive || this.userSilenceMs < USER_TURN_SILENCE_MS) return;
    this.turnHasUserActivity = false;
    this.activeUserTurnId = null;
    this.userSpeechMs = 0;
    this.userSilenceMs = 0;
    this.dispatchQueuedToolResult();
  }

  private handleSpeechDetection(detection: SpeechDetection): void {
    this.lastSpeechDetectionAt = performance.now();
    this.lastSpeechLevel = detection.level;
    this.userSpeechMs = detection.speechMs;
    this.userSilenceMs = detection.silenceMs;
    this.userActivityActive = detection.state === 'started' || detection.state === 'active';
    if (detection.state === 'candidate') this.rejectedCandidateMs = detection.speechMs;
    if (detection.state === 'idle' && this.rejectedCandidateMs) {
      this.emitDiagnostic('realtime_vad_candidate_rejected', {
        speech_ms: this.rejectedCandidateMs,
        speech_probability: detection.probability,
        noise_floor: Math.round(detection.noiseFloor),
      });
      this.rejectedCandidateMs = 0;
    }
    if (detection.state !== 'started') {
      this.interruptWhileUserSpeaking();
      this.releaseFinishedUserTurn();
      return;
    }
    this.rejectedCandidateMs = 0;
    this.turnHasUserActivity = true;
    this.activeUserTurnId = this.newTurnId('voice');
    this.interruptResponse(this.activeUserTurnId, detection.speechMs, detection.level, 80);
    this.emitDiagnostic('realtime_user_turn_started', {
      turn_id: this.activeUserTurnId,
      source: 'silero-v5',
      speech_ms: detection.speechMs,
      speech_probability: detection.probability,
      noise_floor: Math.round(detection.noiseFloor),
      audio_level: Math.round(detection.level),
    });
  }

  private checkTransport(result: ModelTransmission): boolean {
    if (result.status === 'sent') return true;
    this.reportError(result.detail || 'Realtime 发送失败，请重新连接。', 'connection', 'socket_closed');
    this.stop();
    return false;
  }

  private sendAudio(pcm: Int16Array, includeVideo: boolean): void {
    this.checkTransport(this.protocol.sendAudio(pcm, includeVideo,
      includeVideo ? this.callbacks.getVideoFrame() : null, this.userActivityActive));
  }

  private dispatchQueuedToolResult(): void {
    if (!this.pendingToolResults.length && !this.pendingOperations.length && !this.pendingQuestions.length && !this.pendingTextTurns.length && !this.pendingNotices.length) {
      this.toolResultWaitKey = '';
      return;
    }
    const reason =
      !this.protocol.connected || !this.sessionReady
        ? 'connection_not_ready'
        : this.userActivityActive || this.turnHasUserActivity || this.providerSpeechActive || this.awaitingProviderResponse
          ? 'user_speaking'
          : this.responseActive
            ? 'response_generating'
            : '';
    if (reason) {
      const jobId = this.pendingToolResults[0]?.jobId || this.pendingOperations[0]?.callId || this.pendingQuestions[0]?.jobId || 'conversation';
      const waitKey = `${jobId}:${reason}`;
      if (waitKey !== this.toolResultWaitKey) {
        this.toolResultWaitKey = waitKey;
        this.emitDiagnostic('realtime_tool_result_waiting', {
          job_id: jobId,
          reason,
          queued_count: this.pendingToolResults.length,
        });
      }
      return;
    }
    this.toolResultWaitKey = '';
    const textTurn = this.pendingTextTurns.shift();
    if (textTurn) {
      this.latestInputId = this.newTurnId('text');
      const inputId = this.latestInputId;
      this.inputTexts.set(inputId, textTurn.text);
      textTurn.failed = !this.sendResponse(() => this.protocol.sendTextReply(textTurn.text, this.callbacks.getVideoFrame()));
      if (textTurn.failed) this.inputTexts.delete(inputId);
      else this.emitDiagnostic('realtime_text_input_dispatched', { text: textTurn.text });
      return;
    }
    const notice = this.pendingNotices.shift();
    if (notice) {
      if (notice.backgroundOnly) {
        if (!this.checkTransport(this.protocol.sendContext({ context: notice.context }))) return;
        this.dispatchQueuedToolResult();
      } else this.sendResponse(() => this.protocol.sendContext({ context: notice.context, reply: { kind: 'answer', speech: notice.speech } }), false, notice.speech);
      return;
    }
    const question = this.pendingQuestions.shift();
    if (question) {
      const speech = taskQuestionSpeech(question.interaction);
      if (!this.sendResponse(() => this.protocol.sendContext({ context: { kind: 'question', ...question }, reply: { kind: 'answer', speech } }), false, speech)) return;
      this.emitDiagnostic('realtime_question_dispatched', {
        job_id: question.jobId, item_id: question.interaction.request_id,
        source: question.interaction.source,
      });
      return;
    }
    const operation = this.pendingOperations.shift();
    if (operation) {
      const stale = operation.callEpoch !== null && operation.callEpoch < this.inputEpoch;
      const reply = needsReceiptResponse(operation.output);
      const speech = receiptSpeech(operation.output);
      const send = () => this.protocol.sendReceipt({ callId: operation.callId, output: operation.output, delivery: 'queued',
        validity: stale ? 'expired' : 'current', reply: reply ? { kind: 'operation', speech } : undefined });
      if (reply) {
        if (!this.sendResponse(send, true, speech, operation.callId)) return;
      } else {
        const transmission = send();
        if (transmission.status !== 'sent') {
          this.reportTransmissionFailure(transmission, operation.callId);
          this.resumeAfterFailure();
          return;
        }
      }
      this.emitDiagnostic('realtime_tool_output_sent', { call_id: operation.callId });
      if (!reply) this.dispatchQueuedToolResult();
      return;
    }
    while (this.pendingToolResults.length > 0) {
      const toolResult = this.pendingToolResults.shift();
      if (!toolResult) return;
      this.emitDiagnostic('search_result_dispatched', {
        job_id: toolResult.jobId,
        turn_id: toolResult.turnId,
      });

      this.pendingToolResponseJobId = toolResult.jobId;
      const callEpoch = toolResult.callId ? this.toolCalls.get(toolResult.callId)?.epoch : undefined;
      const includeOutput = Boolean(toolResult.callId) && !this.acceptedToolResultIds.has(`operation:${toolResult.callId}`)
        && !(callEpoch !== undefined && callEpoch < this.inputEpoch);
      if (!this.sendResponse(() => this.protocol.announceResult({ callId: toolResult.callId || '', brief: toolResult.brief, context: {
        jobId: toolResult.jobId, turnId: toolResult.turnId, question: toolResult.question,
      }, language: this.config.replyLanguage, outputMode: includeOutput ? 'include' : 'omit' }), false, toolResult.brief.summary,
      includeOutput ? toolResult.callId : undefined)) return;
      this.callbacks.onToolResultDispatched?.(toolResult.jobId);
      this.emitDiagnostic('realtime_tool_result_returned', {
        job_id: toolResult.jobId,
        turn_id: toolResult.turnId,
        call_id: toolResult.callId,
        question: toolResult.question,
      });
      return;
    }
  }

  private handleEvent(event:RealtimeEvent):void {
    if(event.kind==='ready') {
      this.failureState.transition('connection','ready');
      this.sessionReady=true;
      if(this.microphoneMuted && !this.checkTransport(this.protocol.sendMute(true))) return;
      if(this.protocol.policy.capture.requiresReady) this.callbacks.onState('listening');
      this.dispatchQueuedToolResult();
      return;
    }
    if (event.kind === 'reply_waiting') {
      this.responseActive = true;
      this.failureState.transition('response', 'awaiting');
      return;
    }
    if (event.kind === 'reply_preempted') {
      if (!event.responseId || event.responseId === this.responseId) this.clearNotificationSpeech();
      this.pendingResponseInterrupt = false;
      if (!this.responseId) {
        this.finishCorrection('', 'cancelled');
        this.responseActive = false;
        this.failureState.transition('response', 'idle');
      }
      return;
    }
    if (event.kind === 'audio_decode_failed') {
      if (event.responseId && (this.interruptedResponseIds.has(event.responseId)
          || this.finishedOutputResponses.has(event.responseId))) {
        this.emitDiagnostic('realtime_obsolete_audio_decode_failed', { response_id: event.responseId, detail: event.detail });
        return;
      }
      this.reportError(event.detail, 'playback', 'decode_audio', undefined, event.responseId || undefined);
      return;
    }
    if(event.kind==='diagnostic') {this.emitDiagnostic(event.event,event.details);return;}
    if(event.kind==='closed') {this.stop();return;}
    if(event.kind==='idle_timeout') {
      if(this.callbacks.onIdleTimeout) this.callbacks.onIdleTimeout();
      else {this.reportError('Realtime 会话已结束，请重新连接。','connection','socket_closed');this.stop();}
      return;
    }
    if(event.kind==='connection_failure') {
      const {detail,operation}=event;
      if(operation==='socket_closed' && this.failureState.confirm('connection','closed',undefined,detail)) {
        this.stop();
        return;
      }
      if(operation==='parse_event' && (this.responseActive || this.awaitingProviderResponse)) {
        this.reportError(detail,'connection','socket_closed');this.stop();return;
      }
      this.reportError(detail,operation==='parse_event' ? 'response' : 'connection',operation);
      if (operation === 'socket_closed') this.stop();
      return;
    }
    const type=event.kind;
    // Local VAD and provider-confirmed speech use the same interruption path.
    // ASR can follow a tool-only reply for that same input, so it interrupts
    // playback/notifications only; explicit speech-start also stops generation.
    if (event.kind === 'transcript_started' || (event.kind === 'speech_activity' && !event.active))
      this.identifyTranscript(event.inputId);
    const sameInput = type === 'transcript_started' && this.transcriptPending
      && event.inputId === this.latestInputId && !!this.responseId
      && this.responseInputs.get(this.responseId) === this.latestInputId;
    if ((event.kind === 'speech_activity' && event.active)
        || (type === 'transcript_started'
          && ((this.assistantPlaying && !sameInput) || this.notificationSpeechResponseId))) {
      this.interruptResponse(('inputId' in event && event.inputId) || this.newTurnId('provider-speech'),
        0, 0, 0, 'provider_speech');
    }
    const eventResponseId='responseId' in event ? event.responseId : null;
    const responseEnd=event.kind==='reply_ended' ? 'response'
      : event.kind==='audio_ended' ? (event.endsDirectSpeech ? 'direct_audio' : 'audio') : null;
    const outputResponseId = eventResponseId || this.responseId || '';
    if(event.kind==='receipt_ack') this.emitDiagnostic('realtime_tool_output_acknowledged', {
      call_id:event.callId,item_id:event.itemId,
    });
    // A message item may precede a function call in the same response.
    // Keep message text and audio together even when the response also calls a tool.
    if (event.kind === 'message_item') {
      if (
        !this.finishedOutputResponses.has(outputResponseId) && !this.interruptedResponseIds.has(outputResponseId)) {
        const items = this.messageOutputItems.get(outputResponseId) || new Set<string>();
        items.add(event.itemId);
        this.messageOutputItems.set(outputResponseId, items);
        const held = this.heldOutput.get(outputResponseId);
        if (held) {
          this.streamMessageText(outputResponseId, held);
          const pending = held.audio;
          held.audio = [];
          for (const chunk of pending) {
            if (this.isMessageOutput(chunk.itemId, outputResponseId)) this.enqueueAudioDelta(chunk, outputResponseId || null);
            else held.audio.push(chunk);
          }
        }
      }
    }
    if ((event.kind==='output' || event.kind==='audio_ended') && this.holdResponseOutput(event.output, outputResponseId)) return;
    if (responseEnd === 'response') {
      this.releaseResponseOutput(outputResponseId, event.kind==='reply_ended' ? event.status || 'completed' : 'completed');
      this.failureState.confirm('response', 'idle', eventResponseId || this.responseId || undefined);
    }
    if ((event.kind === 'tool_call' || event.kind === 'invalid_tool') && eventResponseId && (
      this.interruptedResponseIds.has(eventResponseId)
      || (this.protocol.policy.reply.verbatim && (!this.responseActive || this.finishedOutputResponses.has(eventResponseId)))
    )) {
      this.emitDiagnostic('realtime_tool_call_stale', { response_id: eventResponseId, call_id: event.kind==='tool_call' ? event.call.callId : event.kind==='invalid_tool' ? event.callId : '' });
      return; // Cancellation may end a function call with incomplete JSON.
    }
    const functionCall = event.kind==='tool_call' ? event.call : null;
    if (functionCall && event.kind === 'tool_call') {
      if (!this.acceptedFunctionCallIds.has(functionCall.callId)) {
        this.acceptedFunctionCallIds.add(functionCall.callId);
        if (this.acceptedFunctionCallIds.size > 32) {
          const oldest = this.acceptedFunctionCallIds.values().next().value;
          if (oldest) this.acceptedFunctionCallIds.delete(oldest);
        }
        const fix = this.correction;
        if (fix) {
          const lateSource = fix.phase !== 'pending' && eventResponseId === fix.source;
          const correcting = fix.phase === 'requested' || (fix.replyId && eventResponseId === fix.replyId);
          const allowed = fix.phase === 'requested' && !fix.superseded && eventResponseId === fix.replyId
            && !this.toolAttempts && this.matchesCorrection(functionCall)
            && this.latestInputId === fix.input && !this.providerSpeechActive && !this.userActivityActive;
          if (lateSource || functionCall.callId === fix.callId || (correcting && !allowed)) {
            this.sendToolOutput(functionCall.callId, { state: 'rejected', retryable: false, error: 'Unexpected correction' });
            return;
          }
        }
        if (event.kind==='tool_call' && !event.available) {
          this.sendToolOutput(functionCall.callId, { state: 'rejected', error: 'Tool unavailable' });
          return;
        }
        this.emitDiagnostic('realtime_tool_call_received', {
          name: functionCall.name,
          call_id: functionCall.callId,
          task: functionCall.task,
          response_id: eventResponseId || '',
        });
        const args = functionCall.parameters;
        const signature = JSON.stringify([functionCall.name, Object.keys(args).sort().map(key => [key, args[key]])]);
        const target = JSON.stringify([functionCall.name, args.job_id || '', args.interaction_id || '']);
        if ((this.toolFailures.get(target) || 0) >= 3 || this.toolAttempts >= 16 || this.rejectedToolCalls.has(signature)) {
          const message = '本次操作未完成：已停止重复或超限尝试，请确认任务和要求后再试。';
          const output = { state: 'rejected', retryable: false, error: message };
          this.sendToolOutput(functionCall.callId, output);
          this.emitDiagnostic('realtime_tool_retry_stopped', { name: functionCall.name, call_id: functionCall.callId, attempt: this.toolAttempts });
          this.reportError(message, 'task', 'execute_task');
          // No response.create: a rejected-call response must not recursively drive more calls.
          return;
        }
        this.toolAttempts += 1;
        this.toolCalls.set(functionCall.callId, { epoch: this.inputEpoch, signature, target, responseId: eventResponseId || undefined });
        const correlatedInputId = this.responseInputs.get(eventResponseId || this.responseId || '');
        const inputId = correlatedInputId || (!['jiuwen_form_answer', 'jiuwen_task_answer'].includes(functionCall.name)
          && this.latestInputId
          && !this.inputTexts.has(this.latestInputId)
          && (this.providerSpeechActive || this.transcriptPending || this.awaitingProviderResponse)
          ? this.latestInputId : '');
        if (inputId && !this.inputTexts.has(inputId)) {
          const pending = this.pendingInputToolCalls.get(inputId) || [];
          pending.push(functionCall);
          this.pendingInputToolCalls.set(inputId, pending);
          this.emitDiagnostic('realtime_tool_call_waiting_for_transcript', {
            name: functionCall.name, call_id: functionCall.callId, input_id: inputId,
          });
          return;
        }
        this.forwardFunctionCall(inputId
          ? {...functionCall, inputId, originalInstruction: this.inputTexts.get(inputId)}
          : functionCall);
      }
    } else if (event.kind === 'invalid_tool') {
      this.rejectTool(event);
    } else if (type === 'session_created') {
      this.callbacks.onState('listening');
    } else if (type === 'reply_started') {
      this.pendingReplyReceiptId = undefined;
      this.awaitingProviderResponse = false;
      this.responseId = eventResponseId || this.newTurnId('response');
      if (this.correction?.phase === 'requested') this.correction.replyId ??= this.responseId;
      this.responseInputs.set(this.responseId, this.latestInputId);
      if (this.responseInputs.size > 64) this.responseInputs.delete(this.responseInputs.keys().next().value!);
      if (this.pendingToolResponseJobId) {
        this.responseToolJobIds.set(this.responseId, this.pendingToolResponseJobId);
        this.pendingToolResponseJobId = null;
        if (this.responseToolJobIds.size > 32) {
          const oldest = this.responseToolJobIds.keys().next().value;
          if (oldest) this.responseToolJobIds.delete(oldest);
        }
      }
      this.failureState.transition('response', 'generating');
      this.responseActive = true;
      if (this.pendingResponseInterrupt) {
        this.pendingResponseInterrupt = false;
        this.speechReplyPendingAt = null;
        this.speechReplyId = null;
        this.interruptedResponseIds.add(this.responseId);
        this.clearNotificationSpeech();
        this.checkTransport(this.protocol.interrupt());
        return;
      }
      if (this.protocol.policy.reply.verbatim && this.notificationSpeechText !== null) {
        this.notificationSpeechResponseId = this.responseId;
        this.finishAssistantText(this.notificationSpeechText, this.responseId);
        this.notificationSpeechText = null;
      }
      this.speechReplyId = this.speechReplyPendingAt !== null ? this.responseId : null;
      if (this.staleReply === 'pending') {
        const fresh = this.speechReplyPendingAt !== null && performance.now() - this.speechReplyPendingAt < 8_000;
        if (fresh && this.hasVoiceCards) this.cancelStaleReply();
        else this.staleReply = null;
      }
      this.speechReplyPendingAt = null;
      // Only VAD ends user speech. A model response must not re-arm interruption.
      if (this.staleReply !== 'cancelling' && !this.interruptWhileUserSpeaking()) this.callbacks.onState('speaking');
    } else if (type==='reply_cancelled') {
      this.releaseResponseOutput(outputResponseId, 'cancelled');
      this.emitDiagnostic('realtime_response_cancelled', {
        response_id: eventResponseId,
        source: eventResponseId && this.interruptedResponseIds.has(eventResponseId) ? 'local_vad' : 'provider',
        event_kind: event.kind,
      });
      if (outputResponseId) {
        this.interruptedResponseIds.add(outputResponseId);
        if (this.interruptedResponseIds.size > 64) {
          this.interruptedResponseIds.delete(this.interruptedResponseIds.values().next().value!);
        }
      }
      if (!eventResponseId || eventResponseId === this.responseId) {
        this.failureState.transition('response', 'idle', eventResponseId || this.responseId || undefined);
        this.responseActive = false;
        this.finishCorrection(outputResponseId, 'cancelled');
        this.clearPlayback();
        this.callbacks.onState('listening');
        this.reissueStaleReply();
        this.dispatchQueuedToolResult();
      }
    } else if (responseEnd) {
      // Direct Seed speech ends with audio.done and has no model response.done.
      const directSpeechDone = responseEnd === 'direct_audio'
          && this.notificationSpeechResponseId === outputResponseId;
      const endsPendingReply = responseEnd === 'response' && !this.responseId
        && (this.responseActive || this.awaitingProviderResponse)
        && Boolean(eventResponseId && !this.responseInputs.has(eventResponseId));
      const affectsActive = !eventResponseId || eventResponseId === this.responseId
        || endsPendingReply;
      if (directSpeechDone && affectsActive) {
        this.clearNotificationSpeech();
        this.responseActive = false;
        this.failureState.transition('response', 'idle', outputResponseId || undefined);
      }
      if(event.kind==='reply_ended' && event.failure) this.reportError(event.failure,'response','response_failed',undefined,eventResponseId || undefined);
      if (responseEnd === 'response' && affectsActive) {
        if (endsPendingReply || (this.protocol.policy.reply.verbatim && !this.interruptedResponseIds.has(outputResponseId)))
          this.awaitingProviderResponse = false;
        this.pendingReplyReceiptId = undefined;
        this.clearNotificationSpeech();
        this.failureState.transition('response', 'idle', eventResponseId || this.responseId || undefined);
        this.responseActive = false;
        this.pendingResponseInterrupt = false;
        if (event.kind === 'reply_ended') this.finishCorrection(outputResponseId, event.status);
        this.emitDiagnostic('realtime_response_finished', { response_id: eventResponseId, reason: event.kind==='reply_ended' ? event.status : '' });
        this.reissueStaleReply();
      }
      if (affectsActive)
        this.enqueuePlaybackDrain(eventResponseId || this.responseId);
      if ((responseEnd === 'response' || directSpeechDone) && affectsActive) this.dispatchQueuedToolResult();
    } else if (event.kind === 'speech_activity') {
      this.providerSpeechActive = event.active;
      if (event.active) this.beginTranscript(event.inputId);
      this.awaitingProviderResponse = true;
      // With a card open the provider leaves this speech unanswered; reply once its audio item exists.
      if (!event.active && this.hasVoiceCards) this.cardTurn = true;
      // Without one the provider answers by itself; a card that opens before that reply redirects it.
      else if (!event.active) this.speechReplyPendingAt = performance.now();
      this.emitDiagnostic('realtime_provider_vad', { source: type, event_kind: event.kind });
    } else if (type === 'transcript_started') {
      this.beginTranscript(event.inputId || (this.transcriptPending ? this.latestInputId : ''));
      if (!this.protocol.policy.reply.verbatim) return;
      this.failureState.transition('input', 'transcribing');
      this.resetToolBudget();
      this.awaitingProviderResponse = true;
      this.cardTurn = this.hasVoiceCards;
    } else if (event.kind === 'transcript_delta') {
      this.callbacks.onUserText(event.text, false);
    } else if (event.kind === 'transcript_failed') {
      const inputId = this.transcriptInputId(event.inputId);
      this.dispatchPendingInputToolCalls(inputId, '');
      if (inputId !== this.latestInputId && (this.transcriptPending || this.pendingTranscripts.has(inputId))) {
        this.flushPendingTranscriptText(inputId);
        if (!event.quiet) this.reportError(event.detail, 'input', 'transcribe');
        return;
      }
      if (event.quiet && this.sessionReady) {
        this.quietInput({ ...event, inputId }, event.quiet, true);
        return;
      }
      this.providerSpeechActive = false;
      this.awaitingProviderResponse = false;
      this.cardTurn = false;
      this.flushPendingTranscriptText(inputId);
      this.reportError(event.detail, 'input', 'transcribe');
      this.failureState.transition('input', 'capturing');
      this.dispatchQueuedToolResult();
    } else if (event.kind === 'transcript_completed') {
      const transcript = event.text;
      const inputId = this.transcriptInputId(event.inputId);
      const stale = inputId !== this.latestInputId && (this.transcriptPending || this.pendingTranscripts.has(inputId));
      if (!stale) this.failureState.transition('input', 'capturing');
      if (inputId && transcript.trim()) this.inputTexts.set(inputId, transcript.trim());
      if (this.inputTexts.size > 64) this.inputTexts.delete(this.inputTexts.keys().next().value!);
      if (!stale && transcript.trim() && this.protocol.policy.reply.clientRequested) this.resetToolBudget();
      this.emitDiagnostic('realtime_native_asr_completed', {
        transcript,
        has_transcript: Boolean(transcript.trim()),
      });
      this.callbacks.onUserText(transcript, true);
      this.dispatchPendingInputToolCalls(inputId, transcript.trim());
      this.flushPendingTranscriptText(inputId);
      if (stale) return;
      // With a card open the provider left this speech unanswered; reply with its words in the card notice.
      this.replyForCardTurn(transcript.trim());
      if (!this.protocol.policy.reply.clientRequested) this.dispatchQueuedToolResult();
    } else if(event.kind==='input_notice') {
      this.quietInput(event,event.quiet);
    } else if(event.kind==='image_rejected') {
      this.emitDiagnostic('realtime_image_input_unsupported',{message:event.message});
      if(event.wasSupported) this.callbacks.onImageInputUnsupported?.(event.message);
    } else if (event.kind === 'operation_failed') {
      const {operation:kind,detail,callId}=event;
      if (kind === 'receipt') {
        if (callId === this.pendingReplyReceiptId) {
          // Some providers reject the output and omit the terminal event for its continuation.
          this.reportError(detail, 'connection', 'socket_closed', undefined, callId);
          this.stop();
        } else {
          this.reportError(detail, 'response', 'send_tool_receipt', undefined, callId);
        }
        return;
      }
      if (kind === 'reply' && (!eventResponseId || eventResponseId === this.responseId)) {
        // Without response.created there is no response.done to release the reservation.
        if (this.responseActive || this.awaitingProviderResponse) {
          if (this.responseId && !eventResponseId) {
            this.reportError(detail, 'connection', 'socket_closed');
            this.stop();
            return;
          }
          this.releaseResponseOutput(outputResponseId, 'failed');
          this.finishRejectedResponse();
          this.reportError(detail, 'response', 'response_failed', 'idle');
          return;
        }
      }
      if (kind === 'unknown' && !eventResponseId && (this.responseActive || this.awaitingProviderResponse)) {
        // The provider did not identify the rejected request. A late reply could still arrive.
        this.releaseResponseOutput(outputResponseId, 'failed');
        this.reportError(detail, 'connection', 'socket_closed');
        this.stop();
        return;
      }
      if (!eventResponseId || eventResponseId === this.responseId) this.clearNotificationSpeech();
      this.releaseResponseOutput(outputResponseId, 'failed');
      this.emitDiagnostic('realtime_error', event.diagnostic);
      this.reportError(detail, 'response', 'provider_event', undefined, eventResponseId || undefined);
    }
  }

  private clearNotificationSpeech(): void {
    this.notificationSpeechText = null;
    this.notificationSpeechResponseId = null;
  }

  private clearPlayback(): void {
    this.clearNotificationSpeech();
    this.playbackGeneration += 1;
    this.playbackOperation = Promise.resolve();
    this.queuedDrainResponseId = null;
    this.assistantPlaying = false;
    this.playbackNode?.port.postMessage({type: 'clear', cancelResponse: false});
  }

  private dispatchPendingInputToolCalls(inputId: string, transcript: string): void {
    if (!inputId) return;
    const calls = this.pendingInputToolCalls.get(inputId);
    if (!calls) return;
    this.pendingInputToolCalls.delete(inputId);
    if (!transcript) {
      for (const call of calls) {
        this.sendToolOutput(call.callId, {
          state: 'rejected', error: 'No valid user input was received; the tool call was not submitted.',
        });
      }
      this.emitDiagnostic('realtime_tool_call_discarded_without_transcript', {
        input_id: inputId, call_ids: calls.map(call => call.callId),
      });
      return;
    }
    this.inputTexts.set(inputId, transcript);
    for (const call of calls) this.forwardFunctionCall({
      ...call, inputId, originalInstruction: transcript,
    });
  }

  private interruptResponse(turnId: string, speechMs: number, level: number, threshold: number,
    source = 'silero-v5'): boolean {
    if (!this.responseActive && !this.assistantPlaying) return false;
    const interruptedResponseId = this.responseId;
    if (this.pendingResponseInterrupt) return false;
    if (interruptedResponseId && this.interruptedResponseIds.has(interruptedResponseId)) return false;
    if (interruptedResponseId) {
      this.interruptedResponseIds.add(interruptedResponseId);
      const interruptedInputId = this.responseInputs.get(interruptedResponseId);
      if (interruptedInputId) this.pendingInputToolCalls.delete(interruptedInputId);
      if (this.interruptedResponseIds.size > 64) {
        this.interruptedResponseIds.delete(this.interruptedResponseIds.values().next().value!);
      }
    }
    const canCancel = this.protocol.policy.input.interrupt;
    const cancellation = this.responseActive && canCancel
      ? this.protocol.interrupt() : null;
    if (cancellation && !this.checkTransport(cancellation)) return true;
    const cancelEventSent = Boolean(cancellation && cancellation.sentPackets > 0);
    if (canCancel && this.responseActive && !interruptedResponseId) this.pendingResponseInterrupt = true;
    this.closeStreamedText(interruptedResponseId || '');
    this.heldOutput.delete(interruptedResponseId || '');
    this.messageOutputItems.delete(interruptedResponseId || '');
    this.clearPlayback();
    // response.cancel is a request, not confirmation that the provider is idle.
    this.emitDiagnostic('realtime_response_interrupted_by_user', {
      turn_id: turnId,
      response_id: interruptedResponseId,
      speech_ms: Math.round(speechMs),
      audio_level: Math.round(level),
      speech_threshold: Math.round(threshold),
      cancel_event_sent: cancelEventSent,
      source,
    });
    this.callbacks.onState('listening');
    return true;
  }

  private forwardFunctionCall(call: RealtimeToolCall): void {
    if (['jiuwen_form_answer', 'jiuwen_task_answer'].includes(call.name)) {
      const args = { ...call.parameters };
      const cards = call.name === 'jiuwen_form_answer' ? this.pendingForms : this.pendingApprovals;
      const openedEpoch = cards.size === 1 ? this.cardOpenedEpochs.get(cards.keys().next().value!) : undefined;
      if (openedEpoch !== undefined && (this.inputEpoch <= openedEpoch
          || (call.inputId && call.inputId !== this.latestInputId))) {
        this.enqueueOperationResult(call.callId, {
          state: 'rejected', error: 'The user has not answered this card. Ask its questions and wait; do not choose answers.',
        });
        return;
      }
      if (call.name === 'jiuwen_task_answer' && !('job_id' in args) && !('interaction_id' in args)) {
        const cards = [...this.pendingApprovals.values()];
        if (cards.length !== 1) {
          this.enqueueOperationResult(call.callId, {
            state: 'rejected', error: 'No unique pending confirmation card; use the on-screen card.',
          });
          return;
        }
        args.job_id = cards[0].job_id;
        args.interaction_id = cards[0].interaction_id;
        call = {...call, parameters: args};
      }
      const key = JSON.stringify([call.inputId || this.latestInputId, call.name,
        Object.keys(args).sort().map(name => [name, args[name]])]);
      if (this.cardAnswers.has(key)) {
        if (!call.callId.startsWith('voice-')) {
          const output = this.cardAnswers.get(key);
          this.sendToolOutput(call.callId, output);
        } else this.spokenCardCalls.delete(call.callId);
        return;
      }
      this.cardAnswers.set(key, {state: 'pending', message: 'Answer submission is in progress; wait for its actual receipt.'});
      this.cardAnswerKeys.set(call.callId, key);
    }
    this.callbacks.onFunctionCall?.(call);
  }

  private identifyTranscript(inputId: string): void {
    const previous = this.latestInputId;
    const pending = this.pendingTranscripts.get(previous);
    if (!inputId || !pending?.anonymous || this.pendingTranscripts.has(inputId)) return;
    // The provider assigned an ID to the same speech. Move all references together.
    this.pendingTranscripts.delete(previous);
    this.pendingTranscripts.set(inputId, { ...pending, anonymous: false });
    this.latestInputId = inputId;
    for (const [response, input] of this.responseInputs) {
      if (input === previous) this.responseInputs.set(response, inputId);
    }
    const calls = this.pendingInputToolCalls.get(previous);
    if (calls) {
      this.pendingInputToolCalls.delete(previous);
      this.pendingInputToolCalls.set(inputId, calls);
    }
  }

  private beginTranscript(inputId: string): void {
    this.latestInputId = inputId || this.newTurnId('audio');
    if (!this.transcriptPending) this.pendingTranscripts.set(this.latestInputId, { anonymous: !inputId, replies: new Map() });
    if (this.pendingTranscripts.size > 64) this.flushPendingTranscriptText(this.pendingTranscripts.keys().next().value!);
  }

  private transcriptInputId(inputId: string): string {
    // Some speech-start frames omit the item ID supplied on completion.
    if (this.pendingTranscripts.has(inputId)) return inputId;
    return this.pendingTranscripts.get(this.latestInputId)?.anonymous
      ? this.latestInputId : inputId || this.latestInputId;
  }

  private flushPendingTranscriptText(inputId = this.latestInputId): void {
    const pending = this.pendingTranscripts.get(inputId);
    if (!pending) return;
    this.pendingTranscripts.delete(inputId);
    for (const [id, { text, final }] of pending.replies) this.callbacks.onAssistantText(text, final, undefined, id || undefined);
  }

  private sendContextNotice(text: string): void {
    this.checkTransport(this.protocol.sendContext({ context: text }));
  }

  private emitAssistantText(text: string, final: boolean, jobId?: string, responseId?: string): void {
    // Only defer the matching voice reply. Playback and task announcements stay live.
    const id = responseId || '';
    const pending = this.pendingTranscripts.get(this.responseInputs.get(id) ?? this.latestInputId);
    if (pending && !jobId && id !== this.notificationSpeechResponseId) {
      pending.replies.set(id, { text, final });
      return;
    }
    this.callbacks.onAssistantText(text, final, jobId, responseId);
  }

  private finishAssistantText(text: string, responseId: string | null): void {
    if (!text) return;
    const toolJobId = this.toolJobIdForResponse(responseId);
    this.emitAssistantText(text, true, toolJobId, responseId || undefined);
    this.emitDiagnostic('realtime_answer_final', {
      realtime_answer: text,
      ...(toolJobId ? { job_id: toolJobId } : {}),
    });
    if (toolJobId) {
      this.emitDiagnostic('search_result_answered', {
        job_id: toolJobId,
        realtime_answer: text,
      });
    }
  }

  private holdResponseOutput(chunk:ModelOutput, responseId:string):boolean {
    if (this.finishedOutputResponses.has(responseId) || this.interruptedResponseIds.has(responseId)) return true;
    if (chunk.kind === 'audio' && this.isMessageOutput(chunk.itemId, responseId)) {
      if (chunk.done) return false;
      if (chunk.pcm?.length) this.enqueueAudioDelta(chunk, responseId || null);
      return true;
    }
    const output: NonNullable<ReturnType<typeof this.heldOutput.get>> =
      this.heldOutput.get(responseId) || { text: '', transcript: '', audio: [] };
    this.heldOutput.set(responseId, output);
    if (chunk.kind === 'text') output.text = chunk.done ? chunk.text || output.text : output.text + chunk.text;
    else if (chunk.kind === 'transcript') {
      if (chunk.done) output.transcript = chunk.text || output.transcript;
      else {
        const delta = chunk.text;
        if (delta.startsWith(output.transcript)) output.transcript = delta;
        else if (!output.transcript.endsWith(delta)) output.transcript += delta;
      }
    } else if (!chunk.done && chunk.pcm?.length) {
      output.audio.push(chunk);
    }
    if (chunk.kind === 'text') output.textItemId = chunk.itemId;
    else if (chunk.kind === 'transcript') output.transcriptItemId = chunk.itemId;
    this.streamMessageText(responseId, output);
    return true;
  }

  private streamMessageText(responseId: string, output: {
    text: string; transcript: string; textItemId?: string; transcriptItemId?: string; streamedText?: string;
  }): void {
    const text = output.transcript && this.isMessageOutput(output.transcriptItemId || '', responseId)
      ? output.transcript : this.isMessageOutput(output.textItemId || '', responseId) ? output.text : '';
    if (!text || output.streamedText === text) return;
    output.streamedText = text;
    this.emitAssistantText(text, false, this.toolJobIdForResponse(responseId), responseId || undefined);
  }

  private closeStreamedText(responseId: string): void {
    const pending = this.pendingTranscripts.get(this.responseInputs.get(responseId) ?? this.latestInputId);
    // Playback may still be interrupted after generation has finished.
    if (pending?.replies.get(responseId)?.final) return;
    if (pending?.replies.delete(responseId)) return;
    const text = this.heldOutput.get(responseId)?.streamedText;
    if (text) this.emitAssistantText(text, true, undefined, responseId || undefined);
  }

  private isMessageOutput(itemId:string, responseId:string):boolean {
    const items = this.messageOutputItems.get(responseId);
    if (!items) return false;
    return itemId ? items.has(itemId) || items.has('') : items.size > 0;
  }

  private releaseResponseOutput(responseId: string, status: string): void {
    this.messageOutputItems.delete(responseId);
    if (this.finishedOutputResponses.has(responseId)) return;
    const output = this.heldOutput.get(responseId);
    if (status !== 'completed') this.closeStreamedText(responseId);
    this.heldOutput.delete(responseId);
    this.finishedOutputResponses.add(responseId);
    if (this.finishedOutputResponses.size > 64) {
      this.finishedOutputResponses.delete(this.finishedOutputResponses.values().next().value!);
    }
    if (!output || status !== 'completed' || this.interruptedResponseIds.has(responseId)) return;
    this.finishAssistantText(output.transcript || output.text, responseId || null);
    for (const chunk of output.audio) this.enqueueAudioDelta(chunk, responseId || null);
  }

  private toolJobIdForResponse(responseId: string | null): string | undefined {
    return responseId ? this.responseToolJobIds.get(responseId) : undefined;
  }

  private userIsSpeakingNow(): boolean {
    // Exclude VAD's end-of-utterance hangover and stale detections after a worker stall.
    return this.userActivityActive && this.userSilenceMs < 160 && performance.now() - this.lastSpeechDetectionAt < 500;
  }

  private interruptWhileUserSpeaking(): boolean {
    if (!this.userIsSpeakingNow() || !this.activeUserTurnId) return false;
    return this.interruptResponse(this.activeUserTurnId, this.userSpeechMs, this.lastSpeechLevel, 80);
  }

  private enqueueAudioDelta(chunk:ModelOutput, responseId:string|null):void {
    if (responseId && this.interruptedResponseIds.has(responseId)) return;
    if (this.userIsSpeakingNow()) {
      this.interruptWhileUserSpeaking();
      if (responseId) this.interruptedResponseIds.add(responseId);
      this.emitDiagnostic('realtime_audio_blocked_during_speech', { response_id: responseId });
      return;
    }
    const generation = this.playbackGeneration;
    this.playbackOperation = this.playbackOperation
      .then(() => chunk.pcm)
      .then((output) => {
        if (generation !== this.playbackGeneration || !output || !this.playbackNode) return;
        if (responseId && this.interruptedResponseIds.has(responseId)) return;
        if (this.userIsSpeakingNow()) {
          this.interruptWhileUserSpeaking();
          if (responseId) this.interruptedResponseIds.add(responseId);
          this.emitDiagnostic('realtime_audio_blocked_during_speech', { response_id: responseId });
          return;
        }
        this.failureState.transition('playback', 'playing');
      this.assistantPlaying = true;
        this.playbackNode.port.postMessage(
          {
            type: 'audio',
            lane: 'normal',
            pcm: output.buffer,
            responseId,
            initialBufferMs: INITIAL_PLAYBACK_BUFFER_MS,
          },
          [output.buffer],
        );
      })
      .catch((error) => {
        const message = duplexErrorDetail(error, { stage: 'audio_decode_or_playback', response_id: responseId, pcm_samples: chunk.pcm?.length || 0 });
        this.emitDiagnostic('realtime_audio_playback_failed', { message, response_id: responseId });
        this.reportError(`Realtime 音频解码或播放失败：${message}`, 'playback', 'decode_audio', undefined, responseId || undefined);
      });
  }

  private enqueuePlaybackDrain(responseId: string | null): void {
    if (responseId && this.queuedDrainResponseId === responseId) return;
    this.queuedDrainResponseId = responseId;
    const generation = this.playbackGeneration;
    this.playbackOperation = this.playbackOperation.then(() => {
      if (generation !== this.playbackGeneration) return;
      this.playbackNode?.port.postMessage({
        type: 'drain',
        lane: 'normal',
        responseId,
      });
    });
  }

  private newTurnId(prefix: string): string {
    this.turnSequence += 1;
    return prefix + '-' + Date.now() + '-' + this.turnSequence;
  }
}
