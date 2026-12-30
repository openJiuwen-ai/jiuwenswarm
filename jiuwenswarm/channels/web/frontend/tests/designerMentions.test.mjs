import assert from 'node:assert/strict';
import test from 'node:test';

import {
  DESIGNER_REFS_MARKER,
  collectMentionedNodes,
  detectAtToken,
  detectMentionQuery,
  filterMentionOptions,
  insertMention,
  isPreviewableMention,
  mentionOptions,
  revealMentionOption,
  stripMentionAppendix,
  withMentionAppendix,
} from '../node_modules/.cache/designer-mentions/designerMentions.js';

const graph = {
  graph_id: 'g1',
  project_id: 'p1',
  title: 't',
  schema_version: '1',
  edges: [],
  nodes: [
    { id: 'n_brief', type: 'text', label: 'Brief: 肚皮滑行', output_ref: { kind: 'text', uri: 'file:///C:/w/brief.md' } },
    {
      id: 'n_character',
      type: 'image',
      label: 'Character 1: 小企鹅',
      output_ref: { kind: 'image', uri: 'file:///C:/Users/a/.jiuwenswarm/p/image_1.png' },
    },
    { id: 'n_clip_1', type: 'video', label: 'Clip 1', output_ref: { kind: 'video', uri: 'file:///C:/w/v1.mp4' } },
    { id: 'n_clip_10', type: 'video', label: 'Clip 10', output_ref: { kind: 'video', uri: 'file:///C:/w/v10.mp4' } },
    { id: 'n_scene', type: 'image', label: 'Scene 1', output_ref: { kind: 'image', uri: 'designer://placeholder' } },
  ],
};

test('detectAtToken finds the token the caret is in', () => {
  assert.deepEqual(detectAtToken('@', 1), { start: 0, query: '' });
  assert.deepEqual(detectAtToken('make @Cha', 9), { start: 5, query: 'Cha' });
  assert.equal(detectAtToken('mail a@b', 8), null, 'an @ inside a word is not a mention');
  assert.equal(detectAtToken('@Clip 1 done', 12), null, 'the token ended at the space');
  assert.equal(detectAtToken('no mention', 10), null);
});

test('mentionOptions lists labelled nodes newest first, without placeholder outputs', () => {
  const options = mentionOptions(graph);
  assert.deepEqual(options.map((o) => o.nodeId), ['n_scene', 'n_clip_10', 'n_clip_1', 'n_character', 'n_brief']);
  assert.equal(options.find((o) => o.nodeId === 'n_scene').uri, null);
  assert.deepEqual(filterMentionOptions(options, 'char').map((o) => o.nodeId), ['n_character']);
  assert.deepEqual(filterMentionOptions(options, '企鹅').map((o) => o.nodeId), ['n_character']);
  assert.equal(filterMentionOptions(options, '').length, 5);
});

test('filterMentionOptions offers every labelled node, not just the first eight', () => {
  // GitCode #8125 / GitHub #15141: a canvas with 9 assets only offered 8 "@"
  // candidates. The menu already scrolls (CSS max-height + overflow-y: auto,
  // plus revealMentionOption keeping the highlighted row in view), so there
  // is no reason to drop matches past an arbitrary count.
  const manyNodesGraph = {
    ...graph,
    nodes: Array.from({ length: 9 }, (_, i) => ({
      id: `n_asset_${i}`,
      type: 'image',
      label: `Asset ${i}`,
      output_ref: { kind: 'image', uri: `file:///C:/w/asset_${i}.png` },
    })),
  };
  const options = mentionOptions(manyNodesGraph);
  assert.equal(options.length, 9);
  assert.equal(filterMentionOptions(options, '').length, 9);
});

test('insertMention replaces the typed token and places the caret after it', () => {
  const value = '把 @cha 表情改开心';
  const token = detectAtToken(value, 6);
  const out = insertMention(value, token, 'Character 1: 小企鹅');
  assert.equal(out.value, '把 @Character 1: 小企鹅  表情改开心');
  assert.equal(out.caret, '把 @Character 1: 小企鹅 '.length);
});

test('collectMentionedNodes prefers the longest label and keeps canvas order', () => {
  const nodes = collectMentionedNodes(graph, '@Clip 10 加快节奏，@Character 1: 小企鹅 更开心');
  assert.deepEqual(nodes.map((n) => n.nodeId), ['n_character', 'n_clip_10']);
  assert.deepEqual(collectMentionedNodes(graph, '@Clip 1 重做').map((n) => n.nodeId), ['n_clip_1']);
  assert.deepEqual(collectMentionedNodes(graph, 'no mentions'), []);
  assert.deepEqual(
    collectMentionedNodes(graph, '@Brief: 肚皮滑行 @Character 1: 小企鹅').filter(isPreviewableMention).map((n) => n.nodeId),
    ['n_brief', 'n_character'],
    // #8056: every node with a real output gets a reference chip, not just image/video --
    // text/table/audio get a kind icon instead of a thumbnail, but still get a chip.
  );
});

