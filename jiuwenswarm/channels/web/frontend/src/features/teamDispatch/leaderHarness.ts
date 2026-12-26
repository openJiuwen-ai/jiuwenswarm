// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useSyncExternalStore } from 'react';
import { parseConfigBoolean } from '../settings/services/settingsContract';

/**
 * Leader 运行在哪个 harness 上，对应后端 LeaderSpec.cli_agent：
 * 'jiuwen' = 原生 DeepAgent；'claude' / 'codex' = 三方 harness（需在外部智能体里启用）。
 */
export type TeamLeaderHarness = 'jiuwen' | 'claude' | 'codex';

export const TEAM_LEADER_HARNESSES: readonly TeamLeaderHarness[] = ['jiuwen', 'claude', 'codex'];

export function normalizeTeamLeaderHarness(value: unknown): TeamLeaderHarness | undefined {
  const name = typeof value === 'string' ? value.trim().toLowerCase() : '';
  return (TEAM_LEADER_HARNESSES as readonly string[]).includes(name) ? (name as TeamLeaderHarness) : undefined;
}

/** config.get 给出的配置快照：默认 harness（leader.cli_agent）与哪些三方 harness 已启用。 */
export interface TeamLeaderHarnessConfig {
  defaultHarness: TeamLeaderHarness;
  available: Record<TeamLeaderHarness, boolean>;
}

const INITIAL_CONFIG: TeamLeaderHarnessConfig = {
  defaultHarness: 'jiuwen',
  available: { jiuwen: true, claude: false, codex: false },
};

let current: TeamLeaderHarnessConfig = INITIAL_CONFIG;
const listeners = new Set<() => void>();

/**
 * 从 config.get 载荷读出 Leader harness 配置。默认值取 team_leader_harness；
 * 三方 harness 只有在 external_cli_agent_<kind>_enabled 为 true 时可选。
 * 配置默认值是未启用的三方 harness 时仍作为默认值展示，后端建队时会给出明确错误。
 */
export function parseTeamLeaderHarnessConfig(config: Record<string, unknown>): TeamLeaderHarnessConfig {
  const claude = parseConfigBoolean(config.external_cli_agent_claude_enabled ?? false);
  const codex = parseConfigBoolean(config.external_cli_agent_codex_enabled ?? false);
  return {
    defaultHarness: normalizeTeamLeaderHarness(config.team_leader_harness) ?? 'jiuwen',
    available: { jiuwen: true, claude, codex },
  };
}

export function setTeamLeaderHarnessConfig(config: Record<string, unknown>): void {
  const next = parseTeamLeaderHarnessConfig(config);
  if (
    next.defaultHarness === current.defaultHarness
    && next.available.claude === current.available.claude
    && next.available.codex === current.available.codex
  ) {
    return;
  }
  current = next;
  listeners.forEach((listener) => listener());
}

export function getTeamLeaderHarnessConfig(): TeamLeaderHarnessConfig {
  return current;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useTeamLeaderHarnessConfig(): TeamLeaderHarnessConfig {
  return useSyncExternalStore(subscribe, getTeamLeaderHarnessConfig, getTeamLeaderHarnessConfig);
}

/** 会话实际生效的 Leader harness：会话选过（或从 metadata 恢复）就用该值，否则取配置默认值。 */
export function resolveTeamLeaderHarness(
  sessionValue: TeamLeaderHarness | undefined,
  config: TeamLeaderHarnessConfig = current,
): TeamLeaderHarness {
  return sessionValue ?? config.defaultHarness;
}

/**
 * 建会话时落成的 Leader harness：总是显式下发，使选择器展示的值就是团队实际使用的值，
 * 首条消息建队后后端持久化，配置文件之后再改也不会静默换掉这个会话的 Leader。
 */
export function resolveNewSessionLeaderHarness(
  pendingValue: TeamLeaderHarness | undefined,
  config: TeamLeaderHarnessConfig = current,
): TeamLeaderHarness {
  return resolveTeamLeaderHarness(pendingValue, config);
}
