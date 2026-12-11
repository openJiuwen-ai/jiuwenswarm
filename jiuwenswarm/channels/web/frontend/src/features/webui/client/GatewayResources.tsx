import { useEffect, useState, useSyncExternalStore, type ImgHTMLAttributes, type VideoHTMLAttributes, type IframeHTMLAttributes } from 'react';
import { isPluginResourceURL, resolvePluginResourceURL } from '../resources/urls.ts';
import { fetchSessionFile, isRemoteSessionFile } from '../../../services/sessionFile';
import { downloadBlob } from '../../../utils/desktopSave';
import { browserClientCapabilities as host } from './browserClient.ts';
import { isPublishedWebUIAsset } from '../../webuiExtensionsV2/packagePaths.ts';

export function needsGatewayResource(url: string, sessionKey?: string | null): boolean {
  if (isRemoteSessionFile(sessionKey, url)) return true;
  if (isPublishedWebUIAsset(url)) return false;
  return isPluginResourceURL(url, host.getGatewayUrl())
    || ((host.hasHTTPBindings() || host.isUnavailable()) && host.isGateway(url));
}

/** Retain each Blob for its URL and component lifetime; authenticated requests also track credential changes. */
export function useGatewayResourceState(url?: string, sessionKey?: string | null): { url?: string; pending: boolean } {
  url = url ? resolvePluginResourceURL(url) : undefined;
  const published = Boolean(url && typeof window !== 'undefined'
    && (isPublishedWebUIAsset(url) || isPluginResourceURL(url, host.getGatewayUrl())));
  const remote = Boolean(url && isRemoteSessionFile(sessionKey, url));
  const getRevision = () => remote ? `session:${sessionKey}` : published ? `file:${url}` : `request:${host.getEpoch()}:${host.isChanging()}`;
  const revision = useSyncExternalStore(
    (listener) => host.subscribe(() => listener()),
    getRevision,
    getRevision,
  );
  const bound = Boolean(url && typeof window !== 'undefined' && needsGatewayResource(url, sessionKey));
  const [resource, setResource] = useState<{ url: string; revision: string; objectUrl?: string } | null>(null);
  useEffect(() => {
    if (!url || !bound || (!remote && !published && host.isChanging())) return;
    const controller = new AbortController();
    let objectUrl: string | undefined;
    let active = true;
    void fetchSessionFile(sessionKey, url, { signal: controller.signal }).then(async (response) => {
      if (!response.ok) throw new Error('RESOURCE_UNAVAILABLE');
      const blob = await response.blob();
      if (!active) return;
      objectUrl = URL.createObjectURL(blob);
      setResource({ url, revision, objectUrl });
    }).catch(() => { if (active) setResource({ url, revision }); });
    return () => { active = false; controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [url, bound, published, remote, revision, sessionKey]);
  if (!bound) return { url, pending: false };
  const current = resource && resource.url === url && resource.revision === revision ? resource : null;
  return { url: current?.objectUrl, pending: current === null };
}

export function useGatewayResource(url?: string, sessionKey?: string | null): string | undefined {
  return useGatewayResourceState(url, sessionKey).url;
}

export function GatewayImage({ sessionKey, ...props }: ImgHTMLAttributes<HTMLImageElement> & { sessionKey?: string | null }) {
  const resource = useGatewayResourceState(props.src, sessionKey);
  return resource.pending ? null : <img data-testid="webui-resource-image" {...props} src={resource.url} />;
}
export function GatewayVideo({ sessionKey, ...props }: VideoHTMLAttributes<HTMLVideoElement> & { sessionKey?: string | null }) {
  const src = useGatewayResource(props.src, sessionKey);
  return <video data-testid="webui-resource-video" {...props} src={src} />;
}
export function GatewayFrame({ sessionKey, ...props }: IframeHTMLAttributes<HTMLIFrameElement> & { sessionKey?: string | null }) {
  const src = useGatewayResource(props.src, sessionKey);
  return <iframe data-testid="webui-resource-frame" {...props} src={src} />;
}

export async function downloadGatewayResource(url: string, filename: string, sessionKey?: string | null): Promise<void> {
  const response = await fetchSessionFile(sessionKey, resolvePluginResourceURL(url));
  if (!response.ok) throw new Error('RESOURCE_UNAVAILABLE');
  downloadBlob(await response.blob(), filename);
}
