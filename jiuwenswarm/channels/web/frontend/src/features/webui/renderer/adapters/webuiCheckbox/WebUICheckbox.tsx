import { Checkbox, type CheckboxProps } from 'antd';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import type { WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

export function WebUICheckbox({ node, context, emit, appearance }: WebUIAdapterProps) {
  const { label, checked, disabled } = node.props as Pick<CheckboxProps, 'checked' | 'disabled'> & {
    label?: LocalizedText;
  };
  const text = useLocalizedText(label);
  return (
    <Checkbox
      data-testid="webui-checkbox"
      checked={checked}
      disabled={disabled || !context.connected}
      className={appearance?.className}
      style={appearance?.style}
      onChange={(event) => {
        if (node.events['ui.change']) void emit('ui.change', { checked: event.target.checked });
      }}
    >
      {text}
    </Checkbox>
  );
}
