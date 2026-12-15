import type { WsEvent } from '../types/websocket';

/** Transport cursors only; accepted inputs are never retried on reconnect. */
export class RuntimeResume {
  private sessions = new Map<string, { instance: string; after: number; seen: Set<number> }>();
  /** Worker cursor of the last authoritative session snapshot per session. */
  private snapshots = new Map<string, { instance: string; cursor: number }>();

  observe(event: WsEvent): boolean {
    const sessionId = event.payload.session_id;
    const marker = event.payload.runtime_event as Record<string, unknown> | undefined;
    if (
      typeof sessionId !== 'string' ||
      !marker ||
      typeof marker.worker_instance !== 'string' ||
      typeof marker.sequence !== 'number'
    )
      return true;
    let cursor = this.sessions.get(sessionId);
    if (!cursor || cursor.instance !== marker.worker_instance) {
      cursor = { instance: marker.worker_instance, after: 0, seen: new Set() };
      this.sessions.set(sessionId, cursor);
    }
    if (cursor.seen.has(marker.sequence)) return false;
    cursor.seen.add(marker.sequence);
    cursor.after = Math.max(cursor.after, marker.sequence);
    if (cursor.seen.size > 4096) cursor.seen.delete(cursor.seen.values().next().value!);
    this.sessions.delete(sessionId);
    this.sessions.set(sessionId, cursor);
    while (this.sessions.size > 256) this.sessions.delete(this.sessions.keys().next().value!);
    return true;
  }

  /**
   * Remember the journal cursor a metadata snapshot already projected.
   *
   * The snapshot is computed from the live dispatch records and is delivered
   * before the journal replay that follows it, so a replayed frame at or below
   * this cursor only describes a state the snapshot has already replaced.
   */
  adoptSnapshot(sessionId: string, instance: unknown, cursor: unknown): void {
    const sid = typeof sessionId === 'string' ? sessionId.trim() : '';
    if (!sid || typeof instance !== 'string' || !instance) return;
    if (typeof cursor !== 'number' || !Number.isSafeInteger(cursor) || cursor < 0) return;
    const known = this.snapshots.get(sid);
    // A new worker starts its own journal; its sequences are not comparable.
    const next = known && known.instance === instance ? Math.max(known.cursor, cursor) : cursor;
    this.snapshots.delete(sid);
    this.snapshots.set(sid, { instance, cursor: next });
    while (this.snapshots.size > 256) this.snapshots.delete(this.snapshots.keys().next().value!);
  }

  /** True when a replayed journal frame is already reflected in a snapshot. */
  superseded(sessionId: string, marker: unknown): boolean {
    const sid = typeof sessionId === 'string' ? sessionId.trim() : '';
    if (!sid) return false;
    const snapshot = this.snapshots.get(sid);
    if (!snapshot || !marker || typeof marker !== 'object') return false;
    const replayed = marker as Record<string, unknown>;
    return replayed.worker_instance === snapshot.instance &&
      typeof replayed.sequence === 'number' &&
      replayed.sequence <= snapshot.cursor;
  }

  queries(): Array<{ session_id: string; runtime_resume: { worker_instance: string; after: number } }> {
    return Array.from(this.sessions, ([session_id, cursor]) => ({
      session_id,
      runtime_resume: { worker_instance: cursor.instance, after: cursor.after },
    }));
  }

  clear(): void {
    this.sessions.clear();
    this.snapshots.clear();
  }
}
