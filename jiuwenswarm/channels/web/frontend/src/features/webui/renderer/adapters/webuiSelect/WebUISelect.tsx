import { withPopupScope } from '../../presentation.ts';
import type { SelectSemanticType } from 'antd/es/select';
import { clsx } from 'clsx';
import { useEffect, useState } from 'react';
import { Select, type SelectProps } from 'antd';
import { fieldAttributes, type WebUIAdapterProps } from '../../types.ts';
import { useTranslation } from 'react-i18next';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { createSelectValueFilter } from '../../../catalog/components/select.ts';
import { resolveLocalizedText, useLocalizedText } from '../../useLocalizedText.ts';

type Selection = string | number | (string | number)[] | null;
const DEFAULT_SELECT_WIDTH = 180;

export function WebUISelect({ node, context, emit, hostStyle, fieldControl }: WebUIAdapterProps) {
  const { i18n } = useTranslation();
  const p = node.props as Pick<
    SelectProps<Selection>,
    | 'value'
    | 'defaultValue'
    | 'mode'
    | 'disabled'
    | 'placeholder'
    | 'allowClear'
    | 'size'
    | 'maxCount'
    | 'variant'
    | 'status'
    | 'maxTagCount'
    | 'popupMatchSelectWidth'
    | 'className'
    | 'style'
  > &
    SelectSemanticType & {
      showSearch: boolean;
      ariaLabel?: LocalizedText;
      options: { value: string | number; label: LocalizedText; disabled?: boolean }[];
    };
  const ariaLabel = useLocalizedText(p.ariaLabel);
  const options = p.options.map(option => ({ ...option, label: resolveLocalizedText(option.label, i18n.resolvedLanguage ?? i18n.language) }));
  const [value, setValue] = useState<Selection>(p.value !== undefined ? p.value : p.defaultValue ?? (p.mode ? [] : null));
  useEffect(() => {
    if (p.value !== undefined) {
      setValue(p.value);
      return;
    }
    const fallback = p.defaultValue ?? (p.mode ? [] : null);
    const isAllowed = createSelectValueFilter(p.options, p.mode === 'tags', p.defaultValue);
    setValue((current) => {
      if (p.mode) {
        if (!Array.isArray(current)) return fallback;
        const valid = current.filter(isAllowed).slice(0, p.maxCount);
        if (valid.length === current.length) return current;
        return valid.length ? valid : fallback;
      }
      if (current === null || (!Array.isArray(current) && isAllowed(current))) return current;
      return fallback;
    });
  }, [p]);
  const disabled = context.connected ? p.disabled : true;
  return <Select<Selection>
    className={clsx(p.className, hostStyle?.className)}
    style={{ ...p.style, ...hostStyle?.style }}
    classNames={withPopupScope(p.classNames, context.styleScope)}
    styles={{ ...p.styles, root: { width: DEFAULT_SELECT_WIDTH, maxWidth: '100%', ...p.styles?.root } }}
    {...fieldAttributes(fieldControl)}
    data-testid="webui-select" aria-label={ariaLabel} options={options}
    value={fieldControl?.onChange ? (fieldControl.value as Selection) : value} mode={p.mode}
    disabled={disabled} placeholder={p.placeholder} allowClear={p.allowClear} size={p.size} maxCount={p.maxCount}
    popupMatchSelectWidth={p.popupMatchSelectWidth}
    variant={p.variant} status={p.status} maxTagCount={p.maxTagCount}
    showSearch={p.showSearch ? { optionFilterProp: 'label', onSearch: (searchValue) => {
      if (!disabled && node.events['ui.search']) void emit('ui.search', { searchValue });
    } } : false}
    onChange={(next) => {
      if (disabled) return;
      const normalized = next ?? (p.mode ? [] : null);
      if (fieldControl?.onChange) fieldControl.onChange(normalized);
      else setValue(normalized);
      if (node.events['ui.change']) void emit('ui.change', { value: normalized });
    }}
    onSelect={(next) => { if (!disabled && node.events['ui.select']) void emit('ui.select', { value: next }); }}
    onClear={() => { if (!disabled && node.events['ui.clear']) void emit('ui.clear', {}); }}
  />;
}
