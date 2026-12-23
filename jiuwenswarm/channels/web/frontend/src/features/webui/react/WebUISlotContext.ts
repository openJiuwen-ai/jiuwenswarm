import { createContext, useContext } from 'react';
import type { WebUINormalizedTarget } from '../contracts/normalized.ts';

export interface WebUIPageTarget extends WebUINormalizedTarget {
  slotId: 'application.menu.main' | 'task.function.main' | 'task.mode.main';
}

/** A custom mode that is selected without opening a plugin page. */
export interface WebUIModeSelection {
  sessionId: string;
  packageId: string;
  instanceKey: string;
}

export interface WebUISlotContextValue {
  sessionId: string | null;
  onOpenPage?: (target: WebUIPageTarget) => void | boolean;
  /** Return false when the user cancels leaving the current page (e.g. unsaved settings). */
  onOpenNativeChat?: () => boolean;
  onClosePage?: () => void;
  activePage?: WebUIPageTarget | null;
  selectedMode?: WebUIModeSelection | null;
  onSelectMode?: (selection: WebUIModeSelection | null) => void;
}

export const WebUISlotContext = createContext<WebUISlotContextValue>({ sessionId: null });

export function useWebUISlotContext(): WebUISlotContextValue {
  return useContext(WebUISlotContext);
}
