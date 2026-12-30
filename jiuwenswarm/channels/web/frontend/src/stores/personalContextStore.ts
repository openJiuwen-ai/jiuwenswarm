/**
 * PersonalContext (主动上下文) 前端状态 store。
 *
 * 集中保存：配置、运行态、图谱、采集服务列表、授权状态、加载态。
 * 面板组件订阅切片，避免 prop drilling；写操作做乐观更新 + 失败回滚。
 */

import { create } from 'zustand';
import {
  type AuthorizationResult,
  type ContextGraph,
  type FetchServiceConfig,
  type FetchServicePatch,
  type FetchProvider,
  type FetchRunRecord,
  type KnowledgeMaintenanceOptions,
  type PersonalContextConfig,
  type PersonalContextStatus,
  pcApi,
} from '../services/personalContextApi';

export type InfoTab = 'graph' | 'services';

/** 未配置时的统一投影（与后端 _unconfigured_projection 字段对齐）。 */
const UNCONFIGURED: PersonalContextConfig = {
  configured: false,
  master_enabled: true,
  collection_enabled: true,
  agent_use_enabled: false,
  strategy_profile: 'agent',
  max_context_size_mb: 50,
  model_index: null,
  model_id: null,
  fetch_services: [],
};

interface PersonalContextState {
  // 数据
  config: PersonalContextConfig;
  status: PersonalContextStatus | null;
  graph: ContextGraph | null;
  authByProvider: Record<string, AuthorizationResult>;
  /** 各服务采集运行历史（由 batchRefresh 一并覆盖，与 config/status 同步写入）。 */
  runHistories: Record<string, FetchRunRecord[]>;

  // UI
  infoTab: InfoTab;
  loadingConfig: boolean;
  loadingStatus: boolean;
  loadingGraph: boolean;
  loadingServices: boolean;
  configNeedsReconciliation: boolean;
  switchWriteGeneration: number;
  /** 仅丢弃晚于更新回复返回的旧快照；有更新请求在途时仍接收已完成回复。 */
  configReadGeneration: number;
  statusReadGeneration: number;
  configAppliedGeneration: number;
  statusAppliedGeneration: number;
  /** Successful capacity saves protect this field from older full-config replies. */
  capacityWriteGeneration: number;
  /** 按字段记录正在提交中的写操作，用于禁用对应控件。 */
  pendingWrites: Record<string, boolean>;

  // Actions
  setInfoTab: (tab: InfoTab) => void;
  loadConfig: () => Promise<void>;
  loadStatus: () => Promise<void>;
  loadServices: () => Promise<void>;
  loadGraph: () => Promise<void>;
  loadAll: () => Promise<void>;
  reconcileConfig: () => void;

  /** 一次 RTT 拉齐 services + status + runHistories，合并成单次 set()。
   *  由 5s 轮询的刷新任务调用，避免三次独立 set() 触发三次级联渲染。 */
  batchRefresh: () => Promise<void>;

  setEnabled: (enabled: boolean) => Promise<void>;
  setAgentUseEnabled: (enabled: boolean) => Promise<void>;
  /** 总开关（独立持久化）：开启=两个子开关都开，关闭=两个子开关都关；子开关切换不影响它。 */
  setMasterEnabled: (enabled: boolean) => Promise<void>;
  setStrategyProfile: (profile: PersonalContextConfig['strategy_profile']) => Promise<void>;
  setMaxContextSize: (sizeMb: number) => Promise<void>;
  setKnowledgeMaintenance: (patch: KnowledgeMaintenanceOptions) => Promise<void>;
  selectModel: (modelIndex: number) => Promise<void>;

  createService: (service: FetchServiceConfig) => Promise<void>;
  /** 保存（编辑）已有采集任务：只更新参数，名称/来源不可改。 */
  updateService: (serviceId: string, patch: FetchServicePatch) => Promise<void>;
  deleteService: (serviceId: string) => Promise<void>;
  setServiceEnabled: (serviceId: string, enabled: boolean) => Promise<void>;
  runOne: (serviceId: string) => Promise<void>;
  /** 停止单次采集任务（不改 enabled 自动调度开关）。 */
  stopRun: (serviceId: string) => Promise<void>;

