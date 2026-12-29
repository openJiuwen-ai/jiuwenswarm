export type HeartbeatIntervalValidationError = 'required' | 'min';

export function minHeartbeatIntervalMinutes(minIntervalSeconds: number): number {
  return Math.max(1, Math.ceil(minIntervalSeconds / 60));
}

export function heartbeatIntervalSecondsToMinutesText(intervalSeconds: number): string {
  const minutes = Number.isFinite(intervalSeconds) ? Math.max(0, Math.round(intervalSeconds / 60)) : 0;
  return String(minutes);
}

// Strip non-digits and leading zeros without converting through Number so very long
// drafts cannot turn into Infinity; "000" stays "0" while "0015" becomes "15".
export function normalizeHeartbeatIntervalMinutesInput(raw: string): string {
  const digitsOnly = raw.replace(/\D/g, '');
  if (!digitsOnly) return '';
  return digitsOnly.replace(/^0+(?=\d)/, '');
}

export function parseHeartbeatIntervalMinutesText(text: string): number | null {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const minutes = Number(trimmed);
  if (!Number.isSafeInteger(minutes) || !Number.isSafeInteger(minutes * 60)) return null;
  return minutes;
}

export function validateHeartbeatIntervalMinutesText(
  text: string,
  minIntervalSeconds: number,
): HeartbeatIntervalValidationError | null {
  const minutes = parseHeartbeatIntervalMinutesText(text);
  if (minutes === null) return 'required';
  if (minutes < minHeartbeatIntervalMinutes(minIntervalSeconds)) return 'min';
  return null;
}
