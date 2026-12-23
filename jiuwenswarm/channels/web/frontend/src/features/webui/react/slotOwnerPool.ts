/**
 * Reference-counted shared mount pool per WebUIRuntime.
 * Consumers with identical slot identity and ready semantics share a single mount handle;
 * consumers with differing ready options or exclusive callbacks mount independently.
 */

import type { WebUISlotScope } from '../catalog/types.ts';
import type { WebUIMountHandle, WebUIMountOptions, WebUIRuntime } from '../runtime/types.ts';

export interface SlotOwnerKey {
  readonly slotId: string;
  readonly scope: WebUISlotScope;
  readonly sessionId: string;
  readonly instanceKey?: string;
  readonly packageId?: string;
}

interface PoolEntry {
  readonly baseKey: string;
  readonly handle: WebUIMountHandle;
  consumers: number;
}

const runtimePools = new WeakMap<WebUIRuntime, Map<string, PoolEntry>>();

function canonicalizeValue(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(canonicalizeValue);
  }
  if (value !== null && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    const sorted: Record<string, unknown> = {};
    for (const key of Object.keys(record).sort()) {
      const entry = record[key];
      if (entry !== undefined) {
        sorted[key] = canonicalizeValue(entry);
      }
    }
    return sorted;
  }
  return value;
}

export function serializeSlotMountOptions(options?: WebUIMountOptions): string {
  const notifyReady = options?.notifyReady !== false;
  const readyOnce = options?.readyOnce === true;
  const readyPayload = options?.readyPayload !== undefined
    ? canonicalizeValue(options.readyPayload)
    : null;
  return JSON.stringify([notifyReady, readyOnce, readyPayload]);
}

function buildBaseKey(key: SlotOwnerKey): string {
  return JSON.stringify([
    key.slotId,
    key.scope,
    key.sessionId,
    key.instanceKey ?? null,
    key.packageId ?? null,
  ]);
}

function isExclusiveMount(options?: WebUIMountOptions): boolean {
  return typeof options?.onReadyStart === 'function' || typeof options?.onReadySettled === 'function';
}

function isDevEnvironment(): boolean {
  try {
    return typeof import.meta !== 'undefined'
      && Boolean((import.meta as { env?: { DEV?: boolean } }).env?.DEV);
  } catch {
    return false;
  }
}

function getRuntimePool(runtime: WebUIRuntime): Map<string, PoolEntry> {
  let pool = runtimePools.get(runtime);
  if (!pool) {
    pool = new Map<string, PoolEntry>();
    runtimePools.set(runtime, pool);
  }
  return pool;
}

function createIdempotentRelease(action: () => void): () => void {
  let released = false;
  return () => {
    if (released) return;
    released = true;
    action();
  };
}

function releasePoolEntry(
  pool: Map<string, PoolEntry>,
  poolKey: string,
  expectedHandle: WebUIMountHandle,
): void {
  const current = pool.get(poolKey);
  if (!current || current.handle !== expectedHandle) return;
  current.consumers -= 1;
  if (current.consumers > 0) return;
  pool.delete(poolKey);
  expectedHandle.release();
}

/**
 * Acquire a mount handle for the given slot identity and mount options.
 * When `onReadyStart` or `onReadySettled` is supplied, the mount bypasses the shared pool
 * so callbacks never collide across consumers.
 */
export function acquireSlotOwner(
  runtime: WebUIRuntime,
  key: SlotOwnerKey,
  mountOptions?: WebUIMountOptions,
): { handle: WebUIMountHandle; release(): void } {
  const mergedOptions: WebUIMountOptions = {
    ...mountOptions,
    scope: key.scope,
    ...(key.instanceKey !== undefined ? { instanceKey: key.instanceKey } : {}),
    ...(key.packageId !== undefined ? { packageId: key.packageId } : {}),
  };

  if (isExclusiveMount(mountOptions)) {
    const handle = runtime.mountSlot(key.sessionId, key.slotId, mergedOptions);
    if (mergedOptions.notifyReady !== false) {
      void handle.notifyReady();
    }
    return {
      handle,
      release: createIdempotentRelease(() => handle.release()),
    };
  }

  const pool = getRuntimePool(runtime);
  const baseKey = buildBaseKey(key);
  const poolKey = `${baseKey}:${serializeSlotMountOptions(mergedOptions)}`;
  const existing = pool.get(poolKey);
  if (existing) {
    existing.consumers += 1;
    return {
      handle: existing.handle,
      release: createIdempotentRelease(() => releasePoolEntry(pool, poolKey, existing.handle)),
    };
  }

  if (isDevEnvironment()) {
    for (const [otherKey, entry] of pool) {
      if (otherKey !== poolKey && entry.baseKey === baseKey) {
        console.warn(
          `[WebUI] Slot "${key.slotId}" (${key.scope}) has multiple consumers with different ready options.`,
        );
        break;
      }
    }
  }

  const handle = runtime.mountSlot(key.sessionId, key.slotId, mergedOptions);
  const entry: PoolEntry = { baseKey, handle, consumers: 1 };
  pool.set(poolKey, entry);
  if (mergedOptions.notifyReady !== false) {
    void handle.notifyReady();
  }
  return {
    handle,
    release: createIdempotentRelease(() => releasePoolEntry(pool, poolKey, handle)),
  };
}
