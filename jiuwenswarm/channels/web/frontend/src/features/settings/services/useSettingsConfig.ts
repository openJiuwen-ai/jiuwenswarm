import { applyMemorySnapshot, getMemoryRevision, isMemoryEnabled, setMemoryEnabled } from '../../memory/featureConfig';
import { parseKVCacheAffinityStatus } from './kvCacheAffinityStatus';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  DEFAULT_MOA_VERIFIER_INTERVAL,
  parseCollaborationScoreThreshold,
} from '../modules/experimental/multiModelCollaborationSettingsState';
import { setTeamScheduledDispatchEnabled } from '../../teamDispatch/featureConfig';
import { getTeamLeaderHarnessConfig, setTeamLeaderHarnessConfig } from '../../teamDispatch/leaderHarness';
import { setTeamSessionControlConfig } from '../../teamDispatch/sessionControl';
import { setComfyuiWorkflowEnabled } from '../../designer/comfyuiFeatureConfig';
import { setTeamOrganizationUiEnabled } from '../../teamOrganization/featureConfig';
import { buildConfigSavePayload, parseConfigBoolean, SETTINGS_CONFIG_CHANGED_EVENT } from './settingsContract';
import { useSettingsServices } from './SettingsServicesProvider';
import { useAcpSessionStore } from '../../../stores/acpSessionStore';

