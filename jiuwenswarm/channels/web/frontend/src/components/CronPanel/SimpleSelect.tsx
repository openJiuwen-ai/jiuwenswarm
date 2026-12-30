import { useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { ChevronDown, Check } from 'lucide-react';
import { useClickOutside } from './useClickOutside';

interface SimpleSelectOption {
  value: string;
  /** 一般是纯文本；也接受 ReactNode（如带状态图标的选项），string 本身就是合法 ReactNode，不影响现有调用方 */
  label: ReactNode;
  disabled?: boolean;
}

interface SimpleSelectProps {
  value: string;
  onChange: (v: string) => void;
  options: SimpleSelectOption[];
  placeholder?: string;
  className?: string;
  disabled?: boolean;
  /**
   * 选项面板的弹出方向，默认 'down'（贴着触发按钮下方展开，原有行为不变）。
   * 传 'up' 时贴着触发按钮上方向上展开——用于触发按钮本身已经贴近容器底部/视口底部、
   * 向下弹出会被遮挡或需要额外滚动才能看到选项的场景（如任务列表分页栏的"每页显示"下拉）。
   */
  menuPlacement?: 'up' | 'down';
}

// 原生 <select> 的浏览器默认下拉箭头样式不统一也不好看，参考 ModelPicker 的自绘下拉结构，
// 做一个通用版本给 项目/时区 等纯文本选项复用。
export default function SimpleSelect({ value, onChange, options, placeholder = '', className = 'w-full', disabled = false, menuPlacement = 'down' }: SimpleSelectProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  useClickOutside(rootRef, open && !disabled, () => setOpen(false));
  const selected = options.find((o) => o.value === value) ?? null;
  // value 为空串统一视为"未选中任何有效项"（即便调用方显式提供了一条 value:'' 的占位选项，
  // 例如 CronTaskDrawer 项目下拉框里代表"未选项目"的"-"），展示上仍走灰色的 muted 样式，
  // 不因为它"命中了一条真实 option"就变成跟真实选中项一样的正常文字颜色。
  const isEmptySelection = value === '';
  const selectedLabel = selected ? selected.label : placeholder;
  // label 允许 ReactNode（见 SimpleSelectOption 注释），只有纯字符串才能塞进 title 提示
  const selectedTitle = typeof selectedLabel === 'string' ? selectedLabel : undefined;

  return (
    <div className={`relative ${className}`} ref={rootRef}>
      <button
        type="button"
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
        data-testid="cron-simple-select-trigger"
        className="flex w-full items-center justify-between gap-2 rounded-md border-input bg-card px-3 py-1.5 text-sm outline-none disabled:cursor-not-allowed disabled:opacity-50"
      >
        {/* 选中值/占位符必须可收缩截断：项目名等用户可控长文本（项目名输入无 maxLength）
            没有 min-w-0 + truncate 时会把右侧箭头顶出按钮边框、文字溢出控件 */}
        <span
          className={`min-w-0 truncate ${selected && !isEmptySelection ? 'text-text' : 'text-text-muted'}`}
          title={selectedTitle}
        >
          {selectedLabel}
        </span>
        <ChevronDown size={14} className={`shrink-0 text-text transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>
      {open && !disabled && (
        <div
          className={`absolute left-0 z-30 max-h-60 w-full overflow-y-auto rounded-lg border border-border bg-popover p-1.5 shadow-lg ${
            menuPlacement === 'up' ? 'bottom-[calc(100%+4px)]' : 'top-[calc(100%+4px)]'
          }`}
        >
          {options.map((opt) => {
            const active = opt.value === value;
            return (
              <button
                key={opt.value}
                type="button"
                disabled={opt.disabled}
                onClick={() => {
                  if (opt.disabled) return;
                  onChange(opt.value);
                  setOpen(false);
                }}
                data-testid="cron-simple-select-option"
                data-variant={opt.value}
                className={`flex w-full items-center justify-between gap-2 rounded-md px-2 py-2 text-left text-sm transition-colors ${
                  opt.disabled
                    ? 'cursor-not-allowed text-text-muted'
                    : active
                      ? 'bg-bg-hover text-text'
                      : 'text-text hover:bg-bg-hover'
                }`}
              >
                {/* 与触发按钮同理：长选项文本截断显示，完整内容靠 title 悬停查看 */}
                <span className="min-w-0 truncate" title={typeof opt.label === 'string' ? opt.label : undefined}>
                  {opt.label}
                </span>
                {active && !opt.disabled && <Check size={14} className="shrink-0 text-accent" />}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
