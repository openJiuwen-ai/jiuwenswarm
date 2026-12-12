import { createContext, useContext } from 'react';

export type EnterpriseUser = { user_id: string; display_name: string };

/** Manager 返回的可访问上下文；任选一项即可访问对应 Agent。 */
export type EnterpriseAgentContext = {
  bot_id: string;
  group_id: string;
  user_id: string;
  cluster_id: string;
  /** 实例/集群展示名（对应 Manager instance_info.cluster_name） */
  cluster_name: string;
  /** 平台展示名：Manager 返回的 Agent 名称，仅用于标签展示 */
  agent_name: string;
  /** 由 runtime_template_id + agent_template_id 编码的 43 位 base62；模板 id 非 UUID 时缺省 */
  agent_id?: string;
  /** 运行时模板 id；无匹配运行时模板时缺省 */
  runtime_template_id?: string;
  /** Agent 模板 id；旧 Manager 缺省 */
  agent_template_id?: string;
  /** 当前 Agent 配置模板是否允许上传本地 Skill；旧 Manager 缺省按 false */
  allow_local_skill_upload?: boolean;
  /** 当前 Agent 配置模板是否允许发布 Skill；旧 Manager 缺省按 false */
  allow_skill_publish?: boolean;
  /** 当前 Agent 配置模板是否允许自定义连接器；旧 Manager 缺省按 false */
  allow_custom_connector?: boolean;
  group_name: string;
};

export type EnterpriseContextSnapshot = {
  user: EnterpriseUser;
  contexts: EnterpriseAgentContext[];
  selected: EnterpriseAgentContext;
};

export type EnterpriseContextValue = EnterpriseContextSnapshot & {
  contextError: string;
  contextSwitching: boolean;
  refreshContexts: (signal: AbortSignal) => Promise<void>;
  onContextChange: (key: string) => void;
  onCustomContextApply: (input: {
    botId: string;
    groupId: string;
    userId: string;
    clusterId: string;
  }) => void;
  onLogout: () => void;
};

export function agentContextKey(
  item: Pick<EnterpriseAgentContext, 'bot_id' | 'group_id' | 'user_id' | 'cluster_id'>,
): string {
  return `${item.bot_id}\u0001${item.group_id}\u0001${item.user_id}\u0001${item.cluster_id}`;
}

export function formatAgentContextLabel(item: EnterpriseAgentContext): string {
  const agentName = item.agent_name?.trim() || item.bot_id;
  const groupName = item.group_name?.trim() || item.group_id;
  const clusterName = item.cluster_name?.trim() || item.cluster_id;
  return `${agentName} | ${groupName} | ${clusterName}`;
}

export const EnterpriseContext = createContext<EnterpriseContextValue | null>(null);
export function useEnterpriseContext() {
  return useContext(EnterpriseContext);
}
