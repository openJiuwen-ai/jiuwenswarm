import assert from 'node:assert/strict';
import test from 'node:test';
import {
  displayFileName,
  findReferencedAssets,
  normalizePath,
  resolveAssetDisplayNames,
  samePath,
  validateAssetName,
  withAssetReferenceNote,
} from '../node_modules/.cache/session-assets/assetReferences.mjs';

const asset = (name, path = `C:\\files\\${name}.png`, kind = 'image') => ({
  asset_id: `id-${name}`, name, kind, path, source: 'upload', created_at: 0,
});

test('finds referenced assets, longest name first, case-insensitively', () => {
  const assets = [asset('Oat'), asset('Oat Serum')];
  const found = findReferencedAssets('make a video of @oat serum next to @Oat', assets);
  assert.deepEqual(found.map((a) => a.name), ['Oat Serum', 'Oat']);
});

test('does not match a name that is only a prefix of a longer word', () => {
  assert.deepEqual(findReferencedAssets('see @foxes', [asset('fox')]), []);
  assert.deepEqual(findReferencedAssets('see @fox, then', [asset('fox')]).length, 1);
  assert.deepEqual(findReferencedAssets('看 @狐狸。', [asset('狐狸')]).length, 1);
});

test('does not match a name embedded in an email address', () => {
  assert.deepEqual(findReferencedAssets('把报价发到 team@fox.com 谢谢', [asset('fox')]), []);
  assert.equal(
    withAssetReferenceNote('把报价发到 team@fox.com 谢谢', [asset('fox', 'C:\\a\\fox.png')]),
    '把报价发到 team@fox.com 谢谢',
  );
  assert.deepEqual(findReferencedAssets('mail fox@example.com', [asset('fox')]), []);
  // 中文紧挨着 @ 时不加空格也能引用，左边界只拦 ASCII 邮箱形态
  assert.deepEqual(findReferencedAssets('用@狐狸。画一张图', [asset('狐狸')]).length, 1);
});

test('no @ or no assets leaves the text untouched', () => {
  assert.equal(withAssetReferenceNote('plain text', [asset('fox')]), 'plain text');
  assert.equal(withAssetReferenceNote('hi @fox', []), 'hi @fox');
  assert.equal(withAssetReferenceNote('hi @nobody', [asset('fox')]), 'hi @nobody');
});

test('appends a path note for each referenced asset once', () => {
  const text = withAssetReferenceNote('use @fox and @fox again', [asset('fox', 'C:\\a\\fox.png')]);
  assert.equal(text, 'use @fox and @fox again\n\n[Referenced assets]\n@fox = C:\\a\\fox.png (image)');
});

test('chinese query keeps the chinese asset-reference header', () => {
  const text = withAssetReferenceNote('用一下 @fox', [asset('fox', 'C:\\a\\fox.png')]);
  assert.equal(text, '用一下 @fox\n\n[引用素材]\n@fox = C:\\a\\fox.png (image)');
});

test('chinese query keeps the chinese header after an ascii upload block', () => {
  const text = withAssetReferenceNote(
    '用一下 @fox\n[Uploaded documents]\n@C:\\uploads\\report.pdf\n@C:\\uploads\\notes.txt',
    [asset('fox', 'C:\\a\\fox.png')],
  );
  assert.match(text, /\[引用素材\]/);
  assert.equal(text.includes('[Referenced assets]'), false);
});

test('validates asset names like the backend', () => {
  assert.deepEqual(validateAssetName('  Oat   Serum '), { name: 'Oat Serum' });
  for (const bad of ['', '   ', 'a@b', 'x'.repeat(61), 'two\nlines']) {
    assert.deepEqual(validateAssetName(bad), { error: 'invalid' });
  }
});

test('compares Windows paths ignoring case and slash direction', () => {
  assert.equal(samePath('C:\\A\\b.png', 'c:/a/B.PNG'), true);
  assert.equal(samePath('C:\\A\\b.png', 'C:\\A\\c.png'), false);
});

test('preserves POSIX paths and compares them case-sensitively', () => {
  assert.equal(normalizePath('/a/B.png'), '/a/B.png');
  assert.equal(samePath('/a/B.png', '/a/b.png'), false);
  assert.equal(samePath('/a/B.png', '/a/B.png'), true);
});

test('preserves relative paths without a Windows prefix', () => {
  assert.equal(normalizePath('assets/Img.png'), 'assets/Img.png');
  assert.equal(normalizePath('assets\\Img.png'), 'assets\\Img.png');
  assert.equal(samePath('assets\\Img.png', 'assets/Img.png'), false);
});

test('normalizes Windows drive paths with either slash direction', () => {
  assert.equal(normalizePath('C:\\A\\b.png'), 'c:/a/b.png');
  assert.equal(normalizePath('c:/A/B.PNG'), 'c:/a/b.png');
});

test('compares UNC paths ignoring case and slash direction', () => {
  assert.equal(normalizePath('\\\\Server\\Share\\B.PNG'), '//server/share/b.png');
  assert.equal(normalizePath('//Server/Share/B.PNG'), '//server/share/b.png');
  assert.equal(samePath('\\\\Server\\Share\\B.PNG', '//server/share/b.png'), true);
  assert.equal(samePath('//server/share/B.png', '//server/share/C.png'), false);
});

test('display name adds the extension back without an @ prefix', () => {
  assert.equal(displayFileName(asset('Panda_Cub')), 'Panda_Cub.png');
  assert.equal(displayFileName(asset('metadata', 'C:\\files\\metadata.json')), 'metadata.json');
  assert.equal(displayFileName(asset('no_ext', 'C:\\files\\no_ext')), 'no_ext');
  assert.equal(displayFileName(asset('fox', 'C:/a/fox.PNG')), 'fox.PNG');
});

