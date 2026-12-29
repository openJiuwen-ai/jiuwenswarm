/**
 * SkillPanel 全局 toast / 进度提示条
 *
 * 从 index.tsx 抽取，结构与样式保持不变。
 */
import { useTranslation } from 'react-i18next';
import { Upload, X } from 'lucide-react';
import type { SkillToastType } from './useSkillToasts';
import type { SkillUploadProgress } from '../../services/skillUploadTransport';

interface SkillToastsProps {
  knowledgeTaskCount: number;
  message: string | null;
  messageType: SkillToastType | null;
  cleanMessage: string;
  onCloseMessage: () => void;
  /** 大包上传进度卡片（#8133）；落盘与安装阶段不提供取消。 */
  uploadProgress: SkillUploadProgress | null;
  /** 上传文件元信息（文件名/大小），用于进度卡片展示。 */
  uploadMeta: { fileName: string; sizeMb: string } | null;
  onCancelUpload: () => void;
}

export function SkillToasts({
  knowledgeTaskCount,
  message,
  messageType,
  cleanMessage,
  onCloseMessage,
  uploadProgress,
  uploadMeta,
  onCancelUpload,
}: SkillToastsProps) {
  const { t } = useTranslation();
  const bannerSlots = (knowledgeTaskCount > 0 ? 1 : 0) + (uploadProgress ? 1 : 0);
  const successTop = (1 + bannerSlots * 3.5) + 'rem';
  const uploadPct = uploadProgress
    ? (uploadProgress.stage === 'uploading' ? (uploadProgress.percent ?? 0) : (uploadProgress.stage === 'reading' ? 0 : 100))
    : 0;
  const uploadStageLabel = uploadProgress
    ? (uploadProgress.stage === 'uploading'
        ? t('skills.uploadProgress.uploadingLabel')
        : t('skills.uploadProgress.' + uploadProgress.stage))
    : '';
  return (
    <>
      {knowledgeTaskCount > 0 && (
        <div
          className="fixed top-4 right-4 z-[9999] rounded-[4px] text-sm text-text shadow-lg flex items-center gap-3 px-4 bg-popover border border-border"
          style={{ width: '564px', height: '40px' }}
          data-testid="skill-panel-knowledge-progress"
        >
          <span className="w-4 h-4 border-2 border-accent border-t-transparent rounded-full animate-spin flex-shrink-0" />
          <span className="flex-1 truncate">
            {knowledgeTaskCount > 1
              ? t('skills.messages.knowledgeSkillCreatingCount', { count: knowledgeTaskCount })
              : t('skills.messages.knowledgeSkillCreating')}
          </span>
        </div>
      )}
      {uploadProgress && (
        <div
          className="fixed right-4 z-[9999] w-[320px] rounded-xl bg-popover border border-border shadow-lg p-3.5"
          style={{ top: knowledgeTaskCount > 0 ? '4.5rem' : '1rem' }}
          data-testid="skill-panel-upload-progress"
        >
          <div className="flex items-center gap-3">
            <span className="w-9 h-9 rounded-lg bg-accent/10 text-accent flex items-center justify-center flex-shrink-0">
              <Upload className="w-[18px] h-[18px]" aria-hidden="true" />
            </span>
            <div className="flex-1 min-w-0">
              <div className="flex items-baseline gap-2">
                <span className="text-sm font-semibold text-text truncate">{uploadMeta?.fileName ?? ''}</span>
                {uploadMeta?.sizeMb && (
                  <span className="text-xs text-text-muted flex-shrink-0">{uploadMeta.sizeMb} MB</span>
                )}
              </div>
              <div className="text-xs text-text-muted truncate">{uploadStageLabel}</div>
            </div>
            {(uploadProgress.stage === 'reading' || uploadProgress.stage === 'uploading') && (
              <button
                type="button"
                onClick={onCancelUpload}
                aria-label={t('skills.uploadProgress.cancel')}
                className="w-7 h-7 rounded-md flex items-center justify-center text-text-muted hover:text-text hover:bg-bg-muted flex-shrink-0"
                data-testid="skill-panel-upload-cancel"
              >
                <X className="w-4 h-4" aria-hidden="true" />
              </button>
            )}
          </div>
          <div className="mt-3 flex items-center gap-2.5">
            <div className="flex-1 h-1.5 rounded-full bg-bg-muted overflow-hidden">
              <div
                className="h-full rounded-full bg-accent transition-[width] duration-150"
                style={{ width: uploadPct + '%' }}
              />
            </div>
            {uploadProgress.stage === 'uploading' && (
              <span className="text-xs font-semibold text-accent tabular-nums w-9 text-right">{uploadProgress.percent ?? 0}%</span>
            )}
          </div>
        </div>
      )}
      {message && messageType === 'success' && (
        <div
          className="fixed right-4 z-[9999] rounded-[4px] text-sm text-text shadow-lg flex items-center gap-3 px-4"
          style={{
            backgroundColor: 'var(--color-feedback-success-toast)',
            maxWidth: '564px',
            height: '40px',
            top: successTop,
          }}
          data-testid="skill-panel-toast"
          data-variant="success"
        >
          <span className="w-4 h-4 rounded-full bg-[var(--color-feedback-success-indicator)] flex items-center justify-center flex-shrink-0">
            <svg className="w-3 h-3 text-text-inverse" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={3} d="M5 13l4 4L19 7" />
            </svg>
          </span>
          <span className="truncate">{cleanMessage}</span>
          <button
            type="button"
            onClick={onCloseMessage}
            className="ml-auto w-5 h-5 flex-shrink-0 flex items-center justify-center hover:bg-card/30 rounded-full "
            data-testid="skill-panel-toast-close-btn"
          >
            <svg className="w-4 h-4 text-text-muted" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      )}
      {message && messageType === 'loading' && knowledgeTaskCount <= 0 && !uploadProgress && (
        <div
          className="fixed top-4 right-4 z-[9999] rounded-[4px] text-sm text-text shadow-lg flex items-center gap-3 px-4 bg-popover border border-border"
          style={{ width: '564px', height: '40px' }}
          data-testid="skill-panel-toast"
          data-variant="loading"
        >
          <span className="w-4 h-4 border-2 border-accent border-t-transparent rounded-full animate-spin flex-shrink-0" />
          {cleanMessage}
        </div>
      )}
      {message && messageType === 'info' && knowledgeTaskCount <= 0 && !uploadProgress && (
        <div
          className="fixed top-4 right-4 z-[9999] rounded-[4px] text-sm text-text shadow-lg flex items-center gap-3 px-4 bg-popover border border-border"
          style={{ width: '564px', height: '40px' }}
          data-testid="skill-panel-toast"
          data-variant="info"
        >
          <span className="w-4 h-4 rounded-full bg-accent flex items-center justify-center flex-shrink-0 text-[10px] font-bold leading-none text-text-inverse">
            i
          </span>
          {cleanMessage}
        </div>
      )}
    </>
  );
}
