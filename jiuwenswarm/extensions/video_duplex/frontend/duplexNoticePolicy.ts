import { duplexErrorFacts } from './duplexErrorDetail';

export type QuietInputReason = 'no_input' | 'empty_commit' | 'cancel_no_active';
type InputStage = 'transcription' | 'provider' | 'response';
const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === 'object' ? value as Record<string, unknown> : {};

const emptyInputCodes = new Set(['empty_audio', 'no_audio', 'no_speech', 'no_valid_audio', 'no_valid_speech', 'audio_empty']);
const emptyCommitCodes = new Set(['input_audio_buffer_commit_empty', 'input_audio_buffer_too_short']);
const actionableFaults = [
  /\b(?:401|403|429|5\d\d)\b|unauthori[sz]ed|forbidden|invalid.?api.?key|quota|rate.?limit|额度|限流/i,
  /permission|notallowederror|notfounderror|notreadableerror|权限|设备.*(?:不可用|不存在)/i,
  /network|socket|connection|request.?timeout|ETIMEDOUT|ECONN|ENOTFOUND|broken.pipe|断开|连接失败/i,
  /internal.?error|server.?error|service.?(?:error|unavailable)|服务异常|服务不可用/i,
  /base64|decode|decoding|corrupt|unsupported|not.support|sample.?rate|codec|音频解码|音频损坏|不支持|采样率/i,
  /audio.?format|invalid.?audio|audio.?invalid|audio.?capture.?failed|\bTTS\b|output_audio|音频格式/i,
  /(?:device|microphone).*(?:not found|unavailable|missing)|no (?:audio |input )?(?:device|microphone)/i,
];
const emptyInputMessages = [
  /\bno (?:valid|usable|detectable) (?:audio|speech|voice)\b/i,
  /\bno (?:audio|speech|voice)(?: data)?(?: (?:was )?(?:received|detected|found|provided|input)|[.!]?\s*$)/i,
  /\bempty audio\b|\binput audio buffer (?:is )?empty\b/i,
  /(?:未|没有)(?:接收|收到|检测|识别|采集|获取)到?(?:任何|可供识别的|可用的?|有效的?)?(?:音频|语音|人声)(?:输入|数据|信号|信息|活动|[，。；,.!\s]|$)/i,
  /无有效的?(?:音频|语音|人声)(?:输入|数据|信号|信息|活动|[，。；,.!\s]|$)/i,
];

/** Only known empty-input outcomes are quiet. Malformed audio and service faults are actionable. */
export function quietDuplexInputReason(error: unknown, stage: InputStage): QuietInputReason | null {
  const data = record(error), payload = record(data.payload), nested = record(data.error || payload.error);
  const codes = [data.code, nested.code, payload.code]
    .filter(value => typeof value === 'string' || typeof value === 'number').map(value => String(value).toLowerCase());
  const messages = [typeof error === 'string' ? error : undefined,
    data.message, nested.message, payload.message, data.detail, nested.detail]
    .filter(value => typeof value === 'string').join(' ');
  const detail = duplexErrorFacts(error).text;
  const statuses = [data.status, nested.status, payload.status, ...codes].map(String);
  if (statuses.some(value => /^(401|403|429|5\d\d)$/.test(value))) return null;
  if (actionableFaults.some(pattern => pattern.test(detail))) return null;
  if (stage === 'provider' && (codes.includes('response_cancel_not_active')
    || /^(?:Cancellation failed: )?no active response(?: found)?[.!]?$/i.test(messages.trim()))) return 'cancel_no_active';
  if (codes.some(code => emptyCommitCodes.has(code))) return 'empty_commit';
  if (codes.some(code => emptyInputCodes.has(code))) return 'no_input';
  if (emptyInputMessages.some(pattern => pattern.test(messages || detail))) return 'no_input';
  if (stage === 'transcription'
    && /(?:audio|speech|utterance)(?: (?:input|segment|duration|buffer|is|was))* (?:is )?too short|(?:音频|语音)(?:时长|片段)?(?:过短|太短)/i.test(messages))
    return 'empty_commit';
  return null;
}

/** A generic NotAllowedError is ambiguous; only explicit picker cancellation is quiet. */
export function quietScreenPickerReason(error: unknown, elapsedMs: number, timeoutMs: number): 'cancelled' | 'picker_timeout' | null {
  const data = record(error), name = String(data.name || ''), message = String(data.message || '');
  if (!['NotAllowedError', 'AbortError'].includes(name)) return null;
  if (/system|policy|security|hardware|failed to|could not start|设备|系统|策略/i.test(message)) return null;
  if (/user (?:cancelled|canceled)|cancelled by (?:the )?user|permission dismissed|picker.*(?:cancel|dismiss)|用户.*取消|取消.*(?:选择|共享)/i.test(message))
    return 'cancelled';
  if (elapsedMs >= timeoutMs && (name === 'AbortError' || /picker|selection|timed out|选屏|选择.*超时/i.test(message)))
    return 'picker_timeout';
  return null;
}
