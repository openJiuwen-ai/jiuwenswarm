import { useEffect, useState, type RefObject } from 'react';
import { useTranslation } from 'react-i18next';
import { useBackgroundTaskStore } from '../../stores/backgroundTaskStore';

export function MoveToBackgroundShortcut({
  sessionId,
  inputRef,
}: {
  sessionId: string;
  inputRef: RefObject<HTMLDivElement | null>;
}) {
  const { t } = useTranslation();
  const candidates = useBackgroundTaskStore(s => s.session_id === sessionId ? s.candidates : undefined);
  const latest = candidates?.[candidates.length - 1];
  const available = !!latest;
  const moving = useBackgroundTaskStore(s => s.pending.includes('move_to_background'));
  const control = useBackgroundTaskStore(s => s.control);
  const [reachedAt, setReachedAt] = useState(0);

  // The first due hint covers all eligible commands in the current turn.
  const hintAt = candidates?.reduce((earliest, candidate) => {
    const delay = candidate.background_hint_after_ms;
    if (candidate.turn_id !== latest?.turn_id || delay == null || delay <= 0) return earliest;
    const remaining = delay - (candidate.elapsed_ms ?? 0);
    return Math.min(earliest, candidate.observedAt + remaining);
  }, Infinity) ?? Infinity;
  const showHint = available && !moving && Math.max(reachedAt, latest.observedAt) >= hintAt;

  useEffect(() => {
    if (!Number.isFinite(hintAt) || moving || showHint) return;
    const timer = window.setTimeout(() => setReachedAt(hintAt), Math.ceil(hintAt - performance.now()));
    return () => window.clearTimeout(timer);
  }, [moving, showHint, hintAt]);

  useEffect(() => {
    if (!available) return;
    function onKeyDown(event: KeyboardEvent) {
      if (!event.ctrlKey || event.altKey || event.shiftKey || event.metaKey || event.isComposing ||
          event.defaultPrevented || event.key.toLowerCase() !== 'b') return;
      const target = event.target;
      if (target instanceof Element && target !== document.body) {
        if (!inputRef.current?.closest('.chat-input-container')?.contains(target)) return;
        if (target.closest('input, textarea, [role="dialog"]')) return;
      }
      event.preventDefault();
      if (!event.repeat && !moving) void control('move_to_background');
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [available, moving, control, inputRef]);

  if (!showHint) return null;

  return (
    <div className="px-4 pb-2 text-xs text-text-muted" role="status" data-testid="chat-panel-move-to-background-hint">
      {t('backgroundTasks.moveHint')}
    </div>
  );
}
