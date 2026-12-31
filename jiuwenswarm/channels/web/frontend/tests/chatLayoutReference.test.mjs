import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

const frontendRoot = new URL('../', import.meta.url);
const readSource = (path) => readFile(new URL(path, frontendRoot), 'utf8');

test('narrow chat composers wrap the toolbar before model and send controls overlap', async () => {
  const css = await readSource('src/components/ChatPanel/ChatPanel.css');
  const compact = css.match(/^@container \(max-width: 300px\) \{([\s\S]*?)^\}/m)?.[1] ?? '';
  assert.match(compact, /\.chat-input-toolbar\s*\{[^}]*flex-wrap:\s*wrap/);
  assert.match(compact, /\.chat-input-actions\s*\{[^}]*flex-shrink:\s*0/);
});

test('conversation sidebar matches the 1-1 and 1-2 reference width', async () => {
  const css = await readSource('src/multi-session/sidebar/ConversationSidebar.css');
  assert.match(css, /--conversation-sidebar-width:\s*320px/);
  const responsiveCss = await readSource('src/index.css');
  const largeScreenRules = responsiveCss.match(/@media\s*\(min-width:\s*1441px\)\s*\{[^}]*\}/)?.[0] ?? '';
  assert.match(largeScreenRules, /\.conversation-sidebar\s*\{\s*width:\s*320px;\s*min-width:\s*320px;/);
});

test('expanded tool panel fills the remaining workspace width', async () => {
  const source = await readSource('src/components/ToolPanel/index.tsx');
  assert.match(source, /className="bg-panel h-full overflow-hidden flex flex-1 flex-col min-w-\[320px\]"/);
  assert.doesNotMatch(source, /flex-\[0_0_368px\]|max-w-\[40vw\]|planningBoardActive/);
});

