import { useEffect, useRef, useState, type HTMLAttributes } from 'react';
import { Check, Copy } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { writeClipboard } from '../../../utils/writeClipboard';
import { Button } from '../../ui/Button/Button';

export function CopyableCodeBlock(props: HTMLAttributes<HTMLPreElement>) {
  const { t } = useTranslation();
  const pre = useRef<HTMLPreElement>(null);
  const [feedback, setFeedback] = useState<{ copied: boolean } | null>(null);

  useEffect(() => {
    if (!feedback) return;
    const timer = window.setTimeout(() => setFeedback(null), 2400);
    return () => window.clearTimeout(timer);
  }, [feedback]);

  async function copyCode() {
    // Read the latest streamed text and remove only Markdown's synthetic newline.
    const code = pre.current?.textContent?.replace(/\n$/, '');
    if (code === undefined) return;
    const copied = await writeClipboard(code);
    setFeedback({ copied });
  }

  const label = t('diagram.copyCode');
  return (
    <div className="markdown-code-block" data-testid="markdown-code-block">
      <pre {...props} ref={pre} />
      <Button
        variant="quiet"
        icon={feedback?.copied ? <Check size={16} /> : <Copy size={16} />}
        aria-label={label}
        title={label}
        data-testid="markdown-copy-code"
        data-variant={feedback ? (feedback.copied ? 'success' : 'error') : 'idle'}
        onClick={copyCode}
      />
      <span role="status" data-testid="markdown-copy-status">
        {feedback && (feedback.copied ? t('diagram.copied') : t('diagram.copyFailed'))}
      </span>
    </div>
  );
}
