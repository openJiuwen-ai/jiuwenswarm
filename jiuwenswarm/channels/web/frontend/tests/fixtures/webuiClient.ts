export { createClientCapabilityHost, ClientCapabilityError } from '../../src/features/webui/client/createClientCapabilityHost.ts';
export { createGatewayFetch } from '../../src/services/gatewayFetch.ts';
export { browserClientCapabilities } from '../../src/features/webui/client/browserClient.ts';
export { webClient } from '../../src/services/webClient.ts';
export { WebHttpClient } from '../../src/services/webHttpClient.ts';
export { WebUIRegistry } from '../../src/features/webuiExtensionsV2/webuiRegistry.ts';
export { pageCaller, pageInvocation } from '../../src/features/webuiExtensionsV2/pageInstances.ts';
export { sendQueuedTaskInput } from '../../src/features/sessionInput.ts';
export { useChatStore } from '../../src/stores/chatStore.ts';
export { useSessionStore } from '../../src/stores/sessionStore.ts';
export { systemPluginApi } from '../../src/services/extensionsV2Api.ts';
export { useSystemPluginStore } from '../../src/stores/systemPluginStore.ts';
export { gitWatchClient } from '../../src/features/code-mode/gitWatchClient.ts';

export { isPluginResourceURL, resolvePluginResourceURL } from '../../src/features/webui/resources/urls.ts';
export { isPublishedWebUIAsset } from '../../src/features/webuiExtensionsV2/packagePaths.ts';
