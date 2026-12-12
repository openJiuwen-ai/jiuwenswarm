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
import { formatPresentationScore } from '../../rsiPresentation';
import { usePptRsiEvents } from '../../usePptRsiEvents';
import { BriefConfirmDialog } from './BriefConfirmDialog';
import { serverStep, stepRank, StepRail, type PptStep } from './StepRail';
import { FeedbackSidePanel, type PptFeedbackItem } from './FeedbackSidePanel';
import { SlideStage } from './SlideStage';
import { SlideThumbRail } from './SlideThumbRail';
import { VersionTabs } from './VersionTabs';
import { PptComparisonDialog } from './PptComparisonDialog';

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
  pptBackend: 'html' | 'relay_native';
  hostStatus: string | null;
  downloadUrl: string | null;
  briefQuestion: string | null;
  briefRevision: number;
  brief: PptBrief | null;
  briefQuestions: PptBriefQuestionItem[];
  briefAnswers: Record<string, string | string[]>;
  outline: PptOutlineSlide[] | null;
  contentPages: PptContentPage[] | null;
  waitReason: string | null;
  flowStatus: string | null;
  stageThought: string | null;
  requirement: string | null;
  focusTarget: 'slide' | 'global' | null;
  notice: string | null;
  slideFeedback: PptFeedbackItem[];
  globalFeedback: PptFeedbackItem[];
}

type Action =
  | { type: 'reset' }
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
  | { type: 'add_global_feedback'; item: PptFeedbackItem }
  | {
      type: 'remember';
      briefAnswers?: Record<string, string | string[]>;
      outline?: PptOutlineSlide[];
      contentPages?: PptContentPage[];
    };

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
    case 'reset':
      return { ...initialState };
    case 'load_start':
      // 已经打开过的工作台在轮询时不要再盖一层「加载中」。
      if (state.artifactId) return state.error ? { ...state, error: null } : state;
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
        pptBackend: payload.ppt_backend ?? 'html',
        hostStatus: payload.host_status ?? null,
        downloadUrl: payload.download_url ?? null,
        briefQuestion: payload.brief_question?.trim() || null,
        briefRevision: payload.brief_revision ?? 0,
        brief: payload.brief ?? null,
        briefQuestions: payload.brief_questions?.length ? payload.brief_questions : state.briefQuestions,
        briefAnswers: payload.brief_answers && Object.keys(payload.brief_answers).length
          ? payload.brief_answers
          : state.briefAnswers,
        outline: payload.outline ?? state.outline,
        contentPages: payload.content_pages ?? state.contentPages,
        waitReason: payload.wait_reason ?? null,
        flowStatus: payload.flow_status ?? null,
        stageThought: payload.stage_thought?.trim() || null,
        requirement: payload.requirement?.trim() || state.requirement,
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
    case 'remember':
      return {
        ...state,
        briefAnswers: action.briefAnswers ?? state.briefAnswers,
        outline: action.outline ?? state.outline,
        contentPages: action.contentPages ?? state.contentPages,
      };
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
  pptBackend: 'html',
  hostStatus: null,
  downloadUrl: null,
  briefQuestion: null,
  briefRevision: 0,
  brief: null,
  briefQuestions: [],
  briefAnswers: {},
  outline: null,
  contentPages: null,
  waitReason: null,
  flowStatus: null,
  stageThought: null,
  requirement: null,
  focusTarget: null,
  notice: null,
  slideFeedback: [],
  globalFeedback: [],
};

function StageThought({ text }: { text: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const node = ref.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [text]);
  return (
    <div ref={ref} className="rsi-brief-insight__thinking-panel rsi-brief-insight__thinking-panel--live">
      <pre className="rsi-brief-insight__thinking-text">{text}</pre>
    </div>
  );
}

