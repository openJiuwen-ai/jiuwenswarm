import { useCallback, useEffect, useState } from 'react';
import { webClient } from '../../services/webClient';
import {
  fetchArtifactPreviewers,
  type ArtifactPreviewCatalog,
  type ArtifactPreviewerInfo,
} from './artifactPreviewers';

let cachedCatalog: ArtifactPreviewCatalog = { revision: '', previewers: [], errors: {} };
let inFlightFetch: Promise<ArtifactPreviewCatalog> | null = null;
const listeners = new Set<(catalog: ArtifactPreviewCatalog) => void>();

function notifyListeners(catalog: ArtifactPreviewCatalog) {
  cachedCatalog = catalog;
  for (const listener of listeners) {
    listener(catalog);
  }
}

export async function refreshArtifactPreviewersCatalog(): Promise<ArtifactPreviewCatalog> {
  if (inFlightFetch) return inFlightFetch;
  inFlightFetch = fetchArtifactPreviewers(webClient)
    .then((catalog) => {
      notifyListeners(catalog);
      return catalog;
    })
    .finally(() => {
      inFlightFetch = null;
    });
  return inFlightFetch;
}

export function useArtifactPreviewers(): {
  previewers: ArtifactPreviewerInfo[];
  refresh: () => Promise<ArtifactPreviewCatalog>;
} {
  const [catalog, setCatalog] = useState<ArtifactPreviewCatalog>(cachedCatalog);

  useEffect(() => {
    listeners.add(setCatalog);
    void refreshArtifactPreviewersCatalog();
    const offInstalled = webClient.on('extensions.v2.installed', () => {
      void refreshArtifactPreviewersCatalog();
    });
    const offState = webClient.onStateChange((state) => {
      if (state === 'ready') {
        void refreshArtifactPreviewersCatalog();
      }
    });
    return () => {
      listeners.delete(setCatalog);
      offInstalled();
      offState();
    };
  }, []);

  const refresh = useCallback(() => refreshArtifactPreviewersCatalog(), []);
  return { previewers: catalog.previewers, refresh };
}