export function useSettingsConfig() {
  const { t } = useTranslation();
  const { isConnected, request, saveQueue, onRecommendationEnabledChange } = useSettingsServices();
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const requestId = useRef(0);
  const saveRevision = useRef(0);
  const configLoaded = useRef(false);
  const configRevision = useRef<string | undefined>(undefined);
  const confirmedUpdates = useRef(new Map<string, { revision: number; value: unknown }>());
  const reload = useCallback(async ({ silent = false }: { silent?: boolean } = {}) => {
    if (!isConnected) {
      setLoading(false);
      return;
    }
    const id = ++requestId.current;
    const revisionAtLoad = saveRevision.current;
    const memoryRevisionAtLoad = getMemoryRevision();
    if (!silent) setLoading(true);
    setError(null);
    try {
      const next = await request<Record<string, unknown>>('config.get');
      if (id === requestId.current) {
        configLoaded.current = true;
        // A read that began before a completed save must not roll the revision
        // pointer back, or the next save would look stale and get CONFLICT.
        const readRevision = typeof next?.config_revision === 'string' ? next.config_revision : undefined;
        const saveOutranRead = Array.from(confirmedUpdates.current.values())
          .some((update) => update.revision > revisionAtLoad);
        configRevision.current = saveOutranRead ? configRevision.current : readRevision;
        const visible: Record<string, unknown> = {
          moa_verifier_interval: DEFAULT_MOA_VERIFIER_INTERVAL,
          moa_execution_score_threshold: 0.5,
          moa_proposal_score_threshold: 0.7,
          moa_persist_reference_proposals: true,
          ...(next ?? {}),
        };
        const affinity = parseKVCacheAffinityStatus(visible.kv_cache_affinity_status);
        visible.kv_cache_affinity_enabled = String(affinity?.enabled ?? false);
        delete visible.moa_jev_api_key;
        delete visible.moa_jev_api_key_clear;
        delete visible.config_revision;
        // A reconnect read that began before a save must not overwrite the confirmed write.
        for (const [key, update] of confirmedUpdates.current) {
          if (update.revision > revisionAtLoad) visible[key] = update.value;
        }
        if (!applyMemorySnapshot(visible.memory_portal_enabled, memoryRevisionAtLoad)) {
          visible.memory_portal_enabled = isMemoryEnabled();
        }
        setConfig(visible);
        setTeamOrganizationUiEnabled(visible.team_organization_ui_enabled);
        setComfyuiWorkflowEnabled(visible.comfyui_workflow_enabled);
        useAcpSessionStore.getState().setEnabled(visible.acp_session_sidebar_enabled);
        setTeamScheduledDispatchEnabled(visible.team_scheduled_dispatch_enabled);
        setTeamLeaderHarnessConfig(visible);
        setTeamSessionControlConfig(visible);
      }
    } catch (loadError) {
      if (id === requestId.current) {
        configLoaded.current = false;
        configRevision.current = undefined;
        setError(loadError instanceof Error ? loadError.message : String(loadError));
      }
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [isConnected, request]);
  useEffect(() => {
    void reload();
    return () => {
      requestId.current += 1;
    };
  }, [reload]);
  useEffect(() => {
    const handleConfigChanged = () => {
      void reload({ silent: true });
    };
    window.addEventListener(SETTINGS_CONFIG_CHANGED_EVENT, handleConfigChanged);
    return () => window.removeEventListener(SETTINGS_CONFIG_CHANGED_EVENT, handleConfigChanged);
  }, [reload]);
  const save = useCallback(
    async (updates: Record<string, string>, operation: string) => {
      if (!configLoaded.current) {
        // Saving while the backend configuration never loaded would write
        // defaults over models/.env; force a reload before any write.
        throw new Error(t('app.configError'));
      }
      let sentPayload: ReturnType<typeof buildConfigSavePayload> | undefined;
      const result = await saveQueue.enqueue(operation, () => {
        for (const key of ['moa_execution_score_threshold', 'moa_proposal_score_threshold']) {
          if (key in updates && parseCollaborationScoreThreshold(updates[key]) === undefined) {
            throw new Error(t('settingsPanel.multiModelCollaboration.errors.scoreInvalid'));
          }
        }
        // Build the payload after the queue admits this write: the previous
        // save may have returned a newer revision while this one waited.
        const payload = buildConfigSavePayload(updates, configRevision.current);
        sentPayload = payload;
        return request<{ kv_cache_affinity_status?: unknown; config_revision?: unknown }>('config.save_all', payload, { timeoutMs: 600_000 });
      });
      if (typeof result?.config_revision === 'string') configRevision.current = result.config_revision;
      const payload = sentPayload ?? buildConfigSavePayload(updates, configRevision.current);
      if ('memory_portal_enabled' in payload.config) setMemoryEnabled(payload.config.memory_portal_enabled);
      if ('team_organization_ui_enabled' in payload.config) {
        setTeamOrganizationUiEnabled(payload.config.team_organization_ui_enabled);
      }
      if ('comfyui_workflow_enabled' in payload.config) {
        setComfyuiWorkflowEnabled(payload.config.comfyui_workflow_enabled);
      }
      if ('acp_session_sidebar_enabled' in payload.config) {
        useAcpSessionStore.getState().setEnabled(payload.config.acp_session_sidebar_enabled);
      }
      if ('team_scheduled_dispatch_enabled' in payload.config) {
        setTeamScheduledDispatchEnabled(payload.config.team_scheduled_dispatch_enabled);
      }
      setTeamSessionControlConfig(payload.config);
      if (
        'external_cli_agent_claude_enabled' in payload.config
        || 'external_cli_agent_codex_enabled' in payload.config
      ) {
        // 外部智能体开关决定 Leader 选择器里 Claude / Codex 是否可选。
        const leaderHarness = getTeamLeaderHarnessConfig();
        setTeamLeaderHarnessConfig({
          team_leader_harness: leaderHarness.defaultHarness,
          external_cli_agent_claude_enabled:
            payload.config.external_cli_agent_claude_enabled ?? leaderHarness.available.claude,
          external_cli_agent_codex_enabled:
            payload.config.external_cli_agent_codex_enabled ?? leaderHarness.available.codex,
        });
      }
      if ('prompt_suggestion_enabled' in payload.config) {
        onRecommendationEnabledChange?.(parseConfigBoolean(payload.config.prompt_suggestion_enabled));
      }
      // Do not retain write-only credentials or one-shot clear actions in settings state.
      const { moa_jev_api_key: newJevKey, moa_jev_api_key_clear: clearJevKey, ...visibleUpdates } = payload.config;
      if (newJevKey) visibleUpdates.moa_jev_api_key_configured = 'true';
      if (clearJevKey === 'true') {
        visibleUpdates.moa_jev_api_key_configured = 'false';
      }
      const status = parseKVCacheAffinityStatus(result?.kv_cache_affinity_status);
      const serverUpdates: Record<string, unknown> = status ? {
        kv_cache_affinity_enabled: String(status.enabled),
        kv_cache_affinity_can_enable: status.can_enable,
        kv_cache_affinity_status: status,
      } : {};
      const revision = ++saveRevision.current;
      for (const [key, value] of Object.entries({ ...visibleUpdates, ...serverUpdates })) {
        confirmedUpdates.current.set(key, { revision, value });
      }
      setConfig((current) => ({ ...current, ...visibleUpdates, ...serverUpdates }));
      window.dispatchEvent(new window.Event(SETTINGS_CONFIG_CHANGED_EVENT));
      return result;
    },
    [onRecommendationEnabledChange, request, saveQueue, t],
  );
  return { config, setConfig, loading, error, reload, save };
}
