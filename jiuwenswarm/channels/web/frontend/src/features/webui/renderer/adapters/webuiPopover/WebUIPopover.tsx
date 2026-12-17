import { useEffect, useState } from 'react';
import { Popover, type PopoverProps } from 'antd';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { useContentActivity, WebUIContentActivity } from '../../ContentActivity.tsx';
import type { WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

type WebUIPopoverProps = Pick<
  PopoverProps,
  'open' | 'defaultOpen' | 'trigger' | 'placement' | 'arrow' | 'autoAdjustOverflow' | 'destroyOnHidden'
> & {
  title?: LocalizedText;
  content?: LocalizedText;
};

export function WebUIPopover({ node, context, children, contentGroups, emit, appearance }: WebUIAdapterProps) {
  const props = node.props as WebUIPopoverProps;
  const title = useLocalizedText(props.title);
  const content = useLocalizedText(props.content);
  const active = useContentActivity() && context.connected;
  const controlled = props.open !== undefined;
  // AntD owns visibility. Only track whether retained content may dispatch events.
  const [uncontrolledActive, setUncontrolledActive] = useState(!controlled && props.defaultOpen === true);
  useEffect(() => {
    if (controlled) setUncontrolledActive(false);
  }, [controlled]);
  const contentActive = active && (props.open ?? uncontrolledActive);
  return (
    <Popover
      title={title}
      content={
        contentGroups.content === undefined ? (
          content
        ) : (
          <WebUIContentActivity active={contentActive}>{contentGroups.content}</WebUIContentActivity>
        )
      }
      // Update the activity boundary even when AntD would cache the hidden popup.
      fresh
      trigger={props.trigger}
      placement={props.placement}
      arrow={props.arrow}
      autoAdjustOverflow={props.autoAdjustOverflow}
      destroyOnHidden={props.destroyOnHidden}
      open={props.open}
      defaultOpen={props.defaultOpen}
      disabled={!active}
      onOpenChange={(next) => {
        if (!controlled) setUncontrolledActive(next);
        if (node.events['ui.change']) void emit('ui.change', { open: next });
      }}
    >
      <span
        data-testid="webui-popover-trigger"
        className={appearance?.className}
        style={{ display: 'inline-flex', ...appearance?.style }}
      >
        {children}
      </span>
    </Popover>
  );
}
