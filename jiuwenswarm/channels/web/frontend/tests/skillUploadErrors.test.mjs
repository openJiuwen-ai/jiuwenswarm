import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  errorToMessage,
  resolveUploadErrorMessage,
} from '../node_modules/.cache/skill-upload-errors/skillUploadErrors.mjs';

function fakeT(key, params) {
  if (!params || Object.keys(params).length === 0) return key;
  return `${key}|${JSON.stringify(params)}`;
}

test('errorToMessage prefers detailKey with params when t is provided', () => {
  const err = Object.assign(new Error('fallback'), {
    detailKey: 'skills.errors.uploadZipDepthExceeded',
    detailParams: { limit: 20 },
  });
  assert.equal(
    errorToMessage(err, fakeT),
    'skills.errors.uploadZipDepthExceeded|{"limit":20}',
  );
});

test('errorToMessage falls back to Error.message without detailKey', () => {
  assert.equal(errorToMessage(new Error('plain upload failure'), fakeT), 'plain upload failure');
});

test('resolveUploadErrorMessage uses detailKey first', () => {
  assert.equal(
    resolveUploadErrorMessage(
      'SKILL_FILE_TOO_LARGE',
      413,
      'skills.errors.skillPackageTooLarge',
      { sizeMB: '60.0', limitMB: '50.0' },
      fakeT,
    ),
    'skills.errors.skillPackageTooLarge|{"sizeMB":"60.0","limitMB":"50.0"}',
  );
});

test('resolveUploadErrorMessage maps 413 with size/limit to skillPackageTooLarge', () => {
  assert.equal(
    resolveUploadErrorMessage(
      undefined,
      413,
      undefined,
      { sizeMB: '60.0', limitMB: '50.0' },
      fakeT,
    ),
    'skills.errors.skillPackageTooLarge|{"sizeMB":"60.0","limitMB":"50.0"}',
  );
});

test('resolveUploadErrorMessage falls back to uploadFailed when 413 lacks params', () => {
  assert.equal(
    resolveUploadErrorMessage('SKILL_FILE_TOO_LARGE', 413, undefined, undefined, fakeT),
    'skills.errors.uploadFailed',
  );
  assert.equal(
    resolveUploadErrorMessage(undefined, 413, undefined, { sizeMB: '60.0' }, fakeT),
    'skills.errors.uploadFailed',
  );
});

test('resolveUploadErrorMessage maps 400 unsafe/invalid package codes', () => {
  assert.equal(
    resolveUploadErrorMessage('SKILL_UNSAFE_PATH', 400, undefined, undefined, fakeT),
    'skills.errors.uploadUnsafePath',
  );
  assert.equal(
    resolveUploadErrorMessage('SKILL_INVALID_PACKAGE', 400, undefined, undefined, fakeT),
    'skills.errors.uploadInvalidRequest',
  );
});

test('resolveUploadErrorMessage defaults to uploadFailed', () => {
  assert.equal(
    resolveUploadErrorMessage('OTHER', 500, undefined, undefined, fakeT),
    'skills.errors.uploadFailed',
  );
});

// ── #8130：frontmatter 解析失败的独立本地化 key ──

const LOCALES = {
  zh: JSON.parse(readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8')),
  en: JSON.parse(readFileSync(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8')),
};

/** 用真实 locale JSON 构造 t，验证最终渲染文案。 */
const realT = (locale) => (key, params) => {
  const template = key.split('.').reduce((node, part) => node?.[part], LOCALES[locale]);
  assert.equal(typeof template, 'string', `missing locale key: ${key}`);
  return template.replace(/\{\{(\w+)\}\}/g, (_, name) => String(params?.[name] ?? ''));
};

test('#8130: frontmatter 三类失败在 zh/en 都有独立文案，英文不含中文', () => {
  const keys = ['frontmatterMissingHeader', 'frontmatterInvalidYaml', 'frontmatterNotObject'];
  for (const key of keys) {
    assert.equal(typeof LOCALES.zh.skills.errors[key], 'string', `zh missing ${key}`);
    assert.equal(typeof LOCALES.en.skills.errors[key], 'string', `en missing ${key}`);
    assert.ok(!/[\u4e00-\u9fff]/.test(LOCALES.en.skills.errors[key]), `en ${key} contains CJK`);
  }
});

test('#8130: errorToMessage 用独立 key 渲染全英文，不再插值中文原文', () => {
  const err = Object.assign(new Error('SKILL.md frontmatter YAML 无效'), {
    detailKey: 'skills.errors.frontmatterInvalidYaml',
    detailParams: { error: 'SKILL.md frontmatter YAML 无效' },
  });
  const message = errorToMessage(err, realT('en'));
  assert.equal(message, LOCALES.en.skills.errors.frontmatterInvalidYaml);
  assert.ok(!/[\u4e00-\u9fff]/.test(message));
});

test('#8130: 中文界面独立 key 渲染与原文案语义一致', () => {
  const err = Object.assign(new Error('SKILL.md frontmatter YAML 无效'), {
    detailKey: 'skills.errors.frontmatterInvalidYaml',
  });
  assert.equal(errorToMessage(err, realT('zh')), 'SKILL.md frontmatter YAML 无效');
});
