import assert from 'node:assert/strict';
import test from 'node:test';

import { uniqueAssetFilename } from '../node_modules/.cache/designer-asset-library/designerAssetLibraryStore.js';

test('uniqueAssetFilename keeps a first-seen name as is', () => {
  assert.equal(uniqueAssetFilename('dog.png', []), 'dog.png');
});

test('uniqueAssetFilename suffixes a repeated name before the extension', () => {
  assert.equal(uniqueAssetFilename('dog.png', ['dog.png']), 'dog-1.png');
});

test('uniqueAssetFilename keeps counting past an already-taken suffix', () => {
  assert.equal(uniqueAssetFilename('dog.png', ['dog.png', 'dog-1.png']), 'dog-2.png');
});

test('uniqueAssetFilename matches case-insensitively, same as other name uniqueness in this codebase', () => {
  assert.equal(uniqueAssetFilename('dog.png', ['Dog.PNG']), 'dog-1.png');
});

test('uniqueAssetFilename handles a name with no extension', () => {
  assert.equal(uniqueAssetFilename('dog', ['dog']), 'dog-1');
});
