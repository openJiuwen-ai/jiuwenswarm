/**
 * Brief 确认弹窗：展示 ppt_opt WAIT_USER 追问，提交后继续生成。
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

interface BriefConfirmDialogProps {
  open: boolean;
  question: string;
  submitting?: boolean;
  error?: string | null;
  onSubmit: (answer: string) => void;
  onClose?: () => void;
}

export function BriefConfirmDialog({
  open,
  question,
  submitting = false,
  error = null,
  onSubmit,
  onClose,
}: BriefConfirmDialogProps) {
  const { t } = useTranslation();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [answer, setAnswer] = useState('');

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    try {
      if (open && !dialog.open) dialog.showModal();
      if (!open && dialog.open) dialog.close();
    } catch {
      // showModal 在部分嵌套/未挂载时会抛错；回落 open 属性。
      if (open) dialog.setAttribute('open', '');
      else dialog.removeAttribute('open');
    }
  }, [open]);

  useEffect(() => {
    if (open) setAnswer('');
  }, [open, question]);

  return (
    <dialog
      ref={dialogRef}
      className="rsi-brief-dialog"
      aria-labelledby="rsi-brief-title"
      data-testid="rsi-brief-confirm-dialog"
      onCancel={(event) => {
        event.preventDefault();
        if (!submitting) onClose?.();
      }}
      onClick={(event) => {
        if (event.target === dialogRef.current && !submitting) onClose?.();
      }}
    >
      <form
        className="rsi-brief-dialog__inner"
        onSubmit={(event) => {
          event.preventDefault();
          const text = answer.trim();
          if (!text || submitting) return;
          onSubmit(text);
        }}
      >
        <div className="rsi-brief-dialog__header">
          <h2 id="rsi-brief-title">{t('rsi.pptWorkbench.briefConfirmTitle')}</h2>
        </div>
        <p className="rsi-brief-dialog__hint">{t('rsi.pptWorkbench.briefConfirmHint')}</p>
        <div className="rsi-brief-dialog__question">{question}</div>
        <label className="rsi-brief-dialog__label" htmlFor="rsi-brief-answer">
          {t('rsi.pptWorkbench.briefAnswerLabel')}
        </label>
        <textarea
          id="rsi-brief-answer"
          className="rsi-brief-dialog__input"
          rows={4}
          value={answer}
          disabled={submitting}
          placeholder={t('rsi.pptWorkbench.briefAnswerPlaceholder')}
          onChange={(event) => setAnswer(event.target.value)}
        />
        {error ? <div className="rsi-brief-dialog__error">{error}</div> : null}
        <div className="rsi-brief-dialog__actions">
          {onClose ? (
            <button type="button" className="rsi-btn" disabled={submitting} onClick={onClose}>
              {t('rsi.createDialog.cancel', { defaultValue: '取消' })}
            </button>
          ) : null}
          <button type="submit" className="rsi-btn rsi-btn--primary" disabled={submitting || !answer.trim()}>
            {submitting
              ? t('rsi.pptWorkbench.briefSubmitting')
              : t('rsi.pptWorkbench.briefConfirmSubmit')}
          </button>
        </div>
      </form>
    </dialog>
  );
}
