import { createContext, useContext, useMemo, type AnchorHTMLAttributes, type HTMLAttributes, type ImgHTMLAttributes } from 'react';
import { GatewayImage } from '../../features/webui/client/GatewayResources';
import ReactMarkdown from 'react-markdown';
import type { Element as HastElement } from 'hast';
import { unescapeLiteralNewlines } from '../../utils/finalContent';
import { getFencedCodeBlock } from './codeBlocks/fencedCode';
import { getFencedCodeAdapter } from './codeBlocks/registry';
import {
  MARKDOWN_REHYPE_HTML_ONLY_PLUGINS,
  MARKDOWN_REHYPE_PLUGINS,
  MARKDOWN_REMARK_PLUGINS,
} from './markdownPlugins';
import { repairCollapsedGfmTables } from './markdownTransforms';
import './MarkdownRenderer.css';

interface MarkdownRendererProps {
  content: string;
  className?: string;
  testId?: string;
  isStreaming?: boolean;
  mermaidCanvasMinHeight?: number;
  /** 拦截非锚点链接点击。返回 true 表示已处理（阻止默认导航/新开标签）。 */
  onLinkClick?: (href: string, event: React.MouseEvent<HTMLAnchorElement>) => boolean | void;
  /** 命中时把链接渲染成纯文本，不生成可点击的锚点。 */
  plainLink?: (href: string) => boolean;
}

const MarkdownContentLinesContext = createContext<string[]>([]);
const MarkdownStreamingContext = createContext(false);
const MermaidCanvasMinHeightContext = createContext<number | undefined>(undefined);
export const MarkdownIncludeMathMLContext = createContext(true);
const MarkdownLinkClickContext = createContext<MarkdownRendererProps['onLinkClick']>(undefined);
const MarkdownPlainLinkContext = createContext<MarkdownRendererProps['plainLink']>(undefined);

function MarkdownLink({ href, children, ...props }: AnchorHTMLAttributes<HTMLAnchorElement>): JSX.Element {
  const plainLink = useContext(MarkdownPlainLinkContext);
  const onLinkClick = useContext(MarkdownLinkClickContext);
  if (href && plainLink?.(href)) {
    return <span>{children}</span>;
  }
  const isFragmentLink = href?.startsWith('#');
  const isExternalLink = /^https?:/i.test(href ?? '');

  const handleClick = (event: React.MouseEvent<HTMLAnchorElement>) => {
    // Native fragment navigation can trigger the chat route's popstate listener.
    if (href && isFragmentLink && onLinkClick) {
      event.preventDefault();
      const fragment = href.slice(1);
      const preview = event.currentTarget.closest('[data-markdown-preview]');
      if (!fragment || !preview) return;
      let decoded: string;
      try {
        decoded = decodeURIComponent(fragment);
      } catch {
        return;
      }
      // GFM keeps percent escapes in footnote IDs, while heading IDs use decoded text.
      const targets = Array.from(preview.querySelectorAll('[id]'));
      const target = targets.find(element => element.id === fragment)
        ?? targets.find(element => element.id === decoded);
      target?.scrollIntoView({ block: 'start' });
      return;
    }
    if (!href || isFragmentLink || isExternalLink || !onLinkClick) {
      props.onClick?.(event);
      return;
    }
    const handled = onLinkClick(href, event);
    if (handled !== false) {
      event.preventDefault();
    }
  };

  // http(s) 链接始终新开标签页（target=_blank），不论是否提供 onLinkClick；
  // 锚点链接不开新页；内部相对链接：提供 onLinkClick 时交给其拦截（不开新页），
  // 未提供时保持新开标签（与历史行为一致，避免相对链接在当前页导航破坏 SPA）。
  const openInNewTab = isExternalLink || (!isFragmentLink && !onLinkClick);

  return (
    <a
      href={href}
      target={openInNewTab ? '_blank' : undefined}
      rel={openInNewTab ? 'noopener noreferrer' : undefined}
      onClick={handleClick}
      {...props}
    >
      {children}
    </a>
  );
}

type MarkdownPreProps = HTMLAttributes<HTMLPreElement> & { node?: HastElement };

function MarkdownPre({ children, node, ...props }: MarkdownPreProps): JSX.Element {
  const contentLines = useContext(MarkdownContentLinesContext);
  const isStreaming = useContext(MarkdownStreamingContext);
  const mermaidCanvasMinHeight = useContext(MermaidCanvasMinHeightContext);
  const codeBlock = getFencedCodeBlock(children, contentLines, node);
  if (codeBlock) {
    const adapter = getFencedCodeAdapter(codeBlock);
    if (adapter) {
      const Renderer = adapter.Renderer;
      return <Renderer code={codeBlock.code} complete={codeBlock.complete} isStreaming={isStreaming} canvasMinHeight={mermaidCanvasMinHeight} />;
    }
  }

  return <pre {...props}>{children}</pre>;
}

function MarkdownTable({ children, ...props }: HTMLAttributes<HTMLTableElement>): JSX.Element {
  return (
    <div className="chat-markdown-table-wrap">
      <table {...props}>{children}</table>
    </div>
  );
}

const MARKDOWN_COMPONENTS = {
  img: ({ node: _node, ...props }: ImgHTMLAttributes<HTMLImageElement> & { node?: HastElement }) => <GatewayImage data-testid="markdown-image" {...props} />,
  a: MarkdownLink,
  pre: MarkdownPre,
  table: MarkdownTable,
};

export function MarkdownRenderer({ content, className, testId, isStreaming = false, mermaidCanvasMinHeight, onLinkClick, plainLink }: MarkdownRendererProps): JSX.Element {
  const markdown = useMemo(() => repairCollapsedGfmTables(unescapeLiteralNewlines(content)), [content]);
  const contentLines = useMemo(() => markdown.split(/\r\n|\n|\r/), [markdown]);
  const includeMathML = useContext(MarkdownIncludeMathMLContext);

  return (
    <div className={className} data-testid={testId} data-markdown-preview={onLinkClick ? '' : undefined}>
      <MarkdownContentLinesContext.Provider value={contentLines}>
        <MarkdownStreamingContext.Provider value={isStreaming}>
          <MermaidCanvasMinHeightContext.Provider value={mermaidCanvasMinHeight}>
            <MarkdownLinkClickContext.Provider value={onLinkClick}>
              <MarkdownPlainLinkContext.Provider value={plainLink}>
                <ReactMarkdown
                  remarkPlugins={MARKDOWN_REMARK_PLUGINS}
                  rehypePlugins={includeMathML ? MARKDOWN_REHYPE_PLUGINS : MARKDOWN_REHYPE_HTML_ONLY_PLUGINS}
                  components={MARKDOWN_COMPONENTS}
                >
                  {markdown}
                </ReactMarkdown>
              </MarkdownPlainLinkContext.Provider>
            </MarkdownLinkClickContext.Provider>
          </MermaidCanvasMinHeightContext.Provider>
        </MarkdownStreamingContext.Provider>
      </MarkdownContentLinesContext.Provider>
    </div>
  );
}