  loadAuthStatus: (provider: string) => Promise<void>;
  /** 授权（飞书 OAuth 设备流不带 credentials；github/gitcode 传 {token}/{pat}）。
   *  reauthorize=true 时强制重新发起授权（飞书已授权后再次授权需传）。 */
  authorizeProvider: (
    provider: string,
    credentials?: Record<string, string> | { cancel: true },
    reauthorize?: boolean,
  ) => Promise<AuthorizationResult>;
  /** 派生：provider 是否已授权（飞书/github/gitcode 走 authByProvider 真实态，其余无需授权）。 */
  isProviderAuthorized: (provider: FetchProvider) => boolean;
}

let bilibiliAuthGeneration = 0;

function preserveSavedCapacity(
  config: PersonalContextConfig,
  generationAtStart: number,
  state: PersonalContextState,
): PersonalContextConfig {
  return state.capacityWriteGeneration === generationAtStart
    ? config
    : {
      ...config, max_context_size_mb: state.config.max_context_size_mb,
      maintenance_enabled: state.config.maintenance_enabled,
      maintenance_max_directories: state.config.maintenance_max_directories,
      maintenance_max_documents: state.config.maintenance_max_documents,
    };
}

export const usePersonalContextStore = create<PersonalContextState>((set, get) => ({
  config: UNCONFIGURED,
  status: null,
  graph: null,
  authByProvider: {},
  runHistories: {},

  infoTab: 'graph',
  loadingConfig: false,
  loadingStatus: false,
  loadingGraph: false,
  loadingServices: false,
  configNeedsReconciliation: false,
  switchWriteGeneration: 0,
  configReadGeneration: 0,
  statusReadGeneration: 0,
  configAppliedGeneration: 0,
  statusAppliedGeneration: 0,
  capacityWriteGeneration: 0,
  pendingWrites: {},

  setInfoTab: (tab) => set({ infoTab: tab }),

  loadConfig: async () => {
    const capacityGenerationAtStart = get().capacityWriteGeneration;
    const generationAtStart = get().switchWriteGeneration;
    const reconcile = get().configNeedsReconciliation;
    const configReadGeneration = get().configReadGeneration + 1;
    const statusReadGeneration = get().statusReadGeneration + (reconcile ? 1 : 0);
    set({ loadingConfig: true, configReadGeneration, statusReadGeneration });
    try {
      const [config, status] = await Promise.all([
        pcApi.getConfig(),
        reconcile ? pcApi.getStatus().catch(() => null) : Promise.resolve(null),
      ]);
      set((state) => {
        if (
          state.switchWriteGeneration !== generationAtStart ||
          configReadGeneration <= state.configAppliedGeneration ||
          state.pendingWrites.collection_enabled || state.pendingWrites.agent_use_enabled
        ) {
          return state;
        }
        const newerStatus = statusReadGeneration > state.statusAppliedGeneration;
        const confirmedStatus = newerStatus ? status : state.status;
        return {
          config: preserveSavedCapacity(config, capacityGenerationAtStart, state),
          configAppliedGeneration: configReadGeneration,
          ...(status && newerStatus ? { status, statusAppliedGeneration: statusReadGeneration } : {}),
          configNeedsReconciliation: state.configNeedsReconciliation && (
            state.capacityWriteGeneration !== capacityGenerationAtStart ||
            !confirmedStatus || confirmedStatus.state === 'STOPPING'
          ),
        };
      });
    } finally {
      set({ loadingConfig: false });
    }
  },

  reconcileConfig: () => {
    if (get().configNeedsReconciliation) return;
    set({ configNeedsReconciliation: true });
    const retry = async (): Promise<void> => {
      if (!get().configNeedsReconciliation) return;
      try {
        await get().loadConfig();
      } catch {
        // 写入结果不明时保留请求态，下次继续核对 Host 配置。
      }
      if (get().configNeedsReconciliation) {
        globalThis.setTimeout(() => {
          void retry();
        }, 5000);
      }
    };
    void retry();
  },

  loadStatus: async () => {
    const statusReadGeneration = get().statusReadGeneration + 1;
    set({ loadingStatus: true, statusReadGeneration });
    try {
      const status = await pcApi.getStatus();
      if (statusReadGeneration > get().statusAppliedGeneration) {
        set({ status, statusAppliedGeneration: statusReadGeneration });
      }
    } finally {
      set({ loadingStatus: false });
    }
  },

  loadServices: async () => {
    set({ loadingServices: true });
    try {
      const { services } = await pcApi.listServices();
      // 合并运行态进 config.fetch_services
      const prev = get().config;
      set({
        config: { ...prev, fetch_services: services },
      });
    } finally {
      set({ loadingServices: false });
    }
  },

  loadGraph: async () => {
    // 防重入：getGraph 走全局流式事件订阅，并发调用会互相收到对方的 nodes/edges 帧，
    // 导致数据串扰；上一轮未结束时跳过本轮，由进行中的那次完成后统一 set。
    if (get().loadingGraph) return;
    set({ loadingGraph: true });
    try {
      const graph = await pcApi.getGraph();
      set({ graph });
    } finally {
      set({ loadingGraph: false });
    }
  },

  loadAll: async () => {
    await Promise.all([get().loadConfig(), get().loadStatus(), get().loadGraph()]);
  },

  batchRefresh: async () => {
    // 开关请求结果不明时额外读取 Host 配置；正常轮询不增加配置请求。
    const capacityGenerationAtStart = get().capacityWriteGeneration;
    const generationAtStart = get().switchWriteGeneration;
    const reconcile = get().configNeedsReconciliation;
    const configReadGeneration = get().configReadGeneration + (reconcile ? 1 : 0);
    const statusReadGeneration = get().statusReadGeneration + 1;
    set({ configReadGeneration, statusReadGeneration });
    const [services, status, runHistories, config] = await Promise.all([
      pcApi.listServices().catch(() => null),
      pcApi.getStatus().catch(() => null),
      pcApi.getRunStatus().catch(() => null),
      reconcile ? pcApi.getConfig().catch(() => null) : Promise.resolve(null),
    ]);
    set((state) => {
      const newerStatus = statusReadGeneration > state.statusAppliedGeneration;
      const confirmedStatus = newerStatus ? status : state.status;
      return {
        ...(config &&
        state.configNeedsReconciliation &&
        state.switchWriteGeneration === generationAtStart &&
        configReadGeneration > state.configAppliedGeneration &&
        !state.pendingWrites.collection_enabled &&
        !state.pendingWrites.agent_use_enabled
          ? {
              config: {
                ...preserveSavedCapacity(config, capacityGenerationAtStart, state),
                fetch_services: services?.services ?? config.fetch_services,
              },
              configAppliedGeneration: configReadGeneration,
              configNeedsReconciliation: state.capacityWriteGeneration !== capacityGenerationAtStart ||
                !confirmedStatus || confirmedStatus.state === 'STOPPING',
            }
          : services
            ? { config: { ...state.config, fetch_services: services.services } }
            : {}),
        ...(status && newerStatus ? { status, statusAppliedGeneration: statusReadGeneration } : {}),
        ...(runHistories
          ? {
              runHistories: Object.fromEntries(
                runHistories.services.map((item) => [item.service_id, item.runs]),
              ),
            }
          : {}),
      };
    });
  },

  setEnabled: async (enabled) => {
    const capacityGenerationAtStart = get().capacityWriteGeneration;
    set((state) => ({
      switchWriteGeneration: state.switchWriteGeneration + 1,
      pendingWrites: { ...state.pendingWrites, collection_enabled: true },
    }));
    const prev = get().config;
    set({ config: { ...prev, collection_enabled: enabled } });
    try {
      const next = enabled ? await pcApi.startRuntime() : await pcApi.stopRuntime();
      const status = await pcApi.getStatus().catch(() => get().status);
      set((state) => ({
        config: preserveSavedCapacity(next, capacityGenerationAtStart, state),
        configNeedsReconciliation: state.configNeedsReconciliation &&
          state.capacityWriteGeneration !== capacityGenerationAtStart,
        status,
      }));
    } catch (e) {
      get().reconcileConfig();
      throw e;
    } finally {
      set({ pendingWrites: { ...get().pendingWrites, collection_enabled: false } });
    }
  },

  setMasterEnabled: async (enabled) => {
    // The Host persists the master switch atomically. First setup keeps Agent use
    // off; later master changes toggle both sub-switches. Lock them while pending
    // and reconcile optimistic state after a failed request.
    const capacityGenerationAtStart = get().capacityWriteGeneration;
    set((state) => ({
      switchWriteGeneration: state.switchWriteGeneration + 1,
      pendingWrites: {
        ...state.pendingWrites,
        collection_enabled: true,
        agent_use_enabled: true,
      },
    }));
    const prev = get().config;
    set({
      config: {
        ...prev,
        master_enabled: enabled,
        collection_enabled: enabled,
        agent_use_enabled: enabled && prev.configured !== false,
      },
    });
    try {
      const next = await pcApi.setMasterEnabled(enabled);
      const status = await pcApi.getStatus().catch(() => get().status);
      set((state) => ({
        config: preserveSavedCapacity(next, capacityGenerationAtStart, state),
        configNeedsReconciliation: state.configNeedsReconciliation &&
          state.capacityWriteGeneration !== capacityGenerationAtStart,
        status,
      }));
    } catch (e) {
      get().reconcileConfig();
      throw e;
    } finally {
      set({
        pendingWrites: {
          ...get().pendingWrites,
          collection_enabled: false,
          agent_use_enabled: false,
        },
      });
    }
  },

  setAgentUseEnabled: async (enabled) => {
    const capacityGenerationAtStart = get().capacityWriteGeneration;
    set({ pendingWrites: { ...get().pendingWrites, agent_use_enabled: true } });
    const prev = get().config;
    set({ config: { ...prev, agent_use_enabled: enabled } });
    try {
      const next = enabled ? await pcApi.startAgentUse() : await pcApi.stopAgentUse();
      const status = await pcApi.getStatus().catch(() => get().status);
      set((state) => ({ config: preserveSavedCapacity(next, capacityGenerationAtStart, state), status }));
    } catch (e) {
      set((state) => ({ config: preserveSavedCapacity(prev, capacityGenerationAtStart, state) }));
      throw e;
    } finally {
      set({ pendingWrites: { ...get().pendingWrites, agent_use_enabled: false } });
    }
  },

  setStrategyProfile: async (profile) => {
    const capacityGenerationAtStart = get().capacityWriteGeneration;
    set({ pendingWrites: { ...get().pendingWrites, strategy_profile: true } });
    const prev = get().config;
    set({ config: { ...prev, strategy_profile: profile } });
    try {
      const next = await pcApi.patchConfig({ strategy_profile: profile });
      set((state) => ({ config: preserveSavedCapacity(next, capacityGenerationAtStart, state) }));
    } catch (e) {
      set((state) => ({ config: preserveSavedCapacity(prev, capacityGenerationAtStart, state) }));
      throw e;
    } finally {
      set({ pendingWrites: { ...get().pendingWrites, strategy_profile: false } });
    }
  },

  setMaxContextSize: async (sizeMb) => {
    set({ pendingWrites: { ...get().pendingWrites, max_context_size_mb: true } });
    try {
      const next = await pcApi.patchConfig({ max_context_size_mb: sizeMb });
      set((state) => ({
        config: { ...state.config, max_context_size_mb: next.max_context_size_mb },
        capacityWriteGeneration: state.capacityWriteGeneration + 1,
      }));
    } catch (e) {
      // The Host may have committed even when its response was lost.
      set((state) => ({ capacityWriteGeneration: state.capacityWriteGeneration + 1 }));
      get().reconcileConfig();
      throw e;
    } finally {
      set({ pendingWrites: { ...get().pendingWrites, max_context_size_mb: false } });
    }
  },

  setKnowledgeMaintenance: async (patch) => {
    const fields = Object.keys(patch);
    const pending = (value: boolean) => Object.fromEntries(fields.map((key) => [key, value]));
    set({ pendingWrites: { ...get().pendingWrites, ...pending(true) } });
    try {
      const saved = await pcApi.patchConfig(patch);
      const applied = Object.fromEntries(fields.map((key) => [key, saved[key as keyof KnowledgeMaintenanceOptions]]));
      set((state) => ({
        config: { ...state.config, ...applied },
        capacityWriteGeneration: state.capacityWriteGeneration + 1,
      }));
    } catch (error) {
      set((state) => ({ capacityWriteGeneration: state.capacityWriteGeneration + 1 }));
      get().reconcileConfig();
      throw error;
    } finally {
      set({ pendingWrites: { ...get().pendingWrites, ...pending(false) } });
    }
  },

  selectModel: async (modelIndex) => {
    const capacityGenerationAtStart = get().capacityWriteGeneration;
    set({ pendingWrites: { ...get().pendingWrites, model_index: true } });
    const prev = get().config;
    set({ config: { ...prev, model_index: modelIndex } });
    try {
      const next = await pcApi.selectModel(modelIndex);
      set((state) => ({ config: preserveSavedCapacity(next, capacityGenerationAtStart, state) }));
    } catch (e) {
      set((state) => ({ config: preserveSavedCapacity(prev, capacityGenerationAtStart, state) }));
      throw e;
    } finally {
      set({ pendingWrites: { ...get().pendingWrites, model_index: false } });
    }
  },

  createService: async (service) => {
    set({ pendingWrites: { ...get().pendingWrites, create_service: true } });
    try {
      await pcApi.createService(service);
      await get().loadServices();
    } catch (e) {
      const requestTimedOut = (e as { code?: unknown })?.code === 'REQUEST_TIMEOUT';
      if (requestTimedOut) {
        try {
          await get().loadServices();
        } catch {
          // 保留原始超时错误；刷新失败不应掩盖更关键的事实。
        }
        if (get().config.fetch_services.some((item) => item.service_id === service.service_id)) {
          return;
        }
      }
      throw e;
    } finally {
      set({ pendingWrites: { ...get().pendingWrites, create_service: false } });
    }
  },

  updateService: async (serviceId, patch) => {
    set({ pendingWrites: { ...get().pendingWrites, [`patch:${serviceId}`]: true } });
    try {
      await pcApi.patchService(serviceId, patch);
      await get().loadServices();
    } finally {
      const next = { ...get().pendingWrites };
      delete next[`patch:${serviceId}`];
      set({ pendingWrites: next });
    }
  },

  deleteService: async (serviceId) => {
    set({ pendingWrites: { ...get().pendingWrites, [`del:${serviceId}`]: true } });
    try {
      await pcApi.deleteService(serviceId);
      await get().loadServices();
    } finally {
      const next = { ...get().pendingWrites };
      delete next[`del:${serviceId}`];
      set({ pendingWrites: next });
    }
  },

  setServiceEnabled: async (serviceId, enabled) => {
    const capacityGenerationAtStart = get().capacityWriteGeneration;
    set({ pendingWrites: { ...get().pendingWrites, [`svc:${serviceId}`]: true } });
    const prev = get().config;
    // 乐观翻转单个服务 enabled
    set({
      config: {
        ...prev,
        fetch_services: prev.fetch_services.map((s) =>
          s.service_id === serviceId ? { ...s, enabled } : s,
        ),
      },
    });
    try {
      if (enabled) await pcApi.startService(serviceId);
      else await pcApi.stopService(serviceId);
      await get().loadServices();
    } catch (e) {
      set((state) => ({ config: preserveSavedCapacity(prev, capacityGenerationAtStart, state) }));
      throw e;
    } finally {
      const next = { ...get().pendingWrites };
      delete next[`svc:${serviceId}`];
      set({ pendingWrites: next });
    }
  },

  runOne: async (serviceId) => {
    set({ pendingWrites: { ...get().pendingWrites, [`run:${serviceId}`]: true } });
    try {
      await pcApi.runOne(serviceId);
      await get().batchRefresh();
    } finally {
      const next = { ...get().pendingWrites };
      delete next[`run:${serviceId}`];
      set({ pendingWrites: next });
    }
  },

  stopRun: async (serviceId) => {
    set({ pendingWrites: { ...get().pendingWrites, [`stop:${serviceId}`]: true } });
    try {
      await pcApi.stopRun(serviceId);
    } finally {
      // 停止请求失败或断连也核对实际运行态，并同步已发布的终态成果。
      await get().batchRefresh();
      const next = { ...get().pendingWrites };
      delete next[`stop:${serviceId}`];
      set({ pendingWrites: next });
    }
  },

  loadAuthStatus: async (provider) => {
    if (provider === 'bilibili' && get().pendingWrites['auth:bilibili']) return;
    const generation = provider === 'bilibili' ? ++bilibiliAuthGeneration : 0;
    try {
      const result = await pcApi.getAuthStatus(provider);
      if (provider === 'bilibili' && generation !== bilibiliAuthGeneration) return;
      set({ authByProvider: { ...get().authByProvider, [provider]: result } });
    } catch {
      // 静默；授权状态读取失败不阻塞主流程
    }
  },

  authorizeProvider: async (provider, credentials, reauthorize) => {
    const generation = provider === 'bilibili' ? ++bilibiliAuthGeneration : 0;
    set({ pendingWrites: { ...get().pendingWrites, [`auth:${provider}`]: true } });
    try {
      const result = await pcApi.authorizeProvider(provider, credentials, reauthorize);
      if (provider === 'bilibili' && generation !== bilibiliAuthGeneration) return result;
      set({ authByProvider: { ...get().authByProvider, [provider]: result } });
      return result;
    } finally {
      if (provider !== 'bilibili' || generation === bilibiliAuthGeneration) {
        const next = { ...get().pendingWrites };
        delete next[`auth:${provider}`];
        set({ pendingWrites: next });
      }
    }
  },

  isProviderAuthorized: (provider) => {
    if (provider === 'feishu' || provider === 'github' || provider === 'gitcode' || provider === 'bilibili') {
      return get().authByProvider[provider]?.state === 'authorized';
    }
    return true;
  },
}));
