import { Checkbox } from 'antd';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import type { WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

export function WebUICheckbox({ node, context, emit, appearance }: WebUIAdapterProps) {
  const label = useLocalizedText(node.props.label as LocalizedText);
  return <Checkbox
    className={appearance?.className}
    checked={node.props.checked === true}
    disabled={!context.connected || node.props.disabled === true}
    onChange={(event) => { if (node.events['ui.change']) void emit('ui.change', { checked: event.target.checked }); }}
    data-testid="webui-checkbox"
  >{label}</Checkbox>;
}
