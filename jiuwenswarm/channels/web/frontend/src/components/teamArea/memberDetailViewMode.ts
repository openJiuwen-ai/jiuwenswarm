// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * 单成员视图的显示方式：聚合列表（list）或对话模式（chat）。
 *
 * 选择全局记住（所有会话、所有成员共用），存在 localStorage；存储不可用时退回默认值。
 */
export type MemberDetailViewMode = 'list' | 'chat';

export const MEMBER_DETAIL_VIEW_MODE_STORAGE_KEY = 'jiuwen.teamMemberDetailViewMode';

type StorageLike = Pick<Storage, 'getItem' | 'setItem'>;

function defaultStorage(): StorageLike | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage : null;
  } catch {
    return null;
  }
}

export function readMemberDetailViewMode(storage: StorageLike | null = defaultStorage()): MemberDetailViewMode {
  try {
    return storage?.getItem(MEMBER_DETAIL_VIEW_MODE_STORAGE_KEY) === 'chat' ? 'chat' : 'list';
  } catch {
    return 'list';
  }
}

export function writeMemberDetailViewMode(
  mode: MemberDetailViewMode,
  storage: StorageLike | null = defaultStorage(),
): void {
  try {
    storage?.setItem(MEMBER_DETAIL_VIEW_MODE_STORAGE_KEY, mode);
  } catch {
    // 隐私模式等存储不可用时只影响记忆，不影响切换本身。
  }
}
