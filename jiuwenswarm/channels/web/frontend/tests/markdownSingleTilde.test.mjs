// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import assert from 'node:assert/strict';
import test from 'node:test';

// Built by `npm run test:markdown-single-tilde` (esbuild bundles parse.ts).
import { parseGfm, parseGfmWithMath } from '../node_modules/.cache/markdown-single-tilde/parse.mjs';

// Single-tilde ranges like `FS-001~012` / `34~39` / `2.3~2.8` must stay literal
// (remark-gfm's default singleTilde: true turns paired single `~` into <del>),
// while `~~text~~` still parses as strikethrough.
function collect(node, predicate, hits = []) {
  if (predicate(node)) hits.push(node);
  for (const child of node.children ?? []) {
    collect(child, predicate, hits);
  }
  return hits;
}

function textValues(root) {
  return collect(root, (node) => node.type === 'text').map((node) => node.value);
}

const SAMPLE = [
  '共 20 条不合格批次（FS-001~012 共 12 条、DJ-001~008 共 8 条）。',
  '',
  '实测：UPF 为 34~39，偏差 2.3~2.8 mm。',
  '',
  '~~双波浪线删除~~',
].join('\n');

for (const [name, parse] of [['parseGfm', parseGfm], ['parseGfmWithMath', parseGfmWithMath]]) {
  test(`${name} keeps single-tilde ranges literal and still parses double-tilde strikethrough`, () => {
    const root = parse(SAMPLE);
    const deletes = collect(root, (node) => node.type === 'delete');
    assert.equal(deletes.length, 1, 'only double-tilde text should produce a delete node');
    const delText = collect(deletes[0], (node) => node.type === 'text').map((node) => node.value).join('');
    assert.equal(delText, '双波浪线删除');
    const texts = textValues(root);
    assert.ok(texts.some((value) => value.includes('FS-001~012 共 12 条、DJ-001~008 共 8 条')));
    assert.ok(texts.some((value) => value.includes('34~39')));
    assert.ok(texts.some((value) => value.includes('2.3~2.8 mm')));
  });
}
