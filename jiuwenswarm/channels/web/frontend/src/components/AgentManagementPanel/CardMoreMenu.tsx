import { useEffect, useRef, useState, type ReactNode } from 'react';
import MoreIcon from '../../assets/work-mode/more-rimless.svg?react';

type CardMoreMenuProps = {
  /** 触发器的可读名称（title / aria-label） */
  label: string;
  triggerTestId: string;
  menuTestId: string;
  children: ReactNode;
};

/**
 * 卡片「⋯」管理菜单：悬停显形 + 受控点击打开双通道。
 * 点击/触屏切换 open（aria-expanded 同步），外点与 Esc 收起；data-open 让
 * 动作区在打开期间保持可见，键盘显形走 :focus-visible（无鼠标点击滞留）。
 */
export function CardMoreMenu({ label, triggerTestId, menuTestId, children }: CardMoreMenuProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => document.removeEventListener('pointerdown', onPointerDown);
  }, [open]);

  return (
    <div
      className="page-card-actions-hover"
      data-open={open ? 'true' : undefined}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        // Esc 收起菜单并把焦点交还触发器
        if (e.key === 'Escape') {
          setOpen(false);
          triggerRef.current?.focus();
        }
      }}
    >
      <div className="relative group" ref={rootRef}>
        <button
          ref={triggerRef}
          type="button"
          className="w-7 h-7 flex items-center justify-center rounded-md hover:bg-secondary text-text-muted hover:text-text"
          data-testid={triggerTestId}
          title={label}
          aria-label={label}
          aria-haspopup="menu"
          aria-expanded={open}
          onClick={(e) => {
            e.stopPropagation();
            setOpen((value) => !value);
          }}
        >
          <MoreIcon aria-hidden />
        </button>
        <div className={open ? 'block' : 'hidden group-hover:block'}>
          <div
            className="dropdown-menu"
            role="menu"
            data-testid={menuTestId}
            onClickCapture={() => setOpen(false)}
          >
            {children}
          </div>
        </div>
      </div>
    </div>
  );
}