export function PresentationWorkbench({ task, onArtifactReadyChange }: PresentationWorkbenchProps) {
  const { t } = useTranslation();
  const [state, dispatch] = useReducer(reducer, initialState);
  const noticeTimer = useRef<number | null>(null);
  // 用户点过版本后钉住；RUNNING 轮询不得悄悄跳到最新 Vn。
  const pinnedArtifactRef = useRef<string | null>(null);
  const refreshSeqRef = useRef(0);
  const patchTaskStatus = useRsiStore((s) => s.patchTaskStatus);
  const refreshDetail = useRsiStore((s) => s.refreshDetail);
  const [handoff, setHandoff] = useState<PptStep | null>(null);
  const [viewStep, setViewStep] = useState<PptStep | null>(null);
  const [briefSubmitting, setBriefSubmitting] = useState(false);
  const [briefError, setBriefError] = useState<string | null>(null);
  const [comparisonTaskId, setComparisonTaskId] = useState<string | null>(null);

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
    dispatch({ type: 'reset' });
    setHandoff(null);
    setViewStep(null);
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
      !task.stop_state &&
      !briefWaiting &&
      !state.waitReason &&
      !state.brief &&
      state.briefQuestions.length === 0,
    [briefWaiting, state.brief, state.briefQuestions.length, state.waitReason, task.status, task.stop_state],
  );
  const suspended = Boolean(task.stop_state) || task.status === 'TERMINATED' || task.status === 'FAILED';

  const reached = useMemo(
    () => serverStep({
      waitReason: state.waitReason,
      flowStatus: state.flowStatus,
      insightPending,
      hasDeck: state.slides.length > 0 || Boolean(state.downloadUrl),
    }),
    [insightPending, state.downloadUrl, state.flowStatus, state.slides.length, state.waitReason],
  );
  const step = handoff && stepRank(handoff) > stepRank(reached) ? handoff : reached;
  const liveRank = stepRank(step);
  const viewing = viewStep != null && stepRank(viewStep) < liveRank ? viewStep : null;
  const shown = viewing ?? step;
  const reviewing = viewing != null;
  const preparing = (step === 'outline' && state.waitReason !== 'outline')
    || (step === 'content' && state.waitReason !== 'content');

  useEffect(() => {
    setViewStep(null);
  }, [liveRank]);

  useEffect(() => {
    if (handoff && stepRank(reached) >= stepRank(handoff)) setHandoff(null);
  }, [handoff, reached]);

  // 进入 PAUSED 后必须重拉 workbench：首次 get 常早于 WAIT_USER 写入 question。
  useEffect(() => {
    if (task.status !== 'PAUSED') return;
    void refresh(pinnedArtifactRef.current ?? undefined, true);
  }, [refresh, task.status, task.task_id]);

  // 优化过程中轮询 workbench；意图洞察等待问卷时加快刷新。
  useEffect(() => {
    if (task.status !== 'RUNNING' || suspended) return;
    let cancelled = false;
    let timer = 0;
    const intervalMs = insightPending || preparing ? 2000 : 4000;
    const tick = async () => {
      try {
        // 已钉住则继续看当前 tab；未钉住才跟随最新产物。
        await refresh(pinnedArtifactRef.current ?? undefined, true);
      } finally {
        if (!cancelled) timer = window.setTimeout(tick, intervalMs);
      }
    };
    timer = window.setTimeout(tick, intervalMs);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [insightPending, preparing, refresh, suspended, task.status, task.task_id]);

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
    if (step === 'optimize') setBriefError(null);
  }, [step]);

  // 「继续任务」：还在问卷、大纲或内容时留在当前步骤，否则直接 resume。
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
        const waiting = BRIEF_WAIT_REASONS.has(String(latest.wait_reason || '').trim())
          || latest.flow_status === 'OUTLINE'
          || latest.flow_status === 'CONTENT';
        if (waiting) return;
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
      setViewStep(null);
      setHandoff(contentPages ? 'optimize' : outline ? 'content' : 'outline');
      if (questionAnswers) dispatch({ type: 'remember', briefAnswers: questionAnswers });
      if (outline) dispatch({ type: 'remember', outline });
      if (contentPages) dispatch({ type: 'remember', contentPages });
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
    if (base?.total_score != null && (versionScore == null || Number(base.total_score) === Number(versionScore))) {
      return { total_score: base.total_score };
    }
    return { total_score: versionScore };
  }, [activeVersion?.evaluation_summary, activeVersion?.score]);

  const currentSlide = state.slides.find((slide) => slide.index === state.slideIndex) ?? state.slides[0] ?? null;
  // 多版本产物优先用 workbench download_url（含 artifact_id）；仅无生成稿时才回落基线路径。
  const pptxPath = task.config.artifact_path;
  const pptxUrl = useMemo(() => {
    const download = state.downloadUrl?.trim();
    if (download) return download;
    const path = pptxPath?.trim();
    return path ? `/file-api/raw-file?path=${encodeURIComponent(path)}` : '';
  }, [pptxPath, state.downloadUrl]);
  const pptxTitle = useMemo(() => {
    const version = activeVersion?.version;
    if (version) return `${version}.pptx`;
    const path = pptxPath?.trim();
    if (path) return path.split(/[\\/]/).pop() || path;
    return 'presentation.pptx';
  }, [activeVersion?.version, pptxPath]);
  // 生成中保持「幻灯片渲染中」。download_url 在文件落盘前也会返回，不能提前预览。
  const showRealPptx = Boolean(pptxUrl) && state.renderStatus === 'ready';
  const guided = shown !== 'optimize';
  const preparingShown = !suspended && !reviewing && preparing;
  const shownWait = shown === 'content' ? 'content' : shown === 'outline' ? 'outline' : 'brief_questions';
  // 问卷、大纲、内容阶段不展示空顶栏；进入优化后再显示分数和页码。
  const showWorkbenchMeta =
    !guided && (showRealPptx || Boolean(state.downloadUrl) || state.slides.length > 0);
  // 优化结果摘要条：一进「优化」步骤就显示（渲染中也可看 token/轮次），不跟预览就绪绑定。
  const showResultSummary = !guided;

  useEffect(() => {
    onArtifactReadyChange?.(showResultSummary);
  }, [onArtifactReadyChange, showResultSummary]);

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
      {state.pptBackend === 'relay_native' ? (
        <div className="rsi-ppt-workbench__meta" role="status">
          Relay 原生 PPT · {({ connecting: '连接中', connected: '已连接', idle: '会话已释放', failed: '连接或执行失败', pending: '等待连接' } as Record<string, string>)[state.hostStatus ?? 'pending'] ?? '等待连接'}
        </div>
      ) : null}
      {showWorkbenchMeta ? (
        <div className="rsi-ppt-workbench__meta">
          <span>{activeVersion?.version ?? activeVersion?.label ?? '—'}</span>
          <span>
            {t('rsi.pptWorkbench.totalScore')}{' '}
            {formatPresentationScore(displayEvaluation?.total_score)}
          </span>
          <span>{t('rsi.pptWorkbench.pageOf', { current: state.slides.length ? state.slideIndex + 1 : 0, total: state.slides.length })}</span>
          <span>{t('rsi.pptWorkbench.openIssueCount', { count: state.openIssueCount })}</span>
          {state.downloadUrl && state.renderStatus === 'ready' ? (
            <a className="rsi-ppt-workbench__download" href={state.downloadUrl}>
              {t('rsi.pptWorkbench.downloadPptx')}
            </a>
          ) : null}
        </div>
      ) : null}

      {state.loading && !state.artifactId ? (
        <div className="rsi-loading">{t('rsi.list.loading', { defaultValue: '加载中…' })}</div>
      ) : null}

      {state.error ? <div className="rsi-ppt-workbench__error">{state.error}</div> : null}

      <div className="rsi-ppt-shell">
        <StepRail
          step={step}
          viewing={viewing}
          onSelect={(id) => {
            if (stepRank(id) < stepRank(step)) setViewStep(id);
            else setViewStep(null);
          }}
        />
        <div className={
          'rsi-ppt-body'
          + (showRealPptx && !guided ? ' rsi-ppt-body--real' : '')
          + (guided ? ' rsi-ppt-body--brief' : '')
        }>
        {!showRealPptx && !guided ? (
          <SlideThumbRail
            slides={state.slides}
            activeIndex={currentSlide?.index ?? 0}
            onSelect={(index) => dispatch({ type: 'set_slide', index })}
          />
        ) : null}

        <main className="rsi-ppt-stage">
          {guided && preparingShown ? (
            <section className="rsi-brief-panel rsi-brief-panel--insight" aria-live="polite">
              <div className="rsi-brief-insight__top">
                <div className="rsi-brief-insight__brand">
                  <span className="rsi-brief-insight__logo" aria-hidden="true">
                    <svg width="22" height="22" viewBox="0 0 24 24" fill="none">
                      <path d="M12 3 4.5 7.5v9L12 21l7.5-4.5v-9L12 3Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round"/>
                      <path d="M12 12 4.7 7.7M12 12l7.3-4.3M12 12v9" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"/>
                    </svg>
                  </span>
                  <div>
                    <h2 className="rsi-brief-insight__title">{step === 'content' ? '内容填充' : '大纲构建'}</h2>
                    <p className="rsi-brief-insight__subtitle">
                      {step === 'content' ? '补全并精简每一页要讲的话' : '梳理逻辑结构，搭建内容框架'}
                    </p>
                  </div>
                </div>
              </div>
              <div className="rsi-brief-dialog__body rsi-brief-insight__body">
                <section className="rsi-brief-insight__thinking">
                  <div className="rsi-brief-insight__thinking-toggle">
                    <span className="rsi-brief-insight__chevron is-open" aria-hidden="true" />
                    <span>思考中…</span>
                  </div>
                  <StageThought
                    text={state.stageThought || (step === 'content'
                      ? '正在按大纲写每一页要讲的话。'
                      : '正在根据问卷整理每一页的题目和顺序。')}
                  />
                </section>
                <div className="rsi-brief-insight__pending">
                  <span className="rsi-brief-insight__spinner" aria-hidden="true" />
                  <p>{step === 'content' ? '内容填充中' : '大纲构建中'}</p>
                </div>
              </div>
            </section>
          ) : guided ? (
            <BriefConfirmDialog
              embedded
              open
              questions={state.briefQuestions}
              outline={state.outline}
              contentPages={state.contentPages}
              waitReason={reviewing ? shownWait : (insightPending || step === 'brief' ? 'brief_questions' : state.waitReason)}
              insightPending={!suspended && !reviewing && (insightPending || (step === 'brief' && state.waitReason !== 'brief_questions'))}
              stageThought={reviewing ? null : state.stageThought}
              readOnly={reviewing || suspended}
              savedAnswers={state.briefAnswers}
              requirement={state.requirement || task.config.optimization_instruction}
              onQuestionsSubmit={(answers, revision) => void handleBriefSubmit(revision, answers)}
              onOutlineSubmit={(slides, revision) => void handleBriefSubmit(revision, undefined, slides)}
              onContentSubmit={(pages, revision) => void handleBriefSubmit(revision, undefined, undefined, pages)}
              revision={state.briefRevision}
              submitting={briefSubmitting}
              error={briefError}
            />
          ) : (
            <>
              <VersionTabs
                versions={state.versions}
                activeArtifactId={state.artifactId}
                onSelect={handleVersionSelect}
                onCompare={() => setComparisonTaskId(task.task_id)}
                onOpenProcessTree={() => showNotice(t('rsi.pptWorkbench.processTreeSoon'))}
              />
              <SlideStage
                slide={currentSlide}
                slideIndex={currentSlide?.index ?? 0}
                total={state.slides.length}
                versionLabel={activeVersion?.label ?? activeVersion?.version ?? ''}
                renderStatus={state.renderStatus}
                suspended={suspended}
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

        {!guided ? (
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
      {!guided && comparisonTaskId === task.task_id && state.versions.length > 1 ? (
        <PptComparisonDialog
          key={task.task_id}
          taskId={task.task_id}
          versions={state.versions}
          activeArtifactId={state.artifactId}
          onClose={() => setComparisonTaskId(null)}
        />
      ) : null}
    </div>
  );
}
