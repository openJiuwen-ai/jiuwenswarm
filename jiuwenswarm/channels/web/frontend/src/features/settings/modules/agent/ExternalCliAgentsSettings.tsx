// Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  EXTERNAL_CLI_AGENT_KINDS,
  ExternalCliAgentsSection,
  applyExternalCliAgentAtomicUpdates,
  externalCliDependencyInstalls,
  externalCliSaveValidationMessage,
  externalCliKey,
  parseExternalCliPathHistories,
  type ExternalCliAgentChoice,
  type ExternalCliAgentKind,
  type ExternalCliConfigSaveResult,
  type ExternalCliPendingChoice,
} from '../../../../components/ExternalCliAgentsSection';
import type { SettingsCustomItemProps } from '../../registry/types';
import { parseConfigBoolean } from '../../services/settingsContract';
import { useSettingsServices } from '../../services/SettingsServicesProvider';
import { useSettingsSource } from '../../services/SettingsSourceProvider';
import { useUnsavedChanges } from '../../services/useUnsavedChanges';
import { applyExternalCliPendingChoices, hasUnsavedExternalCliChanges } from './externalCliInstallState';

function externalCliDefaults(agents: ExternalCliAgentKind[]): Record<string, string> {
  return Object.fromEntries(
    agents.flatMap((agent) => [
      [externalCliKey(agent, 'enabled'), 'false'],
      [externalCliKey(agent, 'use_builtin'), 'false'],
      [externalCliKey(agent, 'cli_path'), ''],
      [externalCliKey(agent, 'path_histories'), '[]'],
    ]),
  );
}

/** Auto-dismiss both the save-failure banner and the auto-save success notice after this delay. */
const NOTICE_AUTO_DISMISS_MS = 8000;

/** Mirrors EXTERNAL_CLI_PATH_HISTORY_LIMIT on the backend (config.py). */
const EXTERNAL_CLI_PATH_HISTORY_LIMIT = 10;

/**
 * Module-scope registry of deferred-choice replays whose async save is still
 * running. Module scope (not a per-component ref) so remounting the Settings
 * page while a replay is in flight cannot fire a duplicate save for the same
 * agent: the marker lives until that save settles. Pending choices themselves
 * are only consumed after a save succeeds, so an interrupted or failed replay
 * is picked up again the next time this component mounts.
 */
const externalCliReplayInFlight = new Set<ExternalCliAgentKind>();

