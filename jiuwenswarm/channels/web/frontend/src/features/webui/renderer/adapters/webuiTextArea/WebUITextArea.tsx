import { Input } from 'antd';
import type { TextAreaProps } from 'antd/es/input';
import type { WebUIAdapterProps } from '../../types.ts';
import { inputFieldKey, useTextInput } from '../webuiInput/useTextInput.ts';

export function WebUITextArea(props: WebUIAdapterProps) {
  return <TextAreaField key={inputFieldKey(props)} {...props} />;
}

function TextAreaField(props: WebUIAdapterProps) {
  const input = useTextInput(props);
  const { rows, autoSize } = props.node.props as Pick<TextAreaProps, 'rows' | 'autoSize'>;
  return <Input.TextArea data-testid="webui-text-area" {...input} rows={rows} autoSize={autoSize} />;
}
