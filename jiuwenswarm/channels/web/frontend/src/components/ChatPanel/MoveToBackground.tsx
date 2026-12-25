import { useEffect, type RefObject } from 'react';
import { useBackgroundTaskStore } from '../../stores/backgroundTaskStore';

export function MoveToBackgroundShortcut({
  sessionId,
  inputRef,
}: {
  sessionId: string;
  inputRef: RefObject<HTMLDivElement | null>;
}) {
  const available = useBackgroundTaskStore(s => s.session_id === sessionId && s.candidates.length > 0);
  const moving = useBackgroundTaskStore(s => s.pending.includes('move_to_background'));
  const control = useBackgroundTaskStore(s => s.control);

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

  return null;
}
