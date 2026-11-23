/**
 * Brief 确认弹窗：意图洞察问卷 →（前端 Mock）大纲构建 → 提交生成。
 */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { briefToForm, formToBrief, type BriefForm, type PptBrief, type PptBriefQuestionItem } from '../../pptBriefForm';
import { buildMockOutline, type PptOutlineMock } from '../../pptOutlineMock';

const CUSTOM_PREFIX = 'custom:';
type InsightUiStage = 'questions' | 'outline';

interface BriefConfirmDialogProps {
  open: boolean;
  question: string;
  brief: PptBrief | null;
  revision: number;
  waitReason?: string | null;
  questions?: PptBriefQuestionItem[];
  requirement?: string | null;
  /** 问卷尚未返回：展示意图洞察思考态。 */
  insightPending?: boolean;
  /** 嵌入工作台主区，不使用 modal 弹窗。 */
  embedded?: boolean;
  onQuestionsSubmit?: (answers: Record<string, string>, revision: number) => void;
  submitting?: boolean;
  error?: string | null;
  onSubmit: (brief: PptBrief, revision: number) => void;
  onClose?: () => void;
}

function isCustomAnswer(value: string | undefined): boolean {
  return Boolean(value?.startsWith(CUSTOM_PREFIX));
}

function customTextOf(value: string | undefined): string {
  return isCustomAnswer(value) ? value!.slice(CUSTOM_PREFIX.length) : '';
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

function thinkingPreview(text: string, max = 72): string {
  const first = text.split('\n').map(line => line.trim()).find(Boolean) || '';
  return first.length > max ? `${first.slice(0, max)}…` : first;
}

export function BriefConfirmDialog({
  open,
  question,
  brief,
  revision,
  waitReason,
  questions = [],
  requirement = null,
  insightPending = false,
  embedded = false,
  onQuestionsSubmit,
  submitting = false,
  error = null,
  onSubmit,
  onClose,
}: BriefConfirmDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [form, setForm] = useState<BriefForm>(() => briefToForm(brief));
  const [formRevision, setFormRevision] = useState(revision);
  const [validationError, setValidationError] = useState('');
  const wasOpen = useRef(false);
  const previousStage = useRef(waitReason);
  const questionStage = waitReason === "brief_questions" || insightPending;
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [customDrafts, setCustomDrafts] = useState<Record<string, string>>({});
  const [customEditing, setCustomEditing] = useState<Record<string, boolean>>({});
  const [thinkingOpen, setThinkingOpen] = useState(false);
  const wasInsightPending = useRef(false);
  const [uiStage, setUiStage] = useState<InsightUiStage>('questions');
  const [outline, setOutline] = useState<PptOutlineMock | null>(null);
  const [outlineBuilding, setOutlineBuilding] = useState(false);
  const [elapsedSec, setElapsedSec] = useState(0);
  const openedAtRef = useRef<number | null>(null);
  const outlineTimerRef = useRef<number | null>(null);
  const stale = formRevision !== revision;
  const insightText = useMemo(
    () => buildInsightText(questions, requirement, insightPending),
    [questions, requirement, insightPending],
  );
  const outlineStage = questionStage && uiStage === 'outline';
  const setField = (key: keyof BriefForm, value: string) => {
    setForm(current => ({ ...current, [key]: value }));
    setValidationError('');
  };
  const fields: { key: keyof BriefForm; label: string; multiline?: boolean; options?: string[] }[] = [
    { key: 'topic', label: '主题' },
    { key: 'audience', label: '目标受众', options: ['管理层', '客户', '技术人员', '公众'] },
    { key: 'presentation_purpose', label: '演示目的', options: ['汇报', '介绍', '培训', '提案'] },
    { key: 'material_paths', label: '素材或模板文件（每行一个绝对路径）', multiline: true },
    { key: 'hard_requirements', label: '必须满足的要求（每行一条）', multiline: true },
    { key: 'visual_requirements', label: '视觉风格要求', multiline: true, options: ['简洁商务', '科技', '学术'] },
  ];

  const clearOutlineTimer = () => {
    if (outlineTimerRef.current != null) {
      window.clearTimeout(outlineTimerRef.current);
      outlineTimerRef.current = null;
    }
  };

  const resetQuestionState = (nextQuestions: PptBriefQuestionItem[]) => {
    clearOutlineTimer();
    setAnswers(Object.fromEntries(nextQuestions.map(item => [item.id, item.options[0]?.id ?? ''])));
    setCustomDrafts({});
    setCustomEditing({});
    setThinkingOpen(false);
    setUiStage('questions');
    setOutline(null);
    setOutlineBuilding(false);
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
    if (open && (!wasOpen.current || previousStage.current !== waitReason)) {
      setForm(briefToForm(brief));
      setFormRevision(revision);
      resetQuestionState(questions);
      setValidationError('');
      openedAtRef.current = Date.now();
      setElapsedSec(0);
      const root = embedded ? panelRef.current : dialogRef.current;
      root?.querySelector<HTMLInputElement>('#brief-topic')?.focus({ preventScroll: true });
    }
    if (!open) openedAtRef.current = null;
    wasOpen.current = open;
    previousStage.current = waitReason;
  }, [open, brief, revision, waitReason, questions, embedded]);

  useEffect(() => {
    if (!open || !questionStage) return;
    const timer = window.setInterval(() => {
      if (openedAtRef.current == null) return;
      setElapsedSec(Math.floor((Date.now() - openedAtRef.current) / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [open, questionStage]);

  useEffect(() => () => clearOutlineTimer(), []);

  // 思考中自动展开；结束后默认收起，避免长文案挤占问卷。
  useEffect(() => {
    if (insightPending) {
      wasInsightPending.current = true;
      setThinkingOpen(true);
      return;
    }
    if (wasInsightPending.current) {
      wasInsightPending.current = false;
      setThinkingOpen(false);
    }
  }, [insightPending]);

  const enterOutlineStage = () => {
    clearOutlineTimer();
    setUiStage('outline');
    setOutline(null);
    setOutlineBuilding(true);
    setThinkingOpen(true);
    outlineTimerRef.current = window.setTimeout(() => {
      setOutline(buildMockOutline(requirement, questions, answers));
      setOutlineBuilding(false);
      setThinkingOpen(false);
      outlineTimerRef.current = null;
    }, 700);
  };

  const updateOutlineSlide = (index: number, patch: Partial<Pick<PptOutlineMock['slides'][number], 'title' | 'description'>>) => {
    setOutline(current => {
      if (!current) return current;
      return {
        ...current,
        slides: current.slides.map(slide => (
          slide.index === index ? { ...slide, ...patch } : slide
        )),
      };
    });
  };

  const selectOption = (questionId: string, optionId: string) => {
    setAnswers(current => ({ ...current, [questionId]: optionId }));
    setCustomEditing(current => ({ ...current, [questionId]: false }));
  };

  const commitCustom = (questionId: string) => {
    const text = (customDrafts[questionId] ?? '').trim();
    if (!text) return;
    setAnswers(current => ({ ...current, [questionId]: `${CUSTOM_PREFIX}${text}` }));
    setCustomEditing(current => ({ ...current, [questionId]: false }));
  };

  const questionsReady = !insightPending && questions.every(item => {
    const value = answers[item.id];
    if (!value) return false;
    if (isCustomAnswer(value)) return Boolean(customTextOf(value).trim());
    return item.options.some(option => option.id === value);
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
        <p className="rsi-brief-dialog__hint">已理解你的需求，可以进入最终确认。</p>
      )}
      {!insightPending && questions.map((item, index) => {
        const answer = answers[item.id] ?? '';
        const customSelected = isCustomAnswer(answer);
        const customLabel = customTextOf(answer);
        const editing = Boolean(customEditing[item.id]);
        return (
          <fieldset key={item.id} className="rsi-brief-questions__item">
            <legend>{index + 1}. {item.title}</legend>
            <div className="rsi-brief-questions__pills" role="radiogroup" aria-label={item.title}>
              {item.options.map(option => {
                const selected = answer === option.id;
                const pillText = option.description
                  ? `${option.label} (${option.description})`
                  : option.label;
                return (
                  <button
                    key={option.id}
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    className={`rsi-brief-questions__pill${selected ? ' is-selected' : ''}`}
                    disabled={submitting}
                    onClick={() => selectOption(item.id, option.id)}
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
                  disabled={submitting}
                  onClick={() => setCustomEditing(current => ({ ...current, [item.id]: true }))}
                >
                  <span className="rsi-brief-questions__pill-radio" aria-hidden="true" />
                  <span className="rsi-brief-questions__pill-text">{customLabel}</span>
                </button>
              )}
              <button
                type="button"
                className={`rsi-brief-questions__custom-btn${editing || customSelected ? ' is-active' : ''}`}
                disabled={submitting}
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
            </div>
            {editing && (
              <div className="rsi-brief-questions__custom-row">
                <input
                  className="rsi-brief-dialog__input"
                  value={customDrafts[item.id] ?? ''}
                  disabled={submitting}
                  placeholder="输入自定义内容"
                  autoFocus
                  onChange={event => setCustomDrafts(current => ({ ...current, [item.id]: event.target.value }))}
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
                  disabled={submitting}
                  onClick={() => {
                    setCustomEditing(current => ({ ...current, [item.id]: false }));
                    if (!customSelected && item.options[0]) selectOption(item.id, item.options[0].id);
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

  const badgeLabel = (badge: PptOutlineMock['slides'][number]['badge']) => {
    if (badge === 'cover') return '封面';
    if (badge === 'closing') return '致谢';
    return null;
  };

  if (!open) return null;

  const shellClass = embedded
    ? `rsi-brief-panel${questionStage ? ' rsi-brief-panel--insight' : ''}`
    : `rsi-brief-dialog${questionStage ? ' rsi-brief-dialog--insight' : ''}`;

  const formBody = (
      <form className="rsi-brief-dialog__inner" onSubmit={event => {
        event.preventDefault();
        if (submitting || stale || insightPending || outlineBuilding) return;
        try {
          if (questionStage && uiStage === 'questions') {
            enterOutlineStage();
            return;
          }
          if (questionStage && uiStage === 'outline') {
            onQuestionsSubmit?.(answers, formRevision);
            return;
          }
          onSubmit(formToBrief(form), formRevision);
        }
        catch (err) { setValidationError(err instanceof Error ? err.message : String(err)); }
      }}>
        {questionStage ? (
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
                    {outlineStage ? '大纲构建' : '意图洞察'}
                  </h2>
                  <p className="rsi-brief-insight__subtitle">
                    {outlineStage ? '梳理逻辑结构，搭建内容框架' : '洞察用户指令，锁定核心目标'}
                  </p>
                </div>
              </div>
              <div className="rsi-brief-insight__meta" aria-live="polite">
                <span className="rsi-brief-insight__timer">{formatSeconds(elapsedSec)}</span>
              </div>
            </div>

            <div className="rsi-brief-dialog__body rsi-brief-insight__body">
              {!outlineStage ? (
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
                    {!thinkingOpen && !insightPending && (
                      <p className="rsi-brief-insight__thinking-preview">{thinkingPreview(insightText)}</p>
                    )}
                    {thinkingOpen && (
                      <div className="rsi-brief-insight__thinking-panel">
                        <pre className="rsi-brief-insight__thinking-text">{insightText}</pre>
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
                      <span>{outlineBuilding ? '思考中…' : '思考完成'}</span>
                    </button>
                    {!thinkingOpen && !outlineBuilding && (
                      <p className="rsi-brief-insight__thinking-preview">
                        {thinkingPreview(outline?.thinking || '已完成大纲框架梳理。')}
                      </p>
                    )}
                    {thinkingOpen && (
                      <div className="rsi-brief-insight__thinking-panel">
                        <pre className="rsi-brief-insight__thinking-text">
                          {outlineBuilding
                            ? '正在根据已确认意图梳理页序与叙事节奏，生成可讲解的大纲框架…'
                            : (outline?.thinking || '')}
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
                      {outlineBuilding ? '大纲构建中' : '大纲已完成'}
                      <span className="rsi-brief-outline__mock-tag">Mock</span>
                    </h3>
                    {outlineBuilding && (
                      <div className="rsi-brief-insight__pending" aria-live="polite">
                        <span className="rsi-brief-insight__spinner" aria-hidden="true" />
                        <p>正在生成大纲卡片…</p>
                      </div>
                    )}
                    {!outlineBuilding && outline && (
                      <ol className="rsi-brief-outline__list">
                        {outline.slides.map(slide => {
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
                                    disabled={submitting}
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
                                disabled={submitting}
                                rows={1}
                                aria-label={`第 ${slide.index} 页说明`}
                                onChange={event => updateOutlineSlide(slide.index, { description: event.target.value })}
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
                <button type="button" className="rsi-btn" disabled={submitting} onClick={() => {
                  setForm(briefToForm(brief)); setFormRevision(revision); setValidationError('');
                  resetQuestionState(questions);
                }}>加载最新版本</button>
              </div>}
              {(error || validationError) && <div role="alert" className="rsi-brief-dialog__error">{error || validationError}</div>}
            </div>

            <div className="rsi-brief-insight__footer">
              <p className="rsi-brief-insight__disclaimer">内容由 AI 生成，请仔细甄别</p>
              <div className="rsi-brief-insight__footer-actions">
                {outlineStage && (
                  <button
                    type="button"
                    className="rsi-btn"
                    disabled={submitting || outlineBuilding}
                    onClick={() => {
                      clearOutlineTimer();
                      setUiStage('questions');
                      setOutline(null);
                      setOutlineBuilding(false);
                    }}
                  >
                    上一步
                  </button>
                )}
                <button
                  type="submit"
                  className="rsi-btn rsi-btn--primary rsi-brief-insight__next"
                  disabled={
                    submitting
                    || stale
                    || insightPending
                    || outlineBuilding
                    || (uiStage === 'questions' && !questionsReady)
                    || (uiStage === 'outline' && (!outline || outline.slides.some(slide => !slide.title.trim())))
                  }
                >
                  {submitting
                    ? '正在保存…'
                    : insightPending
                      ? '分析中…'
                      : outlineBuilding
                        ? '构建中…'
                        : outlineStage
                          ? '确认并生成'
                          : '下一步'}
                </button>
              </div>
            </div>
          </>
        ) : (
          <>
            <div className="rsi-brief-dialog__header">
              <h2 id="rsi-brief-title">确认优化目标</h2>
              <p className="rsi-brief-dialog__hint">第二步：请检查需求字段，确认后开始生成。</p>
            </div>
            <div className="rsi-brief-dialog__body">
              <p className="rsi-brief-dialog__hint">请确认或修改已解析的需求。只有主题必填，其他字段留空表示未指定。</p>
              {question && <div className="rsi-brief-dialog__question">{question}</div>}
              {fields.map(({ key, label, multiline, options }) => (
                <div key={key} className="rsi-brief-dialog__field">
                  <label className="rsi-brief-dialog__label" htmlFor={`brief-${key}`}>{label}{key === 'topic' ? ' *' : '（可选）'}</label>
                  {multiline ? (
                    <textarea id={`brief-${key}`} className="rsi-brief-dialog__input" rows={3} value={form[key]} disabled={submitting}
                      placeholder="未指定" onChange={event => setField(key, event.target.value)} />
                  ) : (
                    <input id={`brief-${key}`} className="rsi-brief-dialog__input" value={form[key]} disabled={submitting}
                      required={key === 'topic'} autoFocus={key === 'topic'} placeholder="未指定" onChange={event => setField(key, event.target.value)} />
                  )}
                  {options && <div className="rsi-brief-dialog__options">{options.map(option => (
                    <button key={option} type="button" className="rsi-btn" disabled={submitting} onClick={() => setField(key, option)}>{option}</button>
                  ))}</div>}
                </div>
              ))}
              <fieldset className="rsi-brief-dialog__counts"><legend>幻灯片页数（可选）</legend>
                {(['target', 'min', 'max'] as const).map((key, index) => (
                  <label key={key}>{['目标页数', '最少页数', '最多页数'][index]}
                    <input type="number" min={1} step={1} className="rsi-brief-dialog__input" value={form[key]} disabled={submitting}
                      placeholder="未指定" onChange={event => setField(key, event.target.value)} />
                  </label>
                ))}
              </fieldset>
              <details><summary>高级设置</summary>
                <label className="rsi-brief-dialog__label" htmlFor="brief-kind">输入方式（可选）</label>
                <select id="brief-kind" className="rsi-brief-dialog__input" value={form.input_kind} disabled={submitting}
                  onChange={event => setField('input_kind', event.target.value)}>
                  <option value="topic">按主题生成</option><option value="material">基于素材生成</option><option value="template">基于模板生成</option>
                </select>
                {form.input_kind === 'template' && <>
                  <label className="rsi-brief-dialog__label" htmlFor="brief-template">模板策略（可选）</label>
                  <select id="brief-template" className="rsi-brief-dialog__input" value={form.template_branch} disabled={submitting}
                    onChange={event => setField('template_branch', event.target.value)}>
                    <option value="">自动适配</option><option value="fill">填充模板</option><option value="preset">预设模板</option>
                    <option value="adapt">适配模板</option><option value="fill-direct">直接填充</option>
                  </select>
                  <label className="rsi-brief-dialog__label" htmlFor="brief-template-reason">模板选择说明（可选）</label>
                  <textarea id="brief-template-reason" className="rsi-brief-dialog__input" value={form.template_reason} disabled={submitting}
                    onChange={event => setField('template_reason', event.target.value)} />
                </>}
                {brief?.source_pptx && <p>已有源文件：{brief.source_pptx}</p>}
                <p className="rsi-brief-dialog__hint">当前状态：待用户确认；需求版本：{formRevision}</p>
              </details>
              {!form.material_paths.trim() && <p className="rsi-brief-dialog__hint">未指定素材或模板，将按主题生成。</p>}
              {stale && <div role="alert" className="rsi-brief-dialog__error">需求版本已更新，当前编辑已保留。请先加载最新版本。
                <button type="button" className="rsi-btn" disabled={submitting} onClick={() => {
                  setForm(briefToForm(brief)); setFormRevision(revision); setValidationError('');
                  resetQuestionState(questions);
                }}>加载最新版本</button>
              </div>}
              {(error || validationError) && <div role="alert" className="rsi-brief-dialog__error">{error || validationError}</div>}
            </div>
            <div className="rsi-brief-dialog__actions">
              {onClose && <button type="button" className="rsi-btn" disabled={submitting} onClick={onClose}>取消</button>}
              <button type="submit" className="rsi-btn rsi-btn--primary" disabled={submitting || stale || !form.topic.trim()}>
                {submitting ? '正在保存…' : '确认并继续'}
              </button>
            </div>
          </>
        )}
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
