/**
 * React 接入层：把 Runtime 与渲染注册表通过 Context 提供给槽位宿主。
 * Provider 不拥有 Runtime、不执行启动与销毁；目录与注册表不匹配时在子树挂载前失败。
 */

import { createContext, useContext, useMemo, type ReactNode } from 'react';
import { assertCatalogMatchesRegistry } from '../renderer/validate.ts';
import type { PresentationCommands } from '../presentation/start.ts';
import type { WebUIRendererRegistry } from '../renderer/types.ts';
import type { WebUIRuntime } from '../runtime/types.ts';
import type { WsEventSource } from '../../../services/sessionEventGate';
import { WebUIThemeProvider } from './WebUIThemeProvider.tsx';

export interface WebUIAppContextValue {
  runtime: WebUIRuntime;
  registry: WebUIRendererRegistry;
  presentationCommands?: PresentationCommands;
  /** Event frames of the Web Client, for the session event handlers of the plugins running in this page. */
  events?: WsEventSource;
}

const WebUIAppContext = createContext<WebUIAppContextValue | null>(null);

export interface WebUIProviderProps extends WebUIAppContextValue {
  children: ReactNode;
}

export function WebUIProvider({ runtime, registry, presentationCommands, events, children }: WebUIProviderProps) {
  // 在子树挂载前校验目录与注册表精确对应；错配直接失败，不做部分展示。
  useMemo(() => assertCatalogMatchesRegistry(runtime.getCatalog(), registry), [runtime, registry]);
  const value = useMemo(
    () => ({ runtime, registry, presentationCommands, events }),
    [runtime, registry, presentationCommands, events],
  );
  return (
    <WebUIAppContext.Provider value={value}>
      <WebUIThemeProvider>{children}</WebUIThemeProvider>
    </WebUIAppContext.Provider>
  );
}

export function useOptionalWebUIAppContext(): WebUIAppContextValue | null {
  return useContext(WebUIAppContext);
}

export function useWebUIAppContext(): WebUIAppContextValue {
  const context = useContext(WebUIAppContext);
  if (!context) {
    throw new Error('WebUI components must be rendered inside <WebUIProvider>');
  }
  return context;
}

export function useWebUIRuntime(): WebUIRuntime {
  return useWebUIAppContext().runtime;
}

export function useWebUIRendererRegistry(): WebUIRendererRegistry {
  return useWebUIAppContext().registry;
}
