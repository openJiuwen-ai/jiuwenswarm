/**
 * Brief 确认弹窗：意图问卷 → 服务端大纲 → 服务端内容 → 生成。
 */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { PptBriefQuestionItem } from '../../pptBriefForm';
import type { PptContentPage, PptOutlineSlide } from '../../pptRsiApi';

const CUSTOM_PREFIX = 'custom:';

interface BriefConfirmDialogProps {
  open: boolean;
  revision: number;
  waitReason?: string | null;
  questions?: PptBriefQuestionItem[];
  outline?: PptOutlineSlide[] | null;
  contentPages?: PptContentPage[] | null;
  requirement?: string | null;
  /** 问卷尚未返回：展示意图洞察思考态。 */
  insightPending?: boolean;
  /** 大纲或内容阶段的模型思考。 */
  stageThought?: string | null;
  /** 回看已完成步骤：展示当时的内容，不能改。 */
  readOnly?: boolean;
  savedAnswers?: Record<string, string | string[]>;
  /** 嵌入工作台主区，不使用 modal 弹窗。 */
  embedded?: boolean;
  onQuestionsSubmit?: (answers: Record<string, string | string[]>, revision: number) => void;
  onOutlineSubmit?: (slides: PptOutlineSlide[], revision: number) => void;
  onContentSubmit?: (pages: PptContentPage[], revision: number) => void;
  submitting?: boolean;
  error?: string | null;
  onClose?: () => void;
}

function questionKind(item: PptBriefQuestionItem): 'single' | 'multiple' | 'text' {
  return item.kind === 'multiple' || item.kind === 'text' ? item.kind : 'single';
}

function defaultAnswer(item: PptBriefQuestionItem): string | string[] {
  if (questionKind(item) === 'text') return '';
  const first = item.options[0]?.id ?? '';
  return questionKind(item) === 'multiple' ? (first ? [first] : []) : first;
}

function savedOrDefault(
  item: PptBriefQuestionItem,
  saved?: Record<string, string | string[]>,
): string | string[] {
  const value = saved?.[item.id];
  if (typeof value === 'string') return value;
  if (Array.isArray(value) && value.every(part => typeof part === 'string')) return value;
  return defaultAnswer(item);
}

function isCustomAnswer(value: string | string[] | undefined): boolean {
  return typeof value === 'string' && value.startsWith(CUSTOM_PREFIX);
}

function customTextOf(value: string | string[] | undefined): string {
  return isCustomAnswer(value) && typeof value === 'string' ? value.slice(CUSTOM_PREFIX.length) : '';
}

function customActionLabel(title: string): string {
  return /页/.test(title) ? '+ 更多页数' : '+ 自定义';
}

function buildInsightText(
  questions: PptBriefQuestionItem[],
  requirement?: string | null,
  pending = false,
): string {
  const lines: string[] = [];
  const trimmed = requirement?.trim();
  if (trimmed) {
    const preview = trimmed.length > 160 ? `${trimmed.slice(0, 160)}…` : trimmed;
    lines.push(`已理解你的优化指令：「${preview}」。`);
  } else {
    lines.push(pending ? '正在分析演示文稿优化意图…' : '已完成对演示文稿优化意图的分析。');
  }
  lines.push('');
  if (pending) {
    lines.push('正在梳理影响生成质量的关键不确定点（受众、页数侧重、视觉风格等），请稍候。');
    lines.push('分析完成后将在下方给出可确认的选项。');
    return lines.join('\n');
  }
  if (questions.length === 0) {
    lines.push('当前需求已相对明确，可直接进入需求说明确认。');
    return lines.join('\n');
  }
  lines.push('为锁定核心目标，仍有若干关键选项会影响后续生成，需要你逐项确认：');
  questions.forEach((item, index) => {
    const recommended = item.options[0]?.label;
    lines.push(`${index + 1}. ${item.title}${recommended ? `（推荐：${recommended}）` : ''}`);
  });
  lines.push('');
  lines.push('请在下方选择最符合预期的选项；确认后将生成可编辑的需求说明。');
  return lines.join('\n');
}

function formatSeconds(total: number): string {
  return `${Math.max(0, total)} s`;
}

