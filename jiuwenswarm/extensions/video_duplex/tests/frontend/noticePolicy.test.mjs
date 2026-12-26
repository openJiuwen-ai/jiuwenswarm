import assert from 'node:assert/strict';
import test from 'node:test';
import { loadModules } from './testSupport.mjs';

const {quietDuplexInputReason,quietScreenPickerReason}=await loadModules(['duplexNoticePolicy.ts']);

test('only definite empty input and expected cancellation outcomes are quiet', () => {
  for (const error of [
    {code:'empty_audio',message:'没有收到可供识别的音频'},
    {code:'no_speech',message:'No speech detected'},
    {error:{code:'asr_error',message:'No valid audio'}},
    new Error('未接收到有效音频'),
    '没有接收到有效音频输入',
    {code:'input_audio_buffer_commit_empty',message:'Expected at least 100ms of audio, but buffer only has 0.00ms'},
  ]) assert.ok(quietDuplexInputReason(error,'provider'),JSON.stringify(error));
  assert.equal(quietDuplexInputReason('The audio is too short','transcription'),'empty_commit');
  assert.equal(quietDuplexInputReason('The audio is too short','response'),null);
  assert.equal(quietDuplexInputReason({code:'response_cancel_not_active'},'provider'),'cancel_no_active');
});

test('permissions, malformed audio, transport faults and service failures remain actionable', () => {
  for (const error of [
    new DOMException('Permission denied','NotAllowedError'),
    {code:'empty_audio',status:401,message:'No valid audio received'},
    {code:503,message:'empty audio'},
    {code:'empty_audio',message:'quota exceeded; no speech detected'},
    {code:'empty_audio',message:'invalid audio format'},
    {code:'empty_audio',message:'invalid base64 encoding'},
    {code:'empty_audio',message:'TTS audio is empty'},
    {code:'REQUEST_TIMEOUT',message:'No valid audio received'},
    {code:'audio_capture_failed',message:'No valid audio received'},
    {code:'empty_audio',message:'WebSocket connection closed'},
    'ASR service unavailable',
    'No audio device available',
    'Unknown ASR processing error',
  ]) assert.equal(quietDuplexInputReason(error,'transcription'),null,JSON.stringify(error));
});

test('diagnostic IDs do not turn quiet input into an actionable fault', () => {
  for (const id of ['trace-401','trace-503','network','invalid_audio_format']) {
    assert.equal(quietDuplexInputReason({code:'empty_audio',message:'No valid audio',request_id:id},'transcription'),'no_input');
    assert.equal(quietDuplexInputReason(`No valid audio [request_id=${id}]`,'transcription'),'no_input');
  }
});

test('screen permission ambiguity is retained while explicit picker cancellation is quiet', () => {
  assert.equal(quietScreenPickerReason(new DOMException('Cancelled by user','NotAllowedError'),200,55000),'cancelled');
  assert.equal(quietScreenPickerReason(new DOMException('Screen selection timed out','AbortError'),60000,55000),'picker_timeout');
  assert.equal(quietScreenPickerReason(new DOMException('Permission denied by system','NotAllowedError'),60000,55000),null);
  assert.equal(quietScreenPickerReason(new DOMException('Permission denied','NotAllowedError'),60000,55000),null);
  assert.equal(quietScreenPickerReason(new DOMException('Permission denied','NotAllowedError'),100,55000),null);
});
