import { duplexErrorDetail, duplexErrorFacts } from './duplexErrorDetail';
import { ApplicationFailureError, formatApplicationFailure, isApplicationFailure, type ApplicationFailure, type FailureCode } from '../../../channels/web/frontend/src/applicationPlugins/applicationFailure';
export { ApplicationFailureError } from '../../../channels/web/frontend/src/applicationPlugins/applicationFailure';

export const DUPLEX_STATES = {
  runtime: ['unknown', 'idle', 'starting', 'active'],
  connection: ['unknown', 'awaiting_confirmation', 'configuring', 'initializing', 'connecting', 'ready', 'closed'],
  input: ['unknown', 'vad_loading', 'permission', 'initializing', 'capturing', 'transcribing', 'stopped'],
  response: ['unknown', 'idle', 'awaiting', 'generating', 'stopped'],
  playback: ['unknown', 'initializing', 'idle', 'playing', 'stopped'],
  task: ['unknown', 'awaiting_confirmation', 'rejected', 'submitting', 'queued', 'running', 'waiting_user', 'cancelling', 'cancelled', 'completed', 'failed'],
  history: ['unknown', 'awaiting_confirmation', 'accepting', 'persisting', 'ready'],
  receipt: ['unknown', 'subscribing', 'renewing', 'ready', 'unconfirmed', 'stopped'],
  screen: ['unknown', 'idle', 'permission', 'capturing', 'stopped'],
} as const;
export type DuplexDomain = keyof typeof DUPLEX_STATES;
export interface DuplexFailure extends ApplicationFailure { domain: DuplexDomain }

export function isDuplexFailure(value: unknown): value is DuplexFailure {
  return isApplicationFailure(value) && value.namespace === 'videoLive.failure' && Object.prototype.hasOwnProperty.call(DUPLEX_STATES, value.domain);
}

function httpFailure(value: string | number): FailureCode {
  const status = String(value).trim();
  if (status === '401') return 'authentication';
  if (status === '403') return 'access';
  if (status === '429') return 'quota';
  if (/^5\d\d$/.test(status)) return 'service';
  return 'unknown';
}

function classify(text: string): FailureCode {
  const http = httpFailure(text);
  if (http !== 'unknown') return http;
  const explicitStatus = text.match(/\b(?:HTTP(?:\/\d(?:\.\d)?)?(?:\s+error)?|(?:http[_ -]?)?status(?:[_ -]?code)?|(?:provider[_ -]?)?code)\s*[:=]?\s*(401|403|429|5\d\d)\b/i);
  if (explicitStatus) return httpFailure(explicitStatus[1]);
  if (/screen_limit=/.test(text)) return 'screen_limit';
  if (/first_frame_unavailable/.test(text)) return 'first_frame';
  if (/not_ready|尚未就绪/i.test(text)) return 'not_ready';
  if (/unauthorized|invalid.?api.?key|authentication|鉴权|认证失败/i.test(text)) return 'authentication';
  if (/forbidden|access.denied/i.test(text)) return 'access';
  if (/quota|rate.?limit|额度|限流|配额/i.test(text)) return 'quota';
  if (/notallowederror|permission.denied|权限/i.test(text)) return 'permission';
  if (/aborterror|cancelled|canceled|取消.*共享/i.test(text)) return 'cancelled';
  if (/not.configured|missing.*(key|model|url|endpoint)|未配置|请配置/i.test(text)) return 'configuration';
  if (/image not configured|image understanding.*not enabled|图像理解.*未启用/i.test(text)) return 'configuration';
  if (/not.support|unsupported|不支持/i.test(text)) return 'unsupported';
  if (/invalid.parameter|invalid_request|参数|invalid.voice/i.test(text)) return 'parameter';
  if (/ModelServingError|InternalError/i.test(text)) return 'service';
  if (/timeout|timed.out|超时/i.test(text)) return 'timeout';
  if (/ENOTFOUND|EAI_AGAIN|getaddrinfo|\bDNS\b/i.test(text)) return 'address';
  if (/network|websocket|socket|connection|连接|断开/i.test(text)) return 'connection';
  return 'unknown';
}

