import { useCallback, useState, type ElementType } from 'react';
import { useTranslation } from 'react-i18next';
import { Workflow } from 'lucide-react';
import { AGENT_MODE_OPTIONS, getAgentModeOptions, PTC_MODE_OPTION, type ChatOptionDef } from '../../config/chatConfig';
import { CHAT_MODE_MENU_SLOT, useWebUIModeItems, WEBUI_ICONS, type WebUIModeMenuItem } from '../../features/webui';
import type { WorkMode } from '../../features/workspace/projectTypes';
import type { AgentMode, ChatModeOption } from '../../types';

const preferenceKey = 'workswarm.chat.modeOption';

function readPreference() {
  try {
    return window.localStorage.getItem(preferenceKey);
  } catch {
    return null;
  }
}

export type ChatModeEntry = {
  value: string;
  label: string;
  description?: string;
  icon: ElementType<{ className?: string }>;
} & ({ native: AgentMode } | { item: WebUIModeMenuItem });

/** Only a live contribution can activate a saved preference. Keep the executor independent. */
export function useChatModeMenu(mode: AgentMode, ptcEnabled: boolean, enabled: boolean, workMode: WorkMode) {
  const { t } = useTranslation();
  const [preferred, setPreferred] = useState(readPreference);
  const { items, activateItem, localViews } = useWebUIModeItems({ enabled, slot: CHAT_MODE_MENU_SLOT, workMode });
  const choose = useCallback((entry: ChatModeEntry) => {
    const key = 'item' in entry ? entry.value : null;
    setPreferred(key);
    try {
      if (key) window.localStorage.setItem(preferenceKey, key);
      else window.localStorage.removeItem(preferenceKey);
    } catch {
      // Browsers with disabled storage keep the choice for the current mount.
    }
    if ('item' in entry) activateItem(entry.item);
  }, [activateItem]);

  const nativeEntry = (option: ChatOptionDef<AgentMode>): ChatModeEntry => ({
    value: option.value,
    label: t(option.i18nKey),
    description: option.descriptionI18nKey ? t(option.descriptionI18nKey) : undefined,
    icon: option.icon,
    native: option.value,
  });
  const choices = getAgentModeOptions(ptcEnabled).map(nativeEntry);
  const extras = items.map((item): ChatModeEntry => ({
    value: item.target.packageId + ':' + item.target.instanceKey,
    label: item.title,
    description: item.description,
    icon: item.icon && Object.prototype.hasOwnProperty.call(WEBUI_ICONS, item.icon) ? WEBUI_ICONS[item.icon] : Workflow,
    item,
  }));
  choices.splice(AGENT_MODE_OPTIONS.length, 0, ...extras);
  const selected = extras.find((entry) => 'item' in entry && entry.value === preferred && !entry.item.disabled);
  const current = selected ?? choices.find((entry) => entry.value === mode)
    ?? nativeEntry(mode === 'ptc' ? PTC_MODE_OPTION : AGENT_MODE_OPTIONS[0]);
  const option: ChatModeOption | undefined = 'item' in current
    ? { package_id: current.item.target.packageId, instance_key: current.item.target.instanceKey }
    : undefined;
  return { choices, current, choose, option, localViews };
}
