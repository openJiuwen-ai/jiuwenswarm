import { Modal } from 'antd';
import { useTranslation } from 'react-i18next';
import type { LocalizedText } from '../../../catalog/components/localizedText.ts';
import type { WebUIAdapterProps } from '../../types.ts';
import { useLocalizedText } from '../../useLocalizedText.ts';

export function WebUIModal({ node, context, emit, children, appearance }: WebUIAdapterProps) {
  const { t } = useTranslation();
  const title = useLocalizedText(node.props.title as LocalizedText);
  const canCancel = context.connected && Boolean(node.events['ui.cancel']);
  return (
    <Modal
      open={node.props.open === true}
      title={title}
      rootClassName={[context.styleScopeClass, appearance?.className].filter(Boolean).join(' ') || undefined}
      closable={canCancel && node.props.closable !== false && { 'aria-label': t('common.close') }}
      keyboard={canCancel && node.props.keyboard !== false}
      mask={{ closable: false }}
      destroyOnHidden
      footer={null}
      onCancel={() => { void emit('ui.cancel', {}); }}
    >
      {children}
    </Modal>
  );
}
