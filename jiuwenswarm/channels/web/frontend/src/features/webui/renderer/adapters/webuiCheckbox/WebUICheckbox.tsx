import { Checkbox, type CheckboxProps } from 'antd';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { fieldAttributes, type WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

export function WebUICheckbox({ node, context, emit, appearance, fieldControl }: WebUIAdapterProps) {
  const { label, checked, disabled } = node.props as Pick<CheckboxProps, 'checked' | 'disabled'> & {
    label?: LocalizedText;
  };
  const text = useLocalizedText(label);
  return (
    <Checkbox
      {...fieldAttributes(fieldControl)}
      data-testid="webui-checkbox"
      checked={fieldControl?.onChange ? fieldControl.checked : checked}
      disabled={context.connected ? disabled : true}
      className={appearance?.className}
      style={appearance?.style}
      onChange={(event) => {
        fieldControl?.onChange?.(event.target.checked);
        if (node.events['ui.change']) void emit('ui.change', { checked: event.target.checked });
      }}
    >
      {text}
    </Checkbox>
  );
}
