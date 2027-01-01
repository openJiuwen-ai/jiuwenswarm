import { useCallback, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ElementType } from 'react';
import type { TFunction } from 'i18next';
import { Workflow } from 'lucide-react';
import { AGENT_MODE_OPTIONS, getAgentModeOptions, PTC_MODE_OPTION, type ChatOptionDef } from '../../config/chatConfig';
import { isEnterprise } from '../../edition';
import { allowsInPlaceModeSwitch } from '../../features/sessionMode/inPlaceModeSwitch';
import {
  browserClientCapabilities,
  resolveLocalizedText,
  useOptionalWebUIAppContext,
  useWebUISlot,
  WEBUI_ICONS,
  type SelectItemOption,
  type WebUISlotEntry,
} from '../../features/webui';
import type { WorkMode } from '../../features/workspace/projectTypes';
import type { AgentMode } from '../../types';
import { getWebTransport } from '../../utils/env';

const slotId = 'conversation.input.mode.menu';

// The native executor is still stored by sessionStore. Only remember the plugin's stable slot address here.
const storageKey = 'jiuwenclaw_chat_mode_item';
const nativeOrder: Partial<Record<AgentMode, number>> = { team: 100, agent: 200, ptc: 400 };
const defaultOrder = 300;

function readChoice() {
  try {
    return window.localStorage.getItem(storageKey);
  } catch {
    return null;
  }
}

function saveChoice(key: string | null) {
  try {
    if (key === null) window.localStorage.removeItem(storageKey);
    else window.localStorage.setItem(storageKey, key);
  } catch {
    // Storage may be disabled. The active menu still holds the choice.
  }
}

/** Acceptance may open a fresh conversation. The boolean reports only an in-place switch. */
export type SwitchChatMode = (mode: AgentMode, onAccepted?: () => void) => Promise<boolean>;

export interface ChatModeEntry {
  key: string;
  native?: AgentMode;
  option: SelectItemOption;
  label: string;
  description?: string;
  icon: ElementType<{ className?: string }>;
  disabled?: boolean;
}

function currentContext() {
  return browserClientCapabilities.isChanging() ? null : browserClientCapabilities.getEpoch();
}

/** Reconnection and client declaration refresh can both replay ui.ready. Announce a restored
 * server choice only after the current frames have arrived, using the final revision. */
function useModeSlot(enabled: boolean, workMode: WorkMode) {
  const runtime = useOptionalWebUIAppContext()?.runtime;
  const active = useRef<{ key: string; lifetimeId: number; epoch: number | null; page: boolean } | null>(null);
  const pending = useRef(0);
  const retained = useRef(new Set<number>());
  const [settledFrames, setSettledFrames] = useState(retained.current);
  const slot = useWebUISlot({
    slotId,
    scope: 'application',
    enabled,
    workMode,
    mountOptions: {
      onReadyStart(packageId) {
        if (packageId !== undefined) return;
        pending.current += 1;
        if (pending.current > 1) return;
        if (!active.current?.page) active.current = null;
        const previous = new Set<number>();
        for (const key of runtime?.getScopeSnapshot('', slotId).instanceKeys ?? []) {
          const snapshot = runtime?.getInstance(key);
          if (snapshot && !snapshot.page) previous.add(snapshot.localFrameId);
        }
        retained.current = previous;
      },
      onReadySettled(_, packageId) {
        if (packageId !== undefined) return;
        pending.current--;
        if (pending.current === 0) setSettledFrames(retained.current);
      },
    },
  });
  const items = useMemo(
    () => slot.entries.filter((entry) => entry.component === 'SelectItem' && !settledFrames.has(entry.localFrameId)),
    [slot.entries, settledFrames],
  );
  // Store subscriptions can commit before React applies the state from the ready callback.
  const isSettled = useCallback(() => settledFrames === retained.current, [settledFrames]);
  return {
    items,
    active,
    isSettled,
    localViews: slot.localViews,
    emit: slot.emit,
    markDisplayed: slot.markDisplayed,
    connected: slot.connected,
  };
}

