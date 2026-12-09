import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { ChatTimelineList } from '../../../components/ChatPanel/MessageList';
import type { Message, ToolExecution } from '../../../types';
import type { ReasoningSegment } from '../../../stores/chatStore';
import { buildTimelineItems, type RenderItem } from '../../chatTimeline/buildTurnTimeline';
import type { JiuwenMateReasoningSegment, JiuwenMateToolExecution } from '../jiuwenmateApi';

const EMPTY_MESSAGES: Message[] = [];
const EMPTY_TOOLS: JiuwenMateToolExecution[] = [];

function displayArguments(summary: string): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(summary);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
  } catch {
    // Core summaries may be plain text rather than JSON arguments.
  }
  return summary ? { summary } : {};
}

/** Adapt private fields; grouping and interaction belong to the personal timeline. */
export function PrivateChatReasoning({
  requestId,
  segments,
  tools = EMPTY_TOOLS,
  pending,
}: {
  requestId: string;
  segments: readonly JiuwenMateReasoningSegment[];
  tools?: readonly JiuwenMateToolExecution[];
  pending: boolean;
}) {
  const { t } = useTranslation();
  const workItems = useMemo<RenderItem[]>(() => {
    const reasoning: ReasoningSegment[] = segments.filter((segment) => segment.text.trim()).map((segment) => ({
      id: segment.segmentId,
      text: segment.text,
      startedAt: segment.startedAt,
      updatedAt: segment.updatedAt,
      closed: segment.closed || !pending,
      closedAt: segment.closed || !pending ? segment.updatedAt : undefined,
    }));
    const executions: ToolExecution[] = tools.map((tool) => {
      const id = `${tool.executionId}:${tool.toolCallId}`;
      const status = tool.status === 'pending' && !pending ? 'unknown' : tool.status;
      return {
        toolCallId: id,
        toolCall: { id, name: tool.toolName, arguments: displayArguments(tool.argsSummary) },
        status: status === 'pending' ? 'pending' : status === 'succeeded' ? 'completed' : 'error',
        startedAt: new Date(tool.startedAt).toISOString(),
        updatedAt: new Date(tool.updatedAt).toISOString(),
        timeoutAt: '',
        requestId,
        ...(status !== 'pending' ? { result: {
          toolName: tool.toolName, toolCallId: id, success: status === 'succeeded',
          result: tool.resultSummary || (status === 'unknown' ? t('chat.applicationTasks.unknown') : ''),
        } } : {}),
      };
    });
    return buildTimelineItems(EMPTY_MESSAGES, executions, reasoning).flatMap<RenderItem>((item) => {
      if (item.type === 'reasoning') return [{
        type: 'reasoning', key: item.key, turnId: 0, showAvatar: false, segment: item.segment,
      }];
      if (item.type === 'toolExecution') return [{
        type: 'toolGroup', key: item.key, turnId: 0, showAvatar: false, executions: [item.execution],
        notices: [], collapseSkillTreeWhenContentStarts: false, viewedSkillIds: [],
      }];
      return [];
    });
  }, [segments, tools, pending, requestId, t]);

  if (workItems.length === 0) return null;

  return (
    <div className="jiuwenmate-chat-reasoning" data-testid="jiuwenmate-chat-reasoning">
      <ChatTimelineList
        messages={EMPTY_MESSAGES}
        workItems={workItems}
        sessionId={`jiuwenmate:${requestId}`}
        virtualized={false}
      />
    </div>
  );
}
