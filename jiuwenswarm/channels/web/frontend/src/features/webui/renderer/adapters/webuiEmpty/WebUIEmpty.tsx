import { clsx } from 'clsx';
import { Empty, type EmptyProps } from 'antd';
import type { WebUIAdapterProps } from '../../types.ts';

export function WebUIEmpty({ node, hostStyle }: WebUIAdapterProps) {
  const p = node.props as Pick<EmptyProps, 'className' | 'style' | 'classNames' | 'styles'> & {
    image?: string;
    description?: string;
  };
  const image = p.image === 'default' ? Empty.PRESENTED_IMAGE_DEFAULT : p.image === 'simple' ? Empty.PRESENTED_IMAGE_SIMPLE : p.image;
  return (
    <Empty
      data-testid="webui-empty"
      image={image}
      description={p.description}
      className={clsx(p.className, hostStyle?.className)}
      style={{ ...p.style, ...hostStyle?.style }}
      classNames={p.classNames}
      styles={p.styles}
    />
  );
}
