import { useEffect, useState } from 'react';

export function trackLiveTab(report: (active: boolean) => void): () => void {
  let channel: BroadcastChannel | undefined;
  let active = false;
  let priority = 0;
  const publish = (next: boolean) => {
    active = next;
    report(next);
  };
  const claim = () => {
    if (document.hidden) return;
    priority = performance.timeOrigin + performance.now() + Math.random() / 100;
    publish(true);
    channel?.postMessage(priority);
  };
  const release = () => {
    if (active) channel?.postMessage('released');
    publish(false);
  };
  const visibility = () => (document.hidden ? release() : claim());
  const connect = () => {
    if (channel) return;
    try {
      channel = new BroadcastChannel('workswarm:live-tab');
      channel.onmessage = ({ data }) => {
        if (data === 'released' && !active && document.hasFocus()) claim();
        if (!active || typeof data !== 'number') return;
        if (data >= priority) publish(false);
        else channel?.postMessage(priority);
      };
    } catch {
      channel = undefined;
    }
    visibility();
  };
  const disconnect = () => {
    release();
    channel?.close();
    channel = undefined;
  };
  connect();
  window.addEventListener('focus', claim);
  window.addEventListener('pagehide', disconnect);
  window.addEventListener('pageshow', connect);
  document.addEventListener('visibilitychange', visibility);
  return () => {
    window.removeEventListener('focus', claim);
    window.removeEventListener('pagehide', disconnect);
    window.removeEventListener('pageshow', connect);
    document.removeEventListener('visibilitychange', visibility);
    disconnect();
  };
}

export function useLiveTab(enabled: boolean): boolean {
  const [active, setActive] = useState(() => !enabled || !document.hidden);
  useEffect(() => {
    if (enabled) return trackLiveTab(setActive);
  }, [enabled]);
  return !enabled || active;
}
