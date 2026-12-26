import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { loadModules, webSource } from './testSupport.mjs';

const require = createRequire(new URL('../../../../channels/web/frontend/package.json', import.meta.url));
const i18n = require('i18next').createInstance();
const resources = Object.fromEntries(['zh', 'en'].map(language => [language, {
  translation: JSON.parse(readFileSync(webSource(`i18n/locales/${language}.json`), 'utf8')),
}]));
await i18n.init({ resources, lng: 'zh', fallbackLng: 'zh' });
const { DuplexFailureState, formatDuplexFailure, formatApplicationFailureContext, DUPLEX_STATES, DUPLEX_FAILURE_RULES } = await loadModules(['duplexFailure.ts',webSource('applicationPlugins/applicationFailure.ts')]);

test('every operation registered by the state diagrams has a bilingual operation-specific fallback', async () => {
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    for (const [domain,rules] of Object.entries(DUPLEX_FAILURE_RULES)) {
      for (const operation of Object.keys(rules)) {
        const state = new DuplexFailureState();
        state.transition(domain,DUPLEX_STATES[domain].find(value=>value!=='unknown'));
        const summary = formatDuplexFailure(state.failure(domain,operation,'UNCLASSIFIED_RAW_42'),i18n.t.bind(i18n));
        assert.notEqual(summary,resources[language].translation.videoLive.failure.reason[domain],`${language}:${domain}:${operation}`);
        assert.doesNotMatch(summary,/UNCLASSIFIED_RAW|videoLive\.|\{\{/);
      }
    }
  }
  await i18n.changeLanguage('zh');
});

test('known device, configuration and startup causes produce actionable bilingual summaries', async () => {
  const cases = [
    ['connection','configuring','configure_connection','请配置 Full-duplex WebSocket 地址',/尚未配置实时语音服务地址/,/service address is missing/],
    ['connection','connecting','connect','session initialization timeout',/启动超时/,/timed out during startup/],
    ['input','permission','request_microphone',new DOMException('Permission denied','NotAllowedError'),/未获准使用麦克风/,/Microphone access was not granted/],
    ['input','permission','request_microphone',new DOMException('No device','NotFoundError'),/未找到可用的麦克风/,/No usable microphone/],
    ['input','initializing','initialize_capture',new DOMException('Device busy','NotReadableError'),/麦克风无法读取/,/microphone could not be read/],
    ['screen','permission','getDisplayMedia',new DOMException('Permission denied','NotAllowedError'),/屏幕共享许可/,/Screen-sharing access/],
    ['playback','initializing','initialize_playback','browser audio unsupported',/浏览器缺少.*音频能力/,/browser lacks the audio capabilities/],
    ['screen','capturing','configure_image','image input unsupported',/模型不支持共享画面输入/,/model does not support shared-screen/],
    ['screen','stopped','configure_image','image not configured',/当前实时模型未启用图像理解/,/Image understanding is not enabled/],
  ];
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    for (const [domain,from,operation,error,zh,en] of cases) {
      const state = new DuplexFailureState(); state.transition(domain,from);
      const failure = state.failure(domain,operation,error);
      const summary = formatDuplexFailure(failure,i18n.t.bind(i18n));
      assert.match(summary,language==='zh'?zh:en);
      assert.doesNotMatch(summary,/State:|状态：|Reason:|原因：|videoLive\.|NotAllowedError|NotFoundError/);
    }
  }
  await i18n.changeLanguage('zh');
});

test('terminal connection errors show the cause and how to reconnect in both languages', async () => {
  const state = new DuplexFailureState();
  state.transition('connection','ready');
  const failure = state.failure('connection','socket_closed',{status:429,message:'Private rate limit detail'});
  for (const [language, expected] of [['zh', /断开.*重新开启语音对话/], ['en', /closed.*Start voice conversation again/]]) {
    await i18n.changeLanguage(language);
    const summary = formatDuplexFailure(failure,i18n.t.bind(i18n));
    assert.match(summary,expected);
    assert.doesNotMatch(summary,/Private rate limit detail/);
  }
  await i18n.changeLanguage('zh');
});

test('terminal task failure is distinguished from an ambiguous control request', async () => {
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    const state = new DuplexFailureState(); state.transition('task','running');
    const failed = state.failure('task','execute_task','Task failed without diagnostics','failed');
    const text = formatDuplexFailure(failed,i18n.t.bind(i18n));
    assert.match(text,language==='zh'?/后台任务执行失败/:/background task failed/);
    assert.doesNotMatch(text,/未能确认|unconfirmed|could not be confirmed|未能提交/);
    const auth = state.failure('task','execute_task',{status:401,message:'private detail'},'failed');
    const authText = formatDuplexFailure(auth,i18n.t.bind(i18n));
    assert.match(authText,language==='zh'?/任务执行失败.*验证登录凭据/:/task failed.*verify your credentials/);
    assert.doesNotMatch(authText,/private detail/);
    const control = state.failure('task','cancel','RPC timeout');
    assert.equal(control.to,'awaiting_confirmation');
    const pending = formatDuplexFailure(control,i18n.t.bind(i18n));
    assert.match(pending,language==='zh'?/请求停止任务.*规定时间/:/requesting to stop the task.*did not respond/);
    assert.doesNotMatch(pending,/任务执行失败|task failed|重试|try again/);
  }
  await i18n.changeLanguage('zh');
});

