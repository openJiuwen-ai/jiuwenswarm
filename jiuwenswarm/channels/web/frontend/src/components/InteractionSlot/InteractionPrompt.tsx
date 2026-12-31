/**
 * InteractionPrompt — Agent 主动提问（ask_user）吸附卡
 *
 * 吸附在输入框正上方。支持单选 / 多选 / 自由输入 / 多轮（每题一页，最多 4 页）。
 * 一次性收集所有页答案后提交；确认后前端合成「问题澄清」卡注入对话流。
 */

import { useCallback, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { FileText, ChevronLeft, ChevronRight, X } from 'lucide-react';
import { useChatStore } from '../../stores';
import type { AskUserQuestionPayload, Message, Question, UserAnswer } from '../../types';
import { ASK_USER_CANCELLED, ASK_USER_SKIPPED } from '../../types/askUserDisposition';
import { buildQaSummaryContent, type QaSummaryData, type QaSummaryItem } from './qaSummary';
import { isSkillPackagePrompt } from './promptRouting';

/** 后端为「有选项的问题」追加的自定义输入占位项。 */
const CUSTOM_OPTION_LABEL = 'Other';

/** 多轮上限（产品约定：多轮确认最多不超过 4 轮）。 */
const MAX_PAGES = 4;

/**
 * Skip/Cancel 协议：disposition + 裸哨兵进 custom_input（语言无关）。
 * 展示文案只用 t('interactionPrompt.skippedAnswer'|'cancelledAnswer'|skippedSummary)。
 */

interface InteractionPromptProps {
  pending: AskUserQuestionPayload;
  conversationId?: string;
  teamLabel?: string;
  echoAnswer?: boolean;
  variant?: 'composer';
  onSubmit: (requestId: string, answers: UserAnswer[], source?: string) => Promise<boolean>;
  /**
   * Team sessions expose the legacy in-stream card anchors on this prompt:
   * the agent channel keeps those anchors on InlineQuestionCard, and team
   * automation drives the same interaction surface through them.
   */
  legacyCardAnchors?: boolean;
}

interface PageState {
  selected: string[];
  custom: string;
  /** 单选场景下是否选中「自定义」项 */
  customActive: boolean;
  /**
   * 该页是否因「点击跳过按钮」而被显式标记为跳过。
   * answerFor 用 disposition+哨兵替代「默认选第一项」兜底，不写本地化 custom_input。
   * 一旦用户在该页重新做出任何选择/输入，会被清除。
   */
  skippedNoSelection?: boolean;
}

function emptyPage(): PageState {
  return { selected: [], custom: '', customActive: false };
}

// Some ask_user calls put choices in the query instead of supplying options.
// Keep the original question as the answer key; split only its presentation.
// Models also often wrap choices in Markdown emphasis/list markers.
const CHOICE_LINE_RE = /^[A-Z][.．、:：)）]\s*\S/;
function normalizeChoiceLine(raw: string): string | undefined {
  let line = raw.trim().replace(/^[-*+]\s+/, '').trim();
  line = line.replace(/^(\*\*|__|\*|_|`)(.+?)\1$/, '$2').trim();
  line = line.replace(/^(\*\*|__|\*|_|`)([A-Z][.．、:：)）])(\*\*|__|\*|_|`)\s*/, '$2 ');
  line = line.replace(/\*\*|__|`/g, '').trim();
  line = line.replace(/(^|\s)[*_]([^*_\s][^*_]*)[*_](?=\s|$)/g, '$1$2').trim();
  return CHOICE_LINE_RE.test(line) ? line : undefined;
}
function inlineChoices(text: string) {
  const lines = text.trimEnd().split(/\r?\n/);
  const choices: Question['options'] = [];
  for (let i = lines.length - 1; i >= 0; i--) {
    if (!lines[i].trim()) continue;
    const label = normalizeChoiceLine(lines[i]);
    if (!label) break;
    choices.unshift({ label });
    if (choices.length > 4) return;
    if (label.startsWith('A')) {
      const stem = lines.slice(0, i).join('\n').trimEnd();
      if (!stem || choices.length < 2 || !choices.every((o, j) => o.label[0] === 'ABCD'[j])) return;
      return { stem, options: [...choices, { label: CUSTOM_OPTION_LABEL }] };
    }
  }
}

