/**
 * Brief 确认弹窗：展示 ppt_opt WAIT_USER 追问，提交后继续生成。
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { briefToForm, formToBrief, type BriefForm, type PptBrief, type PptBriefQuestionItem } from '../../pptBriefForm';

interface BriefConfirmDialogProps {
  open: boolean;
  question: string;
  brief: PptBrief | null;
  revision: number;
  waitReason?: string | null;
  questions?: PptBriefQuestionItem[];
  onQuestionsSubmit?: (answers: Record<string, string>, revision: number) => void;
  submitting?: boolean;
  error?: string | null;
  onSubmit: (brief: PptBrief, revision: number) => void;
  onClose?: () => void;
}

export function BriefConfirmDialog({
  open,
  question,
  brief,
  revision,
  waitReason,
  questions = [],
  onQuestionsSubmit,
  submitting = false,
  error = null,
  onSubmit,
  onClose,
}: BriefConfirmDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [form, setForm] = useState<BriefForm>(() => briefToForm(brief));
  const [formRevision, setFormRevision] = useState(revision);
  const [validationError, setValidationError] = useState('');
  const wasOpen = useRef(false);
  const previousStage = useRef(waitReason);
  const questionStage = waitReason === "brief_questions";
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const stale = formRevision !== revision;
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
    if (open && (!wasOpen.current || previousStage.current !== waitReason)) {
      setForm(briefToForm(brief));
      setFormRevision(revision);
      setAnswers(Object.fromEntries(questions.map(item => [item.id, item.options[0]?.id ?? ''])));
      setValidationError('');
      dialogRef.current?.querySelector<HTMLInputElement>('#brief-topic')?.focus({ preventScroll: true });
    }
    wasOpen.current = open;
    previousStage.current = waitReason;
  }, [open, brief, revision, waitReason, questions]);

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
      <form className="rsi-brief-dialog__inner" onSubmit={event => {
        event.preventDefault();
        if (submitting || stale) return;
        try {
          if (questionStage) onQuestionsSubmit?.(answers, formRevision);
          else onSubmit(formToBrief(form), formRevision);
        }
        catch (err) { setValidationError(err instanceof Error ? err.message : String(err)); }
      }}>
        <div className="rsi-brief-dialog__header"><h2 id="rsi-brief-title">{questionStage ? 'PPT 优化方向确认' : '确认优化目标'}</h2>
          <p className="rsi-brief-dialog__hint">{questionStage ? '第一步：请确认以下需求选项，下一步将生成可编辑的需求说明。' : '第二步：请检查需求字段，确认后开始生成。'}</p>
        </div>
        <div className="rsi-brief-dialog__body">
          {questionStage ? <div className="rsi-brief-questions">
            {questions.length === 0 && <p>已理解你的需求，可以进入最终确认。</p>}
            {questions.map((item, index) => <fieldset key={item.id} className="rsi-brief-questions__item">
              <legend>{index + 1}. {item.title}</legend>
              {item.options.map(option => <label key={option.id} className="rsi-brief-questions__option">
                <input type="radio" name={`question-${item.id}`} value={option.id}
                  checked={answers[item.id] === option.id} disabled={submitting}
                  onChange={() => setAnswers(current => ({ ...current, [item.id]: option.id }))} />
                <span>{option.label}{option.description && <small>{option.description}</small>}</span>
              </label>)}
            </fieldset>)}
          </div> : <>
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
          </>}
          {stale && <div role="alert" className="rsi-brief-dialog__error">需求版本已更新，当前编辑已保留。请先加载最新版本。
            <button type="button" className="rsi-btn" disabled={submitting} onClick={() => {
              setForm(briefToForm(brief)); setFormRevision(revision); setValidationError('');
              setAnswers(Object.fromEntries(questions.map(item => [item.id, item.options[0]?.id ?? ''])));
            }}>加载最新版本</button>
          </div>}
          {(error || validationError) && <div role="alert" className="rsi-brief-dialog__error">{error || validationError}</div>}
        </div>
        <div className={`rsi-brief-dialog__actions${questionStage ? ' rsi-brief-dialog__actions--questions' : ''}`}>
          {onClose && <button type="button" className="rsi-btn" disabled={submitting} onClick={onClose}>取消</button>}
          <button type="submit" className="rsi-btn rsi-btn--primary" disabled={submitting || stale || (questionStage ? questions.some(item => !answers[item.id]) : !form.topic.trim())}>
            {submitting ? '正在保存…' : questionStage ? '确认并生成需求说明' : '确认并继续'}
          </button>
        </div>
      </form>
    </dialog>
  );
}
