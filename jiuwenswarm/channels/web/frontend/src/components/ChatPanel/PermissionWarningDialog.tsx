import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';

interface PermissionWarningDialogProps {
  /** 企业版：展示「会话级全量授权」文案与仍会拦截的高危操作清单。 */
  enterprise?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function PermissionWarningDialog({
  enterprise = false,
  onConfirm,
  onCancel,
}: PermissionWarningDialogProps) {
  const { t } = useTranslation();
  const risksValue = enterprise ? t('chat.config.permission.enterpriseWarning.risks', { returnObjects: true }) : [];
  const risks = Array.isArray(risksValue) ? (risksValue as string[]) : [];

  return createPortal(
    <div className="perm-warning-backdrop" data-testid="chat-panel-perm-warning-backdrop" onClick={onCancel}>
      <div
        className="perm-warning-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="perm-warning-title"
        data-testid="chat-panel-perm-warning-modal"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="perm-warning-header" data-testid="chat-panel-perm-warning-header">
          <div className="perm-warning-icon" data-testid="chat-panel-perm-warning-icon">
            <svg viewBox="0 0 24 24" fill="currentColor" width="22" height="22" aria-hidden="true">
              <path
                fillRule="evenodd"
                d="M9.401 3.003c1.155-2 4.043-2 5.197 0l7.355 12.748c1.154 2-.29 4.5-2.599 4.5H4.645c-2.309 0-3.752-2.5-2.598-4.5L9.4 3.003zM12 8.25a.75.75 0 01.75.75v3.75a.75.75 0 01-1.5 0V9a.75.75 0 01.75-.75zm0 8.25a1 1 0 100-2 1 1 0 000 2z"
                clipRule="evenodd"
              />
            </svg>
          </div>
          <span id="perm-warning-title" className="perm-warning-title" data-testid="chat-panel-perm-warning-title">
            {t(enterprise ? 'chat.config.permission.enterpriseWarning.title' : 'chat.config.permission.fullAccessWarning.title')}
          </span>
          <button
            type="button"
            className="perm-warning-close"
            data-testid="chat-panel-perm-warning-close"
            onClick={onCancel}
            aria-label="close"
          >
            <svg viewBox="0 0 20 20" fill="currentColor" width="24" height="24" aria-hidden="true">
              <path d="M6.28 5.22a.75.75 0 00-1.06 1.06L8.94 10l-3.72 3.72a.75.75 0 101.06 1.06L10 11.06l3.72 3.72a.75.75 0 101.06-1.06L11.06 10l3.72-3.72a.75.75 0 00-1.06-1.06L10 8.94 6.28 5.22z" />
            </svg>
          </button>
        </div>
        <div className="perm-warning-body" data-testid="chat-panel-perm-warning-body">
          <p data-testid="chat-panel-perm-warning-body-paragraph" data-variant="1">
            {t(enterprise ? 'chat.config.permission.enterpriseWarning.body1' : 'chat.config.permission.fullAccessWarning.body1')}
          </p>
          <p data-testid="chat-panel-perm-warning-body-paragraph" data-variant="2">
            {t(enterprise ? 'chat.config.permission.enterpriseWarning.body2' : 'chat.config.permission.fullAccessWarning.body2')}
          </p>
          {enterprise && risks.length > 0 && (
            <div className="perm-warning-risks" data-testid="chat-panel-perm-warning-risks">
              <p className="perm-warning-risks-title">{t('chat.config.permission.enterpriseWarning.risksTitle')}</p>
              <ul className="perm-warning-risks-list">
                {risks.map((risk, index) => (
                  <li key={index}>{risk}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
        <div className="perm-warning-footer" data-testid="chat-panel-perm-warning-footer">
          <button
            type="button"
            className="perm-warning-btn perm-warning-btn--cancel"
            data-testid="chat-panel-perm-warning-cancel"
            onClick={onCancel}
          >
            {t(enterprise ? 'chat.config.permission.enterpriseWarning.cancel' : 'chat.config.permission.fullAccessWarning.cancel')}
          </button>
          <button
            type="button"
            className="perm-warning-btn perm-warning-btn--confirm"
            data-testid="chat-panel-perm-warning-confirm"
            onClick={onConfirm}
          >
            {t(enterprise ? 'chat.config.permission.enterpriseWarning.confirm' : 'chat.config.permission.fullAccessWarning.confirm')}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
