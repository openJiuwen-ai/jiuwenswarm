import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

// Execute the production callbacks with injected dependencies, without mounting the full App.
export function loadCallback(path, name, bindings) {
  const source = ts.createSourceFile(
    path,
    readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8'),
    ts.ScriptTarget.Latest,
    true,
    path.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );
  let callback;
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === name) {
      const initializer = node.initializer;
      if (
        initializer && ts.isCallExpression(initializer) && initializer.expression.getText(source) === 'useCallback'
      ) {
        callback = initializer.arguments[0].getText(source);
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(callback, `${path}: ${name} callback must exist`);
  const { outputText } = ts.transpileModule(`const callback = ${callback};`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
  });
  return new Function(...Object.keys(bindings), `${outputText}\nreturn callback;`)(...Object.values(bindings));
}

// Keep the lifecycle prefix by default; use the full handler to verify completion effects.
export function loadProcessingStatusHandler(bindings, full = false) {
  const path = 'hooks/useWebSocket.ts';
  const source = ts.createSourceFile(
    path,
    readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8'),
    ts.ScriptTarget.Latest,
    true,
  );
  let callback;
  let backgroundGuard;
  let pickString;
  function visit(node) {
    if (ts.isFunctionDeclaration(node) && node.name?.text === 'pickString') pickString = node;
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === 'shouldIgnoreBackgroundTurn') {
      backgroundGuard = node.initializer;
    }
    if (
      ts.isCallExpression(node) &&
      node.expression.getText(source) === 'webClient.on' &&
      node.arguments[0]?.text === 'chat.processing_status'
    )
      callback = node.arguments[1];
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.ok(callback, 'processing status handler must exist');
  assert.ok(backgroundGuard, 'background turn guard must exist');
  assert.ok(pickString, 'background turn request ID helper must exist');
  const statements = [...callback.body.statements];
  const end = full
    ? statements.length
    : statements.findIndex((node) => node.getText(source).startsWith('const sessionPatch:'));
  assert.ok(end > 0);
  const body = statements
    .slice(0, end)
    .map((node) => node.getText(source))
    .join('\n');
  assert.match(body, /applyCommittedProcessingState\(sessionId, committedRevision, payload\.is_processing/);
  const handlerSource = `
    ${pickString.getText(source)}
    const shouldIgnoreBackgroundTurn = ${backgroundGuard.getText(source)};
    const handler = ({payload}) => { ${body} };
  `;
  const { outputText } = ts.transpileModule(handlerSource, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
  });
  return new Function(...Object.keys(bindings), `${outputText}\nreturn handler;`)(...Object.values(bindings));
}
