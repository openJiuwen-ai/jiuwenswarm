import { clsx } from 'clsx';
import { Checkbox, type CheckboxProps } from 'antd';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { fieldAttributes, type WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

export function WebUICheckbox({ node, context, emit, hostStyle, fieldControl }: WebUIAdapterProps) {
  const p = node.props as Pick<
    CheckboxProps,
    'checked' | 'disabled' | 'className' | 'style' | 'classNames' | 'styles'
  > & {
    label?: LocalizedText;
  };
  const text = useLocalizedText(p.label);
  return (
    <Checkbox
      {...fieldAttributes(fieldControl)}
      data-testid="webui-checkbox"
      checked={fieldControl?.onChange ? fieldControl.checked : p.checked}
      disabled={context.connected ? p.disabled : true}
      className={clsx(p.className, hostStyle?.className)}
      style={{ ...p.style, ...hostStyle?.style }}
      classNames={p.classNames}
      styles={p.styles}
      onChange={(event) => {
        fieldControl?.onChange?.(event.target.checked);
        if (node.events['ui.change']) void emit('ui.change', { checked: event.target.checked });
      }}
    >
      {text}
    </Checkbox>
  );
}
