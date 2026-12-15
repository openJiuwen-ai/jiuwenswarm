export { createClientCapabilityHost, ClientCapabilityError } from '../../src/features/webui/client/createClientCapabilityHost.ts';
export { createGatewayFetch } from '../../src/services/gatewayFetch.ts';
export { browserClientCapabilities } from '../../src/features/webui/client/browserClient.ts';
export { webClient } from '../../src/services/webClient.ts';
export { systemPluginApi } from '../../src/services/extensionsV2Api.ts';
export { useSystemPluginStore } from '../../src/stores/systemPluginStore.ts';
export { gitWatchClient } from '../../src/features/code-mode/gitWatchClient.ts';

export { isPluginResourceURL, resolvePluginResourceURL } from '../../src/features/webui/resources/urls.ts';
export { isPublishedWebUIAsset } from '../../src/features/webuiExtensionsV2/packagePaths.ts';
