import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';

const source = readFileSync(new URL('../src/components/ToolPanel/index.tsx', import.meta.url), 'utf8');
const ast = ts.createSourceFile('ToolPanel.tsx', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const mapping = ast.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'todoItemToTeamTask');
assert.ok(mapping);
const mapTodo = vm.runInNewContext(ts.transpileModule(`(${mapping.getText(ast)})`, {
  compilerOptions: { target: ts.ScriptTarget.ES2020 },
}).outputText);

for (const activeForm of ['查询天气', '正在查询天气']) {
  test(`task body uses description when activeForm is ${activeForm}`, () => {
    const task = mapTodo({ id: 'weather', content: '查询天气', activeForm,
      description: '查询未来七天天气和降雨情况', status: 'pending' });
    assert.equal(task.title, '查询天气');
    assert.equal(task.content, '查询未来七天天气和降雨情况');
    assert.equal(task.status, 'pending');
  });
}

for (const description of [undefined, '', '   ']) {
  test(`task without description has no body: ${JSON.stringify(description)}`, () => {
    const task = mapTodo({ id: 'weather', content: '查询天气', activeForm: '正在查询天气',
      description, status: 'completed' });
    assert.equal(task.title, '查询天气');
    assert.equal(task.content, undefined);
    assert.equal(task.status, 'completed');
  });
}