test('the leader appendix maps labels to node ids and is stripped for display', () => {
  const text = '@Character 1: 小企鹅 表情更开心';
  const sent = withMentionAppendix(text, graph);
  assert.ok(sent.startsWith(text));
  assert.ok(sent.includes(DESIGNER_REFS_MARKER));
  assert.ok(sent.includes('- @Character 1: 小企鹅 → node_id=n_character, type=image, output=C:/Users/a/.jiuwenswarm/p/image_1.png'));
  assert.ok(sent.includes('swarmflow(node_id=<id>)'), 'the leader is told to rerun the node with swarmflow');
  assert.ok(!sent.includes('designer_run_graph'), 'no stale tool name');
  assert.equal(stripMentionAppendix(sent), text);
  assert.equal(withMentionAppendix('plain request', graph), 'plain request');
  assert.ok(withMentionAppendix('@Scene 1 换成夜景', graph).includes('output=(not generated yet)'));
  assert.ok(
    !sent.includes('each @mention is its own edit request'),
    'a single mention gets no multi-node note',
  );
});

test('#8123: the appendix tells the leader to treat several @mentions as independent edits', () => {
  const text = '@Character 1: 小企鹅 戴帽子。@Scene 1 加朵花。';
  const sent = withMentionAppendix(text, graph);
  assert.ok(sent.includes('- @Character 1: 小企鹅 → node_id=n_character'));
  assert.ok(sent.includes('- @Scene 1 → node_id=n_scene'));
  assert.ok(
    sent.includes('each @mention is its own edit request'),
    'multiple mentions get an explicit do-not-merge, do-not-drop note',
  );
  assert.ok(sent.includes('do not merge them'));
  assert.ok(sent.includes('do not silently drop any of them'));
});

test('keyboard selection reveals clipped mentions at either end of the menu', () => {
  const menu = {
    clientTop: 1,
    clientHeight: 258,
    scrollTop: 0,
    getBoundingClientRect: () => ({ top: 20 }),
    children: {
      item(index) {
        if (index < 0 || index >= 8) return null;
        const top = 21 + 4 + index * 40 - menu.scrollTop;
        return { getBoundingClientRect: () => ({ top, bottom: top + 40 }) };
      },
    },
  };

  revealMentionOption(menu, 5);
  assert.equal(menu.scrollTop, 0, 'already visible');
  revealMentionOption(menu, 6);
  assert.equal(menu.scrollTop, 26, 'reveal the clipped part of the next row');
  revealMentionOption(menu, 7);
  assert.equal(menu.scrollTop, 66, 'show the last row');
  revealMentionOption(menu, 0);
  assert.equal(menu.scrollTop, 4, 'wrap to the first row');
  revealMentionOption(menu, 7);
  assert.equal(menu.scrollTop, 66, 'wrap backwards to the last row');
  revealMentionOption(menu, 8);
  assert.equal(menu.scrollTop, 66, 'a missing option does not move the menu');
});

test('detectMentionQuery keeps the menu open across spaces inside a label', () => {
  const options = mentionOptions(graph);
  assert.deepEqual(detectMentionQuery('@Clip 1', 7, options), { start: 0, query: 'Clip 1' }, 'label prefix with a space');
  assert.deepEqual(
    detectMentionQuery('把 @Character 1: 小', 18, options),
    { start: 2, query: 'Character 1: 小' },
    'prefix through the colon and CJK',
  );
  const chosen = '@Character 1: 小企鹅 表情更开心';
  assert.equal(detectMentionQuery(chosen, chosen.length, options), null, 'closed once the request text follows');
  const justChosen = '@Character 1: 小企鹅 ';
  assert.equal(detectMentionQuery(justChosen, justChosen.length, options), null, 'closed right after insertion');
  assert.equal(detectMentionQuery('@Nothing here', 13, options), null, 'no label starts with it');
  assert.equal(detectMentionQuery('mail a@b c', 10, options), null, '@ inside a word');
});

test('a music node referenced with @ keeps its canvas name and maps to its node id', () => {
  const musicGraph = {
    ...graph,
    nodes: [
      ...graph.nodes.filter((n) => n.id === 'n_brief'),
      {
        id: 'n_music',
        type: 'audio',
        label: 'BGM: 档案钥匙',
        output_ref: {
          kind: 'audio',
          uri: 'file:///C:/w/designer_music_run_1_n_music.wav',
          mime_type: 'audio/wav',
          // Legacy runs stored the internal file name in the output label.
          label: 'designer_music_run_1_n_music.wav',
        },
      },
    ],
  };
  const options = mentionOptions(musicGraph);
  const music = options.find((o) => o.nodeId === 'n_music');
  assert.equal(music?.label, 'BGM: 档案钥匙');
  assert.deepEqual(filterMentionOptions(options, 'bgm').map((o) => o.nodeId), ['n_music']);

  const text = '@BGM: 档案钥匙 换成钢琴版';
  const mentioned = collectMentionedNodes(musicGraph, text);
  assert.deepEqual(mentioned.map((n) => n.nodeId), ['n_music']);
  assert.equal(isPreviewableMention(mentioned[0]), true, '#8056: audio references still get a chip (icon, not a thumbnail)');
  const sent = withMentionAppendix(text, musicGraph);
  assert.ok(sent.includes('- @BGM: 档案钥匙 → node_id=n_music, type=audio, output=C:/w/designer_music_run_1_n_music.wav'));
  assert.equal(stripMentionAppendix(sent), text);
});