/** Structured status/code/name take precedence over diagnostic text. */
export function classifyDuplexFailure(error: unknown): FailureCode {
  const facts = duplexErrorFacts(error);
  // Actual HTTP failures outrank broad provider envelopes such as invalid_request_error.
  for (const value of [...facts.statuses, ...facts.codes]) {
    const code = httpFailure(value);
    if (code !== 'unknown') return code;
  }
  const classified = [...facts.codes, ...facts.names].map(value => classify(String(value)));
  const hard = ['authentication','access','quota','service'];
  const typedHard = classified.find(code => hard.includes(code));
  if (typedHard) return typedHard;
  const textCode = classify(facts.text);
  if (hard.includes(textCode)) return textCode;
  return classified.find(code => code !== 'unknown') || textCode;
}

/** Select a safe, localizable explanation from facts; diagnostic text never becomes the summary. */
function specificReason(domain: DuplexDomain, from: string, operation: string, error: unknown, code: FailureCode, to: string): string | undefined {
  const text = duplexErrorFacts(error).text;
  // Terminal task facts outrank wording that implies an unconfirmed request.
  if (domain === 'task' && operation === 'execute_task' && to === 'failed')
    return code === 'unknown' ? 'task_failed' : 'task_failed_cause';
  if (code === 'permission' && domain === 'input') return 'microphone_permission';
  if (code === 'permission' && domain === 'screen') return 'screen_permission';
  // Refine broad request/capability envelopes, but never replace a hard fault.
  if (['unknown','parameter','unsupported'].includes(code) && ['input','response','playback'].includes(domain)
    && /invalid_audio|audio.*(?:format|decode|corrupt)|base64.*invalid|invalid.*base64|采样率.*不支持|音频格式.*(?:错误|不支持)/i.test(text))
    return 'audio_format';
  if (code === 'unsupported' && operation === 'initialize_playback') return 'browser_audio_unsupported';
  if (code === 'unsupported' && operation === 'configure_image') return 'model_image_unsupported';
  if (code === 'configuration' && operation === 'configure_image') return 'model_image_disabled';
  if (code === 'configuration' && domain === 'connection') {
    if (/(?:missing|not.configured|请配置|未配置).*(?:websocket|wss?:|地址|endpoint|url)/i.test(text)) return 'missing_address';
    if (/(?:missing|not.configured|未配置|请配置).*(?:api.?key|密钥)/i.test(text)) return 'missing_key';
    if (/(?:missing|not.configured|未配置|请配置).*(?:model|模型)/i.test(text)) return 'missing_model';
  }
  if (code === 'timeout' && domain === 'connection' && ['configuring','initializing','connecting'].includes(from))
    return 'startup_timeout';
  if (domain === 'task' && operation === 'execute_task' && code === 'parameter'
    && /无效的工具调用/.test(text)) return 'invalid_tool_call';
  const mediaService = ['connection','input','response','playback'].includes(domain);
  if (mediaService && code === 'authentication' && /invalid.?api.?key|incorrect.?api.?key|api.?key.*invalid/i.test(text)) return 'invalid_service_key';
  if (mediaService && code === 'quota') {
    if (/insufficient_quota|quota.*(?:exhaust|exceed)|额度不足|余额不足/i.test(text)) return 'quota_exhausted';
    if (/rate.?limit|too many requests|请求过于频繁|限流/i.test(text)) return 'rate_limited';
  }
  if (mediaService && code === 'parameter' && /invalid.voice|voice.*(?:invalid|not found)|音色.*(?:无效|不存在)/i.test(text)) return 'invalid_voice';
  // Do not let textual hints override a known authorization, service or transport fault.
  if (code !== 'unknown') return undefined;
  if (mediaService && /model_not_found|model.*does not exist/i.test(text)) return 'model_unavailable';
  if (domain === 'input' && ['request_microphone','initialize_capture'].includes(operation)) {
    if (/NotFoundError|no (?:input |audio )?device|microphone.*not found/i.test(text)) return 'microphone_missing';
    if (/NotReadableError|device.*(?:busy|in use)|could not start audio/i.test(text)) return 'microphone_busy';
  }
  if (domain === 'response' && operation === 'provider_event' && /结果播报响应冲突，已停止重试/.test(text)) return 'announcement_conflict';
  if (domain === 'task' && operation === 'execute_task' && /已停止重复或超限尝试/.test(text)) return 'tool_retry_limit';
  if (domain === 'screen' && operation === 'getDisplayMedia') {
    if (/NotReadableError/.test(text)) return 'screen_unreadable';
    if (/InvalidStateError/.test(text)) return 'screen_inactive';
    if (/SecurityError/.test(text)) return 'screen_security';
  }
  return undefined;
}

