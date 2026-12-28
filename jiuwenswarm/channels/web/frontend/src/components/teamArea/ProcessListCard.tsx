import { MessageDeliveryInfo } from './MessageDeliveryInfo';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { ToolSkillBadge } from '../ChatPanel/ToolSkillBadge';
import { ToolActionIcon } from '../ChatPanel/ToolActionIcon';
import { AutoReviewerDetails } from '../ChatPanel/AutoReviewerStatus';
import { formatToolArguments } from '../../utils';
import { memberToolReview } from '../../features/teamMemberExecutionMerge';
import { resolveExecutionStatus } from '../../stores/toolResultLifecycle';
import { getToolIconKey } from '../ChatPanel/toolCategory';
import {
  Chevron,
  StatusIcon,
  getTaskStatusLabel,
  type ProcessDetailRow,
  type ProcessItem,
  type TaskStatus,
} from './shared';

type Translate = (key: string, options?: Record<string, unknown>) => string;

function getProcessMessageType(item: ProcessItem, t: Translate): string {
  if (item.event?.isBroadcast) {
    return t('team.process.broadcastMessage');
  }
  if (item.event?.isP2P) {
    return t('team.process.p2pMessage');
  }
  return t('team.process.collaborationMessage');
}

function getExecutionKindLabel(kind: ProcessItem['kind'], t: Translate): string {
  if (kind === 'final') return t('team.process.execution.final');
  if (kind === 'tool_call') return t('team.process.execution.toolCall');
  if (kind === 'tool_result') return t('team.process.execution.toolResult');
  if (kind === 'file') return t('team.process.execution.file');
  return t('team.process.execution.event');
}

function buildProcessDetailRows(item: ProcessItem, t: Translate): ProcessDetailRow[] {
  if (item.detailRows) {
    return item.detailRows;
  }
  if (item.type === 'execution') {
    const rows: ProcessDetailRow[] = [
      [t('team.process.fields.type'), getExecutionKindLabel(item.kind, t)],
      [t('team.process.fields.tool'), item.execution?.tool_name || '-'],
    ];

    if (item.execution?.source_skill) {
      rows.push([t('chatUi.toolResult.sourceSkill'), item.execution.source_skill]);
    }
    const args = item.execution?.tool_arguments;
    const hasArgs = item.kind === 'tool_call' && args && typeof args === 'object' && Object.keys(args).length > 0;
    if (hasArgs) {
      rows.push([t('chatUi.toolResult.arguments'), formatToolArguments(args as Record<string, unknown>)]);
    }
    const content = item.execution?.content;
    if (content && !hasArgs) {
      rows.push([t(item.linkedResult ? 'team.process.fields.call' : 'team.process.fields.content'), content]);
    }
    if (item.linkedResult) {
      const result = item.linkedResult.tool_result;
      const labels = { pending: 'pending', error: 'failed', timeout: 'timeout', completed: 'success' };
      const status = result ? t(`chatUi.toolResult.${labels[resolveExecutionStatus(result)]}`) : '';
      const output = [status, item.linkedResult.content].filter(Boolean).join('\n');
      rows.push([t('team.process.fields.result'), output || '-']);
    }

    return rows;
  }

  if (item.type === 'message') {
    return [
      [t('team.process.fields.type'), getProcessMessageType(item, t)],
      [t('team.process.fields.sender'), item.event?.fromMember || '-'],
      [t('team.process.fields.receiver'), item.event?.isBroadcast ? t('team.allMembers') : item.event?.toMember || '-'],
      [t('team.process.fields.content'), item.event?.content || item.subtitle || '-'],
    ];
  }

  const taskStatusLabel =
    item.progressFrozen && item.status === 'in_progress'
      ? t('team.taskEvents.paused')
      : getTaskStatusLabel(item.status as TaskStatus);
  return [
    [t('team.process.fields.eventType'), item.raw?.type || '-'],
    [t('team.process.fields.taskId'), item.raw?.task_id || '-'],
    [t('team.process.fields.taskStatus'), taskStatusLabel],
    [t('team.process.fields.description'), item.subtitle || '-'],
  ];
}

