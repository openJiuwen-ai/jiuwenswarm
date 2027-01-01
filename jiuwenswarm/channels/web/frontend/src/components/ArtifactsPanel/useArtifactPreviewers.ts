import { useCallback, useEffect, useState } from 'react';
import { webClient } from '../../services/webClient';
import {
  createArtifactPreviewersCatalogStore,
  fetchArtifactPreviewers,
  type ArtifactPreviewCatalog,
  type ArtifactPreviewerInfo,
  type ArtifactPreviewersSnapshot,
} from './artifactPreviewers';

const catalogStore = createArtifactPreviewersCatalogStore(() => fetchArtifactPreviewers(webClient));

export async function refreshArtifactPreviewersCatalog(): Promise<ArtifactPreviewCatalog> {
  return catalogStore.refresh();
}

export function useArtifactPreviewers(): {
  previewers: ArtifactPreviewerInfo[];
  loadFailed: boolean;
  loaded: boolean;
  refresh: () => Promise<ArtifactPreviewCatalog>;
} {
  const [state, setState] = useState<ArtifactPreviewersSnapshot>(catalogStore.getSnapshot());

  useEffect(() => {
    const unsubscribe = catalogStore.subscribe(setState);
    setState(catalogStore.getSnapshot());
    void catalogStore.refresh();
    const offInstalled = webClient.on('extensions.v2.installed', () => {
      void catalogStore.refresh();
    });
    const offState = webClient.onStateChange((connectionState) => {
      if (connectionState === 'ready') {
        void catalogStore.refresh();
      }
    });
    return () => {
      unsubscribe();
      offInstalled();
      offState();
    };
  }, []);

  const refresh = useCallback(() => catalogStore.refresh(), []);
  return {
    previewers: state.catalog.previewers,
    loadFailed: state.loadFailed,
    loaded: state.loaded,
    refresh,
  };
}
