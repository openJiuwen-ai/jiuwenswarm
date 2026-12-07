// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM } from 'jsdom';

import {
  applyExternalCliPendingChoices,
  hasUnsavedExternalCliChanges,
  loadExternalCliPendingChoices,
  persistExternalCliPendingChoices,
} from '../node_modules/.cache/external-cli-install-state/externalCliInstallState.mjs';

function createStorage(initial = {}) {
  const values = new Map(Object.entries(initial));
  return {
    getItem: (key) => values.get(key) ?? null,
    removeItem: (key) => values.delete(key),
    setItem: (key, value) => values.set(key, value),
    values,
  };
}

test('pending external CLI choices survive a page refresh and restore the draft', () => {
  const storage = createStorage();
  const choices = {
    claude: { enabled: 'true', useBuiltin: 'true', cliPath: '' },
    codex: { enabled: 'true', useBuiltin: 'false', cliPath: '/usr/local/bin/codex' },
  };

  persistExternalCliPendingChoices(choices, storage);
  const restoredChoices = loadExternalCliPendingChoices(storage);
  const restoredDraft = applyExternalCliPendingChoices(
    {
      external_cli_agent_claude_enabled: 'false',
      external_cli_agent_claude_use_builtin: 'false',
      external_cli_agent_claude_cli_path: '',
      external_cli_agent_codex_enabled: 'false',
      external_cli_agent_codex_use_builtin: 'false',
      external_cli_agent_codex_cli_path: '',
    },
    restoredChoices,
  );

  assert.deepEqual(restoredChoices, choices);
  assert.equal(restoredDraft.external_cli_agent_claude_enabled, 'true');
  assert.equal(restoredDraft.external_cli_agent_claude_use_builtin, 'true');
  assert.equal(restoredDraft.external_cli_agent_codex_enabled, 'true');
  assert.equal(restoredDraft.external_cli_agent_codex_cli_path, '/usr/local/bin/codex');
});

test('pending external CLI storage ignores malformed entries and clears settled choices', () => {
  const key = 'jiuwenswarm.external-cli.pending-choices.v1';
  const storage = createStorage({
    [key]: JSON.stringify({
      claude: { enabled: true, useBuiltin: 'true', cliPath: '' },
      codex: { enabled: 'true', useBuiltin: 'false', cliPath: 'codex' },
      unknown: { enabled: 'true', useBuiltin: 'true', cliPath: '' },
    }),
  });

  assert.deepEqual(loadExternalCliPendingChoices(storage), {
    codex: { enabled: 'true', useBuiltin: 'false', cliPath: 'codex' },
  });

  persistExternalCliPendingChoices({}, storage);
  assert.equal(storage.values.has(key), false);
});

test('a dependency install managed choice is not reported as unsaved', () => {
  const saved = {
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '',
    external_cli_agent_codex_enabled: 'false',
    external_cli_agent_codex_use_builtin: 'false',
    external_cli_agent_codex_cli_path: '',
  };
  const choices = {
    claude: { enabled: 'true', useBuiltin: 'true', cliPath: '' },
  };
  const draft = applyExternalCliPendingChoices(saved, choices);

  assert.equal(hasUnsavedExternalCliChanges(saved, draft, choices, { claude: { status: 'running' } }), false);
});

test('editing a managed choice during installation is reported as unsaved', () => {
  const saved = {
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '',
  };
  const choices = {
    claude: { enabled: 'true', useBuiltin: 'true', cliPath: '' },
  };
  const draft = {
    ...applyExternalCliPendingChoices(saved, choices),
    external_cli_agent_claude_use_builtin: 'false',
  };

  assert.equal(hasUnsavedExternalCliChanges(saved, draft, choices, { claude: { status: 'running' } }), true);
});

test('an unrelated external CLI edit remains unsaved while another agent installs', () => {
  const saved = {
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '',
    external_cli_agent_codex_enabled: 'false',
    external_cli_agent_codex_use_builtin: 'false',
    external_cli_agent_codex_cli_path: '',
  };
  const choices = {
    claude: { enabled: 'true', useBuiltin: 'true', cliPath: '' },
  };
  const draft = {
    ...applyExternalCliPendingChoices(saved, choices),
    external_cli_agent_codex_enabled: 'true',
  };

  assert.equal(hasUnsavedExternalCliChanges(saved, draft, choices, { claude: { status: 'running' } }), true);
});

test('a stale pending choice is unsaved after the backend reports no active install', () => {
  const saved = {
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '',
  };
  const choices = {
    claude: { enabled: 'true', useBuiltin: 'true', cliPath: '' },
  };
  const draft = applyExternalCliPendingChoices(saved, choices);

  assert.equal(hasUnsavedExternalCliChanges(saved, draft, choices, { claude: { status: 'idle' } }), true);
});

test('restoring install status after refresh does not open the global progress dialog', () => {
  const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const restoreStart = appSource.indexOf('const restoreInstallStatuses = async () => {');
  const restoreEnd = appSource.indexOf('void restoreInstallStatuses();', restoreStart);
  const restoreBlock = appSource.slice(restoreStart, restoreEnd);

  assert.notEqual(restoreStart, -1);
  assert.notEqual(restoreEnd, -1);
  assert.match(restoreBlock, /setExternalCliInstallStatuses/);
  assert.doesNotMatch(restoreBlock, /setExternalCliInstallDialogOpen/);
});

test('the install dialog shows indeterminate activity for web installs without fake percentages', () => {
  // Task rendering lives in ExternalCliInstallProgress.tsx, shared by the
  // legacy dialog and the per-card inline progress block.
  const taskSource = readFileSync(new URL('../src/components/ExternalCliInstallProgress.tsx', import.meta.url), 'utf8');
  const dialogStyles = readFileSync(new URL('../src/components/ExternalCliInstallDialog.css', import.meta.url), 'utf8');

  assert.match(taskSource, /const installerActivity = status\.progress_kind === 'installer_activity'/);
  assert.match(taskSource, /installerActivity \|\| status\.phase === 'downloading'/);
  assert.match(taskSource, /const determinateProgress = status\.phase === 'downloading' && total > 0/);
  assert.match(taskSource, /status\.last_log \|\| status\.log_tail\?\.at\(-1\)/);
  assert.match(taskSource, /external-cli-install-dialog__progress--indeterminate/);
  assert.match(taskSource, /status\.status === 'running' && installerActivity && latestLog/);
  assert.match(taskSource, /config\.externalCli\.installActivity/);
  assert.match(dialogStyles, /\.external-cli-install-dialog \{[\s\S]*?width: 100%/);
  assert.match(dialogStyles, /\.external-cli-install-dialog__body \{[\s\S]*?overflow-x: hidden/);
  assert.match(dialogStyles, /\.external-cli-install-dialog__activity code \{[\s\S]*?overflow-wrap: anywhere/);
});

test('the persisted choice triggers a debounced auto-detection for both agents', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );

  assert.match(sectionSource, /const EXTERNAL_CLI_AUTO_DETECT_DELAY_MS = 400/);
  assert.match(sectionSource, /changeCliPath\(cliAgent, cliPathKey, event\.target\.value\)/);
  // Every listed agent (built-in or uploaded) is detected after its own path
  // changes, in the CLI mode (built-in vs external) it is configured for.
  assert.match(sectionSource, /for \(const \[cliAgent, cliPath\] of currentPaths\)/);
  assert.match(sectionSource, /for \(const \[cliAgent, cliPath, useBuiltin, enabled\] of currentPaths\)/);
  // Automatic detection stays silent; the manual detect button wraps it in
  // detectAndNotify, which toasts the outcome like the models settings'
  // connection test.
  assert.match(sectionSource, /detect\(cliAgent, cliPath, enabled \? useBuiltin : true\)/);
  assert.match(sectionSource, /void detectAndNotify\(cliAgent, cliPath, useBuiltin\)/);
  assert.match(sectionSource, /void detectAndNotify\(cliAgent, draftValues\[cliPathKey\] \|\| ''\)/);
  assert.match(sectionSource, /result\?\.status === 'ok' \|\| result\?\.status === 'warning'/);
  assert.match(sectionSource, /showHint\(t\('config\.externalCli\.savedHint'\)\)/);
  assert.match(sectionSource, /showHint\(t\('config\.externalCli\.detectSucceeded'\)\)/);
  assert.match(sectionSource, /data-testid="settings-external-cli-toast"/);
  assert.match(sectionSource, /detectRequestIdsRef\.current\[cliAgent\] !== requestId/);
});

test('saving an edited path validates it with a throwaway detect before committing', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );

  assert.match(sectionSource, /const probe = await detect\(cliAgent, requestedPath, false, \{ clearError: true \}\)/);
  assert.match(sectionSource, /if \(!probe \|\| \(probe\.status !== 'ok' && probe\.status !== 'warning'\)\)/);
  assert.match(
    sectionSource,
    /await commit\(cliAgent, \{ enabled: true, useBuiltin: false, cliPath: requestedPath \}\)/,
  );
});