/** One owner for both composers: the first message replaces the welcome input with the conversation input. */
export function useChatModeMenu(mode: AgentMode, workMode: WorkMode, readOnly: boolean) {
  const enabled =
    !readOnly &&
    workMode !== 'design' &&
    (mode === 'agent' || mode === 'team') &&
    allowsInPlaceModeSwitch({ enterprise: isEnterprise(), transport: getWebTransport() });
  const { items, active, localViews, emit, markDisplayed, connected, isSettled } = useModeSlot(enabled, workMode);
  const epoch = useSyncExternalStore(browserClientCapabilities.subscribe, currentContext, currentContext);
  const [preferred, setPreferred] = useState(readChoice);
  const latestChoice = useRef(0);
  const candidate = items.find((entry) => entry.key === preferred);
  const selected = candidate?.connected && !candidate.props.disabled ? candidate : undefined;

  const remember = useCallback((key: string | null) => {
    setPreferred(key);
    saveChoice(key);
  }, []);

  useLayoutEffect(
    () => () => {
      latestChoice.current++;
    },
    [],
  );

  useLayoutEffect(() => {
    markDisplayed(items.map((entry) => entry.key));
  }, [items, markDisplayed]);

  const activate = useCallback(
    (entry: WebUISlotEntry) => {
      const option = entry.props;
      active.current = { key: entry.key, lifetimeId: entry.lifetimeId, epoch, page: entry.target.source === 'page' };
      void emit(entry.key, 'ui.change', { value: option.value, option });
    },
    [active, emit, epoch],
  );

  useLayoutEffect(() => {
    if (!enabled) {
      active.current = null;
      return;
    }
    // Page handlers remain reachable offline. Keep their selection and re-announce it when
    // the next client context is ready, after the old context's bindings have been cleared.
    if (!connected || epoch === null) {
      if (active.current?.page) active.current.epoch = null;
      else active.current = null;
    } else if (active.current?.epoch !== epoch) {
      active.current = null;
    }
    // A stored preference may arrive before ui.ready produces the item. Once active, a clear
    // (even followed by a same-address render in the same tick) ends the selection.
    if (active.current !== null && active.current.lifetimeId !== selected?.lifetimeId) {
      active.current = null;
      remember(null);
      return;
    }
    if (!selected || active.current) return;
    if (selected.target.source === 'page' || (connected && epoch !== null && isSettled())) activate(selected);
  }, [active, enabled, connected, epoch, isSettled, selected, activate, remember]);

  // A permission check or mode.set may finish after another explicit choice. Restoring a
  // delayed plugin is not a user choice, so it must not cancel the pending native action.
  const prepareSelection = useCallback(
    (next: ChatModeEntry) => {
      const intent = ++latestChoice.current;
      return () => {
        if (intent !== latestChoice.current || next.disabled) return;
        const previous = active.current;
        if (previous?.key === next.key) return;
        active.current = null;
        remember(next.native ? null : next.key);
        if (previous) void emit(previous.key, 'ui.change', { value: next.option.value, option: next.option });
        // Only automatic restoration waits for discovery. A user can choose a visible frame immediately.
        const entry = items.find((item) => item.key === next.key);
        if (entry) activate(entry);
      };
    },
    [active, remember, emit, items, activate],
  );

  return { items, selectedKey: selected?.key, prepareSelection, localViews };
}

export type ChatModeMenu = ReturnType<typeof useChatModeMenu>;

export function chatModeOptions(
  mode: AgentMode,
  ptcEnabled: boolean,
  menu: ChatModeMenu | undefined,
  t: TFunction,
  language: string,
) {
  function native(definition: ChatOptionDef<AgentMode>): ChatModeEntry {
    const { value, icon, i18nKey, descriptionI18nKey } = definition;
    const label = t(i18nKey);
    const description = descriptionI18nKey ? t(descriptionI18nKey) : undefined;
    const order = nativeOrder[value];
    return {
      key: value,
      native: value,
      option: { value, label, order, ...(description ? { description } : {}) },
      label,
      description,
      icon,
    };
  }
  const choices = getAgentModeOptions(ptcEnabled).map(native);
  for (const item of menu?.items ?? []) {
    const option = item.props as SelectItemOption;
    choices.push({
      key: item.key,
      option,
      label: resolveLocalizedText(option.label, language)!,
      description: resolveLocalizedText(option.description, language),
      icon: option.icon ? WEBUI_ICONS[option.icon] : Workflow,
      disabled: option.disabled || !item.connected,
    });
  }
  choices.sort((a, b) => {
    const order = (a.option.order ?? defaultOrder) - (b.option.order ?? defaultOrder);
    if (order) return order;
    if (!!a.native !== !!b.native) return a.native ? -1 : 1;
    return a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
  });
  const current =
    choices.find((entry) => entry.key === (menu?.selectedKey ?? mode)) ??
    native(mode === 'ptc' ? PTC_MODE_OPTION : AGENT_MODE_OPTIONS[0]);
  return { choices, current };
}
