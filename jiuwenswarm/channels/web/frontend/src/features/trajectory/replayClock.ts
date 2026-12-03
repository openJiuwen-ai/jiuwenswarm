/**
 * Pure replay clock: playhead advance, idle skipping and seeking.
 *
 * Time is injected as `deltaWallMs`, so callers and tests never need a real timer.
 */

import type { ReplayBusyRange } from './replayTimeline';

export const REPLAY_SPEEDS = [1, 2, 5, 10] as const;
export type ReplaySpeed = (typeof REPLAY_SPEEDS)[number];

/** A gap longer than this is skipped when idle skipping is on. */
export const REPLAY_IDLE_SKIP_THRESHOLD_MS = 5000;

export interface ReplayClockState {
  playheadMs: number;
  playing: boolean;
  speed: ReplaySpeed;
  skipIdle: boolean;
  /** True while the playhead stays pinned to the live streaming tail of an active session. */
  followLive?: boolean;
}

export interface ReplayClockTimeline {
  totalMs: number;
  busyRanges: readonly ReplayBusyRange[];
}

export const INITIAL_REPLAY_CLOCK: ReplayClockState = {
  playheadMs: 0,
  playing: false,
  speed: 1,
  skipIdle: false,
  followLive: false,
};

export function normalizeReplaySpeed(speed: number): ReplaySpeed {
  return (REPLAY_SPEEDS as readonly number[]).includes(speed) ? (speed as ReplaySpeed) : 1;
}

function clamp(value: number, totalMs: number): number {
  if (Number.isNaN(value)) return 0;
  return Math.min(Math.max(value, 0), Math.max(0, totalMs));
}

/** The idle gap the playhead sits in (busy ranges are half-open), or `null` inside busy time. */
function gapAround(
  playheadMs: number,
  timeline: ReplayClockTimeline,
): { startMs: number; endMs: number } | null {
  let previousEnd = 0;
  for (const range of timeline.busyRanges) {
    if (playheadMs < range.startMs) {
      return { startMs: previousEnd, endMs: Math.min(range.startMs, timeline.totalMs) };
    }
    if (playheadMs < range.endMs) return null;
    previousEnd = Math.max(previousEnd, range.endMs);
  }
  return playheadMs < timeline.totalMs ? { startMs: previousEnd, endMs: timeline.totalMs } : null;
}

/** All idle gaps longer than `REPLAY_IDLE_SKIP_THRESHOLD_MS`, for rendering on the scrubber. */
export function skippableIdleGaps(timeline: ReplayClockTimeline): ReplayBusyRange[] {
  if (timeline.totalMs <= 0) return [];
  const gaps: ReplayBusyRange[] = [];
  let cursor = 0;
  for (const range of timeline.busyRanges) {
    if (range.startMs - cursor > REPLAY_IDLE_SKIP_THRESHOLD_MS) {
      gaps.push({ startMs: cursor, endMs: Math.min(range.startMs, timeline.totalMs) });
    }
    cursor = Math.max(cursor, range.endMs);
  }
  if (timeline.totalMs - cursor > REPLAY_IDLE_SKIP_THRESHOLD_MS) {
    gaps.push({ startMs: cursor, endMs: timeline.totalMs });
  }
  return gaps;
}

/** The next busy-range edge after the playhead, or `totalMs`; always greater than the playhead. */
function nextBoundary(playheadMs: number, timeline: ReplayClockTimeline): number {
  for (const range of timeline.busyRanges) {
    if (range.startMs > playheadMs) return Math.min(range.startMs, timeline.totalMs);
    if (range.endMs > playheadMs) return Math.min(range.endMs, timeline.totalMs);
  }
  return timeline.totalMs;
}

/**
 * Advance the playhead by `deltaWallMs * speed`. With idle skipping on, a gap longer than
 * `REPLAY_IDLE_SKIP_THRESHOLD_MS` is crossed at no cost. Reaching the end pauses playback.
 * A paused clock and a negative delta leave the state unchanged.
 */
export function advancePlayhead(
  state: ReplayClockState,
  deltaWallMs: number,
  timeline: ReplayClockTimeline,
): ReplayClockState {
  if (!state.playing) return state;
  let budget = Math.max(0, Number.isFinite(deltaWallMs) ? deltaWallMs : 0) * state.speed;
  let playhead = clamp(state.playheadMs, timeline.totalMs);
  while (budget > 0 && playhead < timeline.totalMs) {
    const gap = state.skipIdle ? gapAround(playhead, timeline) : null;
    if (gap !== null && gap.endMs - gap.startMs > REPLAY_IDLE_SKIP_THRESHOLD_MS) {
      playhead = gap.endMs;
      continue;
    }
    const boundary = state.skipIdle ? nextBoundary(playhead, timeline) : timeline.totalMs;
    const step = Math.min(budget, boundary - playhead);
    playhead += step;
    budget -= step;
  }
  const reachedEnd = playhead >= timeline.totalMs;
  return { ...state, playheadMs: playhead, playing: reachedEnd ? false : state.playing };
}

/** Move the playhead for a drag on the progress bar; play or pause state is kept and live follow releases. */
export function seekPlayhead(state: ReplayClockState, targetMs: number, totalMs: number): ReplayClockState {
  return { ...state, playheadMs: clamp(targetMs, totalMs), followLive: false };
}

/** Start playback, restarting from zero when the playhead already sits at the end. */
export function playReplay(state: ReplayClockState, totalMs: number): ReplayClockState {
  if (totalMs <= 0) return { ...state, playing: false, followLive: false };
  return {
    ...state,
    playing: true,
    followLive: false,
    playheadMs: state.playheadMs >= totalMs ? 0 : state.playheadMs,
  };
}

export function pauseReplay(state: ReplayClockState): ReplayClockState {
  return state.playing ? { ...state, playing: false } : state;
}

/** Pin the playhead to the live tail of an actively streaming session. */
export function enableLiveFollow(state: ReplayClockState, totalMs: number): ReplayClockState {
  return {
    ...state,
    playing: false,
    followLive: true,
    playheadMs: Math.max(0, Number.isFinite(totalMs) ? totalMs : 0),
  };
}

export function disableLiveFollow(state: ReplayClockState): ReplayClockState {
  return state.followLive ? { ...state, followLive: false } : state;
}

/**
 * Synchronize playhead whenever live trajectory `totalMs` grows/shrinks or the session finishes.
 * - While `followLive && live`: keeps playhead pinned to the latest `totalMs`.
 * - When `followLive` and `live` flips false (run completed): snaps once to final `totalMs` and releases follow.
 * - Otherwise: clamps playhead if retention shrank `totalMs`.
 */
export function syncLivePlayhead(
  state: ReplayClockState,
  totalMs: number,
  live: boolean,
): ReplayClockState {
  const safeTotal = Math.max(0, Number.isFinite(totalMs) ? totalMs : 0);
  if (state.followLive) {
    if (live) {
      if (state.playheadMs === safeTotal && !state.playing) return state;
      return { ...state, playheadMs: safeTotal, playing: false, followLive: true };
    }
    return { ...state, playheadMs: safeTotal, playing: false, followLive: false };
  }
  return state.playheadMs > safeTotal ? { ...state, playheadMs: safeTotal } : state;
}

export function setReplaySpeed(state: ReplayClockState, speed: number): ReplayClockState {
  return { ...state, speed: normalizeReplaySpeed(speed) };
}

export function setReplaySkipIdle(state: ReplayClockState, skipIdle: boolean): ReplayClockState {
  return { ...state, skipIdle };
}