export function BriefConfirmDialog({
  open,
  revision,
  waitReason,
  questions = [],
  outline = null,
  contentPages = null,
  requirement = null,
  insightPending = false,
  stageThought = null,
  readOnly = false,
  savedAnswers,
  embedded = false,
  onQuestionsSubmit,
  onOutlineSubmit,
  onContentSubmit,
  submitting = false,
  error = null,
  onClose,
}: BriefConfirmDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const thoughtPanelRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [formRevision, setFormRevision] = useState(revision);
  const editedRef = useRef(false);
  const wasOpen = useRef(false);
  const previousStage = useRef(waitReason);
  const questionStage = waitReason === "brief_questions" || insightPending;
  const outlineStage = waitReason === "outline";
  const contentStage = waitReason === "content";
  const guidedStage = questionStage || outlineStage || contentStage;
  const [answers, setAnswers] = useState<Record<string, string | string[]>>({});
  const [customDrafts, setCustomDrafts] = useState<Record<string, string>>({});
  const [customEditing, setCustomEditing] = useState<Record<string, boolean>>({});
  const [thinkingOpen, setThinkingOpen] = useState(true);
  const [outlineDraft, setOutlineDraft] = useState<PptOutlineSlide[]>([]);
  const [contentDraft, setContentDraft] = useState<PptContentPage[]>([]);
  const [elapsedSec, setElapsedSec] = useState(0);
  const openedAtRef = useRef<number | null>(null);
  const stale = !readOnly && formRevision !== revision;
  const locked = submitting || readOnly;
  const insightText = useMemo(
    () => buildInsightText(questions, requirement, insightPending),
    [questions, requirement, insightPending],
  );
  const resetQuestionState = (nextQuestions: PptBriefQuestionItem[]) => {
    setAnswers(Object.fromEntries(nextQuestions.map(item => [
      item.id,
      readOnly ? savedOrDefault(item, savedAnswers) : defaultAnswer(item),
    ])));
    setCustomDrafts({});
    setCustomEditing({});
    setThinkingOpen(true);
    setOutlineDraft(outline ?? []);
    setContentDraft(contentPages ?? []);
  };

  useLayoutEffect(() => {
    if (embedded) return;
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
  }, [embedded, open]);

  useEffect(() => {
    const justOpened = open && !wasOpen.current;
    const stageChanged = previousStage.current !== waitReason;
    if (!open) {
      openedAtRef.current = null;
    } else if (justOpened || stageChanged) {
      editedRef.current = false;
      setFormRevision(revision);
      resetQuestionState(questions);
      openedAtRef.current = Date.now();
      setElapsedSec(0);
    } else if (!editedRef.current && formRevision !== revision) {
      setFormRevision(revision);
      resetQuestionState(questions);
    }
    wasOpen.current = open;
    previousStage.current = waitReason;
  }, [open, revision, waitReason, questions, outline, contentPages, formRevision]);

  useEffect(() => {
    if (!open || !readOnly) return;
    setAnswers(Object.fromEntries(questions.map(item => [item.id, savedOrDefault(item, savedAnswers)])));
    if (waitReason === 'outline') setOutlineDraft(outline ?? []);
    if (waitReason === 'content') setContentDraft(contentPages ?? []);
  }, [open, readOnly, waitReason, questions, savedAnswers, outline, contentPages]);

  useEffect(() => {
    const node = thoughtPanelRef.current;
    if (node && stageThought) node.scrollTop = node.scrollHeight;
  }, [stageThought]);

  useEffect(() => {
    if (!open || !questionStage || readOnly) return;
    openedAtRef.current = Date.now();
    setElapsedSec(0);
    const timer = window.setInterval(() => {
      if (openedAtRef.current == null) return;
      setElapsedSec(Math.floor((Date.now() - openedAtRef.current) / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [open, questionStage, readOnly]);

  const markEdited = () => {
    editedRef.current = true;
  };

  const updateOutlineSlide = (index: number, patch: Partial<Pick<PptOutlineSlide, 'title' | 'description'>>) => {
    markEdited();
    setOutlineDraft(current => current.map(slide => (
      slide.index === index ? { ...slide, ...patch } : slide
    )));
  };

  const updateContentPage = (index: number, patch: Partial<Pick<PptContentPage, 'title' | 'body'>>) => {
    markEdited();
    setContentDraft(current => current.map(page => (
      page.index === index ? { ...page, ...patch } : page
    )));
  };

  const selectOption = (questionId: string, optionId: string) => {
    markEdited();
    setAnswers(current => ({ ...current, [questionId]: optionId }));
    setCustomEditing(current => ({ ...current, [questionId]: false }));
  };

  const toggleOption = (questionId: string, optionId: string) => {
    markEdited();
    setAnswers(current => {
      const selected = Array.isArray(current[questionId]) ? current[questionId] : [];
      const next = selected.includes(optionId)
        ? selected.filter(id => id !== optionId)
        : [...selected, optionId];
      return { ...current, [questionId]: next };
    });
    setCustomEditing(current => ({ ...current, [questionId]: false }));
  };

  const commitCustom = (questionId: string) => {
    markEdited();
    const text = (customDrafts[questionId] ?? '').trim();
    if (!text) return;
    setAnswers(current => ({ ...current, [questionId]: `${CUSTOM_PREFIX}${text}` }));
    setCustomEditing(current => ({ ...current, [questionId]: false }));
  };

  const questionsReady = !insightPending && questions.every(item => {
    const value = answers[item.id];
    const kind = questionKind(item);
    if (kind === 'text') {
      const text = typeof value === 'string' ? value.trim() : '';
      return item.required ? Boolean(text) : true;
    }
    if (kind === 'multiple') {
      if (isCustomAnswer(value)) return Boolean(customTextOf(value).trim());
      const selected = Array.isArray(value) ? value : [];
      return item.required ? selected.length > 0 : true;
    }
    if (!value || Array.isArray(value)) return !item.required;
    if (isCustomAnswer(value)) return Boolean(customTextOf(value).trim());
    return item.options.some(option => option.id === value) || !item.required;
  });

  const renderQuestionPills = () => (
    <div className="rsi-brief-questions">
      {insightPending && (
        <div className="rsi-brief-insight__pending" aria-live="polite">
          <span className="rsi-brief-insight__spinner" aria-hidden="true" />
          <p>正在生成确认选项，完成后可直接选择…</p>
        </div>
      )}
      {!insightPending && questions.length === 0 && (
        <p className="rsi-brief-dialog__hint">
          {readOnly ? '问卷还没有可查看的内容。' : '已理解你的需求，可以进入最终确认。'}
        </p>
      )}
      {!insightPending && questions.map((item, index) => {
        const answer = answers[item.id] ?? '';
        const kind = questionKind(item);
        const customSelected = isCustomAnswer(answer);
        const customLabel = customTextOf(answer);
        const editing = Boolean(customEditing[item.id]);
        if (kind === 'text') {
          const text = typeof answer === 'string' ? answer : '';
          return (
            <fieldset key={item.id} className="rsi-brief-questions__item">
              <legend>{index + 1}. {item.title}{item.required ? '' : '（可选）'}</legend>
              <input
                className="rsi-brief-dialog__input"
                value={text}
                disabled={locked}
                placeholder={item.required ? '请填写' : '可留空'}
                onChange={event => {
                  markEdited();
                  setAnswers(current => ({ ...current, [item.id]: event.target.value }));
                }}
              />
            </fieldset>
          );
        }
        const multiple = kind === 'multiple';
        return (
          <fieldset key={item.id} className="rsi-brief-questions__item">
            <legend>{index + 1}. {item.title}{multiple ? '（可多选）' : ''}{item.required ? '' : '（可选）'}</legend>
            <div className="rsi-brief-questions__pills" role={multiple ? 'group' : 'radiogroup'} aria-label={item.title}>
              {item.options.map(option => {
                const selected = multiple
                  ? Array.isArray(answer) && answer.includes(option.id)
                  : answer === option.id;
                const pillText = option.description
                  ? `${option.label} (${option.description})`
                  : option.label;
                return (
                  <button
                    key={option.id}
                    type="button"
                    role={multiple ? 'checkbox' : 'radio'}
                    aria-checked={selected}
                    className={`rsi-brief-questions__pill${selected ? ' is-selected' : ''}`}
                    disabled={locked}
                    onClick={() => (multiple ? toggleOption(item.id, option.id) : selectOption(item.id, option.id))}
                  >
                    <span className="rsi-brief-questions__pill-radio" aria-hidden="true" />
                    <span className="rsi-brief-questions__pill-text">{pillText}</span>
                  </button>
                );
              })}
              {customSelected && !editing && (
                <button
                  type="button"
                  role="radio"
                  aria-checked
                  className="rsi-brief-questions__pill is-selected"
                  disabled={locked}
                  onClick={() => setCustomEditing(current => ({ ...current, [item.id]: true }))}
                >
                  <span className="rsi-brief-questions__pill-radio" aria-hidden="true" />
                  <span className="rsi-brief-questions__pill-text">{customLabel}</span>
                </button>
              )}
              {!readOnly && (
                <button
                  type="button"
                  className={`rsi-brief-questions__custom-btn${editing || customSelected ? ' is-active' : ''}`}
                  disabled={locked}
                  onClick={() => {
                    setCustomEditing(current => ({ ...current, [item.id]: true }));
                    setCustomDrafts(current => ({
                      ...current,
                      [item.id]: current[item.id] ?? customLabel,
                    }));
                  }}
                >
                  {customActionLabel(item.title)}
                </button>
              )}
            </div>
            {editing && !readOnly && (
              <div className="rsi-brief-questions__custom-row">
                <input
                  className="rsi-brief-dialog__input"
                  value={customDrafts[item.id] ?? ''}
                  disabled={locked}
                  placeholder="输入自定义内容"
                  autoFocus
                  onChange={event => {
                    markEdited();
                    setCustomDrafts(current => ({ ...current, [item.id]: event.target.value }));
                  }}
                  onKeyDown={event => {
                    if (event.key === 'Enter') {
                      event.preventDefault();
                      commitCustom(item.id);
                    }
                  }}
                />
                <button
                  type="button"
                  className="rsi-btn rsi-btn--primary"
                  disabled={submitting || !(customDrafts[item.id] ?? '').trim()}
                  onClick={() => commitCustom(item.id)}
                >
                  确定
                </button>
                <button
                  type="button"
                  className="rsi-btn"
                  disabled={locked}
                  onClick={() => {
                    setCustomEditing(current => ({ ...current, [item.id]: false }));
                    if (!customSelected && !multiple && item.options[0]) selectOption(item.id, item.options[0].id);
                  }}
                >
                  取消
                </button>
              </div>
            )}
          </fieldset>
        );
      })}
    </div>
  );

  const badgeLabel = (badge: PptOutlineSlide['badge']) => {
    if (badge === 'cover') return '封面';
    if (badge === 'closing') return '致谢';
    return null;
  };

  if (!open) return null;

  const shellClass = embedded
    ? `rsi-brief-panel${guidedStage ? ' rsi-brief-panel--insight' : ''}`
    : `rsi-brief-dialog${guidedStage ? ' rsi-brief-dialog--insight' : ''}`;

  const formBody = (
      <form className="rsi-brief-dialog__inner" onSubmit={event => {
        event.preventDefault();
        if (readOnly || submitting || stale || insightPending) return;
        if (questionStage) {
          onQuestionsSubmit?.(answers, formRevision);
          return;
        }
        if (outlineStage) {
          onOutlineSubmit?.(outlineDraft, formRevision);
          return;
        }
        if (contentStage) {
          onContentSubmit?.(contentDraft, formRevision);
        }
      }}>
        {guidedStage ? (
          <>
            <div className="rsi-brief-insight__top">
              <div className="rsi-brief-insight__brand">
                <span className="rsi-brief-insight__logo" aria-hidden="true">
                  <svg width="22" height="22" viewBox="0 0 24 24" fill="none">
                    <path d="M12 3 4.5 7.5v9L12 21l7.5-4.5v-9L12 3Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round"/>
                    <path d="M12 12 4.7 7.7M12 12l7.3-4.3M12 12v9" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"/>
                  </svg>
                </span>
                <div>
                  <h2 id="rsi-brief-title" className="rsi-brief-insight__title">
                    {contentStage ? '内容填充' : outlineStage ? '大纲构建' : '意图洞察'}
                  </h2>
                  <p className="rsi-brief-insight__subtitle">
                    {readOnly
                      ? '已确认，只能查看'
                      : contentStage
                        ? '补全并精简每一页要讲的话'
                        : outlineStage
                          ? '梳理逻辑结构，搭建内容框架'
                          : '洞察用户指令，锁定核心目标'}
                  </p>
                </div>
              </div>
              {!readOnly && (
                <div className="rsi-brief-insight__meta" aria-live="polite">
                  <span className="rsi-brief-insight__timer">{formatSeconds(elapsedSec)}</span>
                </div>
              )}
            </div>

            <div className="rsi-brief-dialog__body rsi-brief-insight__body">
              {questionStage ? (
                <>
                  <section className="rsi-brief-insight__thinking">
                    <button
                      type="button"
                      className="rsi-brief-insight__thinking-toggle"
                      aria-expanded={thinkingOpen}
                      onClick={() => setThinkingOpen(current => !current)}
                    >
                      <span className={`rsi-brief-insight__chevron${thinkingOpen ? ' is-open' : ''}`} aria-hidden="true" />
                      <span>{insightPending ? '思考中…' : '思考完成'}</span>
                    </button>
                    {thinkingOpen && (
                      <div
                        ref={thoughtPanelRef}
                        className={`rsi-brief-insight__thinking-panel${stageThought?.trim() ? ' rsi-brief-insight__thinking-panel--live' : ''}`}
                      >
                        <pre className="rsi-brief-insight__thinking-text">{stageThought?.trim() || insightText}</pre>
                      </div>
                    )}
                  </section>

                  <section className="rsi-brief-insight__confirm">
                    <h3 className="rsi-brief-dialog__title rsi-brief-dialog__title--intent">
                      <span className="rsi-brief-dialog__intent-icon" aria-hidden="true">
                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
                          <path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.8c.6.45 1 1.1 1.1 1.85V17h4.8v-1.35c.1-.75.5-1.4 1.1-1.85A6 6 0 0 0 12 3Z" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/>
                        </svg>
                      </span>
                      {insightPending ? '意图确认准备中' : '意图确认完成'}
                    </h3>
                    {renderQuestionPills()}
                  </section>
                </>
              ) : (
                <>
                  <section className="rsi-brief-insight__thinking">
                    <button
                      type="button"
                      className="rsi-brief-insight__thinking-toggle"
                      aria-expanded={thinkingOpen}
                      onClick={() => setThinkingOpen(current => !current)}
                    >
                      <span className={`rsi-brief-insight__chevron${thinkingOpen ? ' is-open' : ''}`} aria-hidden="true" />
                      <span>思考完成</span>
                    </button>
                    {thinkingOpen && (
                      <div className={`rsi-brief-insight__thinking-panel${stageThought ? ' rsi-brief-insight__thinking-panel--live' : ''}`}>
                        <pre className="rsi-brief-insight__thinking-text">
                          {stageThought
                            || (readOnly
                              ? (contentStage ? '这是已确认的内容。' : '这是已确认的大纲。')
                              : contentStage
                                ? '内容已按大纲写好。可以改标题，也可以把正文改短。确认后开始生成页面。'
                                : '大纲已检索并整理。可以改标题和摘要，确认后开始写每一页的内容。')}
                        </pre>
                      </div>
                    )}
                  </section>

                  <section className="rsi-brief-outline">
                    <h3 className="rsi-brief-outline__heading">
                      <span className="rsi-brief-outline__heading-icon" aria-hidden="true">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
                          <path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"/>
                        </svg>
                      </span>
                      {contentStage ? '内容已完成' : '大纲已完成'}
                    </h3>
                    {readOnly && outlineStage && outlineDraft.length === 0 && (
                      <p className="rsi-brief-dialog__hint">大纲还没有可查看的内容。</p>
                    )}
                    {readOnly && contentStage && contentDraft.length === 0 && (
                      <p className="rsi-brief-dialog__hint">内容还没有可查看的内容。</p>
                    )}
                    {outlineStage && (
                      <ol className="rsi-brief-outline__list">
                        {outlineDraft.map(slide => {
                          const badge = badgeLabel(slide.badge);
                          const indexLabel = String(slide.index).padStart(2, '0');
                          return (
                            <li key={slide.index} className="rsi-brief-outline__card">
                              <div className="rsi-brief-outline__card-top">
                                <label className="rsi-brief-outline__title-row">
                                  <span className="rsi-brief-outline__index-prefix">{indexLabel}</span>
                                  <input
                                    className="rsi-brief-outline__title-input"
                                    value={slide.title}
                                    disabled={locked}
                                    aria-label={`第 ${slide.index} 页标题`}
                                    onChange={event => updateOutlineSlide(slide.index, { title: event.target.value })}
                                  />
                                </label>
                                {badge && (
                                  <span className={`rsi-brief-outline__badge rsi-brief-outline__badge--${slide.badge}`}>
                                    {badge}
                                  </span>
                                )}
                              </div>
                              <textarea
                                className="rsi-brief-outline__desc-input"
                                value={slide.description}
                                disabled={locked}
                                rows={2}
                                aria-label={`第 ${slide.index} 页说明`}
                                onChange={event => updateOutlineSlide(slide.index, { description: event.target.value })}
                              />
                            </li>
                          );
                        })}
                      </ol>
                    )}
                    {contentStage && (
                      <ol className="rsi-brief-outline__list">
                        {contentDraft.map(page => {
                          const badge = badgeLabel(page.badge);
                          const indexLabel = String(page.index).padStart(2, '0');
                          return (
                            <li key={page.index} className="rsi-brief-outline__card">
                              <div className="rsi-brief-outline__card-top">
                                <label className="rsi-brief-outline__title-row">
                                  <span className="rsi-brief-outline__index-prefix">{indexLabel}</span>
                                  <input
                                    className="rsi-brief-outline__title-input"
                                    value={page.title}
                                    disabled={locked}
                                    aria-label={`第 ${page.index} 页标题`}
                                    onChange={event => updateContentPage(page.index, { title: event.target.value })}
                                  />
                                </label>
                                {badge && (
                                  <span className={`rsi-brief-outline__badge rsi-brief-outline__badge--${page.badge}`}>
                                    {badge}
                                  </span>
                                )}
                              </div>
                              <textarea
                                className="rsi-brief-outline__desc-input"
                                value={page.body}
                                disabled={locked}
                                rows={4}
                                aria-label={`第 ${page.index} 页正文`}
                                onChange={event => updateContentPage(page.index, { body: event.target.value })}
                              />
                            </li>
                          );
                        })}
                      </ol>
                    )}
                  </section>
                </>
              )}

              {stale && <div role="alert" className="rsi-brief-dialog__error">需求版本已更新，当前编辑已保留。请先加载最新版本。
                <button type="button" className="rsi-btn" disabled={locked} onClick={() => {
                  editedRef.current = false;
                  setFormRevision(revision);
                  resetQuestionState(questions);
                }}>加载最新版本</button>
              </div>}
              {error && <div role="alert" className="rsi-brief-dialog__error">{error}</div>}
            </div>

            <div className="rsi-brief-insight__footer">
              <p className="rsi-brief-insight__disclaimer">内容由 AI 生成，请仔细甄别</p>
              <div className="rsi-brief-insight__footer-actions">
                {readOnly ? (
                  <span className="rsi-brief-insight__readonly">只能查看</span>
                ) : (
                  <button
                    type="submit"
                    className="rsi-btn rsi-btn--primary rsi-brief-insight__next"
                    disabled={
                      submitting
                      || stale
                      || insightPending
                      || (questionStage && !questionsReady)
                      || (outlineStage && (!outlineDraft.length || outlineDraft.some(slide => !slide.title.trim())))
                      || (contentStage && (!contentDraft.length || contentDraft.some(page => !page.title.trim())))
                    }
                  >
                    {submitting
                      ? '正在保存…'
                      : insightPending
                        ? '分析中…'
                        : contentStage
                          ? '确认并生成'
                          : outlineStage
                            ? '确认大纲'
                            : '下一步'}
                  </button>
                )}
              </div>
            </div>
          </>
        ) : null}
      </form>
  );

  if (embedded) {
    return (
      <div
        ref={panelRef}
        className={shellClass}
        aria-labelledby="rsi-brief-title"
        data-testid="rsi-brief-confirm-dialog"
      >
        {formBody}
      </div>
    );
  }

  return (
    <dialog
      ref={dialogRef}
      className={shellClass}
      aria-labelledby="rsi-brief-title"
      data-testid="rsi-brief-confirm-dialog"
      onCancel={(event) => {
        event.preventDefault();
        if (!submitting && !insightPending) onClose?.();
      }}
      onClick={(event) => {
        if (event.target === dialogRef.current && !submitting && !insightPending) onClose?.();
      }}
    >
      {formBody}
    </dialog>
  );
}
