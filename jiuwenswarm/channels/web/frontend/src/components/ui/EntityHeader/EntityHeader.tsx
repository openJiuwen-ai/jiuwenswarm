import { type MouseEvent, type ReactNode, useLayoutEffect, useRef, useState } from 'react';
import { EntityAvatar } from '../EntityAvatar/EntityAvatar';
import { useAdaptiveTooltip } from '../../../hooks/useAdaptiveTooltip';
import './EntityHeader.css';

/** 结构化头像：iconUrl 有值渲染 img，空值/加载失败回退内置 getSkillAvatar(name) 生成的字母头像 */
export interface EntityImageAvatar {
  /** 实体展示名：字母兜底的取字符与颜色哈希来源 */
  name: string;
  /** 真实图标地址 */
  iconUrl?: string | null;
  /** 头像位 testid（img/letter 互斥同槽位，data-variant 区分形态） */
  testId?: string;
}

export type EntityHeaderAvatar = EntityImageAvatar | ReactNode;

/** 结构化标签：纯字符串之外需要携带图标/testid/variant/tooltip 时使用（如 MCP 集成类型徽标） */
export interface EntityHeaderTagItem {
  label: string;
  icon?: ReactNode;
  testId?: string;
  variant?: string;
  tooltip?: string;
}

export type EntityHeaderTag = string | EntityHeaderTagItem;

function normalizeTag(tag: EntityHeaderTag): EntityHeaderTagItem {
  return typeof tag === 'string' ? { label: tag } : tag;
}

/* 单个标签：tooltip 走 data-tooltip 自适应提示（portal 到 body，不占行内布局）；
   图标/文字用 currentColor 继承标签配色 */
function EntityTag({ item }: { item: EntityHeaderTagItem }) {
  const { tooltip: tooltipNode, handlers } = useAdaptiveTooltip({ placement: 'top' });
  return (
    <>
      <span
        className="entity-header__tag"
        data-testid={item.testId ?? 'entity-header-tag'}
        data-variant={item.variant ?? item.label}
        data-tooltip={item.tooltip}
        {...(item.tooltip ? handlers : {})}
      >
        {item.icon}
        {item.label}
      </span>
      {tooltipNode}
    </>
  );
}

function isEntityImageAvatar(v: EntityHeaderAvatar): v is EntityImageAvatar {
  return v !== null && typeof v === 'object' && !('props' in v) && 'name' in v;
}

function renderAvatarInner(avatar: EntityHeaderAvatar): ReactNode {
  if (isEntityImageAvatar(avatar)) {
    return <EntityAvatar name={avatar.name} iconUrl={avatar.iconUrl} testId={avatar.testId} />;
  }
  return avatar;
}

/* 标签行：卡片/详情统一渲染结构——单行 nowrap，超出容器宽度时截断并显示溢出指示器。
   条目支持纯字符串或结构化 EntityHeaderTagItem（隐藏测量区只渲染内容本体，不带 tooltip） */
