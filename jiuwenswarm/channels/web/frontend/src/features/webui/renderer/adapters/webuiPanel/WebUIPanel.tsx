import type { WebUIAdapterProps } from '../../types.ts';

/** The host owns the entry title and selection; this adapter renders only the body. */
export function WebUIPanel({ children, hostStyle }: WebUIAdapterProps) {
  return <div className={hostStyle?.className} style={hostStyle?.style} data-testid="webui-panel">{children}</div>;
}
