import { useTranslation } from 'react-i18next';
import { PresentationPreview } from '../../../../components/ArtifactsPanel/PresentationPreview';
import type { PptRenderStatus, PptSlideInfo } from '../../pptRsiApi';
import { buildPptFullscreenWindowUrl } from './PptFullscreenWindow';

interface SlideStageProps {
  slide: PptSlideInfo | null;
  slideIndex: number;
  total: number;
  versionLabel: string;
  renderStatus: PptRenderStatus;
  suspended?: boolean;
  /** 真 PPTX 可 fetch 的 URL；有值时优先用 Artifacts PresentationPreview 打开。 */
  pptxUrl?: string | null;
  pptxTitle?: string;
  pptxArtifactId?: string;
  onAccept: () => void;
  onSlideFeedback: () => void;
  onGlobalFeedback: () => void;
  onRetryRender: () => void;
}

export function SlideStage({
  slide,
  slideIndex,
  total,
  versionLabel,
  renderStatus,
  suspended = false,
  pptxUrl = null,
  pptxTitle = 'presentation.pptx',
  pptxArtifactId = 'ppt-preview',
  onAccept,
  onSlideFeedback,
  onGlobalFeedback,
  onRetryRender,
}: SlideStageProps) {
  const { t } = useTranslation();
  const locked = Boolean(slide?.locked);
  // 只有渲染完成才拉 PPTX。生成中的 download_url 指向还不存在的文件，提前打开会显示下载失败。
  const useRealPptx = Boolean(pptxUrl) && renderStatus === 'ready';
  const showPending = !suspended && !useRealPptx && renderStatus === 'pending';
  const showFailed = !suspended && renderStatus === 'failed';
  const showContent = useRealPptx || renderStatus === 'ready';

  const openInNewWindow = () => {
    if (!pptxUrl) return;
    const href = buildPptFullscreenWindowUrl({
      url: pptxUrl,
      title: pptxTitle,
      artifactId: pptxArtifactId,
    });
    window.open(href, '_blank', 'noopener,noreferrer');
  };

  return (
    <div className={'rsi-ppt-preview-wrap' + (useRealPptx ? ' rsi-ppt-preview-wrap--real' : '')}>
      <div
        className={
          'rsi-ppt-slide' +
          (locked ? ' is-locked' : '') +
          (useRealPptx ? ' rsi-ppt-slide--real' : '')
        }
      >
        {locked ? <div className="rsi-ppt-slide__badge">{t('rsi.pptWorkbench.accepted')}</div> : null}

        {showPending ? (
          <div className="rsi-ppt-slide__state">{t('rsi.pptWorkbench.renderPending')}</div>
        ) : null}

        {showFailed ? (
          <div className="rsi-ppt-slide__state">
            <div>{t('rsi.pptWorkbench.renderFailed')}</div>
            <button type="button" className="rsi-btn rsi-btn--primary" onClick={onRetryRender}>
              {t('rsi.pptWorkbench.retryRender')}
            </button>
          </div>
        ) : null}

        {showContent ? (
          useRealPptx ? (
            <div className="rsi-ppt-slide__real">
              <PresentationPreview
                artifactId={pptxArtifactId}
                url={pptxUrl!}
                title={pptxTitle}
                compact
                thumbnails="left"
              />
            </div>
          ) : slide?.preview_url ? (
            <img className="rsi-ppt-slide__img" src={slide.preview_url} alt={slide.title} />
          ) : (
            <>
              <div className="rsi-ppt-slide__kicker">
                {t('rsi.pptWorkbench.pageOf', { current: slideIndex + 1, total })} · {versionLabel}
              </div>
              <div className="rsi-ppt-slide__title">{slide?.title ?? '—'}</div>
              <div className="rsi-ppt-slide__hint">{t('rsi.pptWorkbench.mockPreviewHint')}</div>
            </>
          )
        ) : null}
      </div>

      <div className={'rsi-ppt-toolbar' + (useRealPptx ? ' rsi-ppt-toolbar--real' : '')}>
        {!useRealPptx ? (
          <div className="rsi-ppt-toolbar__page">
            {t('rsi.pptWorkbench.pageOf', {
              current: Math.min(slideIndex + 1, Math.max(total, 1)),
              total,
            })}
          </div>
        ) : (
          <button
            type="button"
            className="rsi-btn rsi-ppt-toolbar__open"
            onClick={openInNewWindow}
          >
            {t('rsi.pptWorkbench.openFullscreen')}
          </button>
        )}
        <button type="button" className="rsi-btn rsi-btn--primary" onClick={onAccept} disabled={locked}>
          {locked ? t('rsi.pptWorkbench.accepted') : t('rsi.pptWorkbench.acceptSlide')}
        </button>
        <button type="button" className="rsi-btn" onClick={onSlideFeedback}>
          {t('rsi.pptWorkbench.slideFeedback')}
        </button>
        <button type="button" className="rsi-btn" onClick={onGlobalFeedback}>
          {t('rsi.pptWorkbench.globalFeedback')}
        </button>
      </div>
    </div>
  );
}