export function EntityTagList({ tags }: { tags: EntityHeaderTag[] }) {
  const items = tags.map(normalizeTag);
  const tagsRef = useRef<HTMLSpanElement>(null);
  const measureRef = useRef<HTMLSpanElement>(null);
  const [visibleCount, setVisibleCount] = useState(items.length);

  useLayoutEffect(() => {
    const tagsRow = tagsRef.current;
    const measure = measureRef.current;
    if (!tagsRow || !measure) return;

    const update = () => {
      const available = tagsRow.getBoundingClientRect().width;

      const styles = window.getComputedStyle(tagsRow);
      const gap = Number.parseFloat(styles.columnGap) || 0;
      const overflowW = Number.parseFloat(styles.getPropertyValue('--entity-header-tag-overflow-width')) || 20;
      const tagWidths = Array.from(measure.children).map((child) => child.getBoundingClientRect().width);
      const totalW = tagWidths.reduce((sum, w) => sum + w, 0) + gap * Math.max(0, tagWidths.length - 1);

      if (totalW <= available) {
        setVisibleCount(items.length);
        return;
      }

      let acc = 0;
      let count = 0;
      for (const w of tagWidths) {
        const next = acc + (count > 0 ? gap : 0) + w;
        if (next + gap + overflowW > available) break;
        acc = next;
        count += 1;
      }
      // Keep only the indicator when even the first tag cannot fit beside it.
      setVisibleCount(count);
    };

    update();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(update);
    observer.observe(tagsRow);
    observer.observe(measure);
    return () => observer.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items.length, items.map((item) => item.label).join('')]);

  const hasOverflow = visibleCount < items.length;
  const allTags = items.map((item) => item.label).join(' · ');
  const visible = items.slice(0, visibleCount);

  return (
    <span ref={tagsRef} className="entity-header__tags" data-testid="entity-header-tags">
      {visible.map((item, i) => (
        <EntityTag key={`${i}-${item.label}`} item={item} />
      ))}
      {hasOverflow ? (
        <span
          className="entity-header__tag-overflow"
          title={allTags}
          aria-label={allTags}
          data-testid="entity-header-tag-overflow"
        >
          <svg viewBox="0 0 16 16" fill="currentColor" width={16} height={16} aria-hidden="true">
            <circle cx="4" cy="8" r="1.5" />
            <circle cx="8" cy="8" r="1.5" />
            <circle cx="12" cy="8" r="1.5" />
          </svg>
        </span>
      ) : null}
      <span ref={measureRef} className="entity-header__tags-measure" aria-hidden="true">
        {items.map((item, i) => (
          <span key={`measure-${i}-${item.label}`} className="entity-header__tag">
            {item.icon}
            {item.label}
          </span>
        ))}
      </span>
    </span>
  );
}

export interface EntityHeaderProps {
  /** card：列表卡片头部（标题区 52px 两端对齐）；detail：详情页头部（整体垂直居中） */
  variant?: 'card' | 'detail';
  avatar: EntityHeaderAvatar;
  title: ReactNode;
  /** 标题元素的 data-testid（名称定位用；卡片不传） */
  titleTestId?: string;
  titleEnd?: ReactNode;
  /** Optional control rendered before the avatar, e.g. a batch-selection checkbox. */
  leading?: ReactNode;
  /** 标签行：字符串或结构化条目（icon/testId/variant/tooltip），统一走溢出测量结构 */
  tags?: EntityHeaderTag[];
  actions?: ReactNode;
  className?: string;
  testId?: string;
}

/* 实体头部：PageCard 卡片与 skill/agent 详情页共用 */
export function EntityHeader({
  variant = 'detail',
  avatar,
  title,
  titleTestId,
  titleEnd,
  leading,
  tags,
  actions,
  className,
  testId,
}: EntityHeaderProps) {
  const hasTags = Array.isArray(tags) && tags.length > 0;
  const classes = ['entity-header', `entity-header--${variant}`];
  if (!hasTags) classes.push('entity-header--center');
  if (className) classes.push(className);
  // Native tooltip for truncated titles (e.g. long skill card names on hover).
  const titleText = typeof title === 'string' ? title : undefined;
  return (
    <div className={classes.join(' ')} data-testid={testId}>
      <div className="entity-header__identity">
        {leading ? <div className="entity-header__leading">{leading}</div> : null}
        <div className="entity-header__avatar">{renderAvatarInner(avatar)}</div>
        <div className="entity-header__text">
          <div className="entity-header__title-row">
            <div className="entity-header__title" data-testid={titleTestId} title={titleText}>
              {title}
            </div>
            {titleEnd ? (
              <div className="entity-header__title-end" onClick={(e: MouseEvent) => e.stopPropagation()}>
                {titleEnd}
              </div>
            ) : null}
          </div>
          {hasTags ? (
            <div className="entity-header__meta">
              <EntityTagList tags={tags} />
            </div>
          ) : null}
        </div>
      </div>
      {actions ? <div className="entity-header__actions">{actions}</div> : null}
    </div>
  );
}
