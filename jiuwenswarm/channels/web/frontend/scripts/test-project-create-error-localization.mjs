import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { transform } from 'esbuild';

const sourcePath = new URL('../src/multi-session/sidebar/projectCreateErrors.ts', import.meta.url);
const source = await readFile(sourcePath, 'utf8');
const compiled = await transform(source, {
  loader: 'ts',
  format: 'esm',
});
const moduleUrl = `data:text/javascript;base64,${Buffer.from(compiled.code).toString('base64')}`;
const { projectCreateErrorKey } = await import(moduleUrl);

assert.equal(
  projectCreateErrorKey(new Error('project_dir already exists')),
  'multiSession.project.errors.pathExists',
);
assert.equal(
  projectCreateErrorKey(new Error('Error: project_dir already exists')),
  'multiSession.project.errors.pathExists',
);
assert.equal(
  projectCreateErrorKey(new Error('project name already exists in this directory')),
  'multiSession.project.errors.nameExists',
);
assert.equal(projectCreateErrorKey(new Error('permission denied')), null);

const zh = JSON.parse(await readFile(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8'));
const en = JSON.parse(await readFile(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8'));

assert.equal(typeof zh.multiSession.project.errors.pathExists, 'string');
assert.equal(typeof en.multiSession.project.errors.pathExists, 'string');
assert.notEqual(zh.multiSession.project.errors.pathExists, 'project_dir already exists');
assert.notEqual(en.multiSession.project.errors.pathExists, 'project_dir already exists');

// 项目恢复冲突沿用 PROJECT_NAME_CONFLICT,两个入口(侧栏撤销移除、归档页撤销归档)
// 共用这两条文案;它们必须说明冲突范围是「同目录」,不能沿用旧的全局同名说法。
for (const [locale, dict] of [['zh', zh], ['en', en]]) {
  for (const path of [
    ['multiSession', 'project', 'errors', 'projectNameConflict'],
    ['settingsPanel', 'archivedTasks', 'errors', 'projectNameConflict'],
  ]) {
    const text = path.reduce((node, key) => node?.[key], dict);
    assert.equal(typeof text, 'string', `${locale}.${path.join('.')} missing`);
    assert.match(
      text,
      locale === 'zh' ? /同目录/ : /in this directory/,
      `${locale}.${path.join('.')} must name the directory condition`,
    );
  }
}

console.log('project create error localization ok');
