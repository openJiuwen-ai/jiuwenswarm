export type HeartbeatIntervalValidationError = 'required' | 'invalid' | 'min';

export function minHeartbeatIntervalMinutes(minIntervalSeconds: number): number {
  return Math.max(1, Math.ceil(minIntervalSeconds / 60));
}

export function heartbeatIntervalSecondsToMinutesText(intervalSeconds: number): string {
  const minutes = Number.isFinite(intervalSeconds) ? Math.max(0, Math.round(intervalSeconds / 60)) : 0;
  return String(minutes);
}

// Raw drafts are kept as typed. Leading/trailing whitespace from pasted values
// is ignored, but only strings made purely of digits and fitting safely into
// seconds are accepted, so decimals/units/commas are rejected instead of being
// stripped and silently concatenated into a different interval.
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
  if (text.trim() === '') return 'required';
  const minutes = parseHeartbeatIntervalMinutesText(text);
  if (minutes === null) return 'invalid';
  if (minutes < minHeartbeatIntervalMinutes(minIntervalSeconds)) return 'min';
  return null;
}
