import type { AudioHTMLAttributes, ImgHTMLAttributes, VideoHTMLAttributes } from 'react';
import { useUserPlaneResourceGate } from '../../webui/client/GatewayResources';

/** Designer previews point straight at /file-api; gate them behind the user-plane handshake. */

export function DesignerUserPlaneImage({ src, ...rest }: ImgHTMLAttributes<HTMLImageElement>) {
  const gate = useUserPlaneResourceGate(typeof src === 'string' ? src : undefined);
  if (gate.pending || !gate.src) return null;
  return <img {...rest} src={gate.src} />;
}

export function DesignerUserPlaneVideo({ src, ...rest }: VideoHTMLAttributes<HTMLVideoElement>) {
  const gate = useUserPlaneResourceGate(typeof src === 'string' ? src : undefined);
  if (gate.pending || !gate.src) return null;
  return <video {...rest} src={gate.src} />;
}

export function DesignerUserPlaneAudio({ src, ...rest }: AudioHTMLAttributes<HTMLAudioElement>) {
  const gate = useUserPlaneResourceGate(typeof src === 'string' ? src : undefined);
  if (gate.pending || !gate.src) return null;
  return <audio {...rest} src={gate.src} />;
}