export function ProcessListCard({
  items,
  expandedIds,
  onToggle,
  maxListHeight,
  emptyText,
}: {
  items: ProcessItem[];
  expandedIds: Set<string>;
  onToggle: (id: string) => void;
  maxListHeight?: string;
  emptyText?: string;
}) {
  const { t } = useTranslation();

  return (
    <div
      className="w-full overflow-hidden rounded-md border border-border bg-card pt-2 pb-1"
      style={maxListHeight ? { maxHeight: maxListHeight, overflowY: 'auto', scrollbarGutter: 'stable' } : undefined}
      data-testid="team-area-process-card"
    >
      {items.length === 0 ? (
        <div className="px-3 py-12 text-center text-sm text-text-muted" data-testid="team-area-process-card-empty">
          {emptyText ?? t('team.noProcessData')}
        </div>
      ) : (
        <>
          {items.flatMap((item, index) => {
            const expanded = expandedIds.has(item.id);
            const nodes: ReactNode[] = [
              <div key={item.id} data-testid="team-area-process-item" data-variant={item.id}>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    onToggle(item.id);
                  }}
                  data-testid="team-area-process-item-toggle"
                  className="flex h-[22px] w-full items-center gap-3 px-3 pr-1 text-left hover:bg-secondary"
                >
                  <ProcessIcon item={item} />
                  <div className="min-w-0 flex-1">
                    <div className="flex min-w-0 items-center gap-2 text-sm text-text-muted">
                      <span className="shrink-0 text-muted-strong" data-testid="team-area-process-item-title">
                        {item.title}
                      </span>
                      {item.execution?.source_skill && <ToolSkillBadge name={item.execution.source_skill} />}
                      {item.subtitle && (
                        <>
                          <span className="flex" data-testid="team-area-process-item-separator">
                            <span className="w-[1px] h-[10px] bg-border" />
                          </span>
                          <span className="flex-1 truncate text-muted" data-testid="team-area-process-item-subtitle">
                            {item.subtitle}
                          </span>
                        </>
                      )}
                    </div>
                  </div>
                  <span className="shrink-0 text-muted">
                    <Chevron expanded={expanded} />
                  </span>
                </button>
                {expanded && <ProcessDetail item={item} />}
              </div>,
            ];
            if (index < items.length - 1) {
              nodes.push(
                <div key={`divider-${item.id}`} className="flex h-4 py-[3px] pl-[20px]">
                  <span className="w-[1px] h-[10px] -translate-x-1/2 rounded-full bg-border" />
                </div>,
              );
            }
            return nodes;
          })}
        </>
      )}
    </div>
  );
}

function ProcessIcon({ item }: { item: ProcessItem }) {
  if (item.type === 'message') {
    // 协作消息统一用「发送消息」信封图标，与工具图标同源（testid 与执行项互斥归一，data-variant 区分）
    return (
      <ToolActionIcon
        iconKey="sendMessage"
        className="flex h-4 w-4 shrink-0 items-center justify-center text-muted"
        testId="team-area-process-item-icon"
      />
    );
  }
  if (item.type === 'execution') {
    // 与 chat-panel 共用同一套设计稿图标；无对应动作 → 扳手兜底
    return (
      <ToolActionIcon
        iconKey={getToolIconKey(item.execution?.tool_name ?? '')}
        className="flex h-4 w-4 shrink-0 items-center justify-center text-muted"
        testId="team-area-process-item-icon"
      />
    );
  }
  return <StatusIcon status={item.status as TaskStatus} frozen={item.progressFrozen} />;
}

function ProcessDetail({ item }: { item: ProcessItem }) {
  const { t } = useTranslation();
  const rows = buildProcessDetailRows(item, t);

  return (
    <div
      className="border-t border-border bg-secondary px-12 py-3 text-xs text-text"
      data-testid="team-area-process-detail"
    >
      {item.event && <MessageDeliveryInfo event={item.event} />}
      <AutoReviewerDetails reviewer={memberToolReview(item.execution, item.linkedResult)} />
      <div className="space-y-2">
        {rows.map(([label, value]) => (
          <div key={label} className="grid grid-cols-[72px_minmax(0,1fr)] gap-3">
            <span className="text-muted" data-testid="team-area-process-detail-label">
              {label}
            </span>
            <span className="whitespace-pre-wrap break-words" data-testid="team-area-process-detail-value">
              {value}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
