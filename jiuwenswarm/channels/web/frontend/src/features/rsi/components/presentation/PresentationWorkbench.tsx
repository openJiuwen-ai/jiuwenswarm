import type { PptBrief, PptBriefQuestionItem } from '../../pptBriefForm';
/**
 * Presentation RSI 工作台：缩略图 + 16:9 预览 + 版本条 + 右侧反馈。
 * P0：workbench.get / version 切换 / render 重试；反馈先本地录入列表（待 P1 RPC）。
 */
import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { RsiTaskGetResult } from '../../types';
import { useRsiStore } from '../../rsiStore';
import {
  pptBriefAnswer,
  pptVersionList,
  pptWorkbenchGet,
  pptWorkbenchRender,
  type PptContentPage,
  type PptEvaluationSummary,
  type PptOutlineSlide,
  type PptRenderStatus,
  type PptSlideInfo,
  type PptVersionInfo,
  type PptWorkbenchResult,
} from '../../pptRsiApi';
import { rsiTrainingResume } from '../../rsiApi';
import { resolvePresentationPreviewUrl } from '../../pptLocalSim';
import { usePptRsiEvents } from '../../usePptRsiEvents';
import { BriefConfirmDialog } from './BriefConfirmDialog';
import { FeedbackSidePanel, type PptFeedbackItem } from './FeedbackSidePanel';
import { SlideStage } from './SlideStage';
import { SlideThumbRail } from './SlideThumbRail';
import { VersionTabs } from './VersionTabs';

const BRIEF_WAIT_REASONS = new Set([
  'brief_questions',
  'outline',
  'content',
]);

interface PresentationWorkbenchProps {
  task: RsiTaskGetResult;
  /** 与顶栏「下载 PPTX」同逻辑：有幻灯片/可下载产物且非 Brief 内嵌阶段时为 true。 */
  onArtifactReadyChange?: (ready: boolean) => void;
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
  briefQuestion: string | null;
  briefRevision: number;
  brief: PptBrief | null;
  briefQuestions: PptBriefQuestionItem[];
  outline: PptOutlineSlide[] | null;
  contentPages: PptContentPage[] | null;
  waitReason: string | null;
  requirement: string | null;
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
        briefQuestion: payload.brief_question?.trim() || null,
        briefRevision: payload.brief_revision ?? 0,
        brief: payload.brief ?? null,
        briefQuestions: payload.brief_questions ?? [],
        outline: payload.outline ?? null,
        contentPages: payload.content_pages ?? null,
        waitReason: payload.wait_reason ?? null,
        requirement: payload.requirement?.trim() || null,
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
  briefQuestion: null,
  briefRevision: 0,
  brief: null,
  briefQuestions: [],
  outline: null,
  contentPages: null,
  waitReason: null,
  requirement: null,
  focusTarget: null,
  notice: null,
  slideFeedback: [],
  globalFeedback: [],
};

