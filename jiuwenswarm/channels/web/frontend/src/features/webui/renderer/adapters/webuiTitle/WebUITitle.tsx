import { clsx } from 'clsx';
import { Typography } from 'antd';
import type { TitleProps } from 'antd/es/typography/Title';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import type { WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

export function WebUITitle({ node, hostStyle }: WebUIAdapterProps) {
  const p = node.props as Pick<TitleProps, 'level' | 'className' | 'style' | 'classNames' | 'styles'> & {
    value?: LocalizedText;
  };
  const value = useLocalizedText(p.value);
  return (
    <Typography.Title
      level={p.level}
      className={clsx(p.className, hostStyle?.className)}
      style={{ ...p.style, ...hostStyle?.style }}
      classNames={p.classNames}
      styles={p.styles}
      data-testid="webui-title"
    >
      {value}
    </Typography.Title>
  );
}
