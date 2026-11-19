/**
 * PPT chat. Confirms a brief, then starts the first draft.
 * This panel does not create or start an RSI task.
 */
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { selectLocalFiles } from '../../workspace/localFilePicker';
import { selectProjectDirectory } from '../../workspace/projectDirectoryPicker';
import { rsiPptBrief, rsiPptEdit, rsiPptGenerate, type PptBriefQuestion, type PptDraftResult } from '../rsiApi';

interface ChatMessage {
  role: 'user' | 'assistant';
  text: string;
  brief?: Record<string, unknown> | null;
  questions?: PptBriefQuestion[];
  result?: Record<string, unknown> | null;
  filePath?: string;
}

interface PptBriefChatProps {
  model: string;
  onBack: () => void;
}

type AttachmentKind = 'material' | 'template-file' | 'template-dir' | 'edit-file';

interface Attachment {
  kind: AttachmentKind;
  path: string;
  name: string;
}

function fileName(path: string): string {
  const parts = path.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || path;
}

function composeMessage(text: string, attachments: Attachment[]): string {
  const lines = [text.trim()].filter(Boolean);
  const materials = attachments.filter((item) => item.kind === 'material');
  const templateFile = attachments.find((item) => item.kind === 'template-file');
  const templateDir = attachments.find((item) => item.kind === 'template-dir');
  const editFile = attachments.find((item) => item.kind === 'edit-file');
  if (materials.length > 0) {
    lines.push('', '素材绝对路径（只记录，不要打开文件）：', ...materials.map((item) => item.path));
  }
  if (templateDir) {
    lines.push('', '模板目录绝对路径（沿用版式写新内容，不是编辑该目录）：', templateDir.path);
  }
  if (templateFile) {
    lines.push('', '模板 pptx 绝对路径（沿用版式写新内容，不是编辑这份文件）：', templateFile.path);
  }
  if (editFile) {
    lines.push('', '要修改的 pptx 绝对路径（改这份文件，不是用它做模板）：', editFile.path);
  }
  return lines.join('\n');
}

function draftMessage(draft: PptDraftResult): ChatMessage {
  const { file_path: filePath, ...result } = draft;
  return {
    role: 'assistant',
    text: '',
    result,
    filePath: filePath || undefined,
  };
}

function errorText(error: unknown): string {
  if (error && typeof error === 'object') {
    const payload = (error as { payload?: { error?: string } }).payload;
    if (payload?.error) return payload.error;
    if ('message' in error && typeof (error as { message?: string }).message === 'string') {
      return (error as { message: string }).message;
    }
  }
  return String(error);
}

