import assert from 'node:assert/strict';
import test from 'node:test';

import {
  filterSlashArgumentSuggestions,
  getSlashArgumentNames,
  getSlashArgumentReplacement,
  getSlashCommandArgSuggestion,
} from '../node_modules/.cache/slash-argument-completion/slashArgumentCompletion.mjs';

const commands = [
  { name: 'mcp', takesArgs: true, allowed_args: ['list', 'show'] },
  { name: 'compact', takesArgs: false, allowed_args: [] },
];

test('detects arg trigger after a selected command chip or typed command + space', () => {
  assert.deepEqual(getSlashCommandArgSuggestion('/mcp ', commands), {
    kind: 'slashArg',
    commandName: 'mcp',
    query: '',
    argumentStart: 5,
  });
  assert.deepEqual(getSlashCommandArgSuggestion('/mcp sh', commands), {
    kind: 'slashArg',
    commandName: 'mcp',
    query: 'sh',
    argumentStart: 5,
  });
  assert.equal(getSlashCommandArgSuggestion('/mcp list ', commands), null);
  assert.equal(getSlashCommandArgSuggestion('/unknown ', commands), null);
});

test('detects arg trigger when contentEditable emits NBSP separators', () => {
  assert.deepEqual(getSlashCommandArgSuggestion('/mcp\u00A0', commands), {
    kind: 'slashArg',
    commandName: 'mcp',
    query: '',
    argumentStart: 5,
  });
  assert.deepEqual(getSlashCommandArgSuggestion('/mcp\u00A0sh', commands), {
    kind: 'slashArg',
    commandName: 'mcp',
    query: 'sh',
    argumentStart: 5,
  });
  assert.equal(getSlashCommandArgSuggestion('/mcp\u00A0sh\u00A0', commands), null);
});

test('commands without allowed args do not open the argument picker', () => {
  assert.equal(getSlashCommandArgSuggestion('/compact ', commands), null);
  assert.deepEqual(getSlashArgumentNames(commands[1]), []);
});

test('filters available args by the current argument prefix', () => {
  assert.deepEqual(filterSlashArgumentSuggestions('mcp', commands, ''), ['list', 'show']);
  assert.deepEqual(filterSlashArgumentSuggestions('mcp', commands, 'sh'), ['show']);
  assert.deepEqual(filterSlashArgumentSuggestions('mcp', commands, 'zzz'), []);
});

test('replaces the current argument token and keeps a trailing separator', () => {
  const suggestion = getSlashCommandArgSuggestion('/mcp sh', commands);
  assert.deepEqual(getSlashArgumentReplacement('/mcp sh', 7, suggestion, 'show'), {
    start: 5,
    end: 7,
    text: 'show ',
  });
  assert.deepEqual(getSlashArgumentReplacement('/mcp sh tail', 7, suggestion, 'show'), {
    start: 5,
    end: 7,
    text: 'show',
  });
});

test('falls back to known args when legacy catalog omits allowed_args', () => {
  assert.deepEqual(getSlashArgumentNames({ name: 'mcp', takesArgs: true }), ['list', 'show']);
  assert.deepEqual(getSlashArgumentNames({ name: 'mcp', takesArgs: true, allowed_args: ['show'] }), ['show']);
});
