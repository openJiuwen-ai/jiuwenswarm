import { createContext } from 'react';
import type { MediaSurfaceHostPolicy, MediaSurfacePicture } from '../renderer/adapters/webuiMediaSurface/hostPolicy.ts';
import type { RegisteredView } from '../../webuiExtensionsV2/webuiRegistry.ts';

export interface WorkspaceLookWatch {
  readonly background: ReturnType<typeof createBackgroundWatch>;
  viewSettled(view: RegisteredView): void;
}

export const WorkspaceLookContext = createContext<WorkspaceLookWatch | null>(null);

/** The single slot mounts only its selected media. A replacement owns a new report, even for the same instance. */
export function createBackgroundWatch() {
  let current: { instanceKey: string; picture: MediaSurfacePicture } | null = null;
  const listeners = new Set<() => void>();
  const notify = () => listeners.forEach((listener) => listener());
  const mount: NonNullable<MediaSurfaceHostPolicy['onPicture']> = (instanceKey) => {
    let report = { instanceKey, picture: 'loading' as MediaSurfacePicture };
    current = report;
    notify();
    return (picture) => {
      if (current !== report || report.picture === picture) return;
      if (picture === null) current = null;
      else current = report = { instanceKey, picture };
      notify();
    };
  };
  return {
    mount,
    getSnapshot: () => current,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  };
}
