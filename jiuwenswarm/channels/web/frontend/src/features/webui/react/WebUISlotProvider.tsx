import { useMemo, type ReactNode } from 'react';
import { WebUISlotContext, type WebUISlotContextValue } from './WebUISlotContext.ts';

/** The application injects view context and navigation; slots never read business stores. */
export function WebUISlotProvider({
  sessionId,
  onOpenPage,
  onClosePage,
  activePage,
  selectedMode,
  onSelectMode,
  children,
}: WebUISlotContextValue & { children: ReactNode }) {
  const value = useMemo(
    () => ({ sessionId, onOpenPage, onClosePage, activePage, selectedMode, onSelectMode }),
    [sessionId, onOpenPage, onClosePage, activePage, selectedMode, onSelectMode],
  );
  return <WebUISlotContext.Provider value={value}>{children}</WebUISlotContext.Provider>;
}