test('exhausted recovery and rejected calls explain what stopped without implying task failure', async () => {
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    for (const [domain,op,raw,zh,en] of [
      ['response','provider_event','结果播报响应冲突，已停止重试。请查看任务结果。',/任务结果语音播报.*停止自动重试/,/voice announcements.*automatic retries stopped/],
      ['task','execute_task','已停止重复或超限尝试',/重复发起.*停止继续提交/,/repeated task calls.*Further submissions stopped/],
      ['task','execute_task','返回了无效的工具调用：工具名或参数不符合约定',/缺少有效的工具名或参数.*未提交/,/valid tool name or arguments.*not submitted/],
    ]) {
      const state = new DuplexFailureState(); state.transition(domain,domain==='task'?'running':'generating');
      const failure = state.failure(domain,op,raw);
      assert.match(formatDuplexFailure(failure,i18n.t.bind(i18n)),language==='zh'?zh:en);
      assert.equal(failure.detail,raw);
    }
  }
  await i18n.changeLanguage('zh');
});

test('unknown causes still explain the failed operation without inventing root causes', async () => {
  const cases = [
    ['input','transcribing','transcribe',/语音未能转成文字/,/could not be transcribed/],
    ['input','vad_loading','load_vad',/加载人声检测组件/,/load speech detection/],
    ['response','generating','parse_event',/模型消息无法解析/,/model message could not be parsed/],
    ['playback','playing','decode_audio',/语音未能解码或播放/,/speech could not be decoded or played/],
    ['history','persisting','persist_history',/对话记录尚未确认保存/,/Saving this conversation entry is not yet confirmed/],
    ['receipt','renewing','renew',/结果订阅尚未确认续期/,/subscription renewal is not yet confirmed/],
    ['screen','capturing','encode_frame',/转换为模型可读取的图片/,/converted to an image for the model/],
    ['runtime','starting','create_conversation',/创建用于全双工的聊天/,/create a chat for full duplex/],
  ];
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    for (const [domain,from,operation,zh,en] of cases) {
      const state = new DuplexFailureState(); state.transition(domain,from);
      const failure = state.failure(domain,operation,{message:'INTERNAL_UNKNOWN_42',request_id:'private-42'});
      const summary = formatDuplexFailure(failure,i18n.t.bind(i18n));
      assert.match(summary,language==='zh'?zh:en);
      assert.doesNotMatch(summary,/INTERNAL_UNKNOWN|private-42|401|网络故障|麦克风损坏/);
      assert.match(failure.detail,/private-42/);
    }
  }
  await i18n.changeLanguage('zh');
});

test('specific semantic hints cannot hide a structured hard fault', () => {
  const state = new DuplexFailureState(); state.transition('connection','connecting');
  const failure = state.failure('connection','connect',{status:401,message:'missing WebSocket address; timeout'});
  assert.equal(failure.code,'authentication');
  assert.equal(failure.reasonKey,undefined);
  assert.match(formatDuplexFailure(failure,i18n.t.bind(i18n)),/验证登录凭据/);
});

test('diagnostic identifiers never determine an error category or specific reason', () => {
  const state=new DuplexFailureState();state.transition('input','transcribing');
  for(const token of ['401','403','429','503','invalid_api_key','unsupported_audio_format','network']) {
    for(const error of [
      {message:'recognition failed',request_id:`trace-${token}`,event_id:`event-${token}`},
      `recognition failed [request_id=trace-${token}, event_id=event-${token}]`,
      `recognition failed request_id="trace-${token}"`,
    ]) {
      const failure=state.failure('input','transcribe',error);
      assert.equal(failure.code,'unknown',JSON.stringify(error));
      assert.equal(failure.reasonKey,undefined);
      assert.match(failure.detail,new RegExp(token));
      assert.match(formatDuplexFailure(failure,i18n.t.bind(i18n)),/语音未能转成文字/);
    }
  }
});

