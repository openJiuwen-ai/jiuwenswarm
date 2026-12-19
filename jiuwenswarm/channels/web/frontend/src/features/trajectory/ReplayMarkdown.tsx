/**
 * Shared Step-2 visual helpers for Swarm Replay Stage:
 * - `ReplayMarkdown`: XSS-safe Markdown + GFM renderer (`react-markdown` + `remark-gfm`)
 *   for opt-in Edge Conversation Thread & Member I/O text.
 * - `ReplayTooltip`: Ant Design `Tooltip` wrapper configured with z-index above the
 *   Replay Stage modal backdrop (z-index 1200) and instant, crisp hover ergonomics.
 */

import { memo, type ReactElement, type ReactNode } from 'react';
import { Tooltip, type TooltipProps } from 'antd';
import ReactMarkdown, { type Components } from 'react-markdown';
import remarkGfm from 'remark-gfm';

import css from './ReplayStage.module.css';

const REMARK_PLUGINS = [remarkGfm];

const MARKDOWN_COMPONENTS: Components = {
  a({ children, href, ...rest }) {
    const safeHref = href !== undefined && /^(https?:|mailto:)/i.test(href) ? href : undefined;
    if (safeHref === undefined) {
      return <span>{children}</span>;
    }
    return (
      <a href={safeHref} target="_blank" rel="noopener noreferrer" {...rest}>
        {children}
      </a>
    );
  },
  // Block outbound image fetches from untrusted agent/tool text (privacy + CORS-safe PNG export).
  img({ alt }) {
    return <span>{alt !== undefined && alt.trim().length > 0 ? `[image: ${alt.trim()}]` : ''}</span>;
  },
};

export interface ReplayMarkdownProps {
  text: string;
  className?: string;
}

export const ReplayMarkdown = memo(function ReplayMarkdown({ text, className }: ReplayMarkdownProps) {
  const base = `prose prose-sm max-w-none ${css.replayMd}`;
  return (
    <div className={className === undefined ? base : `${base} ${className}`}>
      <ReactMarkdown remarkPlugins={REMARK_PLUGINS} components={MARKDOWN_COMPONENTS}>
        {text}
      </ReactMarkdown>
    </div>
  );
});

export interface ReplayTooltipProps {
  title: ReactNode;
  placement?: TooltipProps['placement'];
  children: ReactElement;
}

export function ReplayTooltip({ title, placement = 'top', children }: ReplayTooltipProps) {
  if (title === null || title === undefined || title === '') {
    return children;
  }
  // Force-dismiss when the wrapped control flips to disabled while hovered (prevents stuck tooltips in Chrome).
  const isDisabled = Boolean((children.props as { disabled?: boolean } | null)?.disabled);
  return (
    <Tooltip
      title={title}
      placement={placement}
      open={isDisabled ? false : undefined}
      mouseEnterDelay={0.18}
      mouseLeaveDelay={0.05}
      styles={{ root: { zIndex: 1350, maxWidth: 320 } }}
    >
      {children}
    </Tooltip>
  );
}
