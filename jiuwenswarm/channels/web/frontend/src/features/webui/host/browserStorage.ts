import { isJSONData } from '../protocol/utils.ts';

export function validStorageKey(key: unknown): key is string {
  return typeof key === 'string' && key.trim().length > 0 && new TextEncoder().encode(key).length <= 128;
}

export class StorageValueError extends Error {
  constructor(readonly code: 'SCHEMA_ERROR' | 'VALUE_TOO_LARGE') { super(code); }
}

export function validStorageValue(value: unknown): boolean {
  return isJSONData(value, 0, 8);
}

export function encodeStorageValue(value: unknown): string {
  if (!validStorageValue(value)) throw new StorageValueError('SCHEMA_ERROR');
  const json = JSON.stringify(value);
  if (new TextEncoder().encode(json).length > 64 * 1024) throw new StorageValueError('VALUE_TOO_LARGE');
  return json;
}
