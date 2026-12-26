import type { ReactNode } from 'react';
import { MarkdownRenderer } from '../../MarkdownRenderer';

export interface MarkdownPaneProps {
  content: string | null;
  emptyText?: ReactNode;
  className?: string;
  testId?: string;
  onLinkClick?: (href: string) => boolean | void;
  /** 命中时把链接渲染成纯文本。 */
  plainLink?: (href: string) => boolean;
}

export function MarkdownPane({ content, emptyText, className, testId, onLinkClick, plainLink }: MarkdownPaneProps) {
  return (
    <div
      data-testid={testId}
      className={`flex-1 min-h-[150px] overflow-y-auto text-sm text-text rounded-md p-3${className ? ` ${className}` : ''}`}
    >
      {content != null ? (
        <MarkdownRenderer content={content} className="chat-text chat-markdown" onLinkClick={onLinkClick} plainLink={plainLink} />
      ) : (
        emptyText
      )}
    </div>
  );
}
