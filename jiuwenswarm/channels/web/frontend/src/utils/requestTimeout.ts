const DEFAULT_TIMEOUT_MS = 60_000;
const MAX_TIMEOUT_SECONDS = 2_147_483; // Browser timers use signed 32-bit milliseconds.

/** Read the User Web setting injected by the static server at page load. */
export function getDefaultRequestTimeoutMs(): number {
  const raw = typeof window === 'undefined' ? '' : window.__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS__?.trim();
  if (!raw || !/^[0-9]{1,7}$/.test(raw)) return DEFAULT_TIMEOUT_MS;
  const seconds = Number(raw);
  return seconds > 0 && seconds <= MAX_TIMEOUT_SECONDS ? seconds * 1000 : DEFAULT_TIMEOUT_MS;
}
