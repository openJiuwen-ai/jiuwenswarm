import { Input, type InputProps } from 'antd';
import type { WebUIAdapterProps } from '../../types.ts';
import { inputFieldKey, useTextInput } from './useTextInput.ts';

export function WebUIInput(props: WebUIAdapterProps) {
  return <InputField key={inputFieldKey(props)} {...props} />;
}

function InputField(props: WebUIAdapterProps) {
  const input = useTextInput(props);
  const { node } = props;
  return <Input data-testid="webui-input" {...input} type={node.props.type as InputProps['type']} />;
}