export function PresentationWorkbench({ task, onArtifactReadyChange }: PresentationWorkbenchProps) {
  const { t } = useTranslation();
  const [state, dispatch] = useReducer(reducer, initialState);
  const noticeTimer = useRef<number | null>(null);
  // 用户点过版本后钉住；RUNNING 轮询不得悄悄跳到最新 Vn。
  const pinnedArtifactRef = useRef<string | null>(null);
  const refreshSeqRef = useRef(0);
  const patchTaskStatus = useRsiStore((s) => s.patchTaskStatus);
  const refreshDetail = useRsiStore((s) => s.refreshDetail);
  const [briefOpen, setBriefOpen] = useState(false);
  const [briefSubmitting, setBriefSubmitting] = useState(false);
  const [briefError, setBriefError] = useState<string | null>(null);

  const showNotice = useCallback((message: string) => {
    dispatch({ type: 'notice', message });
    if (noticeTimer.current) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => dispatch({ type: 'notice', message: null }), 1600);
  }, []);

  const refresh = useCallback(
    async (artifactId?: string, keepSlideIndex = true) => {
      const requested = artifactId ?? pinnedArtifactRef.current ?? undefined;
      const seq = ++refreshSeqRef.current;
      dispatch({ type: 'load_start' });
      try {
        let result = await pptWorkbenchGet({
          task_id: task.task_id,
          artifact_id: requested,
        });
        if (seq !== refreshSeqRef.current) return;
        const pinned = pinnedArtifactRef.current;
        // 钉住版本时若服务端回落到最新版，按钉住 id 再拉一次，避免 V0→V2 跳动。
        if (
          pinned &&
          result.artifact_id !== pinned &&
          result.versions.some((item) => item.artifact_id === pinned)
        ) {
          result = await pptWorkbenchGet({
            task_id: task.task_id,
            artifact_id: pinned,
          });
          if (seq !== refreshSeqRef.current) return;
        }
        dispatch({ type: 'load_ok', payload: result, keepSlideIndex });
      } catch (error) {
        if (seq !== refreshSeqRef.current) return;
        dispatch({
          type: 'load_err',
          message: error instanceof Error ? error.message : String(error),
        });
      }
    },
    [task.task_id],
  );

  useEffect(() => {
    pinnedArtifactRef.current = null;
    refreshSeqRef.current += 1;
    void refresh(undefined, false);
    void pptVersionList(task.task_id)
      .then((versions) => dispatch({ type: 'set_versions', versions }))
      .catch(() => undefined);
  }, [refresh, task.task_id]);

  // 只认 workbench.wait_reason；不要用 failure_reason 残留文案误开弹窗。
  const briefWaiting = useMemo(
    () => BRIEF_WAIT_REASONS.has(String(state.waitReason || '').trim()),
    [state.waitReason],
  );

  // 创建后、问卷尚未返回前：brief 为空且无 wait_reason，直接进入「意图洞察」思考态。
  // 确认 Brief 后进入生成时 brief 已有值，不会误开。
  const insightPending = useMemo(
    () =>
      task.status === 'RUNNING' &&
      !briefWaiting &&
      !state.waitReason &&
      !state.brief &&
      state.briefQuestions.length === 0,
    [briefWaiting, state.brief, state.briefQuestions.length, state.waitReason, task.status],
  );

  // 进入 PAUSED 后必须重拉 workbench：首次 get 常早于 WAIT_USER 写入 question。
  useEffect(() => {
    if (task.status !== 'PAUSED') return;
    void refresh(pinnedArtifactRef.current ?? undefined, true);
  }, [refresh, task.status, task.task_id]);

  // 优化过程中轮询 workbench；意图洞察等待问卷时加快刷新。
  useEffect(() => {
    if (task.status !== 'RUNNING') return;
    let cancelled = false;
    let timer = 0;
    const intervalMs = insightPending ? 1500 : 4000;
    const tick = async () => {
      try {
        // 已钉住则继续看当前 tab；未钉住才跟随最新产物。
        await refresh(pinnedArtifactRef.current ?? undefined, true);
      } finally {
        if (!cancelled) timer = window.setTimeout(tick, intervalMs);
      }
    };
    timer = window.setTimeout(tick, insightPending ? 600 : 4000);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [insightPending, refresh, task.status, task.task_id]);

  const onRenderEvent = useCallback(
    (event: { task_id: string; artifact_id?: string; status: PptRenderStatus }) => {
      dispatch({ type: 'set_render', status: event.status });
      if (event.status === 'ready' || event.status === 'failed') {
        const pinned = pinnedArtifactRef.current;
        void refresh(pinned ?? event.artifact_id ?? undefined, true);
      }
    },
    [refresh],
  );

  usePptRsiEvents(true, task.task_id, onRenderEvent);

  useEffect(() => {
    const needsBrief =
      (briefWaiting || insightPending) && (task.status === 'PAUSED' || task.status === 'RUNNING');
    setBriefOpen(needsBrief);
    if (!needsBrief) setBriefError(null);
    // waitReason 变化（问卷 → 最终确认）也要重开弹窗，不能只看 briefWaiting 布尔值。
  }, [briefWaiting, insightPending, state.waitReason, task.status]);

  // 「继续任务」：确有 Brief 等待才开弹窗，否则直接 resume。
  useEffect(() => {
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<{ taskId?: string }>).detail;
      if (detail?.taskId && detail.taskId !== task.task_id) return;
      void (async () => {
        const latest = await pptWorkbenchGet({
          task_id: task.task_id,
          artifact_id: pinnedArtifactRef.current ?? undefined,
        });
        dispatch({ type: 'load_ok', payload: latest, keepSlideIndex: true });
        const waiting = BRIEF_WAIT_REASONS.has(String(latest.wait_reason || '').trim());
        if (waiting) {
          setBriefOpen(true);
          return;
        }
        setBriefOpen(false);
        try {
          const res = await rsiTrainingResume(task.task_id);
          patchTaskStatus(task.task_id, res.status as typeof task.status);
          await refreshDetail(task.task_id);
          await refresh(pinnedArtifactRef.current ?? undefined, true);
        } catch (error) {
          showNotice(error instanceof Error ? error.message : String(error));
        }
      })();
    };
    window.addEventListener('rsi-ppt-open-brief', handler);
    return () => window.removeEventListener('rsi-ppt-open-brief', handler);
  }, [patchTaskStatus, refresh, refreshDetail, showNotice, task.task_id]);

  const handleBriefSubmit = useCallback(
    async (
      revision: number,
      questionAnswers?: Record<string, string | string[]>,
      outline?: PptOutlineSlide[],
      contentPages?: PptContentPage[],
    ) => {
      setBriefSubmitting(true);
      setBriefError(null);
      try {
        const res = await pptBriefAnswer({
          task_id: task.task_id,
          ...(questionAnswers ? { question_answers: questionAnswers } : {}),
          ...(outline ? { outline } : {}),
          ...(contentPages ? { content_pages: contentPages } : {}),
          brief_revision: revision,
        });
        patchTaskStatus(task.task_id, res.status as typeof task.status);
        await refreshDetail(task.task_id);
        const latest = await pptWorkbenchGet({
          task_id: task.task_id,
          artifact_id: pinnedArtifactRef.current ?? undefined,
        });
        dispatch({ type: 'load_ok', payload: latest, keepSlideIndex: true });
        setBriefOpen(false);
        const waiting = latest.wait_reason;
        showNotice(
          waiting === 'outline'
            ? '大纲已生成，请确认或修改'
            : waiting === 'content'
              ? '内容已生成，请确认或精简'
              : questionAnswers
                ? '意图已确认，开始梳理大纲'
                : t('rsi.pptWorkbench.briefSubmitted'),
        );
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        if (message.includes('已确认') || message.includes('不在等待')) {
          setBriefOpen(false);
          setBriefError(null);
          showNotice(
            t('rsi.pptWorkbench.briefAlreadyConfirmed', { defaultValue: 'Brief 已确认，继续生成中' }),
          );
          await refreshDetail(task.task_id);
          await refresh(undefined, true);
          return;
        }
        setBriefError(message);
      } finally {
        setBriefSubmitting(false);
      }
    },
    [patchTaskStatus, refresh, refreshDetail, showNotice, t, task.task_id],
  );

  const activeVersion = useMemo(
    () => state.versions.find((item) => item.artifact_id === state.artifactId) ?? state.versions[0],
    [state.versions, state.artifactId],
  );

  // 顶栏/侧栏评分只跟当前版本走；未评估版本不回落到其它版本/全局分数。
  const displayEvaluation = useMemo(() => {
    const fromVersion = activeVersion?.evaluation_summary;
    const versionScore = activeVersion?.score ?? fromVersion?.total_score ?? null;
    // 当前版本尚无自己的分数时显示「—」，不要借用 V0/全局 evaluation。
    if (versionScore == null && fromVersion?.total_score == null) return null;
    const base = fromVersion;
    if (base != null && (versionScore == null || Number(base.total_score) === Number(versionScore))) {
      return base;
    }
    return {
      total_score: versionScore,
      instruction_following:
        fromVersion?.instruction_following ?? fromVersion?.content ?? null,
      presentation_quality:
        fromVersion?.presentation_quality ?? fromVersion?.visual ?? null,
      content: fromVersion?.content ?? fromVersion?.instruction_following ?? null,
      visual: fromVersion?.visual ?? fromVersion?.presentation_quality ?? null,
      story: fromVersion?.story ?? null,
    };
  }, [activeVersion?.evaluation_summary, activeVersion?.score]);

  const currentSlide = state.slides.find((slide) => slide.index === state.slideIndex) ?? state.slides[0] ?? null;
  // 多版本产物优先用 workbench download_url（含 artifact_id）；仅无生成稿时才回落基线路径。
  const pptxPath = task.config.artifact_path;
  const pptxUrl = useMemo(() => {
    const download = state.downloadUrl?.trim();
    if (download) return download;
    const path = pptxPath?.trim();
    if (path) return resolvePresentationPreviewUrl(path);
    return '';
  }, [pptxPath, state.downloadUrl]);
  const pptxTitle = useMemo(() => {
    const version = activeVersion?.version;
    if (version) return `${version}.pptx`;
    const path = pptxPath?.trim();
    if (path) return path.split(/[\\/]/).pop() || path;
    return 'presentation.pptx';
  }, [activeVersion?.version, pptxPath]);
  const showRealPptx = Boolean(pptxUrl) && state.renderStatus === 'ready';
  const showBriefInline = briefOpen && (briefWaiting || insightPending);
  // 意图洞察 / 大纲阶段不展示空顶栏；等有幻灯片或可下载产物后再显示。
  const showWorkbenchMeta =
    !showBriefInline && (showRealPptx || Boolean(state.downloadUrl) || state.slides.length > 0);

  useEffect(() => {
    onArtifactReadyChange?.(showWorkbenchMeta);
  }, [onArtifactReadyChange, showWorkbenchMeta]);

  const handleVersionSelect = useCallback(
    (version: PptVersionInfo) => {
      pinnedArtifactRef.current = version.artifact_id;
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
      {showWorkbenchMeta ? (
        <div className="rsi-ppt-workbench__meta">
          <span>{activeVersion?.version ?? activeVersion?.label ?? '—'}</span>
          <span>
            {t('rsi.pptWorkbench.totalScore')} {displayEvaluation?.total_score ?? '—'}
          </span>
          <span>{t('rsi.pptWorkbench.pageOf', { current: state.slides.length ? state.slideIndex + 1 : 0, total: state.slides.length })}</span>
          <span>{t('rsi.pptWorkbench.openIssueCount', { count: state.openIssueCount })}</span>
          {state.downloadUrl ? (
            <a className="rsi-ppt-workbench__download" href={state.downloadUrl}>
              {t('rsi.pptWorkbench.downloadPptx')}
            </a>
          ) : null}
        </div>
      ) : null}

      {state.loading && !state.slides.length ? (
        <div className="rsi-loading">{t('rsi.list.loading', { defaultValue: '加载中…' })}</div>
      ) : null}

      {state.error ? <div className="rsi-ppt-workbench__error">{state.error}</div> : null}

      <div className={
        'rsi-ppt-body'
        + (showRealPptx && !showBriefInline ? ' rsi-ppt-body--real' : '')
        + (showBriefInline ? ' rsi-ppt-body--brief' : '')
      }>
        {!showRealPptx && !showBriefInline ? (
          <SlideThumbRail
            slides={state.slides}
            activeIndex={currentSlide?.index ?? 0}
            onSelect={(index) => dispatch({ type: 'set_slide', index })}
          />
        ) : null}

        <main className="rsi-ppt-stage">
          {showBriefInline ? (
            <BriefConfirmDialog
              embedded
              open
              questions={state.briefQuestions}
              outline={state.outline}
              contentPages={state.contentPages}
              waitReason={insightPending ? 'brief_questions' : state.waitReason}
              insightPending={insightPending}
              requirement={state.requirement || task.config.optimization_instruction}
              onQuestionsSubmit={(answers, revision) => void handleBriefSubmit(revision, answers)}
              onOutlineSubmit={(slides, revision) => void handleBriefSubmit(revision, undefined, slides)}
              onContentSubmit={(pages, revision) => void handleBriefSubmit(revision, undefined, undefined, pages)}
              revision={state.briefRevision}
              submitting={briefSubmitting}
              error={briefError}
              onClose={() => {
                if (!briefSubmitting && !insightPending) setBriefOpen(false);
              }}
            />
          ) : (
            <>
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
            </>
          )}
        </main>

        {!showBriefInline ? (
          <FeedbackSidePanel
            evaluation={displayEvaluation}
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
        ) : null}
      </div>
    </div>
  );
}
