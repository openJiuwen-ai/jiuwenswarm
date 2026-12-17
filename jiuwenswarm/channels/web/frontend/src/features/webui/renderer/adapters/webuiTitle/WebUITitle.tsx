import { Typography } from 'antd';
import type { TitleProps } from 'antd/es/typography/Title';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import type { WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

export function WebUITitle({ node, appearance }: WebUIAdapterProps) {
  const value = useLocalizedText(node.props.value as LocalizedText | undefined);
  return (
    <Typography.Title
      level={node.props.level as TitleProps['level']}
      className={appearance?.className}
      style={appearance?.style}
      data-testid="webui-title"
    >
      {value}
    </Typography.Title>
  );
}