test('a failed path validation keeps the edit form open instead of saving', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );

  assert.match(sectionSource, /updates\[useBuiltinKey\] = useBuiltin \? 'true' : 'false'/);
  assert.match(sectionSource, /updates\[cliPathKey\] = !useBuiltin \? cliPath : ''/);
  assert.match(sectionSource, /const committed = await validateAndCommitPath\(cliAgent, requestedPath\)/);
  assert.match(
    sectionSource,
    /if \(committed\) \{\s*setEditing\(\(prev\) => \(\{ \.\.\.prev, \[cliAgent\]: false \}\)\)/,
  );
  assert.match(sectionSource, /const observedCliPathsRef = useRef/);
  assert.match(sectionSource, /observedCliPathsRef\.current\[cliAgent\] = cliPath/);
  assert.match(sectionSource, /clearDetectResult\(cliAgent\)/);
});

test('toggling off keeps the agent choice and toggling on resolves an empty choice', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );

  // Disabling must not wipe the mode/path: re-enabling restores the choice.
  assert.match(sectionSource, /await commit\(cliAgent, \{ enabled: false, useBuiltin, cliPath: requestedPath \}\)/);
  // Empty choices go through PATH resolution before the built-in fallback.
  assert.match(sectionSource, /if \(useBuiltin \|\| !requestedPath\.trim\(\)\) \{/);
  assert.match(sectionSource, /await resolveEnabledChoice\(cliAgent, useBuiltin, requestedPath\)/);
  // Selecting the managed built-in path switches back to built-in mode
  // (use_builtin=true, no custom path) instead of pinning the installer-
  // managed path as a custom cli_path, and mirrors the post-commit echo
  // bookkeeping so the config echo never flashes "not installed" (!10307).
  assert.match(sectionSource, /next === builtinPaths\[cliAgent\]/);
  assert.match(sectionSource, /toggleAgentEnabled\(cliAgent, true, true, ''\)/);
  assert.match(sectionSource, /observedCliPathsRef\.current\[cliAgent\] = ''/);
});

test('re-detecting keeps the card layout stable instead of unmounting the path block', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );

  // `installed` must not depend on detectingNow: gating it unmounted the path
  // block and install button during probes, collapsing and regrowing the card
  // (the whole settings page shook on every 检测 click).
  assert.match(sectionSource, /const installed = isInstalledStatus\(result\)/);
  assert.doesNotMatch(sectionSource, /const installed = [^;]*detectingNow/);
  // Controls stay mounted and are merely disabled while detecting. Detect and
  // install disable independently: detect is a read-only probe, so it stays
  // usable while the agent's own install runs — only the install button
  // freezes then (a re-click would fire a duplicate force install).
  assert.doesNotMatch(sectionSource, /\{!detectingNow \? \(/);
  assert.match(sectionSource, /disabled=\{disabled \|\| !onDetect \|\| editing\[cliAgent\]\}/);
  assert.doesNotMatch(sectionSource, /!onDetect \|\| agentInstalling/);
  // Symmetrically, a running detect must not freeze the install entries:
  // the two actions are independent read-only/probe vs. commit operations.
  assert.doesNotMatch(sectionSource, /!onCommitAgent \|\| detectingNow/);
});

test('installed cards keep the detect+install pair and not-installed ones show the hint', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );

  // One-click install lives in two mutually exclusive places: the path-row
  // button pair (installed card) and the not-installed hint banner. The
  // banner hides only while a detect is in flight with a result on screen,
  // so a manual re-detect never flashes it — once the detect finishes the
  // banner follows the real result.
  const installBtnMatches = sectionSource.match(/settings-panel-external-cli-agent-install-btn/g) ?? [];
  assert.equal(installBtnMatches.length, 2);
  assert.match(sectionSource, /installNow\(cliAgent\)/);
  // A force install on an already-installed agent finishes silently backend-side,
  // so installNow must always toast the outcome to stay responsive.
  assert.match(sectionSource, /showHint\(t\('config\.externalCli\.installSucceeded'\)\)/);
  assert.match(sectionSource, /showNotInstalled && \(!result \|\| !detectingNow\)/);
  assert.doesNotMatch(sectionSource, /manualDetectAgents/);
  // Built-in mode shows the actual built-in CLI path from detection instead of
  // the generic placeholder text.
  assert.match(sectionSource, /useBuiltin && detectedPath && !agentInstalling \? \(/);
  // The path dropdown merges the persisted backend history between the saved
  // path and the PATH-detected candidate, so switching addresses never loses
  // the previous ones; explicit actions prune stale entries via
  // external_cli.validate_paths (backend history, not localStorage). The
  // built-in (managed) CLI path reported by every detection result is offered
  // last and stays constant across local-path switches (#6647) — switching to
  // a local executable must not wipe the built-in entry from the dropdown.
  assert.match(
    sectionSource,
    /for \(const path of \[\s+cliPath,\s+\.\.\.historyPaths,\s+pathCandidates\[cliAgent\] \|\| '',\s+detectedPath,\s+builtinPaths\[cliAgent\] \|\| '',\s+\]\)/,
  );
  assert.match(
    sectionSource,
    /parseExternalCliPathHistories\(draftValues\[externalCliKey\(cliAgent, 'path_histories'\)\]\)/,
  );
  // Built-in paths come from the detection payload (builtin_path), tracked
  // per agent; no localStorage history may reappear here.
  assert.match(sectionSource, /builtin_path \|\| prev\[cliAgent\]/);
  assert.doesNotMatch(sectionSource, /rememberBuiltinPath|removePathHistory|PATH_HISTORY/);
  assert.doesNotMatch(sectionSource, /config\.externalCli\.removePath/);
});