function ExternalCliSettings({
  config,
  onConfigPatch,
  onSave,
  inheritedDisabled,
}: {
  config: Record<string, unknown>;
  onConfigPatch: (updates: Record<string, unknown>) => void;
  onSave: (values: Record<string, string>) => Promise<ExternalCliConfigSaveResult | void>;
  inheritedDisabled: boolean;
}) {
  const { t } = useTranslation();
  const {
    isConnected,
    externalCliInstallStatuses,
    externalCliPendingChoices,
    externalCliDetectResults,
    onDetectExternalCli,
    onExternalCliPendingChoicesChange,
    onExternalCliDetectResultsChange,
    onGetExternalCliInstallStatus,
    onExternalCliInstallStatusChange,
    onSelectExternalCliPath,
    onValidateExternalCliPaths,
    onPruneExternalCliPathHistories,
    onTrackExternalCliDependencyInstalls,
  } = useSettingsServices();
  const sourceValues = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(externalCliDefaults(EXTERNAL_CLI_AGENT_KINDS)).map(([key, fallback]) => [
          key,
          String(config[key] ?? fallback),
        ]),
      ),
    [config],
  );
  // User choices deferred behind a dependency install. Held at the App layer
  // and session storage so they survive navigation and full page refreshes.
  const pendingChoices = externalCliPendingChoices ?? {};
  const setPendingChoices = onExternalCliPendingChoicesChange;
  const restoredDraftValues = useMemo(
    () => applyExternalCliPendingChoices(sourceValues, pendingChoices),
    [pendingChoices, sourceValues],
  );
  const [savedValues, setSavedValues] = useState(sourceValues);
  const [draftValues, setDraftValues] = useState(restoredDraftValues);
  const [saveError, setSaveError] = useState('');
  // Latest CLI detect results, held at the App layer (via services) so they
  // survive unmounting the Settings page; the save flow pre-validates them to
  // surface a localized error instead of the backend's raw English message.
  // Memoized so identity only changes when the App-layer result object does.
  const detectResults = useMemo(() => externalCliDetectResults ?? {}, [externalCliDetectResults]);
  const setDetectResults = onExternalCliDetectResultsChange;
  const [autoSavedAgents, setAutoSavedAgents] = useState<string[]>([]);
  const changed = hasUnsavedExternalCliChanges(
    savedValues,
    draftValues,
    pendingChoices,
    externalCliInstallStatuses,
  );
  useEffect(() => {
    if (!saveError) return undefined;
    const timer = window.setTimeout(() => setSaveError(''), NOTICE_AUTO_DISMISS_MS);
    return () => window.clearTimeout(timer);
  }, [saveError]);
  // Auto-save success notices fade out like the error banner does.
  useEffect(() => {
    if (!autoSavedAgents.length) return undefined;
    const timer = window.setTimeout(() => setAutoSavedAgents([]), NOTICE_AUTO_DISMISS_MS);
    return () => window.clearTimeout(timer);
  }, [autoSavedAgents]);
  // Installs are per-agent: only the installing agent's card is disabled (the
  // section disables it), so the other agent stays installable in parallel.
  // Card-level saves do not lock the panel either: the saving card shows its
  // own busy state, and concurrent saves only ever merge their own keys into
  // savedValues functionally (persistUpdates), so they cannot clobber each
  // other and no global lock is needed.
  const disabled = inheritedDisabled || !isConnected;
  useUnsavedChanges('external-cli', changed);

  useEffect(() => {
    if (!changed) {
      setSavedValues(sourceValues);
      setDraftValues(restoredDraftValues);
    }
  }, [changed, restoredDraftValues, sourceValues]);

  // After a successful detection, drop stale addresses from the persisted
  // Prunes stale entries from the persisted path history: the persisted
  // cli_path and the just-detected path count as known-good, everything
  // else is checked on disk via external_cli.validate_paths. The actual
  // drop happens server-side (external_cli.prune_path_histories) against
  // the on-disk history, so entries appended by a concurrent save — e.g.
  // the just-replaced cli_path — can never be rolled back by this
  // component's snapshot.
  const cleanupPersistedPathHistories = useCallback(
    async (
      cliAgent: ExternalCliAgentKind,
      detectedPath: string,
      options?: { effectivePath?: string },
    ) => {
      if (!onValidateExternalCliPaths || !onPruneExternalCliPathHistories) return;
      const historyKey = externalCliKey(cliAgent, 'path_histories');
      const effectivePath = (options?.effectivePath ?? savedValues[externalCliKey(cliAgent, 'cli_path')] ?? '').trim();
      const histories = parseExternalCliPathHistories(savedValues[historyKey]);
      if (!histories.length) return;
      const knownGood = [effectivePath, detectedPath].filter(Boolean);
      let results: Record<string, boolean | null>;
      try {
        results = await onValidateExternalCliPaths([...new Set([...histories, ...knownGood])]);
      } catch {
        return; // Validation unavailable: keep the history untouched.
      }
      // Only a confirmed miss is handed to the backend: an unreadable path
      // (null) or one the backend could not answer stays put. The server
      // drops only the intersection with the on-disk history, so anything
      // appended after this snapshot was taken survives.
      const removePaths = histories.filter((path) => !knownGood.includes(path) && results[path] === false);
      if (!removePaths.length) return;
      let next: string[];
      try {
        // Adopt the server's survivors: the prune ran against the on-disk
        // history, so this also picks up entries a concurrent save appended
        // after this component's snapshot was taken.
        next = await onPruneExternalCliPathHistories(cliAgent, removePaths);
      } catch {
        return; // The next explicit action retries the cleanup.
      }
      // The survivors must still contain every entry this snapshot did not
      // ask to remove. Fewer survivors mean the server-side history snapshot
      // differs from this component's source of truth (e.g. a split gateway
      // deployment whose prune reads another config file): adopting it would
      // erase still-valid addresses, so keep the untouched history instead.
      const prunedSet = new Set(next);
      if (histories.some((path) => !removePaths.includes(path) && !prunedSet.has(path))) {
        return;
      }
      const updates = { [historyKey]: JSON.stringify(next) };
      setSavedValues((current) => ({ ...current, ...updates }));
      setDraftValues((current) => ({ ...current, ...updates }));
      onConfigPatch(updates);
    },
    [onConfigPatch, onPruneExternalCliPathHistories, onValidateExternalCliPaths, savedValues],
  );

  // On first load, sweep every agent's persisted path history: entries that
  // no longer exist on disk are pruned server-side so the path dropdown does
  // not offer stale addresses. This must not depend on detection results —
  // the saved path itself may be the dead one, in which case detection fails
  // and the detection-gated cleanup never fires. Runs once per mount, after
  // saved values first become available.
  const initialHistorySweepDoneRef = useRef(false);
  useEffect(() => {
    if (initialHistorySweepDoneRef.current) return;
    if (!onValidateExternalCliPaths || !onPruneExternalCliPathHistories) return;
    const pendingAgents = EXTERNAL_CLI_AGENT_KINDS.filter(
      (agent) => parseExternalCliPathHistories(savedValues[externalCliKey(agent, 'path_histories')]).length > 0,
    );
    if (!pendingAgents.length) return; // Saved values not loaded yet: retry on the next render.
    initialHistorySweepDoneRef.current = true;
    for (const agent of pendingAgents) {
      // Empty detectedPath: only the persisted cli_path counts as known-good.
      void cleanupPersistedPathHistories(agent, '');
    }
  }, [cleanupPersistedPathHistories, onPruneExternalCliPathHistories, onValidateExternalCliPaths, savedValues]);

  // When a dependency install finishes, replay the user's deferred choices:
  // save on success, drop on failure (user retries manually as before).
  useEffect(() => {
    const replays = EXTERNAL_CLI_AGENT_KINDS.filter((agent) => {
      const pending = pendingChoices[agent];
      if (!pending) return false;
      const status = externalCliInstallStatuses?.[agent]?.status;
      return status === 'succeeded' || status === 'failed';
    });
    if (!replays.length) return;
    // Guard against StrictMode double-invoke and against remounting the page
    // while a replay save is still running: the in-flight marker is module
    // scoped. Entries are only consumed (deleted from pendingChoices) after
    // their save succeeds, so an interrupted or failed replay is picked up
    // again the next time this component mounts.
    const fresh = replays.filter((agent) => !externalCliReplayInFlight.has(agent));
    const consumed: Record<string, ExternalCliPendingChoice> = {};
    for (const agent of fresh) {
      consumed[agent] = pendingChoices[agent]!;
      externalCliReplayInFlight.add(agent);
    }
    if (!fresh.length) return;
    // Failed installs are not retried: consume their entries immediately.
    const failed = fresh.filter(
      (agent) => externalCliInstallStatuses?.[agent]?.status !== 'succeeded',
    );
    if (failed.length) {
      setPendingChoices?.((current) => {
        const next: typeof current = { ...current };
        for (const agent of failed) {
          delete next[agent];
        }
        return next;
      });
      // Release the in-flight marker for failed installs; otherwise it leaks
      // and blocks future replay saves after the user retries successfully.
      for (const agent of failed) {
        externalCliReplayInFlight.delete(agent);
      }
      // The install failed, so the deferred choice must not linger as unsaved
      // work: roll the drafts back to the persisted values so `changed` clears
      // (the cards commit instantly and there is no global save button that
      // could flush them otherwise).
      setDraftValues((current) => {
        const next = { ...current };
        for (const agent of failed) {
          for (const suffix of ['enabled', 'use_builtin', 'cli_path', 'path_histories'] as const) {
            const key = externalCliKey(agent, suffix);
            next[key] = savedValues[key];
          }
        }
        return next;
      });
    }
    const succeeded = fresh.filter(
      (agent) => externalCliInstallStatuses?.[agent]?.status === 'succeeded',
    );
    if (!succeeded.length) return;
    setSaveError('');
    void (async () => {
      await Promise.allSettled(
          succeeded.map(async (agent) => {
            const pending = consumed[agent];
            const clearPending = (choice: ExternalCliPendingChoice) => {
              setPendingChoices?.((current) => {
                const next: typeof current = { ...current };
                if (next[agent] && next[agent] === choice) delete next[agent];
                return next;
              });
            };
            try {
              await onSave({
                [externalCliKey(agent, 'enabled')]: pending.enabled,
                [externalCliKey(agent, 'use_builtin')]: pending.useBuiltin,
                [externalCliKey(agent, 'cli_path')]: pending.cliPath,
              });
              clearPending(pending);
              // The install flow never re-runs the card's auto-detection: the
              // replayed choice usually equals the drafts already on screen, so
              // the card's cliPath/useBuiltin effect does not fire. Probe the
              // CLI once here and publish the fresh result at the App layer,
              // where the card merges it via initialResults — otherwise the
              // card keeps showing the stale "not installed" hint until the
              // next manual detect or a full page reload.
              try {
                const probe = await onDetectExternalCli?.(agent, pending.cliPath, pending.useBuiltin === 'true');
                if (probe) {
                  setDetectResults?.((current) => ({ ...current, [agent]: probe }));
                  if (probe.status === 'ok' || probe.status === 'warning') {
                    void cleanupPersistedPathHistories(agent, probe.path || '', {
                      effectivePath: pending.cliPath,
                    }).catch(() => {});
                  }
                }
              } catch {
                // Keep the stale result; the user can re-run detect manually.
              }
              setSavedValues((current) => ({
                ...current,
                [externalCliKey(agent, 'enabled')]: pending.enabled,
                [externalCliKey(agent, 'use_builtin')]: pending.useBuiltin,
                [externalCliKey(agent, 'cli_path')]: pending.cliPath,
              }));
              setDraftValues((current) => ({
                ...current,
                [externalCliKey(agent, 'enabled')]: pending.enabled,
                [externalCliKey(agent, 'use_builtin')]: pending.useBuiltin,
                [externalCliKey(agent, 'cli_path')]: pending.cliPath,
              }));
              onConfigPatch({
                [externalCliKey(agent, 'enabled')]: pending.enabled,
                [externalCliKey(agent, 'use_builtin')]: pending.useBuiltin,
                [externalCliKey(agent, 'cli_path')]: pending.cliPath,
              });
              setAutoSavedAgents((current) => [...current, agent]);
            } catch (error) {
              setSaveError(
                error instanceof Error ? error.message : t('settingsPanel.feedback.saveFailed'),
              );
            } finally {
              externalCliReplayInFlight.delete(agent);
            }
          }),
        );
    })();
  }, [cleanupPersistedPathHistories, externalCliInstallStatuses, onConfigPatch, onDetectExternalCli, onSave, pendingChoices, savedValues, setDetectResults, setPendingChoices, t]);

  // Persists one batch of agent updates on behalf of a card-level commit.
  // Errors are rethrown so the calling card can surface them in its own
  // message row instead of the global banner.
  const persistUpdates = useCallback(
    async (
      updates: Record<string, string>,
      effectiveDrafts: Record<string, string>,
      skipValidationFor?: ExternalCliAgentKind,
    ) => {
      // Pre-validate against the latest detect results: fail fast with a
      // localized message before the backend rejects with its raw English error.
      for (const agent of EXTERNAL_CLI_AGENT_KINDS) {
        if (agent === skipValidationFor) continue;
        const validation = externalCliSaveValidationMessage(agent, effectiveDrafts, detectResults[agent], t);
        if (validation) throw new Error(validation);
      }
      const result = await onSave(updates);
      const installs = externalCliDependencyInstalls(result);
      const deferredAgents = EXTERNAL_CLI_AGENT_KINDS.filter(
        (agent) => installs[agent]?.status === 'running',
      );
      // The backend skips persisting agents whose dependency is still
      // installing. Keep the user's choices in the form (so the cards stay as
      // chosen) and remember them for an automatic re-save once it succeeds.
      if (deferredAgents.length) {
        setPendingChoices?.((current) => {
          const next: typeof current = { ...current };
          for (const agent of deferredAgents) {
            next[agent] = {
              enabled: effectiveDrafts[externalCliKey(agent, 'enabled')] === 'true' ? 'true' : 'false',
              useBuiltin: effectiveDrafts[externalCliKey(agent, 'use_builtin')] === 'true' ? 'true' : 'false',
              cliPath: (effectiveDrafts[externalCliKey(agent, 'cli_path')] ?? '').trim(),
            };
          }
          return next;
        });
      }
      if (Object.keys(installs).length) onTrackExternalCliDependencyInstalls?.(installs);
      // Deferred agents are not persisted yet: align savedValues and the config
      // store with what the backend actually stored (agent disabled), while
      // draftValues keeps the user's selection visible until the automatic
      // re-save completes.
      const savedPatch: Record<string, string> = {};
      const configPatch: Record<string, string> = {};
      for (const agent of deferredAgents) {
        savedPatch[externalCliKey(agent, 'enabled')] = 'false';
        savedPatch[externalCliKey(agent, 'use_builtin')] = 'false';
        savedPatch[externalCliKey(agent, 'cli_path')] = '';
        configPatch[externalCliKey(agent, 'enabled')] = 'false';
        configPatch[externalCliKey(agent, 'use_builtin')] = 'false';
        configPatch[externalCliKey(agent, 'cli_path')] = '';
      }
      // Non-deferred updates were persisted verbatim: keep savedValues,
      // draftValues, and the config store in lockstep so `changed` clears.
      const isDeferredKey = (key: string) =>
        deferredAgents.some((agent) => key.startsWith(`external_cli_agent_${agent}_`));
      for (const [key, value] of Object.entries(updates)) {
        if (isDeferredKey(key)) continue;
        savedPatch[key] = value;
        configPatch[key] = value;
      }
      // Mirror the backend's history append locally: when a save replaces one
      // agent's cli_path, the previous effective path joins the path history
      // so the dropdown offers it immediately instead of only after the next
      // config reload. Deferred agents are skipped because the backend has
      // not stored their entry yet; the replay save appends server-side.
      const historyPatch: Record<string, string> = {};
      for (const agent of EXTERNAL_CLI_AGENT_KINDS) {
        if (deferredAgents.includes(agent)) continue;
        const pathKey = externalCliKey(agent, 'cli_path');
        if (!(pathKey in updates)) continue;
        const oldPath = (savedValues[pathKey] ?? '').trim();
        const newPath = (updates[pathKey] ?? '').trim();
        // Switching to the built-in CLI writes an empty path; the replaced
        // custom path must still join the local history. Already-recorded
        // entries move to the tail (resolveEnabledChoice probes the tail
        // first), mirroring the backend's merge.
        if (!oldPath || oldPath === newPath) continue;
        const historyKey = externalCliKey(agent, 'path_histories');
        const history = parseExternalCliPathHistories(savedValues[historyKey]);
        const next = [...history.filter((path) => path !== oldPath), oldPath].slice(
          -EXTERNAL_CLI_PATH_HISTORY_LIMIT,
        );
        if (JSON.stringify(next) !== JSON.stringify(history)) {
          historyPatch[historyKey] = JSON.stringify(next);
        }
      }
      for (const [key, value] of Object.entries(historyPatch)) {
        savedPatch[key] = value;
        configPatch[key] = value;
      }
      // Merge functionally: card-level saves run per agent and can overlap, so
      // each settled save only adds its own keys on top of the latest state —
      // spreading a captured snapshot would clobber the other agent's merge.
      setSavedValues((current) => ({ ...current, ...savedPatch }));
      // draftValues keeps deferred agents' user selections; everything else
      // mirrors what was persisted (including the values the atomic updater
      // produced, e.g. the preserved mode/path on disable).
      setDraftValues((current) => {
        const next = { ...current };
        for (const [key, value] of Object.entries(updates)) {
          if (isDeferredKey(key)) continue;
          next[key] = value;
        }
        for (const [key, value] of Object.entries(historyPatch)) {
          next[key] = value;
        }
        return next;
      });
      if (Object.keys(configPatch).length) onConfigPatch(configPatch);
    },
    [
      detectResults,
      onConfigPatch,
      onSave,
      onTrackExternalCliDependencyInstalls,
      setPendingChoices,
      savedValues,
      t,
    ],
  );

  // Card-level commit from ExternalCliAgentsSection: persists one agent's
  // choice (install / path selection / manual path save / enable switch)
  // immediately. Memoized so the card's callbacks (and their effect deps)
  // stay stable across renders.
  const commitAgentChoice = useCallback(
    async (cliAgent: ExternalCliAgentKind, choice: ExternalCliAgentChoice) => {
      // Install progress is rendered inline above the cards, so a click while
      // this agent's install is running is simply ignored. Other agents stay
      // usable: installs are per-agent (per-agent locks on the backend).
      if (externalCliInstallStatuses?.[cliAgent]?.status === 'running') return;
      const effectiveDrafts: Record<string, string> = {
        ...draftValues,
        [externalCliKey(cliAgent, 'enabled')]: choice.enabled ? 'true' : 'false',
        [externalCliKey(cliAgent, 'use_builtin')]: choice.useBuiltin ? 'true' : 'false',
        [externalCliKey(cliAgent, 'cli_path')]: choice.cliPath,
      };
      const updates: Record<string, string> = {};
      applyExternalCliAgentAtomicUpdates(updates, cliAgent, effectiveDrafts, savedValues);
      // 关闭开关时把保留的路径写入路径历史：重新启用时才能从历史恢复本地
      // 路径，而不是回退内置 CLI（#6753 问题二）。已在历史里的条目移到末尾：
      // resolveEnabledChoice 反序探测（末尾 = 最近一次选择），复用旧地址也
      // 必须刷新位置，否则重启后恢复的是位置过期的另一条历史。
      if (!choice.enabled) {
        const historyKey = externalCliKey(cliAgent, 'path_histories');
        const history = parseExternalCliPathHistories(savedValues[historyKey] ?? draftValues[historyKey]);
        const preservedPath = effectiveDrafts[externalCliKey(cliAgent, 'cli_path')] ?? '';
        if (preservedPath) {
          const next = [...history.filter((path) => path !== preservedPath), preservedPath].slice(
            -EXTERNAL_CLI_PATH_HISTORY_LIMIT,
          );
          if (JSON.stringify(next) !== JSON.stringify(history)) {
            updates[historyKey] = JSON.stringify(next);
          }
        }
      }
      if (!Object.keys(updates).length) {
        if (!choice.force) return;
        // An install click must always produce a payload: the backend only
        // checks/repairs the dependency when this save carries the agent's
        // keys, and the choice can legitimately match the persisted state
        // (e.g. the built-in CLI was deleted and the card shows 未安装).
        updates[externalCliKey(cliAgent, 'enabled')] = choice.enabled ? 'true' : 'false';
        updates[externalCliKey(cliAgent, 'use_builtin')] = choice.useBuiltin ? 'true' : 'false';
        updates[externalCliKey(cliAgent, 'cli_path')] = choice.cliPath;
      }
      // The card pre-validated this agent's path with a probe detect call, so
      // the persisted validation loop skips it here.
      await persistUpdates(updates, effectiveDrafts, cliAgent);
    },
    [draftValues, externalCliInstallStatuses, persistUpdates, savedValues],
  );

  if (config.external_cli_agents_supported !== undefined && !parseConfigBoolean(config.external_cli_agents_supported))
    return null;
  return (
    <div className="settings-experimental-cli" data-testid="settings-experimental-cli">
      {autoSavedAgents.length ? (
        <div className="settings-experimental-cli__install-running settings-experimental-cli__install-running--success" role="status">
          {t('config.externalCli.autoSaved', {
            agents: autoSavedAgents
              .map((agent) => (agent === 'claude' ? 'Claude' : 'Codex'))
              .join(' / '),
          })}
        </div>
      ) : null}
      {saveError ? (
        <div className="settings-page__error" role="alert" data-testid="settings-experimental-cli-error">
          {saveError}
        </div>
      ) : null}
      <ExternalCliAgentsSection
        draftValues={draftValues}
        persistedValues={savedValues}
        onChange={(key, value) => {
          setDraftValues((current) => ({ ...current, [key]: value }));
          setSaveError('');
        }}
        onDetect={onDetectExternalCli}
        onCommitAgent={commitAgentChoice}
        onCleanupPathHistories={cleanupPersistedPathHistories}
        onSelectFile={onSelectExternalCliPath}
        initialResults={detectResults}
        onResultsChange={setDetectResults}
        installStatuses={externalCliInstallStatuses ?? {}}
        onInstallStatusGet={onGetExternalCliInstallStatus}
        onInstallStatusChange={onExternalCliInstallStatusChange}
        t={t}
        disabled={disabled}
      />
    </div>
  );
}

export function ExternalCliSettingsItem({ disabled }: SettingsCustomItemProps) {
  const source = useSettingsSource();
  return (
    <ExternalCliSettings
      config={source.values}
      inheritedDisabled={disabled}
      onConfigPatch={source.patchLocal}
      onSave={(updates) => source.save(updates, 'external-cli-agents') as Promise<ExternalCliConfigSaveResult | void>}
    />
  );
}
