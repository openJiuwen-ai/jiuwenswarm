import { Input, type InputProps } from 'antd';
import type { WebUIAdapterProps } from '../../types.ts';
import { inputFieldKey, useTextInput } from './useTextInput.ts';

export function WebUIInput(props: WebUIAdapterProps) {
  return <InputField key={inputFieldKey(props)} {...props} />;
}

function InputField(props: WebUIAdapterProps) {
  const input = useTextInput(props);
  const { node } = props;
  const autoFocus = node.props.autoFocus as boolean | undefined;
  if (node.component === 'Input.Password') {
    return (
      <Input.Password
        data-testid="webui-input-password"
        {...input}
        autoFocus={autoFocus}
        visibilityToggle={node.props.visibilityToggle as boolean | undefined}
      />
    );
  }
  return (
    <Input data-testid="webui-input" {...input} autoFocus={autoFocus} type={node.props.type as InputProps['type']} />
  );
}
