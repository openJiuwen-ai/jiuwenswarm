import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';

const MENU_GAP = 8;
const VIEWPORT_MARGIN = 8;

export interface AnchoredMenuProps {
  /** The trigger element. Clicks on it are left to the trigger's own handler. */
  anchorRef: RefObject<HTMLElement | null>;
  onClose: () => void;
  className?: string;
  style?: CSSProperties;
  testId?: string;
  children: ReactNode;
}

/**
 * A menu that opens to the right of its trigger.
 *
 * It renders into `document.body` with fixed positioning, so an ancestor that clips its overflow
 * (such as the scrolling navigation rail) cannot cut it off. Outside clicks and Escape close it.
 */
export function AnchoredMenu({ anchorRef, onClose, className, style, testId, children }: AnchoredMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);

  useLayoutEffect(() => {
    const place = () => {
      const anchor = anchorRef.current;
      const menu = menuRef.current;
      if (!anchor || !menu) return;
      const rect = anchor.getBoundingClientRect();
      const maxTop = Math.max(VIEWPORT_MARGIN, window.innerHeight - menu.offsetHeight - VIEWPORT_MARGIN);
      const maxLeft = Math.max(VIEWPORT_MARGIN, window.innerWidth - menu.offsetWidth - VIEWPORT_MARGIN);
      setPosition({
        top: Math.min(Math.max(rect.top, VIEWPORT_MARGIN), maxTop),
        left: Math.min(Math.max(rect.right + MENU_GAP, VIEWPORT_MARGIN), maxLeft),
      });
    };
    place();
    const observer = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(place) : null;
    observer?.observe(menuRef.current!);
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [anchorRef]);

  useEffect(() => {
    const getItems = () =>
      Array.from(
        menuRef.current?.querySelectorAll<HTMLElement>(
          '[role="menuitem"]:not([disabled]):not([aria-disabled="true"]), button:not([disabled]):not([aria-disabled="true"])',
        ) ?? [],
      );
    const onMouseDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (menuRef.current?.contains(target) || anchorRef.current?.contains(target)) return;
      onClose();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
        anchorRef.current?.focus();
        return;
      }
      if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
      const items = getItems();
      if (items.length === 0) return;
      const active = document.activeElement as HTMLElement | null;
      const inMenu = active && menuRef.current?.contains(active);
      if (!inMenu && active !== anchorRef.current) return;
      event.preventDefault();
      const current = inMenu ? items.indexOf(active) : -1;
      let next = 0;
      if (event.key === 'ArrowDown') next = (current + 1) % items.length;
      else if (event.key === 'ArrowUp') next = current <= 0 ? items.length - 1 : current - 1;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = items.length - 1;
      items[next]?.focus();
    };
    document.addEventListener('mousedown', onMouseDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onMouseDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [anchorRef, onClose]);

  return createPortal(
    <div
      ref={menuRef}
      role="menu"
      tabIndex={-1}
      className={className}
      data-testid={testId}
      style={{
        ...style,
        position: 'fixed',
        top: position?.top ?? 0,
        left: position?.left ?? 0,
        visibility: position ? 'visible' : 'hidden',
      }}
    >
      {children}
    </div>,
    document.body,
  );
}