test('employee chat uses the conversation list as the first content column', async () => {
  const page = await readSource('src/features/jiuwenmate/pages/ColleagueWorkspacePage.tsx');
  assert.doesNotMatch(page, /<ColleagueList/);
  assert.match(page, /data-testid="jiuwenmate-conversation-record-list"/);
  assert.match(page, /<strong>\{colleagues\.find\(\(item\) => item\.id === record\.agentId\)\?\.name \?\? record\.agentId\}<\/strong>\s*<small>\{record\.lastMessage \|\| record\.title\}<\/small>/);
  assert.match(page, /<h2>\{t\('jiuwenmate\.nav\.messages'\)\}<\/h2>/);
  assert.match(page, /jiuwenmate-chat-sidebar-actions/);
  assert.doesNotMatch(page, /startGroupChat/);
  assert.doesNotMatch(page, /<SegmentedTabs|jiuwenmate-search--block/);
  assert.match(page, /colleagues\.map\(async \(item\) =>/);
  assert.match(page, /\(reason: unknown\) => \{[\s\S]*?return \[\];/);
  assert.match(page, /mergeWorkspaceConversations\(/);
  assert.match(page, /openConversation\(record\.agentId, record\.id\)/);
  assert.match(page, /onSelectColleague\(conversationAgentId\)/);
  const css = await readSource('src/features/jiuwenmate/jiuwenmate.css');
  assert.match(css, /\.jiuwenmate-workspace\s*\{[^}]*grid-template-columns:\s*minmax\(320px, 368px\) minmax\(0, 1fr\)/);
  assert.match(css, /\.jiuwenmate-records\s*\{[^}]*grid-column:\s*1/);
  assert.match(css, /\.jiuwenmate-records__item--conversation::before\s*\{[^}]*inset:\s*2px 6px 2px 1px/);
  assert.match(css, /\.jiuwenmate-records__item--conversation > button\s*\{[^}]*align-items:\s*center/);
  assert.match(css, /\.jiuwenmate-records__item--conversation > button time\s*\{[^}]*margin-top:\s*12px/);
  assert.match(css, /\.jiuwenmate-records__item--conversation\[aria-current='true'\]::before\s*\{[^}]*background:\s*var\(--color-surface-hover\)/);
  assert.match(css, /\.jiuwenmate-records__item--conversation\s*\{[^}]*width:\s*calc\(100% \+ 14px\)[^}]*min-width:\s*0/);
  assert.match(css, /\.jiuwenmate-records__section\s*\{[^}]*grid-template-columns:\s*minmax\(0, 1fr\)[^}]*min-width:\s*0/);
  assert.match(page, /record\.pinned \? 'jiuwenmate\.workspace\.unpinConversation' : 'jiuwenmate\.workspace\.pinConversation'/);
  assert.match(page, /pinnedRecords\.map\(renderConversation\)/);
  const zh = JSON.parse(await readSource('src/i18n/locales/zh.json'));
  const en = JSON.parse(await readSource('src/i18n/locales/en.json'));
  assert.equal(zh.jiuwenmate.workspace.pinConversation, '置顶对话');
  assert.equal(zh.jiuwenmate.workspace.unpinConversation, '取消置顶');
  assert.equal(zh.jiuwenmate.workspace.deleteConversation, '删除对话');
  assert.equal(en.jiuwenmate.workspace.unpinConversation, 'Unpin conversation');
  assert.equal(en.jiuwenmate.workspace.deleteConversation, 'Delete conversation');
  assert.match(page, /onRenameColleague\(sessionAgentId, nextName\)/);
  assert.match(page, /defaultValue=\{colleagues\.find\(\(item\) => item\.id === record\.agentId\)\?\.name \?\? ''\}/);
  assert.match(page, /className="jiuwenmate-records__conversation"/);
  assert.match(css, /\.jiuwenmate-records__conversation input\s*\{[^}]*z-index:\s*1;/);
  assert.match(css, /\.jiuwenmate-records__conversation input\s*\{[^}]*background:\s*#fff;/);
  assert.match(page, /t\('jiuwenmate\.workspace\.deleteConversation'\)/);
  assert.doesNotMatch(page, /deleteColleague|renameConversation/);
  assert.match(page, /key: 'rename'/);
  assert.match(page, /key: 'pin'/);
  assert.match(page, /key: 'delete'/);
  assert.match(css, /\.jiuwenmate-workspace__main\s*\{[^}]*grid-column:\s*2/);
  const emptyPage = await readSource('src/features/jiuwenmate/pages/ColleagueEmptyPage.tsx');
  assert.doesNotMatch(emptyPage, /<ColleagueList/);
  assert.match(emptyPage, /jiuwenmate-conversation-record-list/);
});

test('employee chat side panels stay closed until opened from the chat header', async () => {
  const page = await readSource('src/features/jiuwenmate/pages/ColleagueWorkspacePage.tsx');
  assert.match(page, /type RightPanel = 'management' \| 'artifacts' \| null/);
  assert.match(page, /data-testid="jiuwenmate-open-management-panel"/);
  assert.match(page, /data-testid="jiuwenmate-open-artifacts-panel"/);
  assert.match(page, /renderChatPanelButtons\(\)/);
  assert.match(page, /jiuwenmate-chat-welcome__header/);
  assert.match(page, /rightPanel === 'management'/);
  assert.match(page, /rightPanel === 'artifacts'/);
  assert.match(page, /aria-pressed=\{rightPanel === 'management'\}/);
  assert.match(page, /aria-pressed=\{rightPanel === 'artifacts'\}/);
  assert.match(page, /<strong>\s*\{colleague\.name\}/);
  assert.doesNotMatch(page, /newSession'\)\}\s*<\/button>\s*<\/\>/);
  assert.match(page, /managementSearch/);
  assert.match(page, /jiuwenmate\.workspace\.channelsCount/);
  assert.match(page, /<FilePreview artifact=\{\{ id: selectedArtifact\.outputId/);
  const css = await readSource('src/features/jiuwenmate/jiuwenmate.css');
  assert.match(css, /\.jiuwenmate-workspace--panel-open:not\(\.jiuwenmate-workspace--collapsed\)\s*\{[^}]*grid-template-columns:/);
});

test('employee rail entry is labeled Chat', async () => {
  const zh = await readSource('src/i18n/locales/zh.json');
  const en = await readSource('src/i18n/locales/en.json');
  assert.equal(JSON.parse(zh).jiuwenmate.nav.messages, '聊天');
  assert.equal(JSON.parse(en).jiuwenmate.nav.messages, 'Chat');
});

test('editor session header cannot paint over the right panel tabs when the panel widens', async () => {
  // The app-edit session header shares its row with the right panel's tab bar. A
  // narrow chat column used to let its action group overflow across the divider.
  // Wrap the rows instead of clipping so every control stays reachable.
  const chatCss = await readSource('src/components/ChatPanel/ChatPanel.css');
  const headerRule = chatCss.match(/^\.chat-panel-header\s*\{[^}]*\}/m)?.[0] ?? '';
  assert.doesNotMatch(headerRule, /overflow:\s*hidden/);

  const chatSurface = String.raw`\.single-agent-surface--chat:not\(\.single-agent-surface--navigation\)`;
  assert.match(chatCss, new RegExp(`${chatSurface} \\.chat-panel-header \\{[^}]*flex-wrap: wrap`));
  assert.match(chatCss, new RegExp(`${chatSurface} \\.chat-panel-header \\{[^}]*min-height: 68px`));
  assert.match(chatCss, new RegExp(`${chatSurface} \\.chat-panel-header__actions \\{[^}]*flex-wrap: wrap`));
  assert.match(chatCss, new RegExp(`${chatSurface} \\.chat-panel-header__actions \\{[^}]*max-width: 100%`));

  // The resource monitor belongs to the app market page, not the editor header.
  const action = await readSource('src/components/AppMarketPanel/AppMarketEditorAction.tsx');
  assert.doesNotMatch(action, /AppMarketResources/);
  assert.match(action, /className="app-market-editor-open-preview"/);

  // At narrow widths the labelled preview action collapses to its icon so the
  // remaining header actions still fit beside the session title.
  const marketCss = await readSource('src/components/AppMarketPanel/AppMarketPanel.css');
  assert.match(
    marketCss,
    /@container \(max-width: 360px\) \{[\s\S]*?\.app-market-editor-open-preview \.ui-button__label \{\s*display: none;/,
  );
  assert.match(marketCss, /\.app-market-editor-open-preview \{[^}]*width: 32px;/);
});

test('composer actions keep their hit targets when the model name is long', async () => {
  // The model picker sits in the composer action row next to the send button.
  // Its trigger was content-sized, so a long model name overflowed the row and
  // flex-shrunk the send button (GitCode #7349 / GitHub #13397). Constrain the
  // picker to the action row and keep icon buttons from shrinking.
  const css = await readSource('src/components/ChatPanel/ChatPanel.css');
  const modeSelectRule = css.match(/^\.chat-model-selector \.chat-mode-select\s*\{[^}]*\}/m)?.[0] ?? '';
  assert.match(modeSelectRule, /max-width:\s*100%/);

  // Keep the constraint scoped to the model picker; the mode/permission pickers
  // in the left group must not collapse when the action row is tight.
  const bareModeSelectRule = css.match(/^\.chat-mode-select\s*\{[^}]*\}/m)?.[0] ?? '';
  assert.doesNotMatch(bareModeSelectRule, /max-width:\s*100%/);

  const actionButtonRule = css.match(/^\.chat-input-btn\s*\{[^}]*\}/m)?.[0] ?? '';
  assert.match(actionButtonRule, /flex:\s*0 0 auto/);

  // The left control group must keep a content-based basis; with a zero basis
  // it collapsed to 0px and its children overlapped the action row.
  const leftGroupRule = css.match(/^\.chat-input-toolbar-left\s*\{[^}]*\}/m)?.[0] ?? '';
  assert.match(leftGroupRule, /flex:\s*0 1 auto/);

  const labelRule = css.match(/^\.chat-mode-select__label\s*\{[^}]*\}/m)?.[0] ?? '';
  assert.match(labelRule, /overflow:\s*hidden/);
  assert.match(labelRule, /text-overflow:\s*ellipsis/);
});
