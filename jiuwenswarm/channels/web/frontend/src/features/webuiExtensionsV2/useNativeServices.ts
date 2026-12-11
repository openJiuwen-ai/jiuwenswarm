import { useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import { nativeConnections } from '../../services/webClient';
import { entityServiceId } from '../../services/serviceIdentity';
import { useWebUIExtensionContext } from './WebUIExtensionRoot';
import type { ConversationSourceRef, Locale, SourceAppearance } from './extensionSdkTypes';

/** Built-in source of conversations that run on this host without an extension service. */
const localSource: ConversationSourceRef = Object.freeze({ packageId: 'workswarm.builtin', sourceId: 'local' });

export function useNativeServices() {
  return useSyncExternalStore(nativeConnections.subscribe, nativeConnections.getSnapshot);
}


export function useNativeSourceAppearance() {
  const { i18n } = useTranslation();
  const brand = useWebUIExtensionContext()?.brand;
  const { services } = useNativeServices();
  const locale: Locale = i18n.language.startsWith('zh') ? 'zh' : 'en';
  const forService = (serviceId: string | undefined): SourceAppearance | undefined => {
    const service = services.find((item) => item.id === serviceId);
    const source = service ? { packageId: service.packageId, sourceId: service.id } : localSource;
    return brand?.sourceAppearance?.find((item) => item.source.packageId === source.packageId
      && item.source.sourceId === source.sourceId);
  };
  return {
    locale,
    forService,
    forEntity: (key: string | null | undefined) => forService(entityServiceId(key)),
  };
}
