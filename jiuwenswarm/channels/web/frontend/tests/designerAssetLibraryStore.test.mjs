import assert from 'node:assert/strict';
import test from 'node:test';

import { uniqueAssetFilename } from '../node_modules/.cache/designer-asset-library/designerAssetLibraryStore.js';

test('uniqueAssetFilename keeps a first-seen name as is', () => {
  assert.equal(uniqueAssetFilename('dog.png', []), 'dog.png');
});

test('uniqueAssetFilename suffixes a repeated name before the extension', () => {
  const existing = [{ filename: 'dog.png' }];
  assert.equal(uniqueAssetFilename('dog.png', existing), 'dog-1.png');
});

test('uniqueAssetFilename keeps counting past an already-taken suffix', () => {
  const existing = [{ filename: 'dog.png' }, { filename: 'dog-1.png' }];
  assert.equal(uniqueAssetFilename('dog.png', existing), 'dog-2.png');
});

test('uniqueAssetFilename matches case-insensitively, same as other name uniqueness in this codebase', () => {
  const existing = [{ filename: 'Dog.PNG' }];
  assert.equal(uniqueAssetFilename('dog.png', existing), 'dog-1.png');
});

test('uniqueAssetFilename handles a name with no extension', () => {
  const existing = [{ filename: 'dog' }];
  assert.equal(uniqueAssetFilename('dog', existing), 'dog-1');
});
