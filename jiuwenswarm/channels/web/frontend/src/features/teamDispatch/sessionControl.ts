// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useSyncExternalStore } from 'react';
import { parseConfigBoolean } from '../settings/services/settingsContract';

/**
 * 集群模式「会话控制」开关（config.get 的 team_session_* 键，后端定义见
 * jiuwenswarm/common/team_session_control.py）。
 *
 * 总开关关闭时，输入框“+”菜单里的会话级团队选项全部隐藏；总开关打开后由各子开关
 * 决定对应选项是否出现。选项隐藏时其会话值也不随 chat.send 下发，后端沿用团队配置。
 */
export type TeamSessionOption = 'gitIdentity' | 'leaderHarness' | 'hitt';

export const TEAM_SESSION_CONTROL_ENABLED_KEY = 'team_session_control_enabled';

export const TEAM_SESSION_OPTION_KEYS: Record<TeamSessionOption, string> = {
  gitIdentity: 'team_session_git_identity_enabled',
  leaderHarness: 'team_session_leader_harness_enabled',
  hitt: 'team_session_hitt_enabled',
};

/** 与后端 TEAM_SESSION_CONTROL_DEFAULTS 保持一致：会话控制默认关闭，开启后仅人类成员默认可见。 */
const DEFAULTS: Record<string, boolean> = {
  [TEAM_SESSION_CONTROL_ENABLED_KEY]: false,
  [TEAM_SESSION_OPTION_KEYS.gitIdentity]: false,
  [TEAM_SESSION_OPTION_KEYS.leaderHarness]: false,
  [TEAM_SESSION_OPTION_KEYS.hitt]: true,
};

let state: Record<string, boolean> = { ...DEFAULTS };
const listeners = new Set<() => void>();

/** 从 config.get 载荷或 config.save_all 的部分更新里读取会话控制开关；缺失的键保持当前值。 */
export function setTeamSessionControlConfig(config: Record<string, unknown> | null | undefined): void {
  if (!config) return;
  let changed = false;
  const next = { ...state };
  for (const key of Object.keys(DEFAULTS)) {
    if (!(key in config)) continue;
    const value = parseConfigBoolean(config[key] ?? DEFAULTS[key]);
    if (next[key] !== value) {
      next[key] = value;
      changed = true;
    }
  }
  if (!changed) return;
  state = next;
  listeners.forEach((listener) => listener());
}

/** 选项在“+”菜单中是否可见、可配置：需要总开关与对应子开关同时打开。 */
export function isTeamSessionOptionEnabled(option: TeamSessionOption): boolean {
  return state[TEAM_SESSION_CONTROL_ENABLED_KEY] && state[TEAM_SESSION_OPTION_KEYS[option]];
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useTeamSessionOptionEnabled(option: TeamSessionOption): boolean {
  const read = () => isTeamSessionOptionEnabled(option);
  return useSyncExternalStore(subscribe, read, read);
}

/** 测试用：恢复默认值。 */
export function resetTeamSessionControlConfig(): void {
  state = { ...DEFAULTS };
  listeners.forEach((listener) => listener());
}
