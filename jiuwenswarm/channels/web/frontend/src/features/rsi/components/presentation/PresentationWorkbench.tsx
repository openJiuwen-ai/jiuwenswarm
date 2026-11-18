/**
 * Presentation RSI 工作台：缩略图 + 16:9 预览 + 版本条 + 右侧反馈。
 * P0：workbench.get / version 切换 / render 重试；反馈先本地录入列表（待 P1 RPC）。
 */
import { useCallback, useEffect, useMemo, useReducer, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import type { RsiTaskGetResult } from '../../types';
import {
  pptVersionList,
  pptWorkbenchGet,
  pptWorkbenchRender,
  type PptEvaluationSummary,
  type PptRenderStatus,
  type PptSlideInfo,
  type PptVersionInfo,
  type PptWorkbenchResult,
} from '../../pptRsiApi';
import { resolvePresentationPreviewUrl } from '../../pptLocalSim';
import { usePptRsiEvents } from '../../usePptRsiEvents';
import { FeedbackSidePanel, type PptFeedbackItem } from './FeedbackSidePanel';
import { SlideStage } from './SlideStage';
import { SlideThumbRail } from './SlideThumbRail';
import { VersionTabs } from './VersionTabs';

interface PresentationWorkbenchProps {
  task: RsiTaskGetResult;
}

interface WorkbenchState {
  loading: boolean;
  error: string | null;
  artifactId: string;
  versions: PptVersionInfo[];
  slides: PptSlideInfo[];
  slideIndex: number;
  evaluation: PptEvaluationSummary | null;
  openIssueCount: number;
  renderStatus: PptRenderStatus;
  downloadUrl: string | null;
  focusTarget: 'slide' | 'global' | null;
  notice: string | null;
  slideFeedback: PptFeedbackItem[];
  globalFeedback: PptFeedbackItem[];
}

type Action =
  | { type: 'load_start' }
  | { type: 'load_ok'; payload: PptWorkbenchResult; keepSlideIndex?: boolean }
  | { type: 'load_err'; message: string }
  | { type: 'set_slide'; index: number }
  | { type: 'set_versions'; versions: PptVersionInfo[] }
  | { type: 'set_render'; status: PptRenderStatus }
  | { type: 'accept_slide' }
  | { type: 'notice'; message: string | null }
  | { type: 'focus'; target: 'slide' | 'global' | null }
  | { type: 'add_slide_feedback'; item: PptFeedbackItem }
  | { type: 'add_global_feedback'; item: PptFeedbackItem };

function isUsableImageUrl(url: string | null | undefined): boolean {
  if (!url) return false;
  // 后端 HTTP 资源未落地前，占位 /api/ppt-rsi 路径会裂图；改用标题预览。
  if (url.startsWith('/api/ppt-rsi/')) return false;
  return true;
}

function sanitizeWorkbench(result: PptWorkbenchResult): PptWorkbenchResult {
  return {
    ...result,
    slides: result.slides.map((slide) => ({
      ...slide,
      thumb_url: isUsableImageUrl(slide.thumb_url) ? slide.thumb_url : null,
      preview_url: isUsableImageUrl(slide.preview_url) ? slide.preview_url : null,
    })),
  };
}

function reducer(state: WorkbenchState, action: Action): WorkbenchState {
  switch (action.type) {
    case 'load_start':
      return { ...state, loading: true, error: null };
    case 'load_ok': {
      const payload = sanitizeWorkbench(action.payload);
      const nextIndex = action.keepSlideIndex
        ? Math.min(state.slideIndex, Math.max(payload.slides.length - 1, 0))
        : 0;
      return {
        ...state,
        loading: false,
        error: null,
        artifactId: payload.artifact_id,
        versions: payload.versions.length ? payload.versions : state.versions,
        slides: payload.slides,
        slideIndex: nextIndex,
        evaluation: payload.evaluation_summary,
        openIssueCount: payload.open_issue_count,
        renderStatus: payload.render_status,
        downloadUrl: payload.download_url ?? null,
      };
    }
    case 'load_err':
      return { ...state, loading: false, error: action.message };
    case 'set_slide':
      return { ...state, slideIndex: action.index, focusTarget: null };
    case 'set_versions':
      return { ...state, versions: action.versions };
    case 'set_render':
      return { ...state, renderStatus: action.status };
    case 'accept_slide': {
      const slides = state.slides.map((slide) =>
        slide.index === state.slideIndex ? { ...slide, locked: true } : slide,
      );
      return { ...state, slides };
    }
    case 'notice':
      return { ...state, notice: action.message };
    case 'focus':
      return { ...state, focusTarget: action.target };
    case 'add_slide_feedback':
      return { ...state, slideFeedback: [action.item, ...state.slideFeedback] };
    case 'add_global_feedback':
      return { ...state, globalFeedback: [action.item, ...state.globalFeedback] };
    default:
      return state;
  }
}

const initialState: WorkbenchState = {
  loading: true,
  error: null,
  artifactId: '',
  versions: [],
  slides: [],
  slideIndex: 0,
  evaluation: null,
  openIssueCount: 0,
  renderStatus: 'pending',
  downloadUrl: null,
  focusTarget: null,
  notice: null,
  slideFeedback: [],
  globalFeedback: [],
};

export function PresentationWorkbench({ task }: PresentationWorkbenchProps) {
  const { t } = useTranslation();
  const [state, dispatch] = useReducer(reducer, initialState);
  const noticeTimer = useRef<number | null>(null);

  const showNotice = useCallback((message: string) => {
    dispatch({ type: 'notice', message });
    if (noticeTimer.current) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => dispatch({ type: 'notice', message: null }), 1600);
  }, []);

  const refresh = useCallback(
    async (artifactId?: string, keepSlideIndex = true) => {
      dispatch({ type: 'load_start' });
      try {
        const result = await pptWorkbenchGet({
          task_id: task.task_id,
          artifact_id: artifactId,
        });
        dispatch({ type: 'load_ok', payload: result, keepSlideIndex });
      } catch (error) {
        dispatch({
          type: 'load_err',
          message: error instanceof Error ? error.message : String(error),
        });
      }
    },
    [task.task_id],
  );

  useEffect(() => {
    void refresh(undefined, false);
    void pptVersionList(task.task_id)
      .then((versions) => dispatch({ type: 'set_versions', versions }))
      .catch(() => undefined);
  }, [refresh, task.task_id]);

  const onRenderEvent = useCallback(
    (event: { task_id: string; artifact_id?: string; status: PptRenderStatus }) => {
      dispatch({ type: 'set_render', status: event.status });
      if (event.status === 'ready' || event.status === 'failed') {
        void refresh(event.artifact_id ?? (state.artifactId || undefined), true);
      }
    },
    [refresh, state.artifactId],
  );

  usePptRsiEvents(true, task.task_id, onRenderEvent);

  const activeVersion = useMemo(
    () => state.versions.find((item) => item.artifact_id === state.artifactId) ?? state.versions[0],
    [state.versions, state.artifactId],
  );

  const currentSlide = state.slides.find((slide) => slide.index === state.slideIndex) ?? state.slides[0] ?? null;
  const pptxPath = task.config.artifact_path;
  const pptxUrl = useMemo(() => resolvePresentationPreviewUrl(pptxPath), [pptxPath]);
  const pptxTitle = useMemo(() => {
    const path = pptxPath?.trim();
    if (!path) return 'huang-renxun.pptx';
    return path.split(/[\\/]/).pop() || path;
  }, [pptxPath]);
  const showRealPptx = Boolean(pptxUrl) && state.renderStatus === 'ready';

  const handleVersionSelect = useCallback(
    (version: PptVersionInfo) => {
      void refresh(version.artifact_id, true);
      showNotice(version.label ?? version.version);
    },
    [refresh, showNotice],
  );

  const handleRetryRender = useCallback(async () => {
    dispatch({ type: 'set_render', status: 'pending' });
    try {
      await pptWorkbenchRender({ task_id: task.task_id, artifact_id: state.artifactId || undefined });
      await refresh(state.artifactId || undefined, true);
    } catch (error) {
      dispatch({ type: 'set_render', status: 'failed' });
      showNotice(error instanceof Error ? error.message : String(error));
    }
  }, [refresh, showNotice, state.artifactId, task.task_id]);

  return (
    <div className="rsi-ppt-workbench" data-testid="rsi-ppt-workbench">
      <div className="rsi-ppt-workbench__meta">
        <span>{activeVersion?.label ?? activeVersion?.version ?? '—'}</span>
        <span>
          {t('rsi.pptWorkbench.totalScore')} {state.evaluation?.total_score ?? '—'}
        </span>
        <span>{t('rsi.pptWorkbench.pageOf', { current: state.slides.length ? state.slideIndex + 1 : 0, total: state.slides.length })}</span>
        <span>{t('rsi.pptWorkbench.openIssueCount', { count: state.openIssueCount })}</span>
        {state.downloadUrl ? (
          <a className="rsi-ppt-workbench__download" href={state.downloadUrl}>
            {t('rsi.pptWorkbench.downloadPptx')}
          </a>
        ) : null}
      </div>

      {state.loading && !state.slides.length ? (
        <div className="rsi-loading">{t('rsi.list.loading', { defaultValue: '加载中…' })}</div>
      ) : null}

      {state.error ? <div className="rsi-ppt-workbench__error">{state.error}</div> : null}

      <div className={'rsi-ppt-body' + (showRealPptx ? ' rsi-ppt-body--real' : '')}>
        {!showRealPptx ? (
          <SlideThumbRail
            slides={state.slides}
            activeIndex={currentSlide?.index ?? 0}
            onSelect={(index) => dispatch({ type: 'set_slide', index })}
          />
        ) : null}

        <main className="rsi-ppt-stage">
          <VersionTabs
            versions={state.versions}
            activeArtifactId={state.artifactId}
            onSelect={handleVersionSelect}
            onOpenProcessTree={() => showNotice(t('rsi.pptWorkbench.processTreeSoon'))}
          />
          <SlideStage
            slide={currentSlide}
            slideIndex={currentSlide?.index ?? 0}
            total={state.slides.length}
            versionLabel={activeVersion?.label ?? activeVersion?.version ?? ''}
            renderStatus={state.renderStatus}
            pptxUrl={pptxUrl}
            pptxTitle={pptxTitle}
            pptxArtifactId={task.task_id}
            onAccept={() => {
              dispatch({ type: 'accept_slide' });
              showNotice(t('rsi.pptWorkbench.accepted'));
            }}
            onSlideFeedback={() => dispatch({ type: 'focus', target: 'slide' })}
            onGlobalFeedback={() => dispatch({ type: 'focus', target: 'global' })}
            onRetryRender={() => void handleRetryRender()}
          />
        </main>

        <FeedbackSidePanel
          evaluation={state.evaluation}
          openIssueCount={state.openIssueCount}
          slideFeedback={state.slideFeedback.filter(
            (item) => item.slideIndex == null || item.slideIndex === (currentSlide?.index ?? 0),
          )}
          globalFeedback={state.globalFeedback}
          activeSlideIndex={currentSlide?.index ?? 0}
          focusTarget={state.focusTarget}
          toastMessage={state.notice}
          onSubmitSlideFeedback={(text) => {
            const slideIndex = currentSlide?.index ?? 0;
            dispatch({
              type: 'add_slide_feedback',
              item: {
                id: `sf_${Date.now()}`,
                title: t('rsi.pptWorkbench.pageOf', {
                  current: slideIndex + 1,
                  total: Math.max(state.slides.length, 1),
                }),
                text,
                createdAt: new Date().toISOString(),
                slideIndex,
              },
            });
            showNotice(t('rsi.pptWorkbench.feedbackSubmitted'));
          }}
          onSubmitGlobalFeedback={(text) => {
            dispatch({
              type: 'add_global_feedback',
              item: {
                id: `gf_${Date.now()}`,
                title: t('rsi.pptWorkbench.globalFeedback'),
                text,
                createdAt: new Date().toISOString(),
              },
            });
            showNotice(t('rsi.pptWorkbench.feedbackSubmitted'));
          }}
        />
      </div>
    </div>
  );
}
