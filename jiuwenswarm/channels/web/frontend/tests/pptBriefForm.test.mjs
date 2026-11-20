import assert from 'node:assert/strict';
import test from 'node:test';
import { briefToForm, formToBrief } from '../node_modules/.cache/ppt-brief/pptBriefForm.mjs';

test('only topic is required and optional values can be cleared', () => {
  const form = briefToForm(null);
  assert.throws(() => formToBrief(form), /主题/);
  form.topic = ' 新主题 ';
  const brief = formToBrief(form);
  assert.equal(brief.topic, '新主题');
  assert.equal(brief.slide_count, null);
  assert.deepEqual(brief.material_paths, []);
});

test('parsed values round trip and clearing sources removes template routing', () => {
  const form = briefToForm({ topic: '产品介绍', input_kind: 'template', audience: '客户',
    material_paths: ['C:/demo.pptx'], template_branch: 'fill', hard_requirements: ['保留数据'],
    slide_count: { target: 8, min: 5, max: 10 } });
  assert.equal(formToBrief(form).audience, '客户');
  assert.equal(formToBrief(form).slide_count.target, 8);
  form.material_paths = '';
  assert.equal(formToBrief(form).input_kind, 'topic');
  assert.equal(formToBrief(form).template_branch, null);
});

test('page count validation rejects fractions and inverted or excluded bounds', () => {
  const form = briefToForm({ topic: '主题', input_kind: 'topic' });
  form.target = '1.5';
  assert.throws(() => formToBrief(form), /正整数/);
  form.target = '8'; form.min = '10'; form.max = '5';
  assert.throws(() => formToBrief(form), /最少页数/);
  form.min = '2';
  assert.throws(() => formToBrief(form), /范围/);
});
