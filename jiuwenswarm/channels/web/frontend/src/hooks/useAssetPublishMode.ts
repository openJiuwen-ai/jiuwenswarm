import { useEffect, useState } from 'react';
import { isEnterprise } from '../edition';
import { assetPublishApi, type PublishAuthMode } from '../services/assetPublishApi';
import { webClient } from '../services/webClient';

export function useAssetPublishMode() {
  const enterprise = isEnterprise();
  const [mode, setMode] = useState<PublishAuthMode | null | undefined>(enterprise ? null : 'gitcode');

  useEffect(() => {
    if (!enterprise) return;
    let current = true;
    let generation = 0;
    const resolve = () => {
      const version = ++generation;
      void assetPublishApi.authMode().then(
        ({ auth_mode: next }) => {
          if (current && version === generation) {
            setMode(next === 'keycloak' || next === 'gitcode' ? next : undefined);
          }
        },
        (error: { code?: string }) => {
          if (current && version === generation) {
            setMode(error?.code === 'METHOD_NOT_FOUND' ? 'gitcode' : undefined);
          }
        },
      );
    };
    const unsubscribe = webClient.onStateChange((state) => {
      if (state === 'ready') resolve();
    });
    if (webClient.getState() === 'ready') resolve();
    return () => {
      current = false;
      unsubscribe();
    };
  }, [enterprise]);

  return mode;
}
