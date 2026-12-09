import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { PresentationPreview } from '../../../../components/ArtifactsPanel/PresentationPreview';
import '../../styles/rsi.css';

/** 独立窗口：只渲染 PPT 预览，由 ?ppt_fs=1&url=... 进入。 */
export function PptFullscreenWindow() {
  const { t } = useTranslation();
  const { url, title, artifactId } = useMemo(() => {
    const params = new URLSearchParams(window.location.search);
    return {
      url: params.get('url')?.trim() || '',
      title: params.get('title')?.trim() || 'presentation.pptx',
      artifactId: params.get('artifactId')?.trim() || 'ppt-fs',
    };
  }, []);

  return (
    <div className="rsi-ppt-fullscreen rsi-ppt-fullscreen--window" data-testid="rsi-ppt-fullscreen-window">
      <div className="rsi-ppt-fullscreen__bar">
        <span className="rsi-ppt-fullscreen__title">{title}</span>
        <button
          type="button"
          className="rsi-btn rsi-ppt-fullscreen__close"
          onClick={() => window.close()}
        >
          {t('rsi.pptWorkbench.closeFullscreen')}
        </button>
      </div>
      <div className="rsi-ppt-fullscreen__body">
        {url ? (
          <PresentationPreview artifactId={artifactId} url={url} title={title} thumbnails="left" />
        ) : (
          <div className="rsi-ppt-slide__state">{t('rsi.pptWorkbench.renderFailed')}</div>
        )}
      </div>
    </div>
  );
}

export function isPptFullscreenWindowRequest(search = window.location.search): boolean {
  return new URLSearchParams(search).get('ppt_fs') === '1';
}

export function buildPptFullscreenWindowUrl(input: {
  url: string;
  title: string;
  artifactId?: string;
}): string {
  const target = new URL(window.location.href);
  target.search = '';
  target.hash = '';
  target.searchParams.set('ppt_fs', '1');
  target.searchParams.set('url', input.url);
  target.searchParams.set('title', input.title);
  if (input.artifactId) target.searchParams.set('artifactId', input.artifactId);
  return target.toString();
}
