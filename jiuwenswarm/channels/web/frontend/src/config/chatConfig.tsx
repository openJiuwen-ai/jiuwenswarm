import { CircleAlert, Code2, Sparkles } from 'lucide-react';
import type { AgentMode, Permission } from '../types';

export interface ChatOptionDef<T extends string> {
  value: T;
  i18nKey: string;
  descriptionI18nKey?: string;
  icon: (props: { className?: string }) => JSX.Element;
}

// ── 工作模式图标 ────────────────────────────────────────────────

function ClusterModeIcon({ className }: { className?: string }) {
  return <span className={`chat-config-icon chat-config-icon--cluster ${className ?? ''}`} aria-hidden="true" />;
}

function SingleAgentModeIcon({ className }: { className?: string }) {
  return <span className={`chat-config-icon chat-config-icon--single-agent ${className ?? ''}`} aria-hidden="true" />;
}

function PtcModeIcon({ className }: { className?: string }) {
  return <Code2 className={className} aria-hidden="true" />;
}

// ── 权限图标 ────────────────────────────────────────────────────

function DefaultPermissionIcon({ className }: { className?: string }) {
  return <span className={`chat-config-icon chat-config-icon--permission ${className ?? ''}`} aria-hidden="true" />;
}

function SafeAccessPermissionIcon({ className }: { className?: string }) {
  return <CircleAlert className={className} aria-hidden="true" />;
}

function AutomaticPermissionIcon({ className }: { className?: string }) {
  return <Sparkles className={className} aria-hidden="true" />;
}

// ── 工作模式选项 ────────────────────────────────────────────────
// 只暴露面向用户的 2 种模式；auto_harness 不在此列

export const AGENT_MODE_OPTIONS: ChatOptionDef<AgentMode>[] = [
  {
    value: 'team',
    i18nKey: 'chat.config.mode.cluster',
    descriptionI18nKey: 'chat.config.mode.clusterDesc',
    icon: ClusterModeIcon,
  },
  {
    value: 'agent',
    i18nKey: 'chat.config.mode.singleAgent',
    icon: SingleAgentModeIcon,
  },
];

export const PTC_MODE_OPTION: ChatOptionDef<AgentMode> = {
  value: 'ptc',
  i18nKey: 'chat.config.mode.ptc',
  descriptionI18nKey: 'chat.config.mode.ptcDesc',
  icon: PtcModeIcon,
};

export const DEFAULT_PTC_ENABLED = false;

export function parsePtcEnabled(config: Record<string, unknown> | null | undefined): boolean | undefined {
  const value = config?.ptc_enabled;
  if (value === true || value === 'true') return true;
  if (value === false || value === 'false') return false;
  return undefined;
}

export function getPtcComposerGate(
  isPtcMode: boolean,
  enabled: boolean | undefined,
  requiresFullAccess: boolean,
  permission: string | null | undefined,
): 'loading' | 'disabled' | 'permission' | null {
  if (!isPtcMode) return null;
  if (enabled === undefined) return 'loading';
  if (!enabled) return 'disabled';
  if (requiresFullAccess && permission !== 'full_access') return 'permission';
  return null;
}

export function getAgentModeOptions(
  ptcEnabled: boolean = DEFAULT_PTC_ENABLED,
): ChatOptionDef<AgentMode>[] {
  return ptcEnabled ? [...AGENT_MODE_OPTIONS, PTC_MODE_OPTION] : AGENT_MODE_OPTIONS;
}

// ── 权限选项 ────────────────────────────────────────────────────

export const PERMISSION_OPTIONS: ChatOptionDef<Permission>[] = [
  {
    value: 'default',
    i18nKey: 'chat.config.permission.default',
    descriptionI18nKey: 'chat.config.permission.defaultDesc',
    icon: DefaultPermissionIcon,
  },
  {
    value: 'automatic',
    i18nKey: 'chat.config.permission.automatic',
    descriptionI18nKey: 'chat.config.permission.automaticDesc',
    icon: AutomaticPermissionIcon,
  },
  {
    value: 'full_access',
    i18nKey: 'chat.config.permission.fullAccess',
    descriptionI18nKey: 'chat.config.permission.fullAccessDesc',
    icon: SafeAccessPermissionIcon,
  },
];
