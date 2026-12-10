import {
  forwardRef,
  Fragment,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import './Select.css';

export type SelectOption = {
  value: string;
  label: ReactNode;
  title?: string;
  disabled?: boolean;
  disabledReason?: string;
  /** 行尾附加内容（如徽标）；渲染在 label 之后、对勾之前，旧版 space-between 布局的尾部子项 */
  trailing?: ReactNode;
};
type SelectBaseProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'onChange' | 'value' | 'defaultValue'> & {
  options: readonly SelectOption[];
  invalid?: boolean;
  allowReselect?: boolean;
  /** 无匹配选项时触发器显示的占位文案；不注入选项列表，仅影响触发器显示 */
  placeholder?: string;
  /** 面板顶部渲染的非交互头部（如分组标题）；不参与键盘导航与选项匹配 */
  panelHeader?: ReactNode;
  /** 选中项行尾渲染对勾图标；默认关闭，供沿用旧版下拉观感的调用方开启 */
  showSelectedCheck?: boolean;
  /** 覆盖触发器的显示内容（面板仍用 option.label）：调用方可让触发器截断、
   * 面板完整显示同一段长文本 */
  triggerLabel?: ReactNode;
  /** 面板最大宽度（px）；不传则随内容自适应。限宽后超长 label 需由调用方截断 */
  maxPanelWidth?: number;
};
export type SelectProps = SelectBaseProps & (
  | { multiple?: false; value?: string | number; defaultValue?: string | number; onChange?: (value: string) => void }
  | { multiple: true; value?: readonly string[]; defaultValue?: readonly string[]; onChange?: (value: string[]) => void }
);

const TRIGGER_GAP = 6;
const VIEWPORT_MARGIN = 8;
/** 退出动画时长，需与 Select.css 中 ui-dropdown-menu--closing 的 animation-duration 保持一致 */
const EXIT_DURATION_MS = 120;

/** 自定义下拉：面板挂到所属 dialog 或 body，样式复用 ui-dropdown-menu。 */
export const Select = forwardRef<HTMLButtonElement, SelectProps>(function Select(
  { options, invalid = false, allowReselect = false, className, onChange, value, defaultValue, multiple, disabled, onBlur, id, placeholder, panelHeader, showSelectedCheck = false, triggerLabel, maxPanelWidth, ...props },
  forwardedRef,
) {
  const isControlled = value !== undefined;
  const [internalValue, setInternalValue] = useState(() => String(defaultValue ?? ''));
  const [internalValues, setInternalValues] = useState<readonly string[]>(() => multiple ? (defaultValue ?? []) : []);
  const selected = multiple ? '' : isControlled ? String(value) : internalValue;
  const selectedValues = multiple ? (value ?? internalValues) : [];
  const selectedOption = options.find((option) => option.value === selected);
  const selectedOptions = options.filter((option) => selectedValues.includes(option.value));
  const [open, setOpen] = useState(false);
  // 三态渲染：open 挂载并播放入场动画；closing 播完出场动画再卸载（同 DropdownMenuContent）
  const [phase, setPhase] = useState<'open' | 'closing' | null>(open ? 'open' : null);
  const [position, setPosition] = useState<{ left: number; top: number; minWidth: number } | null>(null);
  const positioned = position !== null;
  const panelId = useId();
  const innerRef = useRef<HTMLButtonElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const [portalHost, setPortalHost] = useState<HTMLElement | null>(null);
  const restoreFocusRef = useRef(false);

  const setTrigger = (node: HTMLButtonElement | null) => {
    innerRef.current = node;
    if (typeof forwardedRef === 'function') forwardedRef(node);
    else if (forwardedRef != null) (forwardedRef as { current: HTMLButtonElement | null }).current = node;
  };

  // phase 在渲染期与受控 open 同步，打开首帧即挂载并定位
  if (open && phase !== 'open') setPhase('open');
  else if (!open && phase === 'open') setPhase('closing');

  useEffect(() => {
    if (phase !== 'closing') return;
    const timer = window.setTimeout(() => setPhase(null), EXIT_DURATION_MS);
    return () => window.clearTimeout(timer);
  }, [phase]);

  const close = useCallback(() => {
    if (!open) return;
    restoreFocusRef.current = panelRef.current?.contains(document.activeElement) ?? false;
    setOpen(false);
  }, [open]);

  // 关闭前焦点在面板内（键盘/点选）才把焦点还给 trigger
  useEffect(() => {
    if (open || !restoreFocusRef.current) return;
    restoreFocusRef.current = false;
    const active = document.activeElement;
    if (active === document.body || panelRef.current?.contains(active)) {
      innerRef.current?.focus();
    }
  }, [open, phase, portalHost]);

  useLayoutEffect(() => {
    if (!open) return;
    const trigger = innerRef.current;
    const panel = panelRef.current;
    if (!trigger || !panel) return;

    const reposition = () => {
      const triggerRect = trigger.getBoundingClientRect();
      // Layout dimensions exclude the dropdown's opening scale animation.
      const panelWidth = panel.offsetWidth;
      const panelHeight = panel.offsetHeight;
      const below = triggerRect.bottom + TRIGGER_GAP;
      const top =
        below + panelHeight <= window.innerHeight - VIEWPORT_MARGIN
          ? below
          : Math.max(VIEWPORT_MARGIN, triggerRect.top - panelHeight - TRIGGER_GAP);
      const left = Math.min(
        Math.max(triggerRect.left, VIEWPORT_MARGIN),
        Math.max(VIEWPORT_MARGIN, window.innerWidth - panelWidth - VIEWPORT_MARGIN),
      );
      setPosition({ left, top, minWidth: triggerRect.width });
    };
    reposition();
    window.addEventListener('scroll', reposition, true);
    window.addEventListener('resize', reposition);
    return () => {
      window.removeEventListener('scroll', reposition, true);
      window.removeEventListener('resize', reposition);
    };
  }, [open, phase, portalHost]);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (panelRef.current?.contains(target) || innerRef.current?.contains(target)) return;
      close();
    };
    document.addEventListener('mousedown', handlePointerDown);
    return () => document.removeEventListener('mousedown', handlePointerDown);
  }, [open, close]);

  useEffect(() => {
    if (!open || !positioned) return;
    panelRef.current?.focus({ preventScroll: true });
  }, [open, positioned]);

  const openPanel = useCallback(() => {
    if (disabled) return;
    // 模态 dialog 外的节点不可交互；面板必须留在触发器所属的顶层对话框内。
    setPortalHost(innerRef.current?.closest('dialog') ?? document.body);
    setPosition(null);
    setOpen(true);
  }, [disabled]);

  const select = (option: SelectOption) => {
    if (option.disabled) return;
    if (multiple) {
      const next = selectedValues.includes(option.value)
        ? selectedValues.filter((item) => item !== option.value)
        : [...selectedValues, option.value];
      if (!isControlled) setInternalValues(next);
      onChange?.(next);
      return;
    }
    // 点击已选中项不重复触发 onChange（与原生 select 一致），仅关闭面板
    if (option.value !== selected || allowReselect) {
      if (!isControlled) setInternalValue(option.value);
      onChange?.(option.value);
    }
    close();
  };

  const handleTriggerKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (open) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      openPanel();
    }
  };

  const handlePanelKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const panel = panelRef.current;
    if (!panel) return;
    const items = Array.from(panel.querySelectorAll<HTMLButtonElement>('[role="option"]:not([disabled])'));
    if (items.length === 0) return;
    const currentIndex = items.indexOf(document.activeElement as HTMLButtonElement);
    switch (event.key) {
      case 'ArrowDown':
        event.preventDefault();
        items[currentIndex < 0 ? 0 : (currentIndex + 1) % items.length].focus();
        break;
      case 'ArrowUp':
        event.preventDefault();
        items[currentIndex < 0 ? items.length - 1 : (currentIndex - 1 + items.length) % items.length].focus();
        break;
      case 'Home':
        event.preventDefault();
        items[0].focus();
        break;
      case 'End':
        event.preventDefault();
        items[items.length - 1].focus();
        break;
      case 'Enter':
      case ' ': {
        event.preventDefault();
        const active = document.activeElement as HTMLButtonElement | null;
        if (active && items.includes(active)) active.click();
        break;
      }
      case 'Escape':
        event.preventDefault();
        close();
        break;
      case 'Tab':
        close();
        break;
      default:
        break;
    }
  };

  const style: CSSProperties = {
    position: 'fixed',
    left: position?.left ?? 0,
    top: position?.top ?? 0,
    minWidth: position ? `${Math.max(position.minWidth, 154)}px` : undefined,
    maxWidth: maxPanelWidth ? `${maxPanelWidth}px` : undefined,
    visibility: position ? 'visible' : 'hidden',
  };

  return (
    <>
      <button
        data-testid="ui-select-trigger"
        {...props}
        ref={setTrigger}
        id={id}
        type="button"
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-invalid={invalid || undefined}
        data-state={open ? 'open' : 'closed'}
        className={`ui-select${invalid ? ' ui-select--invalid' : ''}${className ? ` ${className}` : ''}`}
        onClick={() => (open ? close() : openPanel())}
        onKeyDown={handleTriggerKeyDown}
        onBlur={onBlur}
      >
        {triggerLabel ?? (multiple && selectedOptions.length ? selectedOptions.map((option, index) => (
          <Fragment key={option.value}>{index > 0 ? ', ' : ''}{option.label}</Fragment>
        )) : selectedOption?.label ?? placeholder ?? '')}
      </button>
      {phase !== null && portalHost
        ? createPortal(
            <div
              ref={panelRef}
              data-testid="ui-select-panel"
              role="listbox"
              aria-multiselectable={multiple || undefined}
              id={panelId}
              aria-labelledby={id}
              tabIndex={-1}
              data-side="bottom"
              // 门户不在宿主面板 DOM 子树内：宿主的"点击外部关闭"逻辑
              // 靠该标记把面板内部识别为"内部点击"，避免点选项时误关宿主面板
              data-select-panel=""
              className={`ui-dropdown-menu ui-select__panel${phase === 'closing' ? ' ui-dropdown-menu--closing' : ''}`}
              style={style}
              onKeyDown={handlePanelKeyDown}
            >
              {panelHeader ? (
                <div className="ui-select__panel-header" role="presentation">
                  {panelHeader}
                </div>
              ) : null}
              {options.map((option) => {
                const isSelected = multiple ? selectedValues.includes(option.value) : option.value === selected;
                return (
                  <button
                    key={option.value}
                    data-testid="ui-select-option"
                    data-variant={option.value}
                    type="button"
                    role="option"
                    aria-selected={isSelected}
                    disabled={option.disabled}
                    title={option.disabledReason ?? option.title}
                    className={`ui-dropdown-menu__item ui-select__option${
                      isSelected ? ' ui-select__option--selected' : ''
                    }`}
                    onClick={() => select(option)}
                  >
                    <span className="ui-dropdown-menu__item-label">{option.label}</span>
                    {option.trailing}
                    {(showSelectedCheck || multiple) && isSelected ? (
                      <svg
                        className="ui-select__option-check"
                        viewBox="0 0 20 20"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth={2}
                        aria-hidden="true"
                      >
                        <path strokeLinecap="round" strokeLinejoin="round" d="M5 10.5l3 3L15 6.5" />
                      </svg>
                    ) : null}
                  </button>
                );
              })}
            </div>,
            portalHost,
          )
        : null}
    </>
  );
});