type FailureRule = { next: 'retain' | 'remote' | string; observe?: string[] };
const retain: FailureRule = { next: 'retain' };
const remote: FailureRule = { next: 'remote', observe: ['queued', 'running', 'waiting_user', 'cancelling', 'cancelled', 'completed', 'failed'] };
/** Named rules describe failure outcomes; no unknown operation silently becomes a waiting state. */
export const DUPLEX_FAILURE_RULES: Record<DuplexDomain, Record<string, FailureRule>> = {
  runtime: { start_session: {next:'idle'}, stop_session: {next:'idle'}, create_conversation: retain, report_error: retain },
  connection: {
    configure_connection: {next:'closed'}, 'video.realtime.config': {next:'closed'},
    realtime_session_create: {next:'closed'}, realtime_session_start: {next:'closed'}, connect: {next:'closed'},
    socket_closed: {next:'closed'}, gateway_closed: {next:'closed'},
    socket_error: {next:'awaiting_confirmation',observe:['ready','closed']}, provider_event: retain,
  },
  input: {load_vad:{next:'stopped'}, request_microphone:{next:'stopped'}, initialize_capture:{next:'stopped'},
    vad_error:retain, transcribe:{next:'capturing'}, mute_microphone:retain},
  playback: {initialize_playback:{next:'stopped'}, decode_audio:{next:'retain',observe:['idle','stopped']}, mute_speaker:retain},
  response: {provider_event:{next:'retain',observe:['idle','stopped']}, parse_event:retain, send_response:{next:'idle'}, send_tool_receipt:retain, update_context:retain, response_failed:{next:'idle'}},
  task: {execute_task:{next:'rejected'}, cancel:remote, next:remote, before:remote, preempt:remote, cancel_session:remote,
    jiuwen_delegate:remote,jiuwen_research:remote,jiuwen_queue_manage:remote,jiuwen_task_query:remote,
    jiuwen_task_cancel:remote,jiuwen_task_modify:remote,jiuwen_task_reorder:remote,jiuwen_task_answer:remote,
    jiuwen_form_answer:remote},
  history: {persist_history:{next:'awaiting_confirmation',observe:['ready']}},
  receipt: {subscribe:{next:'unconfirmed',observe:['ready','stopped']},renew:{next:'unconfirmed',observe:['ready','stopped']}},
  screen: {configure_image:retain,getDisplayMedia:retain,videoTrack:retain,attachStream:retain,
    first_frame:retain,encode_frame:retain,preview_play:retain,stop_screen:{next:'stopped'}},
};
let failureSequence = 0;
const failurePrefix = Date.now().toString(36);

/** Follow-up observations update only the matching operation, preserving its original snapshot. */
export class DuplexFailureState {
  private states: Partial<Record<DuplexDomain, string>> = {};
  private pending = new Map<string, {failure:DuplexFailure; observe:string[]}>();
  constructor(private scope?: ApplicationFailure['scope'], private onUpdate?: (failure:DuplexFailure)=>void) {}