test('an explicit detect or save prunes stale path-history entries through the backend', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );
  const settingsSource = readFileSync(
    new URL('../src/features/settings/modules/agent/ExternalCliAgentsSettings.tsx', import.meta.url),
    'utf8',
  );
  const providerSource = readFileSync(
    new URL('../src/features/settings/services/SettingsServicesProvider.tsx', import.meta.url),
    'utf8',
  );

  // Cleanup only runs when the caller marks the detect as an explicit user
  // action: automatic probes (debounce, post-install, toggle) never touch it.
  assert.match(
    sectionSource,
    /\(result\.status === 'ok' \|\| result\.status === 'warning'\) && options\?\.cleanupHistory/,
  );
  assert.match(sectionSource, /onCleanupPathHistories\?\.\(cliAgent, result\.path \|\| ''\)/);
  assert.match(sectionSource, /detect\(cliAgent, cliPath, useBuiltin, \{ cleanupHistory: true, clearError: true \}\)/);
  assert.match(sectionSource, /detect\(cliAgent, requestedPath, false, \{ cleanupHistory: true, clearError: true \}\)/);
  // The settings module owns the cleanup: it validates history entries on
  // disk and hands only the confirmed misses to the backend prune, which
  // drops them from the on-disk history (never the whole key).
  assert.match(settingsSource, /const cleanupPersistedPathHistories = useCallback/);
  assert.match(settingsSource, /onValidateExternalCliPaths\(\[\.\.\.new Set\(\[\.\.\.histories, \.\.\.knownGood\]\)\]\)/);
  // Only a confirmed miss evicts an entry; unreadable (null) stays put.
  assert.match(settingsSource, /const removePaths = histories\.filter\(\(path\) => !knownGood\.includes\(path\) && results\[path\] === false\);/);
  assert.match(settingsSource, /await onPruneExternalCliPathHistories\(cliAgent, removePaths\);/);
  // The prune survivors must still contain every entry this snapshot did not
  // ask to remove; a server-side snapshot from another config file (split
  // gateway deployment) would erase still-valid addresses — skip instead.
  assert.match(settingsSource, /const prunedSet = new Set\(next\);/);
  assert.match(
    settingsSource,
    /histories\.some\(\(path\) => !removePaths\.includes\(path\) && !prunedSet\.has\(path\)\)/,
  );
  assert.match(settingsSource, /onCleanupPathHistories=\{cleanupPersistedPathHistories\}/);
  // The service contract exposes the backend batch validator (three-valued)
  // and the server-side prune used by the cleanup.
  assert.match(
    providerSource,
    /onValidateExternalCliPaths\?: \(paths: string\[\]\) => Promise<Record<string, boolean \| null>>;/,
  );
  assert.match(
    providerSource,
    /onPruneExternalCliPathHistories\?: \(agent: ExternalCliAgentKind, removePaths: string\[\]\) => Promise<string\[\]>;/,
  );
});

test('a saved cli_path change appends the previous path to the local history', () => {
  const settingsSource = readFileSync(
    new URL('../src/features/settings/modules/agent/ExternalCliAgentsSettings.tsx', import.meta.url),
    'utf8',
  );

  // persistUpdates mirrors the backend merge so the dropdown offers the
  // replaced path immediately, without waiting for a config reload.
  assert.match(settingsSource, /const EXTERNAL_CLI_PATH_HISTORY_LIMIT = 10;/);
  assert.match(settingsSource, /if \(!oldPath \|\| oldPath === newPath\) continue;/);
  assert.match(settingsSource, /historyPatch\[historyKey\] = JSON\.stringify\(next\);/);
  // The replaced path moves to the tail (newest last): resolveEnabledChoice
  // probes the tail first, so re-selecting an old address must refresh its
  // position or the restart restore picks a stale entry (#6753).
  assert.match(
    settingsSource,
    /\[\.\.\.history\.filter\(\(path\) => path !== oldPath\), oldPath\]\.slice\(\s*-EXTERNAL_CLI_PATH_HISTORY_LIMIT,\s*\)/,
  );
  // The mirrored history reaches savedValues, draftValues, and the config store.
  assert.match(settingsSource, /for \(const \[key, value\] of Object\.entries\(historyPatch\)\) \{\s*next\[key\] = value;\s*\}/);
});

test('disabling moves the preserved path to the history tail even when already recorded', () => {
  const settingsSource = readFileSync(
    new URL('../src/features/settings/modules/agent/ExternalCliAgentsSettings.tsx', import.meta.url),
    'utf8',
  );
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );

  // The disable flow must keep the "tail = most recent" invariant for the
  // same address too: a dedup-only skip leaves a stale position behind and
  // the restart restore then picks the wrong entry (#6753 关闭重启后恢复旧地址).
  assert.match(
    settingsSource,
    /const next = \[\.\.\.history\.filter\(\(path\) => path !== preservedPath\), preservedPath\]\.slice\(\s*-EXTERNAL_CLI_PATH_HISTORY_LIMIT,\s*\)/,
  );
  assert.match(settingsSource, /if \(JSON\.stringify\(next\) !== JSON\.stringify\(history\)\) \{\s*updates\[historyKey\] = JSON\.stringify\(next\);\s*\}/);
  // The disable commit carries the preserved path (enabled=false) that feeds
  // the move-to-end merge above.
  assert.match(sectionSource, /await commit\(cliAgent, \{ enabled: false, useBuiltin, cliPath: requestedPath \}\);/);
});

test('the replay save hands its pre-save path to the server-side prune cleanup', () => {
  const settingsSource = readFileSync(
    new URL('../src/features/settings/modules/agent/ExternalCliAgentsSettings.tsx', import.meta.url),
    'utf8',
  );

  // The replay flow hands the pre-save path to the cleanup so the just
  // appended old path is treated as known-good, never pruned away.
  assert.match(settingsSource, /options\?: \{ effectivePath\?: string \}/);
  assert.match(settingsSource, /effectivePath: pending\.cliPath,/);
  // Cleanup must not overwrite the whole history key from a React snapshot:
  // the backend prune is the only writer, so entries appended by a
  // concurrent save between the snapshot and the prune survive.
  assert.doesNotMatch(settingsSource, /replacedPath/);
  assert.doesNotMatch(settingsSource, /const cleanupPersistedPathHistories = useCallback\((?:[^{}]|\{[^{}]*\})*?onSave\(updates\)/);
});

test('install-now bypasses the no-change short circuit so a deleted built-in CLI can be repaired', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );
  const settingsSource = readFileSync(
    new URL('../src/features/settings/modules/agent/ExternalCliAgentsSettings.tsx', import.meta.url),
    'utf8',
  );

  // The install click must carry force so the commit always sends a payload.
  assert.match(
    sectionSource,
    /await commit\(cliAgent, \{ \.\.\.choice, force: true \}\)/,
  );
  // The settings commit short-circuits identical choices EXCEPT for forced
  // ones: without this the backend never sees the agent's keys and its
  // dependency repair never runs, so 一键安装 is a silent no-op when the
  // built-in CLI file was deleted manually.
  assert.match(settingsSource, /if \(!choice\.force\) return;/);
  assert.match(
    settingsSource,
    /updates\[externalCliKey\(cliAgent, 'enabled'\)\] = choice\.enabled \? 'true' : 'false';/,
  );
});

test('installation with an empty path commits the built-in CLI regardless of PATH discovery', async () => {
  // !10678：检测语义改为"内置 SDK+CLI 是否可用"——PATH 上的第三方 CLI 不再
  // 被自动提交为自定义路径，空路径的一键安装一律落内置（SDK+CLI 由一键安装
  // 流程安装）。available 翻转模拟"机器上有/没有可用 PATH CLI"，结果不变。
  const initial = {
    external_cli_agent_codex_enabled: 'true',
    external_cli_agent_codex_use_builtin: 'false',
    external_cli_agent_codex_cli_path: '',
  };
  let available = true;
  const env = await mountCliSection(initial, async (agent) => ({
    cli_agent: agent,
    status: available ? 'warning' : 'missing',
    path: available ? '/local/codex' : '',
  }));
  try {
    const install = '[data-testid="settings-panel-external-cli-agent-install-btn"][data-variant="codex"]';
    await env.click(install);
    assert.deepEqual(env.commits.at(-1), ['codex', {
      enabled: true, useBuiltin: true, cliPath: '', force: true,
    }]);
    available = false;
    await env.click(install);
    assert.deepEqual(env.commits.at(-1), ['codex', {
      enabled: true, useBuiltin: true, cliPath: '', force: true,
    }]);
  } finally {
    env.cleanup();
  }
});

