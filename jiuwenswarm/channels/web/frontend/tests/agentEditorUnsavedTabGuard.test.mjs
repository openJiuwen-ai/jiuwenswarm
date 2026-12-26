import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

// B-L4 守护：创建态页签互切不得静默丢弃未保存草稿——onCreateGroup/onCreateAgent
// 必须经 confirmEditorSwitch 包裹（dirty 时 window.confirm）；编辑态两个编辑器都
// 不渲染页签且切换入口置 undefined，确认文案 key 双语齐全。

const frontend = fileURLToPath(new URL('../', import.meta.url));
const panel = 'src/components/AgentManagementPanel/index.tsx';

test('editor tab switches are guarded by confirmEditorSwitch and hidden while editing', async () => {
  const source = await readFile(new URL(`../${panel}`, import.meta.url), 'utf8');
  assert.ok(
    /const confirmEditorSwitch = \(dirty: boolean, proceed: \(\) => void\)/.test(source),
    'confirmEditorSwitch helper must exist',
  );
  assert.ok(
    /onCreateGroup=\{editingId \? undefined : \(\) => confirmEditorSwitch\(/.test(source),
    'agent editor tab switch must be wrapped and disabled while editing',
  );
  assert.ok(
    /JSON\.stringify\(draft\) !== JSON\.stringify\(initialAgentDraft\.current\)/.test(source),
    'agent draft must be compared against its initial snapshot',
  );
  assert.ok(
    /onCreateAgent=\{groupEditingId \? undefined : \(\) => confirmEditorSwitch\(/.test(source),
    'group editor tab switch must be wrapped and disabled while editing',
  );
  assert.ok(
    /JSON\.stringify\(groupDraft\) !== JSON\.stringify\(EMPTY_GROUP_DRAFT\)/.test(source),
    'group draft must be compared against the empty group draft',
  );
  // 编辑态标题只渲染 editTitle 分支（页签仅存在于创建态分支）
  for (const [file, key] of [
    ['AgentEditor.tsx', 'agentManagement.form.editTitle'],
    ['AgentGroupEditor.tsx', 'agentManagement.group.form.editTitle'],
  ]) {
    const editor = await readFile(
      new URL(`../src/components/AgentManagementPanel/${file}`, import.meta.url),
      'utf8',
    );
    const escaped = key.replace(/\./g, '\\.');
    assert.ok(
      new RegExp(`mode === 'edit' \\? \\(\\s*<span>\\{t\\('${escaped}'\\)\\}<\\/span>`).test(editor),
      `${file} must hide create tabs in edit mode`,
    );
  }
});

for (const locale of ['zh', 'en']) {
  test(`unsavedTabConfirm key exists in ${locale}.json`, async () => {
    const locales = JSON.parse(
      await readFile(new URL(`../src/i18n/locales/${locale}.json`, import.meta.url), 'utf8'),
    );
    const confirm = locales?.agentManagement?.form?.unsavedTabConfirm;
    assert.equal(typeof confirm, 'string');
    assert.ok(confirm.length > 0);
  });
}
