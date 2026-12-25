import assert from 'node:assert/strict';
import test from 'node:test';
import { parseGfm, parseGfmWithMath } from '../node_modules/.cache/markdown-single-tilde/parse.mjs';

for (const parse of [parseGfm, parseGfmWithMath]) {
  test(`${parse.name} preserves ranges and requires double tildes for strikethrough`, () => {
    const ranges = 'FS-001~012 / DJ-001~008 / 34~39 / 2.3~2.8';
    const [prefix, deleted, suffix] = parse(`${ranges} ~~deleted~~ and ~literal~`).children[0].children;

    assert.equal(prefix.value, `${ranges} `);
    assert.equal(deleted.type, 'delete');
    assert.equal(deleted.children[0].value, 'deleted');
    assert.equal(suffix.value, ' and ~literal~');
  });
}