async function mountCliSection(draftValues, onDetect, sectionProps = {}) {
  const { ExternalCliAgentsSection } = await import(
    '../node_modules/.cache/external-cli-section/components/ExternalCliAgentsSection.mjs'
  );
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
  const previous = new Map();
  for (const [key, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    localStorage: dom.window.localStorage,
    HTMLElement: dom.window.HTMLElement,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key));
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  const root = createRoot(document.getElementById('root'));
  const commits = [];
  const props = {
    draftValues,
    // 自动落闸依据持久化快照决策；未显式传入时与草稿一致，保持既有用例行为
    persistedValues: sectionProps.persistedValues ?? draftValues,
    onDetect,
    onChange: () => {},
    onCommitAgent: async (agent, choice) => { commits.push([agent, choice]); },
    initialResults: {
      // 生产网关每次探测都携带 builtin_path（#6647）；种子结果对齐该契约，
      // 内置卡的已安装判定依赖 path === builtin_path（#6753）。
      claude: { cli_agent: 'claude', status: 'ok', path: '/bundled/claude', builtin_path: '/bundled/claude', reference_version: '2.1.206' },
    },
    t: (key) => key,
    ...sectionProps,
  };
  const render = async (values) => {
    props.draftValues = values;
    await act(async () => { root.render(createElement(ExternalCliAgentsSection, props)); });
    await act(() => new Promise((resolve) => setTimeout(resolve, 400)));
  };
  await render(draftValues);
  return {
    commits,
    render,
    click: async (selector) => {
      const element = document.querySelector(selector);
      assert.ok(element, selector);
      assert.equal(element.disabled, false, selector);
      await act(async () => { element.click(); });
    },
    cleanup: () => {
      act(() => root.unmount());
      dom.window.close();
      for (const [key, descriptor] of previous) {
        if (descriptor) Object.defineProperty(globalThis, key, descriptor);
        else delete globalThis[key];
      }
    },
  };
}

function assertCliStatus(agent, expected) {
  const status = document.querySelector(
    `[data-testid="settings-panel-external-cli-agent-status"][data-variant="${agent}"]`,
  );
  assert.ok(status, `${agent} status badge`);
  assert.equal(status.textContent, `config.externalCli.${expected}`, agent);
}

for (const [name, enabled, detectionStatus, referenceVersion, expected] of [
  ['undetected and disabled', false, null, undefined, 'notInstalled'],
  ['missing CLI with an SDK', false, 'missing', '0.144.4', 'notInstalled'],
  ['usable CLI without an SDK and disabled', false, 'ok', '', 'notInstalled'],
  ['usable CLI without an SDK and enabled', true, 'ok', undefined, 'notInstalled'],
  ['installed and disabled', false, 'ok', '0.144.4', 'disabled'],
  ['installed with a warning and disabled', false, 'warning', '0.144.4', 'disabled'],
  ['installed and enabled', true, 'ok', '0.144.4', 'installed'],
]) {
  test(`external CLI status labels: ${name}`, async () => {
    const agents = ['claude', 'codex'];
    const draft = Object.fromEntries(agents.map((agent) => [
      `external_cli_agent_${agent}_enabled`, String(enabled),
    ]));
    const managedProbePath = 'D:\\tools\\builtin\\cli.exe';
    const initialResults = detectionStatus === null ? {} : Object.fromEntries(agents.map((agent) => [
      agent, {
        cli_agent: agent,
        status: detectionStatus,
        reference_version: referenceVersion,
        // 完整内置路径探测形态：ok/warning 结果的 path 命中托管路径
        // （#6753 已安装判定要求 path === builtin_path）。
        ...(detectionStatus === 'ok' || detectionStatus === 'warning'
          ? { path: managedProbePath, builtin_path: managedProbePath }
          : {}),
      },
    ]));
    const env = await mountCliSection(draft, undefined, { initialResults });
    try {
      for (const agent of agents) {
        assertCliStatus(agent, expected);
        const installHint = document.querySelector(
          `[data-testid="settings-panel-external-cli-agent-install-hint"][data-variant="${agent}"]`,
        );
        assert.equal(Boolean(installHint), expected === 'notInstalled', agent);
      }
    } finally {
      env.cleanup();
    }
  });
}

test('a PATH-fallback probe cannot mark a disabled builtin agent installed (#6753)', async () => {
  const managed = 'D:\\每日构建\\20261202\\venv\\Lib\\site-packages\\codex_cli_bin\\bin\\codex.exe';
  const switchSelector = '[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="codex"]';
  // 场景一：探测走 PATH 兜底命中外部 codex（path ≠ builtin_path）→ 未安装、开关锁死。
  // 内置模式的禁用者经 disabled_modes 恢复 use_builtin=true，卡片处于内置模式。
  const envPath = await mountCliSection(
    { external_cli_agent_codex_enabled: 'false', external_cli_agent_codex_use_builtin: 'true' },
    (agent, path, builtin) => Promise.resolve({
      cli_agent: agent, status: 'ok', path: 'D:\\codex\\codex.exe', version: '0.171.0',
      reference_version: '0.171.0', builtin_path: managed,
    }),
  );
  try {
    await new Promise((resolve) => setTimeout(resolve, 650));
    // 状态行必须是"未安装"（内置不完整不得显示已安装态的"已关闭"），
    // 但开关保持可点：PATH 上的可用 codex 允许用户直接启用或引导一键安装。
    assertCliStatus('codex', 'notInstalled');
    const sw = document.querySelector(switchSelector);
    assert.ok(sw, 'codex switch');
    assert.equal(sw.disabled, false, '内置不完整时开关不应锁死（PATH 可用仍可启用）');
  } finally {
    envPath.cleanup();
  }
  // 场景二：探测命中托管路径（path = builtin_path）且 reference_version 有值
  // → 已关闭（已安装未启用，开关可点）
  const envManaged = await mountCliSection(
    { external_cli_agent_codex_enabled: 'false' },
    (agent, path, builtin) => Promise.resolve({
      cli_agent: agent, status: 'ok', path: managed, version: '0.144.4',
      reference_version: '0.144.4', builtin_path: managed,
    }),
  );
  try {
    await new Promise((resolve) => setTimeout(resolve, 650));
    assertCliStatus('codex', 'disabled');
    const sw = document.querySelector(switchSelector);
    assert.ok(sw, 'codex switch');
    assert.equal(sw.disabled, false, '已安装未启用时开关应可点');
  } finally {
    envManaged.cleanup();
  }
  // 场景三：用户刻意配置的本地路径（禁用时保留在 cli_path 里）——探测结果
  // 的 path 是本地地址、与托管路径不等，但不算"未安装"：本地 CLI 可用，
  // 禁用后显示"已关闭"，不得引导重装内置包（#6753 检视）。
  const envLocal = await mountCliSection(
    { external_cli_agent_codex_enabled: 'false', external_cli_agent_codex_cli_path: 'D:\\claude.exe' },
    (agent, path, builtin) => Promise.resolve({
      cli_agent: agent, status: 'ok', path: 'D:\\claude.exe', version: '2.1.0',
      reference_version: '2.1.0', builtin_path: managed,
    }),
  );
  try {
    await new Promise((resolve) => setTimeout(resolve, 650));
    assertCliStatus('codex', 'disabled');
    const sw = document.querySelector(switchSelector);
    assert.ok(sw, 'codex switch');
    assert.equal(sw.disabled, false, '已配置本地路径的禁用态开关应可点');
  } finally {
    envLocal.cleanup();
  }
  // 场景三：本地路径模式的禁用者——刷新页面后 flatten 对禁用者不回显
  // cli_path（external_cli_read.py:89/104），自动探测走 PATH 兜底命中本地
  // 可执行文件（ok + reference_version），但卡片处于本地模式、不属于
  // "内置不完整"：状态行保持"已关闭"，不得退化为"未安装"引导重装
  // （#6753 检视：builtinComplete 只在内置模式生效）。
  const envLocalRefresh = await mountCliSection(
    { external_cli_agent_codex_enabled: 'false' },
    (agent, path, builtin) => Promise.resolve({
      cli_agent: agent, status: 'ok', path: 'D:\\codex\\codex.exe', version: '0.171.0',
      reference_version: '0.144.4', builtin_path: managed,
    }),
  );
  try {
    await new Promise((resolve) => setTimeout(resolve, 650));
    assertCliStatus('codex', 'disabled');
    const sw = document.querySelector(switchSelector);
    assert.ok(sw, 'codex switch');
    assert.equal(sw.disabled, false, '本地路径模式的禁用态开关应可点');
  } finally {
    envLocalRefresh.cleanup();
  }
});

