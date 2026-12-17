import { Input, type InputProps } from 'antd';
import type { WebUIAdapterProps } from '../../types.ts';
import { inputFieldKey, useTextInput } from './useTextInput.ts';

export function WebUIInput(props: WebUIAdapterProps) {
  return <InputField key={inputFieldKey(props)} {...props} />;
}

function InputField(props: WebUIAdapterProps) {
  const input = useTextInput(props);
  const { fieldControl, node } = props;
  return (
    <Input
      data-testid="webui-input"
      {...input}
      type={node.props.type as InputProps['type']}
      id={fieldControl?.id}
      aria-invalid={fieldControl?.['aria-invalid']}
      aria-describedby={fieldControl?.['aria-describedby']}
      aria-required={fieldControl?.['aria-required']}
    />
  );
}
