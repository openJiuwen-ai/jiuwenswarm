import clsx from 'clsx';
import { useTranslation } from 'react-i18next';
import {
  topicStarterShowsStatus,
  topicStarterStatusMessageKey,
  type TopicStarterTopic,
  type TopicStarterVisibleSlate,
} from '../../features/topicStarterVisibility';
import './TopicSuggestions.css';

// Only absolute http(s) URLs may reach an href: a javascript:/data: value from the
// backend must not become a clickable script.
function safeHttpUrl(value: unknown): string {
  return typeof value === 'string' && /^https?:\/\//i.test(value) ? value : '';
}

function extractUrlHost(url: string): string | undefined {
  return /^https?:\/\/(?:www\.)?([^/?#:]+)/i.exec(url)?.[1];
}

function formatListedAt(value: unknown): string {
  const listedAt = typeof value === 'string' ? new Date(value) : null;
  if (!listedAt || Number.isNaN(listedAt.getTime())) {
    return '';
  }
  const datePart = [
    listedAt.getFullYear(),
    String(listedAt.getMonth() + 1).padStart(2, '0'),
    String(listedAt.getDate()).padStart(2, '0'),
  ].join('-');
  return `${datePart} ${String(listedAt.getHours()).padStart(2, '0')}:${String(listedAt.getMinutes()).padStart(2, '0')}`;
}

function SuggestionCard({
  topic,
  onClick,
  onHoverChange,
  disabled = false,
}: {
  topic: TopicStarterTopic;
  onClick: () => void;
  onHoverChange?: (hovering: boolean) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  // Reports open their original page; hot-list entries preview the frozen source and offer news search.
  const source = topic.evidence?.[0];
  const sourceUrl = safeHttpUrl(source?.source_url);
  const datePageUrl = safeHttpUrl(source?.date_page_url);
  const separateDatePage = Boolean(datePageUrl) && datePageUrl !== sourceUrl;
  const sourceSite = extractUrlHost(sourceUrl);
  const hotList = source?.source_kind === 'hot_list_entry' && typeof source.hot_list_rank === 'number';
  const sourceText = typeof source?.source_text === 'string' ? source.source_text : '';
  const searchUrl = safeHttpUrl(typeof source?.search_url === 'string' ? source.search_url : sourceUrl);
  const listedAtLabel = formatListedAt(source?.listed_at);
  const sourceBadge = !sourceSite
    ? null
    : hotList
      ? [
          t(source?.publisher === 'weibo.com' ? 'chat.topicStarter.weiboHotList' : 'chat.topicStarter.baiduHotList'),
          t('chat.topicStarter.hotListRank', { rank: source?.hot_list_rank }),
          listedAtLabel ? t('chat.topicStarter.hotListListedAt', { time: listedAtLabel }) : '',
        ]
          .filter(Boolean)
          .join(' · ')
      : [
          source?.source_kind === 'news_report' ? t('chat.topicStarter.newsReport') : t('chat.topicStarter.recent'),
          sourceSite,
          typeof source?.published_at === 'string' ? source.published_at.slice(5, 10).replace('-', '/') : '',
        ]
          .filter(Boolean)
          .join(' · ');

  return (
    <div
      className={`chat-suggestion-card${sourceBadge ? ' chat-suggestion-card--sourced' : ''}${hotList ? ' chat-suggestion-card--hot-list' : ''}`}
      data-testid="chat-panel-welcome-suggestion"
      data-variant={topic.title}
      onMouseEnter={onHoverChange ? () => onHoverChange(true) : undefined}
      onMouseLeave={onHoverChange ? () => onHoverChange(false) : undefined}
    >
      {sourceBadge && (
        <div data-testid="chat-panel-topic-sources" data-variant={topic.title} className="chat-suggestion-card__sources">
          {hotList ? (
            <details data-testid="chat-panel-topic-source-preview" data-variant={topic.title}>
              <summary
                data-testid="chat-panel-topic-source"
                data-variant={topic.title}
                className="chat-suggestion-card__source"
                aria-label={t('chat.topicStarter.viewHotListEntry', { source: sourceBadge })}
              >
                {sourceBadge}
              </summary>
              <div className="chat-suggestion-card__source-preview">
                <span data-testid="chat-panel-topic-source-label">{t('chat.topicStarter.hotListEntry')}</span>
                <p data-testid="chat-panel-topic-source-text">{sourceText}</p>
                {searchUrl && (
                  <a
                    data-testid="chat-panel-topic-news-search"
                    data-variant={topic.title}
                    className="chat-suggestion-card__source"
                    href={searchUrl}
                    target="_blank"
                    rel="noreferrer"
                    aria-label={t('chat.topicStarter.openNewsSearch')}
                  >
                    {t('chat.topicStarter.searchRelatedNews')} <span aria-hidden="true">↗</span>
                  </a>
                )}
              </div>
            </details>
          ) : (
            <a
              data-testid="chat-panel-topic-source"
              data-variant={topic.title}
              className="chat-suggestion-card__source"
              href={sourceUrl}
              target="_blank"
              rel="noreferrer"
              aria-label={t('chat.topicStarter.openOriginal', { source: sourceBadge })}
            >
              {sourceBadge} <span aria-hidden="true">↗</span>
            </a>
          )}
          {separateDatePage && (
            <a
              data-testid="chat-panel-topic-date-source"
              data-variant={topic.title}
              className="chat-suggestion-card__source chat-suggestion-card__date-source"
              href={datePageUrl}
              target="_blank"
              rel="noreferrer"
              aria-label={t('chat.topicStarter.openDateAndVersion')}
            >
              {t('chat.topicStarter.dateAndVersion')} <span aria-hidden="true">↗</span>
            </a>
          )}
        </div>
      )}
      <button
        data-testid="chat-panel-topic-open"
        data-variant={topic.title}
        className="chat-suggestion-card__main"
        type="button"
        onClick={onClick}
        disabled={disabled}
      >
        <span className="chat-suggestion-card__text">{topic.title}</span>
      </button>
    </div>
  );
}

export interface TopicSuggestionsProps {
  className?: string;
  reserveSpace: boolean;
  recommendationState: string;
  visibleTopicSlate: TopicStarterVisibleSlate | null;
  topicStarterErrorKey: string | null;
  showStatusHints: boolean;
  disabled: boolean;
  onSelectTopic: (topic: TopicStarterTopic) => void;
  onCardHoverChange?: (hovering: boolean) => void;
}

export function TopicSuggestions({
  className,
  reserveSpace,
  recommendationState,
  visibleTopicSlate,
  topicStarterErrorKey,
  showStatusHints,
  disabled,
  onSelectTopic,
  onCardHoverChange,
}: TopicSuggestionsProps) {
  const { t } = useTranslation();

  return (
    <div
      className={clsx('chat-suggestions', className, { 'chat-suggestions--reserve-space': reserveSpace })}
      data-testid="chat-panel-welcome-suggestions"
    >
      {/* ChatPanel suppresses list hints in enterprise, where there is no recommendation setting.
          When personal recommendations are off, ChatPanel shows the setup hint in the welcome bubble. */}
      {showStatusHints && topicStarterShowsStatus(recommendationState, Boolean(visibleTopicSlate)) ? (
        <div
          className="chat-suggestions__title"
          role="status"
          data-testid={
            recommendationState === 'missing_configuration'
              ? 'chat-panel-topic-configuration-hint'
              : 'chat-panel-recommendation-preparation-state'
          }
        >
          {t(topicStarterStatusMessageKey(recommendationState, Boolean(visibleTopicSlate)))}
        </div>
      ) : null}
      {showStatusHints && topicStarterErrorKey && topicStarterErrorKey !== 'network.requestFailed' && (
        <p role="alert" data-testid="chat-panel-welcome-topic-starter-error">
          {t(topicStarterErrorKey)}
        </p>
      )}
      {Boolean(visibleTopicSlate?.topics.length) && (
        <h2 className="chat-suggestions__title" data-testid="chat-panel-topic-heading">
          {t('chat.topicStarter.recommendedForYou')}
        </h2>
      )}
      {(visibleTopicSlate?.topics ?? []).map(topic => (
        <SuggestionCard
          key={topic.id}
          topic={topic}
          onClick={() => onSelectTopic(topic)}
          disabled={disabled}
          onHoverChange={onCardHoverChange}
        />
      ))}
    </div>
  );
}
