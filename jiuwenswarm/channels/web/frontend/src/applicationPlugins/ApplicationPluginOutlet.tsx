import type { ComponentType } from 'react';

import type {
  ApplicationPluginBeforeTurnContext,
  ApplicationPluginContribution,
  ApplicationPluginSettingsProps,
  ApplicationPluginTaskComposerProps,
  ApplicationPluginTaskInputActionProps,
  ApplicationPluginTaskRuntimeProps,
} from './types';
import {
  registerApplicationPluginTaskHooks,
  runApplicationPluginBeforeChatSend,
  runApplicationPluginBeforeTurn,
} from './taskHooks';
import { useSessionStore } from '../stores/sessionStore';
import './applicationPlugins.css';

export { registerApplicationPluginTaskHooks };

type BundledPluginModule = {
  applicationPluginBeforeChatSend?: (sessionId: string) => Promise<void>;
  applicationPluginBeforeTurn?: (ctx: ApplicationPluginBeforeTurnContext) => Promise<void>;
  applicationPluginId?: string;
  applicationPluginSettings?: ComponentType<ApplicationPluginSettingsProps>;
  applicationPluginTaskComposer?: ComponentType<ApplicationPluginTaskComposerProps>;
  applicationPluginTaskInputAction?: ComponentType<ApplicationPluginTaskInputActionProps>;
  applicationPluginTaskRuntime?: ComponentType<ApplicationPluginTaskRuntimeProps>;
  default?: ComponentType;
};

const bundledModules = import.meta.glob<BundledPluginModule>('../../../../../extensions/*/frontend/index.tsx', { eager: true });

if (typeof window !== 'undefined') {
  (window as unknown as { workswarmRegisterPluginHooks?: typeof registerApplicationPluginTaskHooks }).workswarmRegisterPluginHooks =
    registerApplicationPluginTaskHooks;
}

export async function flushApplicationConversationHistory(sessionId: string): Promise<void> {
  await runApplicationPluginBeforeChatSend(
    sessionId,
    Object.values(bundledModules).map((module) => module.applicationPluginBeforeChatSend),
  );
}

function createEnableSessionMcp(sessionId: string): (mcpName: string) => void {
  return (mcpName: string) => {
    const normalized = String(mcpName || '').trim();
    if (!normalized || !sessionId || sessionId === 'new') return;
    const store = useSessionStore.getState();
    const runtime = store.getRuntime(sessionId);
    if (runtime?.appliedPresetMcps?.includes(normalized)) return;
    store.addEnabledMcp(sessionId, normalized);
  };
}

/** Persist plugin-managed session inputs before dispatching a turn. Errors abort submission. */
export async function applicationPluginBeforeTurn(ctx: ApplicationPluginBeforeTurnContext): Promise<void> {
  const enrichedCtx: ApplicationPluginBeforeTurnContext = {
    enableSessionMcp: createEnableSessionMcp(ctx.sessionId),
    ...ctx,
  };
  await runApplicationPluginBeforeTurn(
    enrichedCtx,
    Object.values(bundledModules).map((module) => module.applicationPluginBeforeTurn),
  );
}

const bundledComponents = new Map<string, ComponentType>();
const bundledSettingsComponents = new Map<string, ComponentType<ApplicationPluginSettingsProps>>();
const bundledTaskComposers: ComponentType<ApplicationPluginTaskComposerProps>[] = [];
const bundledTaskInputActions: ComponentType<ApplicationPluginTaskInputActionProps>[] = [];
const bundledTaskRuntimes: ComponentType<ApplicationPluginTaskRuntimeProps>[] = [];
for (const module of Object.values(bundledModules)) {
  if (module.applicationPluginId && module.default) {
    bundledComponents.set(module.applicationPluginId, module.default);
  }
  if (module.applicationPluginId && module.applicationPluginSettings) {
    bundledSettingsComponents.set(module.applicationPluginId, module.applicationPluginSettings);
  }
  if (module.applicationPluginTaskComposer) {
    bundledTaskComposers.push(module.applicationPluginTaskComposer);
  }
  if (module.applicationPluginTaskInputAction) {
    bundledTaskInputActions.push(module.applicationPluginTaskInputAction);
  }
  if (module.applicationPluginTaskRuntime) {
    bundledTaskRuntimes.push(module.applicationPluginTaskRuntime);
  }
}

export function applicationPluginSettingsComponent(
  pluginId: string,
): ComponentType<ApplicationPluginSettingsProps> | undefined {
  return bundledSettingsComponents.get(pluginId);
}

export function ApplicationPluginTaskComposers(props: ApplicationPluginTaskComposerProps) {
  if (bundledTaskComposers.length === 0) return null;
  return bundledTaskComposers.map((Composer, index) => (
    <Composer key={`application-plugin-task-composer-${index}`} {...props} />
  ));
}

export function ApplicationPluginTaskInputActions(props: ApplicationPluginTaskInputActionProps) {
  return bundledTaskInputActions.reduceRight(
    (fallback, Action) => <Action {...props} fallback={fallback} />,
    props.fallback,
  );
}

export function ApplicationPluginTaskRuntimes(props: ApplicationPluginTaskRuntimeProps) {
  return bundledTaskRuntimes.map((Runtime, index) => (
    <Runtime key={`application-plugin-task-runtime-${index}`} {...props} />
  ));
}

function iframePermissions(permissions: string[] = []): string {
  const supported = new Set(permissions);
  return [supported.has('camera') ? 'camera' : '', supported.has('microphone') ? 'microphone' : '', supported.has('display_capture') ? 'display-capture' : '']
    .filter(Boolean)
    .join('; ');
}

export function ApplicationPluginOutlet({ contribution }: { contribution: ApplicationPluginContribution }) {
  if (contribution.render_mode === 'none') return null;
  if (contribution.render_mode === 'iframe') {
    if (!contribution.entry_url) return null;
    return (
      <iframe
        className="application-plugin-frame"
        src={contribution.entry_url}
        title={contribution.title}
        allow={iframePermissions(contribution.permissions)}
      />
    );
  }

  const Component = bundledComponents.get(contribution.plugin_id);
  return Component ? <Component /> : null;
}
