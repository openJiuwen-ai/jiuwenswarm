import { withPopupScope } from '../../presentation.ts';
import type { ImageSemanticType } from 'antd/es/image';
import { clsx } from 'clsx';
import { Image, type ImageProps } from 'antd';
import type { WebUIAdapterProps } from '../../types.ts';
import { useGatewayResource, useGatewayResourceState } from '../../../client/GatewayResources.tsx';

export function WebUIImage({ node, hostStyle, context }: WebUIAdapterProps) {
  const p = node.props as Pick<ImageProps, 'className' | 'style'> &
    ImageSemanticType & {
      src: string;
      alt?: string;
      width?: number | string;
      height?: number | string;
      fallback?: string;
      preview?: boolean | { src: string };
      fit?: 'contain' | 'cover';
    };
  const resource = useGatewayResourceState(p.src);
  const fallback = useGatewayResource(p.fallback);
  const previewSrc = useGatewayResource(typeof p.preview === 'object' ? p.preview.src : undefined);
  if (resource.pending) return null;
  return <Image data-testid="webui-image" src={resource.url} alt={p.alt} width={p.width} height={p.height}
    className={clsx(p.className, hostStyle?.className)}
    style={{ ...p.style, ...hostStyle?.style }}
    classNames={withPopupScope(p.classNames, context.styleScope)}
    styles={p.fit ? { ...p.styles, image: { objectFit: p.fit, ...p.styles?.image } } : p.styles}
    fallback={fallback} preview={typeof p.preview === 'object' ? { src: previewSrc } : p.preview} />;
}