test('explicit HTTP hard failures outrank generic request codes at every supported error boundary', () => {
  const state=new DuplexFailureState();state.transition('response','generating');
  for(const [status,expected] of [[401,'authentication'],[403,'access'],[429,'quota'],[503,'service']]) {
    for(const error of [
      {code:'invalid_request_error',status,message:'invalid_audio: invalid base64'},
      {code:'invalid_request_error',error:{status:String(status),message:'audio sample rate unsupported'}},
      {code:'invalid_request_error',payload:{error:{status,message:'invalid_audio'}}},
      {code:'invalid_request_error',error:{code:String(status),message:'invalid_audio'}},
      {code:'invalid_request_error',message:`HTTP ${status}: invalid_audio`},
    ]) {
      const failure=state.failure('response','response_failed',error);
      assert.equal(failure.code,expected,JSON.stringify(error));
      assert.notEqual(failure.reasonKey,'audio_format');
    }
  }
});

test('audio format details refine generic request and unsupported errors in both languages', async () => {
  for(const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    for(const error of [
      {code:'invalid_request_error',message:'invalid_audio: invalid base64 encoding'},
      {code:'unsupported_audio_format',message:'audio sample rate unsupported'},
      {code:'invalid_request_error',payload:{error:{code:'invalid_audio',message:'音频格式错误'}}},
      {code:'invalid_parameter',message:'采样率不支持'},
    ]) {
      const state=new DuplexFailureState();state.transition('input','transcribing');
      const failure=state.failure('input','transcribe',error);
      assert.equal(failure.reasonKey,'audio_format');
      const text=formatDuplexFailure(failure,i18n.t.bind(i18n));
      assert.match(text,language==='zh'?/音频格式.*音频编码和采样率/:/audio format.*encoding and sample rate/);
      assert.doesNotMatch(text,/invalid_request_error|base64|状态：|State:/);
    }
  }
  await i18n.changeLanguage('zh');
});

test('confirmation updates replace pending wording while retaining the original cause in details', async () => {
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    for (const [domain,from,op,to,zh,en] of [
      ['connection','ready','socket_error','ready',/现已确认连接就绪/,/now confirmed ready/],
      ['connection','ready','socket_error','closed',/现已确认连接关闭/,/now confirmed closed/],
      ['history','persisting','persist_history','ready',/记录保存成功/,/now confirmed saved/],
      ['receipt','renewing','renew','ready',/现已恢复订阅/,/now recovered/],
      ['receipt','renewing','renew','stopped',/订阅现已停止/,/subscription has now stopped/],
      ['task','running','cancel','cancelled',/现已确认任务已取消/,/now confirmed cancelled/],
    ]) {
      let updated;
      const state = new DuplexFailureState(undefined,value=>updated=value); state.transition(domain,from);
      const failure = state.failure(domain,op,'network failure req-42');
      state.transition(domain,to);
      assert.ok(updated,`${domain}:${op}`);
      assert.equal(updated.id,failure.id);
      assert.equal(updated.detail,failure.detail);
      assert.match(formatDuplexFailure(updated,i18n.t.bind(i18n)),language==='zh'?zh:en);
      assert.doesNotMatch(formatDuplexFailure(updated,i18n.t.bind(i18n)),/正在等待连接|尚未确认保存|尚未确认续期|req-42/);
    }
  }
  await i18n.changeLanguage('zh');
});

test('model settings and provider limits are explained without confusing them with background task services', async () => {
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    for (const [raw,zh,en] of [
      [{code:'invalid_api_key'},/拒绝了当前密钥/,/rejected the current key/],
      [{code:'insufficient_quota'},/服务额度不足/,/quota is exhausted/],
      [{code:'rate_limit_exceeded'},/被服务限流/,/rate-limited/],
      [{code:'invalid_voice'},/不接受当前音色/,/rejected the selected voice/],
      [{code:'model_not_found'},/找不到所配置/,/could not find the configured/],
      [{code:'invalid_audio'},/无法读取当前音频格式/,/could not read the audio format/],
    ]) {
      const state = new DuplexFailureState(); state.transition('response','generating');
      const failure = state.failure('response','response_failed',raw);
      assert.match(formatDuplexFailure(failure,i18n.t.bind(i18n)),language==='zh'?zh:en);
    }
    const state = new DuplexFailureState(); state.transition('task','running');
    const task = state.failure('task','execute_task',{code:'insufficient_quota'},'failed');
    assert.doesNotMatch(formatDuplexFailure(task,i18n.t.bind(i18n)),/实时语音|real-time voice/);
  }
  await i18n.changeLanguage('zh');
});

test('Chinese reasons explain provider errors without exposing raw diagnostics', () => {
  for (const [raw, expected] of [
    ['HTTP 401 unauthorized [request_id=private-42]', '服务未能验证登录凭据'],
    ['insufficient_quota provider_code=429', '服务额度不足'],
    ['UnrecognizedProviderFailure internal stack line 42', '本轮模型回应未能正常完成'],
  ]) {
    const state = new DuplexFailureState();
    state.transition('response', 'generating');
    const failure = state.failure('response', 'unknown_provider_operation', raw);
    const message = formatDuplexFailure(failure, i18n.t.bind(i18n));
    assert.ok(message.includes(expected), message);
    assert.equal(message.includes(raw), false);
    assert.equal(message.includes('unknown_provider_operation'), false);
    assert.equal(failure.detail, raw);
  }
});