  current(domain: DuplexDomain): string { return this.states[domain] || 'unknown'; }

  transition(domain: DuplexDomain, state: string, correlation?: string): void {
    const observed = (DUPLEX_STATES[domain] as readonly string[]).includes(state) ? state : 'unknown';
    this.states[domain] = observed;
    if (observed === 'unknown') return;
    this.confirm(domain,observed,correlation);
  }

  confirm(domain: DuplexDomain, observed: string, correlation?: string, detail?: string): number {
    if (!(DUPLEX_STATES[domain] as readonly string[]).includes(observed) || observed === 'unknown') return 0;
    let confirmed = 0;
    for (const [id, item] of this.pending) {
      if (item.failure.domain !== domain || !item.observe.includes(observed)) continue;
      if (item.failure.correlation !== correlation) continue;
      this.pending.delete(id);
      confirmed++;
      this.onUpdate?.({...item.failure,to:observed,transitionConfirmed:true,resolution:'confirmed',
        waitingFor:undefined,revision:(item.failure.revision || 0)+1, ...(detail ? {detail} : {})});
    }
    return confirmed;
  }

  settle(domain: DuplexDomain, state: string): void {
    const correlations = new Set([...this.pending.values()].filter(item=>item.failure.domain===domain).map(item=>item.failure.correlation));
    if (!correlations.size) this.transition(domain,state);
    for (const key of correlations) this.transition(domain,state,key);
  }

  failure(domain: DuplexDomain, operation: string, error: unknown, to?: string, code?: FailureCode, correlation?: string): DuplexFailure {
    if (error instanceof ApplicationFailureError && isDuplexFailure(error.failure))
      return { ...error.failure, ...(this.scope ? { scope: { ...this.scope } } : {}) } as DuplexFailure;
    const rules = DUPLEX_FAILURE_RULES[domain];
    const from = this.current(domain), rule = Object.prototype.hasOwnProperty.call(rules,operation) ? rules[operation] : undefined;
    const failureCode = code || classifyDuplexFailure(error);
    let next = to || rule?.next || 'diagnostic_gap';
    if (next === 'remote') next = ['authentication','access','quota','permission','configuration','parameter','unsupported','not_ready','cancelled'].includes(failureCode)
      ? from : 'awaiting_confirmation';
    if (next === 'retain') next = from;
    const valid = (DUPLEX_STATES[domain] as readonly string[]).includes(next) && next !== 'unknown';
    const waiting = valid && (next === 'awaiting_confirmation' || next === 'unconfirmed');
    const failure: DuplexFailure = { kind:'application_failure',version:1,namespace:'videoLive.failure',
      id:`duplex-${failurePrefix}-${++failureSequence}`,revision:0,
      domain,from,to:valid ? next : 'diagnostic_gap',operation,code:failureCode,
      reasonKey:specificReason(domain,from,operation,error,failureCode,next),
      result:operation === 'socket_closed' || operation === 'gateway_closed' ? 'closed' : failureCode,
      transitionConfirmed:valid,resolution:!valid ? 'untracked' : waiting ? 'waiting' : 'confirmed',
      ...(waiting ? {waitingFor:[...(rule?.observe || [])]} : {}),
      ...(!valid ? {trackingIssue:rule || to ? 'missing_state' as const : 'missing_rule' as const} : {}),
      ...(correlation ? {correlation} : {}),detail:duplexErrorDetail(error),
      ...(this.scope ? {scope:{...this.scope}} : {}),
    };
    if (to && valid) this.states[domain] = next;
    if (rule?.observe && valid && (waiting || next === from)) {
      this.pending.set(failure.id!,{failure,observe:rule.observe});
      if (this.pending.size > 128) this.pending.delete(this.pending.keys().next().value!);
    }
    return failure;
  }
}

export function formatDuplexFailure(failure: DuplexFailure,
  translate: (key: string, options?: Record<string, string>) => string): string {
  return formatApplicationFailure(failure, translate);
}