export function PptBriefChat({ model, onBack }: PptBriefChatProps) {
  const { t } = useTranslation();
  const [conversationId] = useState(() =>
    typeof crypto !== 'undefined' && crypto.randomUUID ? crypto.randomUUID() : `ppt-${Date.now()}`,
  );
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState<'brief' | 'draft' | 'edit'>('brief');
  const [picking, setPicking] = useState(false);
  const [error, setError] = useState('');

  function addMaterial(path: string) {
    setAttachments((current) => {
      if (current.some((item) => item.kind === 'material' && item.path === path)) return current;
      return [...current, { kind: 'material', path, name: fileName(path) }];
    });
  }

  function setTemplate(kind: 'template-file' | 'template-dir', path: string) {
    setAttachments((current) => [
      ...current.filter((item) => item.kind !== kind && item.kind !== 'edit-file'),
      { kind, path, name: fileName(path) },
    ]);
  }

  function setEditFile(path: string) {
    setAttachments((current) => [
      ...current.filter((item) => item.kind !== 'edit-file' && item.kind !== 'template-file' && item.kind !== 'template-dir'),
      { kind: 'edit-file', path, name: fileName(path) },
    ]);
  }

  async function pickMaterial() {
    if (busy || picking) return;
    setPicking(true);
    setError('');
    try {
      const result = await selectLocalFiles(true);
      if (result.ok) {
        result.files.forEach((file) => addMaterial(file.path));
        return;
      }
      if (result.reason !== 'cancelled') setError(result.message || t('rsi.pptChat.pickFailed'));
    } finally {
      setPicking(false);
    }
  }

  async function pickTemplateFile() {
    if (busy || picking) return;
    setPicking(true);
    setError('');
    try {
      const result = await selectLocalFiles(false);
      if (result.ok && result.files[0]) {
        setTemplate('template-file', result.files[0].path);
        return;
      }
      if (!result.ok && result.reason !== 'cancelled') setError(result.message || t('rsi.pptChat.pickFailed'));
    } finally {
      setPicking(false);
    }
  }

  async function pickEditFile() {
    if (busy || picking) return;
    setPicking(true);
    setError('');
    try {
      const result = await selectLocalFiles(false);
      if (result.ok && result.files[0]) {
        setEditFile(result.files[0].path);
        return;
      }
      if (!result.ok && result.reason !== 'cancelled') setError(result.message || t('rsi.pptChat.pickFailed'));
    } finally {
      setPicking(false);
    }
  }

  async function pickTemplateDir() {
    if (busy || picking) return;
    setPicking(true);
    setError('');
    try {
      const result = await selectProjectDirectory();
      if (result.ok) {
        setTemplate('template-dir', result.path);
        return;
      }
      if (result.reason !== 'cancelled') setError(result.message || t('rsi.pptChat.pickFailed'));
    } finally {
      setPicking(false);
    }
  }

  async function send(text: string, includeAttachments = true) {
    const message = composeMessage(text, includeAttachments ? attachments : []);
    if (!message || busy) return;
    if (includeAttachments) {
      setInput('');
      setAttachments([]);
    }
    setError('');
    setPhase('brief');
    setBusy(true);
    setMessages((current) => [...current, { role: 'user', text: message }]);
    try {
      const turn = await rsiPptBrief({ conversationId, model, message });
      setMessages((current) => [
        ...current,
        {
          role: 'assistant',
          text: turn.reply || '',
          brief: turn.brief,
          questions: turn.questions,
        },
      ]);
      if (turn.brief?.status === 'confirmed') {
        const revising = turn.brief.input_kind === 'edit';
        setPhase(revising ? 'edit' : 'draft');
        const run = revising ? rsiPptEdit : rsiPptGenerate;
        const draft = await run({ conversationId, model, brief: turn.brief });
        setMessages((current) => [...current, draftMessage(draft)]);
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rsi-ppt-chat" data-testid="ppt-brief-chat">
      <header className="rsi-ppt-chat__header">
        <button type="button" className="rsi-btn rsi-btn--ghost" onClick={onBack}>
          {t('rsi.pptChat.back')}
        </button>
        <div>
          <h2>{t('rsi.pptChat.title')}</h2>
          <p>{model}</p>
        </div>
      </header>

      <div className="rsi-ppt-chat__log">
        {messages.length === 0 && <p className="rsi-ppt-chat__empty">{t('rsi.pptChat.empty')}</p>}
        {messages.map((message, index) => (
          <article key={`${message.role}-${index}`} className={`rsi-ppt-chat__bubble rsi-ppt-chat__bubble--${message.role}`}>
            {message.text && !message.brief && !message.result && <p>{message.text}</p>}
            {message.questions?.map((question, questionIndex) => (
              <div key={`${question.question}-${questionIndex}`} className="rsi-ppt-chat__question">
                {question.header && <strong>{question.header}</strong>}
                <p>{question.question}</p>
                {questionIndex === 0 && (
                  <div className="rsi-ppt-chat__options">
                    {question.options.map((option) => (
                      <button
                        key={option.label}
                        type="button"
                        className="rsi-btn rsi-btn--ghost"
                        disabled={busy}
                        onClick={() => void send(option.label, false)}
                      >
                        {option.label}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            ))}
            {message.brief && (
              <pre className="rsi-ppt-chat__brief">{JSON.stringify(message.brief, null, 2)}</pre>
            )}
            {message.result && (
              <pre className="rsi-ppt-chat__brief">{JSON.stringify(message.result, null, 2)}</pre>
            )}
            {message.filePath && <p className="rsi-ppt-chat__path">{message.filePath}</p>}
          </article>
        ))}
        {busy && (
          <p className="rsi-ppt-chat__empty">
            {t(phase === 'draft' ? 'rsi.pptChat.drafting' : phase === 'edit' ? 'rsi.pptChat.editing' : 'rsi.pptChat.waiting')}
          </p>
        )}
      </div>

      {error && (
        <p className="rsi-ppt-chat__error" role="alert">
          {error}
        </p>
      )}

      <form
        className="rsi-ppt-chat__composer"
        onSubmit={(event) => {
          event.preventDefault();
          void send(input);
        }}
      >
        <div className="rsi-ppt-chat__attach">
          <button type="button" className="rsi-btn rsi-btn--ghost" disabled={busy || picking} onClick={() => void pickMaterial()}>
            {t('rsi.pptChat.addMaterial')}
          </button>
          <button type="button" className="rsi-btn rsi-btn--ghost" disabled={busy || picking} onClick={() => void pickTemplateFile()}>
            {t('rsi.pptChat.addTemplateFile')}
          </button>
          <button type="button" className="rsi-btn rsi-btn--ghost" disabled={busy || picking} onClick={() => void pickTemplateDir()}>
            {t('rsi.pptChat.addTemplateDir')}
          </button>
          <button type="button" className="rsi-btn rsi-btn--ghost" disabled={busy || picking} onClick={() => void pickEditFile()}>
            {t('rsi.pptChat.addEditFile')}
          </button>
        </div>
        {attachments.length > 0 && (
          <ul className="rsi-ppt-chat__files">
            {attachments.map((item) => (
              <li key={`${item.kind}:${item.path}`} className="rsi-ppt-chat__chip" title={item.path}>
                <span>{t(`rsi.pptChat.kind.${item.kind}`)} · {item.name}</span>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setAttachments((current) => current.filter((entry) => entry.path !== item.path || entry.kind !== item.kind))}
                >
                  {t('rsi.pptChat.removeFile')}
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="rsi-ppt-chat__composer-row">
          <textarea
            value={input}
            rows={3}
            placeholder={t('rsi.pptChat.placeholder')}
            onChange={(event) => setInput(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                void send(input);
              }
            }}
          />
          <button type="submit" className="rsi-btn rsi-btn--primary" disabled={busy || (!input.trim() && attachments.length === 0)}>
            {t('rsi.pptChat.send')}
          </button>
        </div>
      </form>
    </section>
  );
}