test('display name does not double the extension when the asset was renamed to already include it', () => {
  // Rename inputs don't strip extensions, so asset.name can legitimately already end in ".png".
  assert.equal(displayFileName(asset('mybottle.png')), 'mybottle.png');
  // Case-insensitive match (real extension vs. a differently-cased one the user typed).
  assert.equal(displayFileName(asset('mybottle.PNG')), 'mybottle.PNG');
  // A name that merely contains the extension mid-string, not as a suffix, still gets it appended.
  assert.equal(displayFileName(asset('png_export_v2')), 'png_export_v2.png');
});

// 真实数据：会话 web_1a1102fc6e1_5e63432faddc 的 history.jsonl 与 session_assets.json。
// 附件在历史里只有原始 filename，改成 serum 的名字只存在素材表里，靠路径对回去。
const SERUM_PATH =
  'C:\\Users\\Administrator\\.jiuwenswarm\\agent\\sessions\\web_1a1102fc6e1_5e63432faddc\\uploads\\' +
  'EMXN1y8qOwoGdXBsb2FkEg55bGFiLXN0dW50LXNncBohY2FudmFzL0FnZW5057Sg5p2QL2JvdHRsZSAoMSkucG5n_100x100.webp';
const SERUM_HISTORY_ITEM = {
  type: 'image',
  mime_type: 'image/webp',
  filename: 'EMXN1y8qOwoGdXBsb2FkEg55bGFiLXN0dW50LXNncBohY2FudmFzL0FnZW5057Sg5p2QL2JvdHRsZSAoMSkucG5n_100x100.webp',
  path: SERUM_PATH,
  size_bytes: 528,
};
const SERUM_ASSET = {
  asset_id: 'asset_664b5fff',
  name: 'serum',
  kind: 'image',
  path: SERUM_PATH,
  source: 'upload',
  created_at: 0,
};

test('restores a renamed asset name on history media after a page refresh', () => {
  const [resolved] = resolveAssetDisplayNames([SERUM_HISTORY_ITEM], [SERUM_ASSET]);
  assert.equal(resolved.displayName, 'serum');
  // 真实文件名不受影响：扩展名标签、下载名仍按 filename 走
  assert.equal(resolved.filename, SERUM_HISTORY_ITEM.filename);
  assert.equal(resolved.path, SERUM_PATH);
});

test('matches the path even when the asset list uses forward slashes', () => {
  const [resolved] = resolveAssetDisplayNames(
    [SERUM_HISTORY_ITEM],
    [{ ...SERUM_ASSET, path: SERUM_PATH.replace(/\\/g, '/') }],
  );
  assert.equal(resolved.displayName, 'serum');
});

test('leaves items alone when nothing resolves, keeping array identity', () => {
  const items = [SERUM_HISTORY_ITEM];
  assert.equal(resolveAssetDisplayNames(items, []), items);
  const renamed = resolveAssetDisplayNames(items, [{ ...SERUM_ASSET, path: 'C:\\other\\file.webp' }]);
  assert.equal(renamed, items);
  assert.equal(items[0].displayName, undefined);
});

test('never overrides a displayName that is already present', () => {
  const item = { ...SERUM_HISTORY_ITEM, displayName: 'kept' };
  const [resolved] = resolveAssetDisplayNames([item], [SERUM_ASSET]);
  assert.equal(resolved.displayName, 'kept');
});

test('two messages that attached the same path each keep their OWN asset name, matched by client_id', () => {
  // Same path, two separate attach actions (each its own draft/client_id) -- the
  // backend gives each its own distinctly-named asset (session_assets.py no longer
  // dedupes uploads by path). Resolving purely by path would make BOTH messages
  // show whichever asset is iterated last ("1-1" for both), silently renaming the
  // first message's chip whenever a second attach of the same file happens later
  // in the SAME live session (no reload needed to see it).
  const path = 'C:\\Users\\Administrator\\Desktop\\1.json';
  const firstMessageItem = { type: 'document', filename: '1.json', path, clientId: 'draft-A' };
  const secondMessageItem = { type: 'document', filename: '1.json', path, clientId: 'draft-B' };
  const assets = [
    { asset_id: 'asset_1', name: '1', kind: 'document', path, source: 'upload', created_at: 0, client_id: 'draft-A' },
    { asset_id: 'asset_2', name: '1-1', kind: 'document', path, source: 'upload', created_at: 1, client_id: 'draft-B' },
  ];
  const [firstResolved, secondResolved] = resolveAssetDisplayNames([firstMessageItem, secondMessageItem], assets);
  assert.equal(firstResolved.displayName, '1', 'the first message must keep showing its OWN asset\'s name');
  assert.equal(secondResolved.displayName, '1-1');
});

test('falls back to the path guess when an item has no client_id (older message, no idempotency key)', () => {
  const [resolved] = resolveAssetDisplayNames([SERUM_HISTORY_ITEM], [SERUM_ASSET]);
  assert.equal(resolved.displayName, 'serum');
});

test('resolves several attachments and leaves unmatched ones untouched', () => {
  const other = { type: 'image', filename: 'plain.png', path: 'C:\\files\\plain.png' };
  const out = resolveAssetDisplayNames([SERUM_HISTORY_ITEM, other], [SERUM_ASSET]);
  assert.equal(out[0].displayName, 'serum');
  assert.equal(out[1].displayName, undefined);
  assert.equal(out[1], other);
});