test('specific configuration, capability and service causes beat transport words', () => {
  const state = new DuplexFailureState();
  for (const [error, code] of [
    ['请配置 Full-duplex WebSocket 地址', 'configuration'],
    ['WebSocket unsupported', 'unsupported'],
    ['HTTP 503 WebSocket service unavailable', 'service'],
    [{code:'insufficient_quota',message:'network connection failed'}, 'quota'],
    [{status:401,message:'WebSocket internal server error'}, 'authentication'],
  ]) assert.equal(state.failure('connection','connect',error).code, code);
  assert.equal(state.failure('connection','connect','WebSocket error',undefined,'configuration').code, 'configuration');
});

test('all declared domain states have bilingual labels and unknown operations stay localizable', async () => {
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    for (const [domain, states] of Object.entries(DUPLEX_STATES)) {
      for (const name of states) {
        assert.ok(resources[language].translation.videoLive.failure.state[name], `${language}:${domain}:${name}`);
        const state = new DuplexFailureState(); state.transition(domain,name);
        const failure = state.failure(domain,'unmapped_internal_operation','UNRECOGNIZED_RAW_PROVIDER');
        const text = formatDuplexFailure(failure,i18n.t.bind(i18n));
        assert.doesNotMatch(text,/videoLive\.failure\.|unmapped_internal_operation|UNRECOGNIZED_RAW_PROVIDER/);
      }
    }
  }
  await i18n.changeLanguage('zh');
});

test('English UI uses English reasons even when the provider returns Chinese', async () => {
  await i18n.changeLanguage('en');
  try {
    const state = new DuplexFailureState();
    const failure = state.failure('connection', 'socket_closed', '连接已断开');
    const message = formatDuplexFailure(failure, i18n.t.bind(i18n));
    assert.match(message, /^The real-time voice connection has closed/);
    assert.doesNotMatch(message, /连接已断开/);
    assert.equal(failure.detail, '连接已断开');
  } finally {
    await i18n.changeLanguage('zh');
  }
});

test('summary contains only the reason; state and transition are formatted for details', async () => {
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    const state = new DuplexFailureState(); state.transition('connection','ready');
    const failure = state.failure('connection','socket_closed','HTTP 401 request_id=layout-42','closed');
    const reason = formatDuplexFailure(failure,i18n.t.bind(i18n));
    assert.ok(reason.includes(resources[language].translation.videoLive.failure.reason.authentication));
    assert.doesNotMatch(reason,/^(原因：|Reason:)|状态：|State:|转移：|Transition:|影响：|Impact:|layout-42/);
    const details = formatApplicationFailureContext(failure,i18n.t.bind(i18n));
    assert.match(details,language==='zh'?/状态：连接 \/ 就绪/:/State: Connection \/ Ready/);
    assert.match(details,language==='zh'?/转移：连接已关闭 → 已关闭/:/Transition: Connection closed → Closed/);
    assert.doesNotMatch(details,/影响：|Impact:/);
  }
  await i18n.changeLanguage('zh');
});

test('operation results distinguish an unrecorded successor from a confirmed unchanged state', async () => {
  for (const language of ['zh','en']) {
    await i18n.changeLanguage(language);
    const state = new DuplexFailureState(); state.transition('connection','ready');
    const absent = state.failure('connection','socket_error','network error');
    assert.equal(absent.transitionConfirmed,true);
    assert.equal(absent.resolution,'waiting');
    assert.deepEqual(absent.waitingFor,['ready','closed']);
    const pending = formatApplicationFailureContext(absent,i18n.t.bind(i18n));
    assert.match(pending,language==='zh'?/通信发生异常 → 等待确认/:/Communication error → Awaiting confirmation/);
    assert.doesNotMatch(pending,/未观察到状态转移|就绪 →|Ready →/);
    const unchanged = state.failure('connection','socket_error','network error','ready');
    assert.equal(unchanged.transitionConfirmed,true);
    assert.match(formatApplicationFailureContext(unchanged,i18n.t.bind(i18n)),language==='zh'?/通信发生异常 → 就绪/:/Communication error → Ready/);
    const permission = new DuplexFailureState(); permission.transition('input','permission');
    const failed = permission.failure('input','request_microphone',new DOMException('Permission denied','NotAllowedError'),'stopped');
    assert.match(formatApplicationFailureContext(failed,i18n.t.bind(i18n)),language==='zh'?/设备访问未获允许 → 已停止/:/Device access not granted → Stopped/);
  }
  await i18n.changeLanguage('zh');
});