export function InteractionPrompt({
  pending, onSubmit, conversationId, teamLabel, echoAnswer = true, variant, legacyCardAnchors = false,
}: InteractionPromptProps) {
  const { t } = useTranslation();
  const addMessage = useChatStore((s) => s.addMessage);
  const isSwarmflowHuman = pending.source === 'swarmflow_human';
  const isSkillPackage = isSkillPackagePrompt(pending);
  // Source prefix for swarmflow human prompts, composed from meta (i18n'd).
  // Runs without team context (no executor) and legacy meta (field absent)
  // keep the plain header.
  const swarmflowPrefix = isSwarmflowHuman && pending.swarmflowMeta?.executor
    ? t('swarmflow.executorOrchestration', {
        name: pending.swarmflowMeta.executor,
        workflow: pending.swarmflowMeta.workflow_name ?? '',
      })
    : '';

  const questions = useMemo<Question[]>(
    () => (pending.questions ?? []).slice(0, MAX_PAGES),
    [pending.questions],
  );
  const total = questions.length;

  const [page, setPage] = useState(0);
  const [reached, setReached] = useState(0);
  const [states, setStates] = useState<Record<number, PageState>>({});
  const statesRef = useRef<Record<number, PageState>>({});
  const [submitting, setSubmitting] = useState(false);
  const [submittingAction, setSubmittingAction] = useState<string | null>(null);

  const current = questions[page];
  const st = states[page] ?? emptyPage();
  const isLast = page >= total - 1;

  const inline = useMemo(() => (
    (!pending.source || pending.source === 'ask_user_interrupt') && current && !current.options?.length && !isSkillPackage
      ? inlineChoices(current.question)
      : undefined
  ), [pending.source, current, isSkillPackage]);
  const options = inline?.options ?? current?.options ?? [];
  const hasCustomOption = options.some((o) => o.label === CUSTOM_OPTION_LABEL);
  const normalOptions = options.filter((o) => o.label !== CUSTOM_OPTION_LABEL);
  const isMulti = !!current?.multi_select;
  const isFreeInput = normalOptions.length === 0; // 无选项 → 纯输入题
  const skillPackageActions = useMemo(() => {
    if (!isSkillPackage) return { create: undefined, defer: undefined };
    const options = current?.options ?? [];
    return {
      create: options.find((option) => (option.value || option.label) === 'install'),
      defer: options.find((option) => (option.value || option.label) === 'defer'),
    };
  }, [current, isSkillPackage]);

  const patch = useCallback(
    (updater: (prev: PageState) => PageState) => {
      setStates((prev) => {
        const next = { ...prev, [page]: updater(prev[page] ?? emptyPage()) };
        statesRef.current = next;
        return next;
      });
    },
    [page],
  );

  const toggleOption = useCallback(
    (label: string) => {
      if (submitting) return;
      patch((prev) => {
        if (isMulti) {
          const has = prev.selected.includes(label);
          return {
            ...prev,
            selected: has ? prev.selected.filter((v) => v !== label) : [...prev.selected, label],
            skippedNoSelection: false,
          };
        }
        // 选中预定义选项后，清掉自定义输入及其激活态，避免旧 custom_input
        // 与新的 selected_options 同时提交，导致后端拿到混合答案。
        return {
          ...prev,
          selected: [label],
          custom: '',
          customActive: false,
          skippedNoSelection: false,
        };
      });
    },
    [submitting, isMulti, patch],
  );

  const selectCustom = useCallback(() => {
    if (submitting) return;
    patch((prev) => ({ ...prev, selected: [], customActive: true, skippedNoSelection: false }));
  }, [submitting, patch]);

  const setCustomText = useCallback(
    (text: string) => patch((prev) => {
      if (isMulti || !hasCustomOption) return { ...prev, custom: text, skippedNoSelection: false };
      return {
        ...prev,
        custom: text,
        customActive: prev.customActive || !!text.trim(),
        selected: [],
        skippedNoSelection: false,
      };
    }),
    [isMulti, hasCustomOption, patch],
  );

  /**
   * 当前页是否选了 Other 却未填写自定义内容（禁止前进/提交，避免空答触发 thinking）。
   * 已经选中预定义选项时不再视为“自定义未完成”，否则残留的 customActive 会误禁用确认按钮。
   */
  const incompleteCustom =
    st.customActive && st.selected.length === 0 && !st.custom.trim();

  /** 把某页状态转为一个 UserAnswer。 */
  const answerFor = useCallback(
    (idx: number, overrides?: Record<number, PageState>): UserAnswer => {
      const q = questions[idx];
      const s = overrides?.[idx] ?? states[idx] ?? emptyPage();
      const customText = s.custom.trim();
      // 该页是被「跳过」按钮显式标记为「无选择」的：如实告知后端「已跳过」，
      // 不再套用下面「默认选第一项」的兜底（否则会把跳过误传成某个具体选项）。
      if (s.skippedNoSelection && s.selected.length === 0 && !customText) {
        return {
          question: q?.question,
          selected_options: [],
          custom_input: ASK_USER_SKIPPED,
          disposition: 'skipped',
        };
      }
      // Other 已激活但未输入：不得回落成第一个普通选项（#2330）。
      // 已选中预定义选项时优先使用 selected_options，不能被残留的 customActive 抢走。
      if (s.customActive && s.selected.length === 0 && !customText) {
        return { question: q?.question, selected_options: [], custom_input: '' };
      }
      const answer: UserAnswer = { question: q?.question, selected_options: [...s.selected] };
      // 多选：选项与补充说明可以共存；单选：仅在没有预定义选项时提交 custom_input，
      // 避免残留的 custom 与 selected_options 混用。
      if (customText && (q?.multi_select || s.selected.length === 0)) {
        answer.custom_input = customText;
      }
      // 兜底：既无选择也无输入、且不是显式跳过时，默认第一个普通选项（避免后端拿到空答案）。
      // 未作答就是 skipped，不能替用户选择第一个选项；该兜底覆盖页签等未显式标记跳过的前进路径。
      if (answer.selected_options.length === 0 && !customText) {
        return {
          question: q?.question,
          selected_options: [],
          custom_input: ASK_USER_SKIPPED,
          disposition: 'skipped',
        };
      }
      return answer;
    },
    [questions, states],
  );

  const buildAnswers = useCallback(
    (
      overrides?: Record<number, PageState>,
      forcedByIdx?: Record<number, Pick<UserAnswer, 'custom_input' | 'disposition'>>,
    ): UserAnswer[] =>
      questions.map((q, idx) => {
        const forced = forcedByIdx?.[idx];
        if (forced !== undefined) {
          return {
            question: q.question,
            selected_options: [],
            custom_input: forced.custom_input,
            disposition: forced.disposition,
          };
        }
        return answerFor(idx, overrides);
      }),
    [questions, answerFor],
  );

  /** 组装「问题澄清」回显数据（仅展示用户真实作答内容）。 */
  const buildSummary = useCallback((overrides?: Record<number, PageState>): QaSummaryData => {
    const items: QaSummaryItem[] = questions.map((q, idx) => {
      const s = overrides?.[idx] ?? states[idx] ?? emptyPage();
      const customText = s.custom.trim();
      if (s.skippedNoSelection && s.selected.length === 0 && !customText) {
        return {
          header: q.header,
          question: q.question,
          answers: [t('interactionPrompt.skippedSummary')],
          answerSources: ['skipped'],
        };
      }
      if (s.selected.length === 0 && !customText) {
        return {
          header: q.header,
          question: q.question,
          answers: [t('interactionPrompt.skippedSummary')],
          answerSources: ['skipped'],
        };
      }
      const answers: string[] = [...s.selected];
      const answerSources: NonNullable<QaSummaryItem['answerSources']> = s.selected.map(() => 'option');
      if (customText) {
        answers.push(customText);
        answerSources.push('input');
      }
      return { header: q.header, question: q.question, answers, answerSources };
    });
    return { title: t('qaSummary.title'), items };
  }, [questions, states, t]);

  const submit = useCallback(
    (
      withEcho: boolean,
      overrides?: Record<number, PageState>,
      forcedByIdx?: Record<number, Pick<UserAnswer, 'custom_input' | 'disposition'>>,
    ) => {
      if (submitting) return;
      setSubmitting(true);
      const nextStates = overrides ?? statesRef.current;
      if (withEcho && echoAnswer) {
        const sid = conversationId ?? useChatStore.getState().activeSessionId;
        if (sid) {
          const message: Message = {
            id: `qa-summary-${pending.request_id || Date.now()}`,
            role: 'assistant',
            content: buildQaSummaryContent(buildSummary(nextStates)),
            timestamp: new Date().toISOString(),
          };
          addMessage(sid, message);
        }
      }
      void onSubmit(
        pending.request_id,
        buildAnswers(nextStates, forcedByIdx),
        pending.source,
      ).finally(() => setSubmitting(false));
    },
    [submitting, pending, buildSummary, buildAnswers, addMessage, onSubmit, echoAnswer, conversationId],
  );

  const goPrev = useCallback(() => setPage((p) => Math.max(0, p - 1)), []);
  const goNextPage = useCallback(() => {
    setPage((p) => {
      const next = Math.min(total - 1, p + 1);
      setReached((r) => Math.max(r, next));
      return next;
    });
  }, [total]);

  const handleNextOrConfirm = useCallback(() => {
    // Other 空输入：留在当前页提示用户填写，勿提交以免进入黄色 thinking（#2330）。
    if (incompleteCustom) return;
    const unanswered = st.selected.length === 0 && !st.custom.trim();
    if (!unanswered) {
      if (isLast) submit(true);
      else goNextPage();
      return;
    }
    // 直接点“下一步/确定”等同于跳过当前页。末页提交时必须显式传入覆盖态，
    // 避免异步 setState 尚未生效时由 answerFor 回落到第一个选项（#7325）。
    const skippedState: PageState = { ...emptyPage(), skippedNoSelection: true };
    const overridden = { ...statesRef.current, [page]: skippedState };
    patch(() => skippedState);
    if (isLast) submit(true, overridden);
    else goNextPage();
  }, [incompleteCustom, st, isLast, submit, goNextPage, page, patch]);

  const handleSkip = useCallback(() => {
    // 跳过：无论当前页此前是否已经选中过某个选项/填过自定义输入，点击"跳过"
    // 都必须视为"这道题被跳过了"，绝不能把之前的选择原样带出去（bug011）。
    // 显式标记 skippedNoSelection；answerFor 发 disposition+裸哨兵，不写本地化句。
    // patch() 触发的 setStates 是异步的，若末页直接 submit 会读到旧值，
    // 因此显式构造覆盖态传给 submit，避免依赖尚未生效的 state。
    const skippedState: PageState = { ...emptyPage(), skippedNoSelection: true };
    const overridden = { ...states, [page]: skippedState };
    patch(() => skippedState);
    if (isLast) submit(true, overridden);
    else goNextPage();
  }, [states, page, patch, isLast, submit, goNextPage]);

  const handleCancel = useCallback(() => {
    // 取消整轮：每题 disposition+裸哨兵；不回显到聊天记录。
    const forcedByIdx: Record<number, Pick<UserAnswer, 'custom_input' | 'disposition'>> = {};
    questions.forEach((_, idx) => {
      forcedByIdx[idx] = {
        custom_input: ASK_USER_CANCELLED,
        disposition: 'cancelled',
      };
    });
    submit(false, undefined, forcedByIdx);
  }, [submit, questions]);

  const submitSkillPackageAction = useCallback(
    (action: Question['options'][number] | undefined) => {
      if (!current || !action || submitting) return;
      const value = action.value || action.label;
      setSubmitting(true);
      setSubmittingAction(value);
      void onSubmit(
        pending.request_id,
        [{ question: current.question, selected_options: [value] }],
        pending.source,
      ).finally(() => {
        setSubmitting(false);
        setSubmittingAction(null);
      });
    },
    [current, onSubmit, pending, submitting],
  );

  if (!current) return null;

  const prompt = (
    <div className="ix-prompt" role="dialog" aria-label={t('interactionPrompt.title')} data-testid="interaction-slot-ix-prompt">
      <div className="ix-prompt__head" data-testid="interaction-slot-ix-head">
        <div className="ix-prompt__title" data-testid="interaction-slot-ix-title">
          <FileText size={15} strokeWidth={2} className="ix-prompt__title-icon" data-testid="interaction-slot-ix-title-icon" />
          <span data-testid="interaction-slot-ix-title-text">
            {teamLabel && `${teamLabel} · `}
            {swarmflowPrefix}{variant === 'composer' ? t('interactionPrompt.title') : current.header || t('interactionPrompt.title')}
          </span>
        </div>
        {total > 1 && (
          <div className="ix-prompt__pager" data-testid="interaction-slot-ix-pager">
            <button
              type="button"
              className="ix-prompt__pager-btn"
              onClick={goPrev}
              disabled={page === 0}
              aria-label={t('interactionPrompt.prev')}
              data-testid="interaction-slot-ix-pager-prev"
            >
              <ChevronLeft size={16} strokeWidth={2} />
            </button>
            <span className="ix-prompt__pager-label" data-testid="interaction-slot-ix-pager-label">
              {page + 1}/{total}
            </span>
            <button
              type="button"
              className="ix-prompt__pager-btn"
              onClick={goNextPage}
              disabled={page >= reached || page >= total - 1}
              aria-label={t('interactionPrompt.next')}
              data-testid="interaction-slot-ix-pager-next"
            >
              <ChevronRight size={16} strokeWidth={2} />
            </button>
          </div>
        )}
        {variant === 'composer' && <button type="button" className="ix-prompt__pager-btn"
          onClick={handleCancel} disabled={submitting} aria-label={t('interactionPrompt.cancel')}
          data-testid="interaction-slot-ix-close"><X size={16} aria-hidden /></button>}
      </div>

      {variant === 'composer' && total > 1 && <div className="ix-prompt__tabs"
        data-testid="interaction-slot-ix-tabs" role="group" aria-label={t('interactionPrompt.title')}>
        {questions.map((question, index) => <button key={index} type="button"
          aria-pressed={page === index} disabled={submitting} onClick={() => { setPage(index); setReached(Math.max(reached, index)); }}
          data-testid="interaction-slot-ix-tab" data-variant={index}>
          {question.header || `${index + 1}`}
        </button>)}
      </div>}

      <div className="ix-prompt__body" data-testid="interaction-slot-ix-body">
        <div className="ix-prompt__question chat-text" data-testid="interaction-slot-ix-question">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{inline?.stem ?? current.question}</ReactMarkdown>
        </div>

        {!isSkillPackage && (
          <div
            className={`ix-prompt__group${isMulti ? ' ix-prompt__group--multi' : ''}`}
            data-testid="interaction-slot-ix-options"
            data-variant={isMulti ? 'multi' : undefined}
          >
          {normalOptions.map((option) => {
            const value = option.value || option.label;
            const selected = st.selected.includes(value) || st.selected.includes(option.label);
            return (
              <button
                type="button"
                key={option.label}
                className={`ix-option${selected ? ' ix-option--selected' : ''}`}
                onClick={() => toggleOption(value)}
                disabled={submitting}
                data-testid={
                  legacyCardAnchors
                    ? 'chat-panel-inline-question-item-option'
                    : 'interaction-slot-ix-option'
                }
                data-variant={option.label}
              >
                <span className={`ix-option__mark ix-option__mark--${isMulti ? 'check' : 'radio'}`} />
                <span className="ix-option__text">
                  <span className="ix-option__label" data-testid="interaction-slot-ix-option-label">{option.label}</span>
                  {option.description && (
                    <span className="ix-option__desc" data-testid="interaction-slot-ix-option-desc">{option.description}</span>
                  )}
                </span>
              </button>
            );
          })}

          {/* 单选：自定义项作为一个可选项 */}
          {hasCustomOption && !isMulti && (
            <button
              type="button"
              className={`ix-option${st.customActive ? ' ix-option--selected' : ''}`}
              onClick={selectCustom}
              disabled={submitting}
              data-testid="interaction-slot-ix-option-custom"
            >
              <span className="ix-option__mark ix-option__mark--radio" />
              <span className="ix-option__text">
                <span className="ix-option__label" data-testid="interaction-slot-ix-option-custom-label">{t('interactionPrompt.customOption')}</span>
              </span>
            </button>
          )}

          {/* 自定义输入框：纯输入题 / 多选题常驻；单选题选中自定义后出现 */}
          {(isFreeInput || !!inline || (hasCustomOption && (isMulti || st.customActive))) && (
            <textarea
              className="ix-prompt__custom"
              value={st.custom}
              placeholder={t('interactionPrompt.customPlaceholder')}
              onChange={(e) => setCustomText(e.target.value)}
              rows={2}
              disabled={submitting}
              data-testid="interaction-slot-ix-custom-input"
            />
          )}
          </div>
        )}
      </div>

      <div className="ix-prompt__foot" data-testid="interaction-slot-ix-foot">
        {isSkillPackage ? (
          <>
            <button
              type="button"
              className="ix-btn ix-btn--ghost"
              onClick={() => submitSkillPackageAction(skillPackageActions.defer)}
              disabled={submitting}
              data-testid="interaction-slot-skill-package-defer-button"
            >
              {skillPackageActions.defer?.label}
            </button>
            <button
              type="button"
              className="ix-btn ix-btn--primary"
              onClick={() => submitSkillPackageAction(skillPackageActions.create)}
              disabled={submitting}
              data-testid="interaction-slot-skill-package-create-button"
              data-variant={submittingAction === 'install' ? 'loading' : 'idle'}
            >
              {submittingAction === 'install'
                ? t('skillPackagePrompt.creating')
                : skillPackageActions.create?.label}
            </button>
          </>
        ) : (
          <>
            {variant !== 'composer' && <button
              type="button"
              className="ix-btn ix-btn--ghost"
              onClick={handleCancel}
              disabled={submitting}
              data-testid="interaction-slot-ix-cancel-button"
            >
              {isSwarmflowHuman
                ? t('interactionPrompt.replyLater')
                : t('interactionPrompt.cancel')}
            </button>}
            <button
              type="button"
              className="ix-btn ix-btn--ghost"
              onClick={handleSkip}
              disabled={submitting}
              data-testid="interaction-slot-ix-skip-button"
            >
              {t('interactionPrompt.skip')}
            </button>
            <button
              type="button"
              className="ix-btn ix-btn--primary"
              onClick={handleNextOrConfirm}
              disabled={submitting || incompleteCustom}
              data-testid={
                legacyCardAnchors
                  ? 'chat-panel-inline-question-submit'
                  : 'interaction-slot-ix-confirm-button'
              }
              data-variant={isLast ? 'confirm' : 'next'}
            >
              {isLast ? t('interactionPrompt.confirm') : t('interactionPrompt.nextStep')}
            </button>
          </>
        )}
      </div>
    </div>
  );

  return legacyCardAnchors ? (
    <div data-testid="chat-panel-inline-question-card">{prompt}</div>
  ) : prompt;
}
