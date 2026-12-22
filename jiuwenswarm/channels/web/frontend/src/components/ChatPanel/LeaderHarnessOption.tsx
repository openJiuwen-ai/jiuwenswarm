// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import { Bot } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  TEAM_LEADER_HARNESSES,
  type TeamLeaderHarness,
  type TeamLeaderHarnessConfig,
} from '../../features/teamDispatch/leaderHarness';

interface LeaderHarnessOptionProps {
  visible: boolean;
  value: TeamLeaderHarness;
  config: TeamLeaderHarnessConfig;
  /** 忙态或团队已建好：只读展示当前 Leader harness。 */
  disabled: boolean;
  onChange: (harness: TeamLeaderHarness) => void;
}

/**
 * 集群模式「+」菜单里的 Leader harness 选择：原生 Jiuwen / Claude / Codex。
 * 值随下一条团队 chat.send 下发；团队按首条消息建好后固定，换 harness 需新建对话。
 */
export function LeaderHarnessOption(props: LeaderHarnessOptionProps) {
  const { t } = useTranslation();
  if (!props.visible) return null;
  const hint = t(props.disabled ? 'teamLeaderHarness.readonlyHint' : 'teamLeaderHarness.toggleHint');
  return (
    <div
      className={props.disabled ? 'chat-mode-select__option chat-mode-select__option--disabled' : 'chat-mode-select__option'}
      role="menuitem"
      data-testid="chat-panel-input-attach-menu-team-leader-harness"
      title={hint}
    >
      <span className="chat-mode-select__option-main">
        <span className="chat-mode-select__icon" aria-hidden="true">
          <Bot className="w-4 h-4" />
        </span>
        <span className="chat-mode-select__label">{t('teamLeaderHarness.label')}</span>
      </span>
      <span className="chat-leader-harness" role="radiogroup" aria-label={t('teamLeaderHarness.label')}>
        {TEAM_LEADER_HARNESSES.map((harness) => {
          const selected = props.value === harness;
          // 当前值即使未启用也保持可见（配置默认值可能指向未启用的 harness）。
          const unavailable = !props.config.available[harness] && !selected;
          return (
            <button
              key={harness}
              type="button"
              role="radio"
              aria-checked={selected}
              className={selected ? 'chat-leader-harness__item is-active' : 'chat-leader-harness__item'}
              disabled={props.disabled || unavailable}
              title={unavailable ? t('teamLeaderHarness.unavailableHint') : undefined}
              data-testid={`chat-panel-team-leader-harness-${harness}`}
              onClick={(event) => {
                event.stopPropagation();
                if (!selected) props.onChange(harness);
              }}
            >
              {t(`teamLeaderHarness.options.${harness}`)}
            </button>
          );
        })}
      </span>
    </div>
  );
}
