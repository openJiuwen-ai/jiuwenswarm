import { clsx } from 'clsx';
import { Tag, type TagProps } from 'antd';
import type { WebUIAdapterProps } from '../../types.ts';

export function WebUITag({ node, hostStyle }: WebUIAdapterProps) {
  const p = node.props as Pick<
    TagProps,
    'color' | 'variant' | 'disabled' | 'href' | 'target' | 'className' | 'style' | 'classNames' | 'styles'
  > & { children?: string };
  return <Tag data-testid="webui-tag" color={p.color} variant={p.variant} disabled={p.disabled}
    className={clsx(p.className, hostStyle?.className)}
    style={{ ...p.style, ...hostStyle?.style }}
    classNames={p.classNames}
    styles={p.styles}
    href={p.href} target={p.href ? p.target : undefined} rel={p.href && p.target === '_blank' ? 'noopener noreferrer' : undefined}>
    {p.children}
  </Tag>;
}
