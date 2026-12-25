import { useLayoutEffect, useRef, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';

export function ToolRevertDrawer({ triggerRef, label, children }: {
  triggerRef: RefObject<HTMLButtonElement>;
  label: string;
  children: ReactNode;
}) {
  const panelRef = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const button = triggerRef.current;
    const panel = panelRef.current;
    if (!button || !panel) return;
    const header = button.closest('.chat-panel-header');
    const toolbar = button.parentElement;
    const margin = 8;
    const reposition = () => {
      const anchor = button.getBoundingClientRect();
      const bounds = header?.getBoundingClientRect();
      const leftEdge = Math.max(0, bounds?.left ?? 0) + margin;
      const rightEdge = Math.min(window.innerWidth, bounds?.right ?? window.innerWidth) - margin;
      const width = Math.max(0, Math.min(380, rightEdge - leftEdge));
      const top = anchor.bottom + margin;
      panel.style.top = `${top}px`;
      panel.style.left = `${Math.max(leftEdge, Math.min(anchor.right, rightEdge) - width)}px`;
      panel.style.width = `${width}px`;
      panel.style.maxHeight = `${Math.max(0, window.innerHeight - top - margin)}px`;
    };
    reposition();
    const observer = new ResizeObserver(reposition);
    if (header) observer.observe(header);
    if (toolbar) observer.observe(toolbar);
    observer.observe(button);
    window.addEventListener('resize', reposition);
    window.addEventListener('scroll', reposition, true);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', reposition);
      window.removeEventListener('scroll', reposition, true);
    };
  }, [triggerRef]);

  return createPortal(
    <aside ref={panelRef} className="tool-revert-drawer" data-testid="tool-revert-drawer" aria-label={label}>
      {children}
    </aside>,
    document.body,
  );
}
