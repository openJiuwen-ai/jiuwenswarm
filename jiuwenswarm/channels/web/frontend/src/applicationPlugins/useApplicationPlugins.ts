import { useCallback, useEffect, useState } from 'react';

import { fetchApplicationPlugins } from './manifest';
import type { ApplicationPluginContribution } from './types';

export interface ApplicationPluginsState {
  plugins: ApplicationPluginContribution[];
  loading: boolean;
  error: string;
  refresh: () => Promise<void>;
}

function isUnauthorized(error: unknown): boolean {
  return (error as { status?: number } | null)?.status === 401;
}

function isAbort(error: unknown): boolean {
  return (error as { name?: string } | null)?.name === 'AbortError';
}

export function useApplicationPlugins(
  isGatewayConnected: boolean,
  requestContextReady: boolean,
): ApplicationPluginsState {
  const [plugins, setPlugins] = useState<ApplicationPluginContribution[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    if (!isGatewayConnected || !requestContextReady) return;
    setLoading(true);
    setError('');
    try {
      setPlugins(await fetchApplicationPlugins());
    } catch (refreshError) {
      if (isUnauthorized(refreshError) || isAbort(refreshError)) return;
      console.warn('Application plugin discovery failed:', refreshError);
      setError(refreshError instanceof Error ? refreshError.message : 'Application plugin discovery failed');
    } finally {
      setLoading(false);
    }
  }, [isGatewayConnected, requestContextReady]);

  useEffect(() => {
    if (!isGatewayConnected) {
      setPlugins([]);
      setLoading(false);
      setError('');
      return;
    }
    // Requests sent before the client request context is armed are rejected by
    // authenticating extensions, so wait instead of recording a false failure.
    if (!requestContextReady) return;
    const controller = new AbortController();
    setLoading(true);
    setError('');
    void fetchApplicationPlugins(controller.signal)
      .then(nextPlugins => {
        if (controller.signal.aborted) return;
        setPlugins(nextPlugins);
        setError('');
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || isAbort(error)) return;
        // A 401 means this browser has not signed in yet: the entry view belongs
        // to the authenticating extension, so this is not a discovery failure.
        if (isUnauthorized(error)) {
          setError('');
          return;
        }
        console.warn('Application plugin discovery failed:', error);
        setError(error instanceof Error ? error.message : 'Application plugin discovery failed');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [isGatewayConnected, requestContextReady]);

  return { plugins, loading, error, refresh };
}
