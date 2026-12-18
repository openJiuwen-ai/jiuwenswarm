import { Modal, type ModalProps } from 'antd';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import { useContentActivity, WebUIContentActivity } from '../../ContentActivity.tsx';
import type { WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

type WebUIModalProps = Pick<
  ModalProps,
  | 'open'
  | 'width'
  | 'centered'
  | 'closable'
  | 'keyboard'
  | 'mask'
  | 'destroyOnHidden'
  | 'okType'
  | 'confirmLoading'
  | 'okButtonProps'
  | 'cancelButtonProps'
> & {
  title?: LocalizedText;
  okText?: LocalizedText;
  cancelText?: LocalizedText;
  footer?: null;
};

export function WebUIModal({ node, context, children, contentGroups, emit, appearance }: WebUIAdapterProps) {
  const props = node.props as WebUIModalProps;
  const title = useLocalizedText(props.title);
  const okText = useLocalizedText(props.okText);
  const cancelText = useLocalizedText(props.cancelText);
  const visible = useContentActivity() && context.connected && props.open === true;
  return (
    <WebUIContentActivity active={visible}>
      <Modal
        data-testid="webui-modal"
        open={visible}
        title={title}
        width={props.width}
        centered={props.centered}
        closable={props.closable}
        keyboard={props.keyboard}
        mask={props.mask}
        destroyOnHidden={props.destroyOnHidden}
        okText={okText}
        cancelText={cancelText}
        okType={props.okType}
        confirmLoading={props.confirmLoading}
        okButtonProps={props.okButtonProps}
        cancelButtonProps={props.cancelButtonProps}
        footer={props.footer === null ? null : contentGroups.footer}
        className={appearance?.className}
        style={appearance?.style}
        onOk={() => {
          if (visible && node.events['ui.ok']) void emit('ui.ok', {});
        }}
        onCancel={() => {
          if (visible && node.events['ui.cancel']) void emit('ui.cancel', {});
        }}
      >
        {children}
      </Modal>
    </WebUIContentActivity>
  );
}