test('a disabled uploaded custom agent keeps the installed/disabled state (#6753)', async () => {
  // 自定义（上传）agent 的 reference_version/builtin_path 恒为空（后端只对
  // claude/codex 提供），builtinComplete 恒为 false——但 custom 卡片的状态行
  // 由 statusText(displayResult) 驱动（探测状态），不消费 showNotInstalled，
  // 所以禁用+探测 ok 显示 statusOk；!custom 守卫防御未来 custom 卡片引入
  // showNotInstalled 消费时重蹈"未安装误判"（#6753 检视）。
  const customAgent = { name: 'opencode', version: '0.1.0', summary: 'OpenCode', has_cli: true };
  const env = await mountCliSection(
    { external_cli_agent_opencode_enabled: 'false' },
    (agent) => Promise.resolve({
      cli_agent: agent, status: 'ok', path: '/uploaded/opencode-cli', version: '1.0.0',
    }),
    { customAgents: [customAgent] },
  );
  try {
    await new Promise((resolve) => setTimeout(resolve, 650));
    assertCliStatus('opencode', 'statusOk');
    const sw = document.querySelector(
      '[data-testid="settings-panel-external-cli-agent-toggle"][data-variant="opencode"]',
    );
    assert.ok(sw, 'opencode toggle');
    assert.equal(sw.getAttribute('aria-checked'), 'false', 'custom 禁用态显示 OFF');
  } finally {
    env.cleanup();
  }
});

test('external CLI status labels prioritize detection and installation over disabled or missing', async () => {
  const pending = [];
  const onDetect = (agent) => new Promise((resolve) => {
    pending.push(() => resolve({ cli_agent: agent, status: 'missing' }));
  });
  const env = await mountCliSection({
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_codex_enabled: 'false',
  }, onDetect, {
    initialResults: {},
    installStatuses: { claude: { status: 'running' }, codex: { status: 'running' } },
  });
  try {
    assertCliStatus('claude', 'detecting');
    assertCliStatus('codex', 'detecting');
    await act(async () => { for (const resolve of pending) resolve(); });
    assertCliStatus('claude', 'installPhase.running');
    assertCliStatus('codex', 'installPhase.running');
  } finally {
    env.cleanup();
  }
});

test('PATH remains selectable with a saved built-in choice and after changing executables', async () => {
  const initial = {
    external_cli_agent_claude_enabled: 'true',
    external_cli_agent_claude_use_builtin: 'true',
    external_cli_agent_claude_cli_path: '',
  };
  const onDetect = async (agent, path, builtin) => ({
    cli_agent: agent, status: 'ok', path: path || (builtin ? '/bundled/claude' : '/local/claude'),
    builtin_path: '/bundled/claude',
    reference_version: '2.1.206',
  });
  const env = await mountCliSection(initial, onDetect);
  try {
    const select = '[data-testid="settings-panel-external-cli-agent-cli-path-select"][data-variant="claude"]';
    await env.click(select);
    const localOption = [...document.querySelectorAll('[role="option"]')].find(
      (item) => item.textContent.includes('/local/claude'),
    );
    assert.ok(localOption);
    await act(async () => { localOption.click(); });
    assert.deepEqual(env.commits.at(-1), ['claude', {
      enabled: true, useBuiltin: false, cliPath: '/local/claude',
    }]);
    await env.render({ ...initial, external_cli_agent_claude_use_builtin: 'false', external_cli_agent_claude_cli_path: '/other/claude' });
    await env.click(select);
    assert.ok([...document.querySelectorAll('[role="option"]')].some(
      (item) => item.textContent.includes('/local/claude'),
    ));
  } finally {
    env.cleanup();
  }
});

test('enabling with an empty path falls back to the built-in CLI; explicit choices survive repair', async () => {
  // !10678：空路径的启用/安装不再探测 PATH 候选（PATH 上的裸 CLI 不能满足
  // 集群模式的 SDK 需求），历史为空时一律落内置；显式路径的修复保存不变。
  const initial = {
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '',
  };
  const env = await mountCliSection(initial, async (agent, path) => ({
    cli_agent: agent, status: 'ok', path: path || '/local/claude',
    builtin_path: '/local/claude',
    reference_version: '2.1.206',
  }));
  try {
    await env.click('[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="claude"]');
    assert.deepEqual(env.commits.at(-1), ['claude', { enabled: true, useBuiltin: true, cliPath: '' }]);
    const install = '[data-testid="settings-panel-external-cli-agent-install-btn"][data-variant="claude"]';
    await env.render({ ...initial, external_cli_agent_claude_enabled: 'true' });
    await env.click(install);
    assert.deepEqual(env.commits.at(-1)[1], { enabled: true, useBuiltin: true, cliPath: '', force: true });
    // 显式自定义路径的修复保存保持不变
    await env.render({ ...initial, external_cli_agent_claude_enabled: 'true', external_cli_agent_claude_cli_path: '/custom/claude' });
    await env.click(install);
    assert.equal(env.commits.at(-1)[1].cliPath, '/custom/claude');
    await env.render({ ...initial, external_cli_agent_claude_enabled: 'true', external_cli_agent_claude_use_builtin: 'true' });
    await env.click(install);
    assert.deepEqual(env.commits.at(-1)[1], { enabled: true, useBuiltin: true, cliPath: '', force: true });
  } finally {
    env.cleanup();
  }
});

