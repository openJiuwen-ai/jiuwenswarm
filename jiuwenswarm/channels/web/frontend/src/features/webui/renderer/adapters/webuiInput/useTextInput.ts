import { clsx } from 'clsx';
import {
  useEffect,
  useRef,
  useState,
  type CompositionEvent,
  type ChangeEvent,
  type KeyboardEvent,
  type MouseEvent,
} from 'react';
import type { InputProps } from 'antd';
import type { InputSemanticType } from 'antd/es/input/Input';
import type { TextAreaSemanticType } from 'antd/es/input/TextArea';
import { fieldAttributes, type WebUIAdapterProps } from '../../types.ts';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

type TextControl = HTMLInputElement | HTMLTextAreaElement;

export function inputFieldKey({ node, fieldControl }: WebUIAdapterProps) {
  // Retained trees reuse positions across frames. Reset standalone drafts when the field changes.
  return fieldControl?.onChange
    ? undefined
    : JSON.stringify(
        [
          node.props.ariaLabel,
          node.props.type,
          node.props.value === undefined ? node.props.defaultValue : undefined,
          node.events,
        ],
        (_key, value: unknown) => {
          if (!value || typeof value !== 'object' || Array.isArray(value)) return value;
          return Object.fromEntries(Object.entries(value).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));
        },
      );
}

export function useTextInput({ node, context, emit, hostStyle, fieldControl }: WebUIAdapterProps) {
  const p = node.props as Pick<
    InputProps,
    | 'value'
    | 'defaultValue'
    | 'disabled'
    | 'maxLength'
    | 'allowClear'
    | 'showCount'
    | 'size'
    | 'variant'
    | 'readOnly'
    | 'status'
    | 'autoComplete'
    | 'className'
    | 'style'
  > &
    (InputSemanticType | TextAreaSemanticType) & { ariaLabel?: LocalizedText; placeholder?: LocalizedText };
  const ariaLabel = useLocalizedText(p.ariaLabel);
  const placeholder = useLocalizedText(p.placeholder);
  const controlled = fieldControl?.onChange !== undefined;
  const [localValue, setValue] = useState(String(p.value ?? p.defaultValue ?? ''));
  const value = controlled ? String(fieldControl?.value ?? '') : localValue;
  const updateValue = (next: string) => {
    if (controlled) fieldControl?.onChange?.(next);
    else setValue(next);
  };
  const composing = useRef(false);
  const compositionCommit = useRef<string | null>(null);
  useEffect(() => {
    // Each accepted frame can confirm or roll back the draft, even with the same value.
    if (!controlled && p.value !== undefined && !composing.current) setValue(String(p.value));
  }, [node, p.value, controlled]);
  const disabled = context.connected ? p.disabled : true;
  const emitChange = (next: string, isComposing: boolean) => {
    if (node.events['ui.change']) void emit('ui.change', { value: next, isComposing });
  };
  return {
    ...fieldAttributes(fieldControl),
    className: clsx(p.className, hostStyle?.className),
    style: { ...p.style, ...hostStyle?.style },
    classNames: p.classNames,
    styles: p.styles,
    'aria-label': ariaLabel,
    value,
    placeholder,
    disabled,
    readOnly: p.readOnly,
    maxLength: p.maxLength,
    allowClear: p.allowClear,
    showCount: p.showCount,
    size: p.size,
    variant: p.variant,
    status: p.status,
    autoComplete: p.autoComplete,
    onCompositionStart: () => {
      composing.current = true;
      compositionCommit.current = null;
    },
    onCompositionEnd: (event: CompositionEvent<TextControl>) => {
      composing.current = false;
      if (disabled || p.readOnly) return;
      const next = event.currentTarget.value;
      updateValue(next);
      compositionCommit.current = next;
      emitChange(next, false);
    },
    onClick: (event: MouseEvent<TextControl>) => {
      if (node.events['ui.click'] && !disabled) {
        void emit('ui.click', { value: event.currentTarget.value });
      }
    },
    onChange: (event: ChangeEvent<TextControl>) => {
      // AntD TextArea also forwards compositionend here, before onCompositionEnd commits it.
      if (disabled || p.readOnly || event.nativeEvent.type === 'compositionend') return;
      const next = event.target.value;
      updateValue(next);
      const isComposing = composing.current || (event.nativeEvent as InputEvent).isComposing === true;
      const duplicateCommit = !isComposing && compositionCommit.current === next;
      compositionCommit.current = null;
      if (!duplicateCommit) emitChange(next, isComposing);
    },
    onPressEnter: (event: KeyboardEvent<TextControl>) => {
      if (
        node.events['ui.press_enter'] &&
        !disabled &&
        !composing.current &&
        !event.nativeEvent.isComposing &&
        event.keyCode !== 229
      ) {
        void emit('ui.press_enter', { value: event.currentTarget.value });
      }
    },
    onBlur: () => {
      if (!composing.current) fieldControl?.onBlur?.();
    },
  };
}
