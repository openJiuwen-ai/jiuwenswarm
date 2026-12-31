import { useMemo, type ReactNode } from 'react';
import { supportsWebUIExtensions } from '../../../edition';
import { WebUIExtensionSlot, useWebUIExtensionContext } from '../../webuiExtensionsV2/WebUIExtensionRoot';
import type { ExtensionContext } from '../../webuiExtensionsV2/extensionSdkTypes';
import { WebUISlotContext, type WebUISlotContextValue } from './WebUISlotContext.ts';
import { TASK_MODE_MENU_SLOT } from './useWebUIModeItems.tsx';

/** The application injects view context and navigation; slots never read business stores. */
export function WebUISlotProvider({
  sessionId,
  onOpenPage,
  onOpenNativeChat,
  onClosePage,
  activePage,
  selectedMode,
  onSelectMode,
  workMode,
  modeMenuEnabled = supportsWebUIExtensions(),
  children,
}: WebUISlotContextValue & {
  children: ReactNode;
  workMode?: ExtensionContext['workMode'];
  modeMenuEnabled?: boolean;
}) {
  const extensions = useWebUIExtensionContext();
  const value = useMemo(
    () => ({ sessionId, onOpenPage, onOpenNativeChat, onClosePage, activePage, selectedMode, onSelectMode }),
    [sessionId, onOpenPage, onOpenNativeChat, onClosePage, activePage, selectedMode, onSelectMode],
  );
  return (
    <WebUISlotContext.Provider value={value}>
      {modeMenuEnabled && extensions ? (
        <WebUIExtensionSlot mountOnly slot={TASK_MODE_MENU_SLOT} scope="application" workMode={workMode} />
      ) : null}
      {children}
    </WebUISlotContext.Provider>
  );
}
