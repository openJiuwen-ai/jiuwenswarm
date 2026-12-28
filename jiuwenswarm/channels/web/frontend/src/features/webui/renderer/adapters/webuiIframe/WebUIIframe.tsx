import type { WebUIAdapterProps } from '../../types.ts';
import { useContentActivity } from '../../ContentActivity.tsx';
import { Iframe } from './Iframe.tsx';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';
import { resolvePluginResourceURL } from '../../../resources/urls.ts';

export function WebUIIframe({ node, context, hostStyle }: WebUIAdapterProps) {
  const active = useContentActivity();
  const p = node.props as {
    src?: LocalizedText;
    srcDoc?: LocalizedText;
    title: LocalizedText;
    minWidth?: number;
    permissions?: readonly string[];
    hideRoute?: boolean;
  };
  const title = useLocalizedText(p.title)!;
  const srcDoc = useLocalizedText(p.srcDoc);
  const source = useLocalizedText(p.src);
  const src = source ? resolvePluginResourceURL(source) : undefined;
  return (
    <Iframe
      src={src}
      srcDoc={srcDoc}
      title={title}
      minWidth={p.minWidth}
      permissions={p.permissions}
      hideRoute={p.hideRoute}
      active={active && context.connected}
      packageId={context.packageId}
      sessionId={context.sessionId}
      messageBridge={context.messageBridge === true}
      className={hostStyle?.className}
      style={hostStyle?.style}
    />
  );
}