test('an existing directory is reported as an invalid CLI executable path', () => {
  const sectionSource = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );
  const zhLocale = readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8');
  const enLocale = readFileSync(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8');

  assert.match(sectionSource, /result\.reason === 'directory'/);
  assert.match(sectionSource, /config\.externalCli\.directoryPath/);
  assert.match(zhLocale, /"directoryPath": "所填路径是一个目录/);
  assert.match(enLocale, /"directoryPath": "The entered path is a directory/);
});

test('the detection hint distinguishes PATH lookup from executable validation', () => {
  const zhLocale = readFileSync(new URL('../src/i18n/locales/zh.json', import.meta.url), 'utf8');
  const enLocale = readFileSync(new URL('../src/i18n/locales/en.json', import.meta.url), 'utf8');
  const section = readFileSync(
    new URL('../src/components/ExternalCliAgentsSection.tsx', import.meta.url),
    'utf8',
  );

  assert.match(zhLocale, /"detectHint": "检测 CLI 可执行文件并校验版本；未填写路径时从系统 PATH 查找"/);
  assert.match(enLocale, /"detectHint": "Validate the CLI executable and check its version/);
  // Saved paths are mandatory (an empty path cannot pass save validation), so
  // the installed-card detect button uses a dedicated hint without the PATH
  // fallback wording, and editing a path freezes the sibling controls.
  assert.match(zhLocale, /"redetectHint": "重新检测当前 CLI 可执行文件并校验版本"/);
  assert.match(enLocale, /"redetectHint": "Re-check the current CLI executable and validate its version"/);
  assert.match(section, /title=\{t\('config\.externalCli\.redetectHint'\)\}/);
  assert.match(section, /disabled=\{disabled \|\| !onDetect \|\| editing\[cliAgent\]\}/);
  // The install buttons freeze like their siblings while a commit runs or an
  // install is in flight; the one-click install spinner must only reflect its
  // own action (installInFlight), never a generic card commit — re-enabling an
  // already-installed agent toggles the switch, not a re-install (#6620).
  assert.match(section, /!onCommitAgent \|\| committing\[cliAgent\] \|\| installInFlight\[cliAgent\] \|\| agentInstalling \|\| editing\[cliAgent\]/);
  assert.match(section, /loading=\{installInFlight\[cliAgent\]\}/);
  // 卡片开关的 spinner 是保存在途反馈本身（#6823）：有意跟随卡片级 commit，
  // 与一键安装按钮"只认 installInFlight"（上一行正向断言钉死）相区分。
  assert.match(section, /loading=\{committing\[cliAgent\]\}/);
  // 未安装（探测缺失/无结果）时开关只能是禁用：显示 OFF 并锁死，启用必须先
  // 经一键安装就绪 SDK（!10678 检视）。已启用但 SDK 消失的 agent 同样锁定
  // 显示为禁用；持久化仍由手动检测的自动落闸或显式保存负责，自动探测不改写配置。
  assert.match(section, /disabled=\{disabled \|\| !installed \|\| committing\[cliAgent\] \|\| agentInstalling \|\| editing\[cliAgent\]\}/);
  assert.match(section, /checked=\{enabled && installed\}/);
  assert.match(section, /检测确认当前配置的可执行文件不存在/);
  // 自动落闸只认 missing/unsupported（地址不存在/不可执行）；unavailable
  // （可执行文件在、版本命令失败）不落闸，保留手动关闭的能力。
  assert.match(section, /result\.status === 'missing' \|\| result\.status === 'unsupported'/);
  // 自动落闸只依据持久化快照决策与提交，不持久化未保存的草稿路径（!10406）。
  assert.match(section, /probedPersistedChoice/);
  assert.match(section, /await commit\(cliAgent, \{\s+enabled: false,\s+useBuiltin: persistedValues\[useBuiltinKey\] === 'true',/);
  // 落闸后不用顶部成功弹窗，改在卡片内下方红字提醒无法启用该地址。
  assert.match(section, /unableEnableDeletedPath/);
  assert.match(section, /unableEnableDeletedBuiltin/);
});

test('a confirmed miss on the persisted path auto-disables the agent', async () => {
  // 手动检测确认持久化路径缺失 → 自动落闸：提交 enabled=false 且保留
  // 持久化的模式/路径，未安装徽标与开关状态保持一致（!10406 检视）。
  // 检测按钮仅在 installed && enabled 的路径行上渲染，桩需先返回可用
  // 状态让按钮挂载，点击时再返回缺失。
  const initial = {
    external_cli_agent_codex_enabled: 'true',
    external_cli_agent_codex_use_builtin: 'false',
    external_cli_agent_codex_cli_path: '/local/codex',
  };
  let available = true;
  const env = await mountCliSection(initial, async (agent, cliPath, useBuiltin) => ({
    cli_agent: agent,
    // 落闸后的自动探测以禁用兜底的内置模式（useBuiltin=true）跑：内置 CLI
    // 完好时返回 ok——回归场景正是这个 ok 曾把落闸红字清掉（#6753）。
    status: available ? 'warning' : (useBuiltin ? 'ok' : 'missing'),
    path: available ? (cliPath || '/local/codex') : (useBuiltin ? '/bundled/codex' : ''),
    version: available ? '0.163.0' : (useBuiltin ? '0.144.4' : ''),
    // installed 判定要求探测结果携带 reference_version（SDK 门控的前端映射）
    reference_version: available || useBuiltin ? '0.163.0' : '',
  }), { persistedValues: initial });
  try {
    await env.click('[data-testid="settings-panel-external-cli-agent-detect-btn"][data-variant="codex"]');
    // 第一次点击探测可用：顶部成功弹窗出现，3 秒后自动消失。等它消失，
    // 既验证自动消失，也为落闸断言清场（否则会把上一次成功提示误判为
    // 落闸后仍弹窗）。
    assert.ok(document.querySelector('[data-testid="settings-external-cli-toast"]'), 'passing detect toasts');
    await act(() => new Promise((resolve) => setTimeout(resolve, 3200)));
    // 元素存在性断言一律用 assert.ok：失败的 assert.equal(element, null) 会在
    // 错误消息里无限深度 inspect react fiber 图（百 MB 级字符串），把进程拖到
    // OOM（RangeError）而不是干净失败。
    assert.ok(!document.querySelector('[data-testid="settings-external-cli-toast"]'), 'success toast auto-dismisses');
    available = false;
    await env.click('[data-testid="settings-panel-external-cli-agent-detect-btn"][data-variant="codex"]');
    assert.deepEqual(env.commits.at(-1), ['codex', {
      enabled: false, useBuiltin: false, cliPath: '/local/codex',
    }]);
    // 落闸提示在卡片内下方红字呈现（t 桩返回 key），不再弹顶部成功提示。
    const cardError = document.querySelector(
      '[data-testid="settings-panel-external-cli-agent-error"][data-variant="codex"]',
    );
    assert.ok(cardError, 'in-card error hint should render');
    assert.match(cardError.textContent, /unableEnableDeletedPath/);
    assert.ok(!document.querySelector('[data-testid="settings-external-cli-toast"]'), 'gate path must not toast');
    // 落闸提交的配置回显（enabled 变化）会触发自动探测重跑（400ms 防抖），
    // 且探测以禁用兜底的内置模式跑出 ok：自动探测不得清落闸红字，否则提醒
    // 一闪而过（#6753）。
    await env.render({ ...initial, external_cli_agent_codex_enabled: 'false' });
    await act(() => new Promise((resolve) => setTimeout(resolve, 1200)));
    assert.ok(
      document.querySelector('[data-testid="settings-panel-external-cli-agent-error"][data-variant="codex"]'),
      'gate error hint survives the follow-up auto detect',
    );
  } finally {
    env.cleanup();
  }
});

test('switching to a local path keeps the built-in CLI path in the dropdown', async () => {
  // 场景：内置已安装（内置模式），切换/保存为本地可用地址后，下拉框里的
  // 内置路径应仍然保留（#6647 修复的行为不回归）。
  const initial = {
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_claude_use_builtin: 'true',
    external_cli_agent_claude_cli_path: '',
  };
  const BUILTIN = '/bundled/claude';
  const onDetect = async (agent, path) => ({
    cli_agent: agent,
    status: 'ok',
    path: path || BUILTIN,
    builtin_path: BUILTIN,
    // installed 判定要求探测结果携带 reference_version（SDK 门控的前端映射）
    reference_version: '0.171.0',
  });
  const env = await mountCliSection(initial, onDetect, {
    onResultsChange: (r) => console.error('[T34-results]', JSON.stringify(r.claude ?? null)),
  });
  try {
    // 切到本地路径草稿并点开关启用 → 提交本地路径
    await env.render({
      ...initial,
      external_cli_agent_claude_use_builtin: 'false',
      external_cli_agent_claude_cli_path: '/local/claude',
    });
    console.error('[T34-debug]', JSON.stringify({
      switchDisabled: document.querySelector('[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="claude"]')?.disabled,
      status: document.querySelector('[data-testid="settings-panel-external-cli-agent-status"][data-variant="claude"]')?.textContent,
    }));
    await env.click('[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="claude"]');
    assert.deepEqual(env.commits.at(-1), ['claude', {
      enabled: true, useBuiltin: false, cliPath: '/local/claude',
    }]);
    // 配置回显（真实流程由 persistUpdates + 配置刷新同步草稿）
    await env.render({
      ...initial,
      external_cli_agent_claude_enabled: 'true',
      external_cli_agent_claude_use_builtin: 'false',
      external_cli_agent_claude_cli_path: '/local/claude',
    });
    // 保存后打开下拉：内置路径应仍在选项中
    const select = '[data-testid="settings-panel-external-cli-agent-cli-path-select"][data-variant="claude"]';
    await env.click(select);
    const optionTexts = [...document.querySelectorAll('[role="option"]')].map((item) => item.textContent);
    assert.ok(optionTexts.some((t) => t.includes(BUILTIN)), '内置路径应仍在下拉选项中（#6647）');
    assert.ok(optionTexts.some((t) => t.includes('/local/claude')), '本地路径也应在选项中');
  } finally {
    env.cleanup();
  }
});

test('DIAG1: initial state shows the one-click install entry', async () => {
  // #6753 问题一：三方 agent 初始化状态应有一键安装入口
  const initial = {
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '',
  };
  const env = await mountCliSection(initial, async (agent, path) => ({
    cli_agent: agent,
    status: 'missing',
    path: '',
    message: 'not found',
  }));
  try {
    // 初始状态（探测尚未落结果）：一键安装横幅应可见
    let banner = document.querySelector('[data-testid="settings-panel-external-cli-agent-install-hint"][data-variant="claude"]');
    console.error('[DIAG-A1] initial banner:', !!banner);
    assert.ok(banner, '初始状态应有一键安装入口');
    // 探测确认缺失后：横幅仍应可见（未安装 → 禁用）
    await act(async () => new Promise((resolve) => setTimeout(resolve, 500)));
    banner = document.querySelector('[data-testid="settings-panel-external-cli-agent-install-hint"][data-variant="claude"]');
    console.error('[DIAG-A2] after-missing-probe banner:', !!banner);
    assert.ok(banner, '探测确认缺失后一键安装入口应保留');
  } finally {
    env.cleanup();
  }
});

test('DIAG2: disable then re-enable keeps the local path', async () => {
  // #6753 问题二：本地路径配置后，关闭开关再打开，路径不得变回内置 CLI
  const initial = {
    external_cli_agent_claude_enabled: 'true',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '/local/claude',
    // 持久化的路径历史：真实流程由关闭时的历史捕获写入，harness 直接预置
    external_cli_agent_claude_path_histories: JSON.stringify(['/local/claude']),
  };
  const onDetect = async (agent, path) => ({
    cli_agent: agent,
    status: 'ok',
    path: path || '/managed/claude',
    builtin_path: '/managed/claude',
    message: '',
    // installed 判定要求探测结果携带 reference_version（SDK 门控的前端映射）
    reference_version: '0.171.0',
  });
  const env = await mountCliSection(initial, onDetect);
  try {
    const toggle = '[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="claude"]';
    // 关闭开关
    await env.click(toggle);
    assert.deepEqual(env.commits.at(-1), ['claude', { enabled: false, useBuiltin: false, cliPath: '/local/claude' }]);
    // 重新打开：应恢复本地路径，而不是回退内置 CLI
    await env.render({
      ...initial,
      external_cli_agent_claude_enabled: 'false',
      external_cli_agent_claude_use_builtin: 'false',
      external_cli_agent_claude_cli_path: '',
    });
    // 重新打开：SDK 已安装（探测 ok）→ 开关解锁，点击重开；历史回退恢复
    // 本地路径而不是回退内置 CLI（#6753）
    await env.click(toggle);
    const last = env.commits.at(-1);
    assert.equal(last[1].enabled, true, '重开应恢复启用');
    assert.equal(last[1].useBuiltin, false, '重开不应回退内置 CLI');
    assert.equal(last[1].cliPath, '/local/claude', '重开应恢复本地路径');
  } finally {
    env.cleanup();
  }
});

test('DIAG3: disable then re-enable keeps the local path (full cycle)', async () => {
  // #6753 问题二完整链路：本地路径 → 关闭 → 重开，路径不得回退内置 CLI
  const initial = {
    external_cli_agent_claude_enabled: 'true',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '/local/claude',
    external_cli_agent_claude_path_histories: JSON.stringify(['/local/claude']),
  };
  const onDetect = async (agent, path) => ({
    cli_agent: agent,
    status: 'ok',
    path: path || '/managed/claude',
    builtin_path: '/managed/claude',
    message: '',
    // installed 判定要求探测结果携带 reference_version（SDK 门控的前端映射）
    reference_version: '0.171.0',
  });
  const env = await mountCliSection(initial, onDetect);
  try {
    const toggle = '[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="claude"]';
    // 1) 关闭开关（禁用保留路径）
    await env.click(toggle);
    assert.deepEqual(env.commits.at(-1), ['claude', { enabled: false, useBuiltin: false, cliPath: '/local/claude' }]);
    // 2) 配置回显：禁用态（cli_path 清空，历史保留本地路径）
    await env.render({
      ...initial,
      external_cli_agent_claude_enabled: 'false',
      external_cli_agent_claude_use_builtin: 'false',
      external_cli_agent_claude_cli_path: '',
      external_cli_agent_claude_path_histories: JSON.stringify(['/local/claude']),
    });
    // 3) 重新打开：SDK 已安装（探测 ok）→ 开关解锁，点击重开；
    // resolveEnabledChoice 探测路径历史 → 恢复本地路径
    await env.click(toggle);
    const last = env.commits.at(-1);
    console.error('[DIAG3] re-enable commit:', JSON.stringify(last));
    assert.equal(last[1].enabled, true, '重开应恢复启用');
    assert.equal(last[1].useBuiltin, false, '重开不应回退内置 CLI');
    assert.equal(last[1].cliPath, '/local/claude', '重开应恢复本地路径');
  } finally {
    env.cleanup();
  }
});

test('re-enable restores the local path from histories written in the same session', async () => {
  // 检视回归（!10548）：path_histories 由关闭开关的同会话写入，挂载快照里没有。
  // resolveEnabledChoice 若缺 draftValues 依赖，会持挂载时快照跳过历史回退而
  // 回退内置 CLI——本用例挂载不带历史、仅在关闭回显中携带历史，可暴露该问题。
  const initial = {
    external_cli_agent_claude_enabled: 'true',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '/local/claude',
  };
  const onDetect = async (agent, path) => ({
    cli_agent: agent,
    status: 'ok',
    path: path || '/managed/claude',
    builtin_path: '/managed/claude',
    message: '',
    // installed 判定要求探测结果携带 reference_version（SDK 门控的前端映射）
    reference_version: '0.171.0',
  });
  const env = await mountCliSection(initial, onDetect);
  try {
    const toggle = '[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="claude"]';
    // 关闭开关：保留路径由上层写入 path_histories
    await env.click(toggle);
    assert.deepEqual(env.commits.at(-1), ['claude', { enabled: false, useBuiltin: false, cliPath: '/local/claude' }]);
    // 配置回显：禁用态 cli_path 清空，同会话写入的 path_histories 随之到达（非挂载预置）
    await env.render({
      ...initial,
      external_cli_agent_claude_enabled: 'false',
      external_cli_agent_claude_use_builtin: 'false',
      external_cli_agent_claude_cli_path: '',
      external_cli_agent_claude_path_histories: JSON.stringify(['/local/claude']),
    });
    // 重开：SDK 已安装（探测 ok）→ 开关解锁，点击重开走历史回退
    await env.click(toggle);
    const last = env.commits.at(-1);
    assert.equal(last[1].enabled, true, '重开应恢复启用');
    assert.equal(last[1].useBuiltin, false, '过期闭包会把重开回退成内置 CLI');
    assert.equal(last[1].cliPath, '/local/claude', '重开应恢复本地路径');
  } finally {
    env.cleanup();
  }
});

test('history fallback never promotes the builtin managed path into cli_path', async () => {
  // !10678 检视：旧版本配置可能把内置托管路径写进 path_histories。托管路径由
  // 安装器管理（升级/重装会挪位置），经历史回退固化成自定义 cli_path 与内置
  // 语义相悖（!10307 同款约束）——回退必须跳过它，落到真正的本地路径。
  const initial = {
    external_cli_agent_claude_enabled: 'true',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '/local/claude',
    // 历史按写入顺序：托管路径是最新一条（回退时最先被探测到）
    external_cli_agent_claude_path_histories: JSON.stringify(['/local/claude', '/bundled/claude']),
  };
  const BUILTIN = '/bundled/claude';
  const onDetect = async (agent, path) => ({
    cli_agent: agent,
    status: path === '/local/claude' || path === BUILTIN ? 'ok' : 'missing',
    path: path === '/local/claude' || path === BUILTIN ? path : '',
    builtin_path: BUILTIN,
    message: path === '/local/claude' || path === BUILTIN ? '' : 'not found',
    // installed 判定要求探测结果携带 reference_version（SDK 门控的前端映射）
    reference_version: path === '/local/claude' || path === BUILTIN ? '0.171.0' : '',
  });
  const env = await mountCliSection(initial, onDetect);
  try {
    const toggle = '[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="claude"]';
    await env.click(toggle);
    assert.deepEqual(env.commits.at(-1), ['claude', { enabled: false, useBuiltin: false, cliPath: '/local/claude' }]);
    // 配置回显：禁用态 cli_path 清空（一键安装曾翻内置的典型现场），历史保留
    await env.render({
      ...initial,
      external_cli_agent_claude_enabled: 'false',
      external_cli_agent_claude_use_builtin: 'false',
      external_cli_agent_claude_cli_path: '',
    });
    await env.click('[data-testid="settings-panel-external-cli-agent-install-btn"][data-variant="claude"]');
    const last = env.commits.at(-1);
    assert.equal(last[1].enabled, true, '重开应恢复启用');
    assert.equal(last[1].useBuiltin, false, '历史里仍有可用本地路径，不应回退内置 CLI');
    assert.equal(last[1].cliPath, '/local/claude', '托管路径必须被跳过，恢复真正的本地路径');
  } finally {
    env.cleanup();
  }
});

test('the enable switch shows a loading spinner while the save is in flight (#6823)', async () => {
  // #6823：保存往返（含启用前的探测校验）期间开关进入 loading 态，把"短暂
  // 置灰"变成明确的"处理中"反馈；保存落定后 spinner 退场、开关恢复可点。
  const saved = {
    external_cli_agent_claude_enabled: 'false',
    external_cli_agent_claude_use_builtin: 'false',
    external_cli_agent_claude_cli_path: '/local/claude',
  };
  const onDetect = async (agent, path) => ({
    cli_agent: agent,
    status: 'ok',
    path: path || '/local/claude',
    builtin_path: '/local/claude',
    reference_version: '0.171.0',
  });
  let releaseCommit;
  const env = await mountCliSection(saved, onDetect, {
    persistedValues: saved,
    onCommitAgent: (agent, choice) => new Promise((resolve, reject) => {
      releaseCommit = { resolve, reject };
    }),
  });
  try {
    const toggle = '[data-testid="settings-panel-external-cli-agent-enable-switch"][data-variant="claude"]';
    await env.click(toggle);
    // 保存挂起期间：loading 类与 spinner 在位，开关锁定交互
    const busy = document.querySelector(toggle);
    assert.ok(busy, '开关应存在');
    assert.ok(busy.className.includes('ui-switch--loading'), '保存期间应带 loading 类');
    assert.ok(busy.querySelector('.ui-switch__spinner'), 'loading 期间应渲染 spinner');
    assert.equal(busy.getAttribute('aria-busy'), 'true');
    assert.equal(busy.disabled, true, '保存期间开关应锁定');
    // 保存成功：loading 退场
    await act(async () => { releaseCommit.resolve(); });
    const settled = document.querySelector(toggle);
    assert.ok(!settled.className.includes('ui-switch--loading'), '保存落定后 loading 类应移除');
    assert.equal(settled.querySelector('.ui-switch__spinner'), null, '保存落定后 spinner 应卸载');
    assert.equal(settled.getAttribute('aria-busy'), null);
    // CSS 契约钉住（JSDOM 环境 esbuild 的 css loader 为 empty，真实可见性无法在
    // DOM 层断言，只能以源码正则钉住 atomgit 检视的可见性修复）：spinner 颜色按
    // 轨道状态分档——OFF 灰轨道用深色 text-strong（启用是主场景），checked 蓝轨道
    // 用 inverse；loading 抵消 disabled 的整块减淡。
    const switchCss = readFileSync(
      new URL('../src/components/ui/Switch/Switch.css', import.meta.url),
      'utf8',
    );
    assert.match(switchCss, /\.ui-switch__spinner \{[^}]*color: var\(--color-text-strong\)/);
    assert.match(switchCss, /\.ui-switch--checked \.ui-switch__spinner \{[^}]*color: var\(--color-text-inverse\)/);
    assert.match(switchCss, /\.ui-switch--loading:disabled \{\s*opacity: 1;\s*\}/);
    // 抵消规则与 .ui-switch:disabled 同特异性 (0,2,0)，必须位于其后靠源码顺序取胜
    assert.ok(
      switchCss.indexOf('.ui-switch--loading:disabled') > switchCss.indexOf('.ui-switch:disabled'),
      'loading:disabled 抵消规则必须在 :disabled 之后',
    );
  } finally {
    env.cleanup();
  }
});

test('uploaded custom agents are listed after Claude and Codex', async () => {
  const section = await import('../node_modules/.cache/external-cli-section/components/ExternalCliAgentsSection.mjs');
  const customAgents = section.parseExternalCliCustomAgents(
    JSON.stringify([
      { name: 'opencode', version: '0.1.0', summary: 'OpenCode', has_cli: true },
      { name: '', version: '1' },
      'not-an-object',
    ]),
  );

  assert.deepEqual(customAgents, [{ name: 'opencode', version: '0.1.0', summary: 'OpenCode', has_cli: true }]);
  assert.deepEqual(section.externalCliAgentKinds(customAgents), ['claude', 'codex', 'opencode']);
  assert.equal(section.externalCliAgentDisplayName('opencode'), 'opencode');
  assert.deepEqual(section.parseExternalCliCustomAgents('not json'), []);
  assert.deepEqual(section.parseExternalCliCustomAgents(undefined), []);
});

test('a usable custom agent does not require an SDK reference version', async () => {
  const env = await mountCliSection({ external_cli_agent_opencode_enabled: 'true' }, undefined, {
    customAgents: [{ name: 'opencode', version: '0.1.0', summary: 'OpenCode', has_cli: true }],
    initialResults: { opencode: { cli_agent: 'opencode', status: 'ok', reference_version: '' } },
  });
  try {
    const card = document.querySelector('[data-testid="settings-panel-external-cli-agent"][data-variant="opencode"]');
    assert.equal(card?.getAttribute('data-state'), 'installed');
  } finally {
    env.cleanup();
  }
});

test('custom agent switches are accepted settings keys', async () => {
  const contract = await import('../node_modules/.cache/external-cli-section/features/settings/services/settingsContract.mjs');

  assert.deepEqual(
    contract.normalizeSettingsConfigUpdates({
      external_cli_agent_opencode_enabled: 'true',
      external_cli_agent_opencode_cli_path: ' /opt/opencode ',
    }),
    { external_cli_agent_opencode_enabled: 'true', external_cli_agent_opencode_cli_path: '/opt/opencode' },
  );
  assert.throws(() => contract.normalizeSettingsConfigUpdates({ external_cli_agent_opencode_bogus: 'x' }));
});
