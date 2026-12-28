import { useCallback } from 'react';
import { useTimelineRowState } from './timelineRowState';
import { useTranslation } from 'react-i18next';
import clsx from 'clsx';
import { ToolExecution } from '../../types';
import { formatToolArguments, formatToolResult } from '../../utils';
import {
  countResultWords,
  isSymphonyCommandTool,
} from '../../utils/symphonyCommandDisplay';
import { TeamLeaderAvatar } from '../TeamMemberAvatar';
import { AgentAvatar } from '../AgentAvatar';
import { SkillTreePath } from './SkillTreePath';
import { BeamSearchTree } from './BeamSearchTree';
import { MarkdownRenderer } from '../MarkdownRenderer/MarkdownRenderer';
import { ToolSkillBadge } from './ToolSkillBadge';
import { ToolActionIcon } from './ToolActionIcon';
import { classifyToolCall, describeToolCall, getToolIconKey, type ToolCategory, type ToolIconKey } from './toolCategory';
import {
  resolveTeamLeaderDisplayName,
  type TeamLeaderIdentity,
} from '../../features/teamLeaderIdentity';
import { AutoReviewerDetails } from './AutoReviewerStatus';
import { McpAppView } from './McpAppView';
import { isSensitiveQuestion } from '../InteractionSlot/qaSummary';
import { remapAskUserDispositionResult } from '../../types/askUserDisposition';
import { PtcRunCard } from '../../features/ptc/PtcRunCard';
import { parseRunIdFromOuterText, usePtcStore, type PtcRunRecord } from '../../features/ptc/ptcStore';

interface ToolGroupDisplayProps {
  executions: ToolExecution[];
  sessionId?: string | null;
  notices?: string[];
  showAvatar?: boolean;
  teamLayout?: boolean;
  agentTemplateName?: string;
  teamLeaderIdentity?: TeamLeaderIdentity | null;
  collapseSkillTreeWhenContentStarts?: boolean;
  viewedSkillIds?: string[];
}

type ToolStatusTone = 'success' | 'warning' | 'error' | 'pending';
// 结果内容框为 168px，流程图只对齐工具栏下方的内框。
const TOOL_FLOWCHART_CANVAS_MIN_HEIGHT = 168;

function ToolStatusIcon({
  tone,
  className,
}: {
  tone: ToolStatusTone;
  className?: string;
}) {
  return (
    <span className={clsx('tool-status-icon', `is-${tone}`, className)}>
      {tone === 'success' ? (
        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="10" cy="10" r="6.8" />
          <path strokeLinecap="round" strokeLinejoin="round" d="M7.2 10.15 9.1 12.05l3.7-4.05" />
        </svg>
      ) : tone === 'error' ? (
        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="10" cy="10" r="6.8" />
          <path strokeLinecap="round" d="m7.6 7.6 4.8 4.8M12.4 7.6l-4.8 4.8" />
        </svg>
      ) : tone === 'warning' ? (
        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="10" cy="10" r="6.8" />
          <path strokeLinecap="round" d="M10 6.4v4.5" />
          <circle cx="10" cy="13.65" r="0.75" fill="currentColor" stroke="none" />
        </svg>
      ) : (
        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="10" cy="10" r="6.8" opacity="0.4" />
          <circle cx="10" cy="10" r="2.1" fill="currentColor" stroke="none" />
        </svg>
      )}
    </span>
  );
}

export function isToolResultSuccessful(result?: ToolExecution['result']) {
  if (!result) {
    return false;
  }
  if (result.pending) {
    return false;
  }
  if (result.timedOut) {
    return false;
  }
  if (result.toolName === 'ttse_consult') {
    return Boolean(result.success);
  }
  return Boolean(result.success && !result.result.includes('success=False'));
}

/** 失败与超时统一按失败态展示（文案可区分超时）。 */
export function isToolExecutionFailed(execution: ToolExecution): boolean {
  if (execution.status === 'error' || execution.status === 'timeout') {
    return true;
  }
  if (execution.result?.pending) {
    return false;
  }
  if (execution.result && !isToolResultSuccessful(execution.result)) {
    return true;
  }
  return false;
}

function getExecutionLabel(
  execution: ToolExecution,
  sessionCompletedLabel: string,
  t: (key: string, options?: Record<string, unknown>) => string
) {
  if (execution.toolCall.name === 'session') {
    return execution.toolCall.formatted_args || sessionCompletedLabel;
  }

  const reviewer = execution.result?.reviewer ?? execution.toolCall.reviewer;
  return describeToolCall({ ...execution.toolCall, reviewer }, t);
}

function isSkillToolName(name: string): boolean {
  const normalized = name.trim().toLowerCase();
  const compact = normalized.replace(/[\s-]+/g, '_');
  return (
    compact === 'skill_tool' ||
    compact.endsWith('.skill_tool') ||
    compact.endsWith('/skill_tool') ||
    compact.endsWith(':skill_tool')
  );
}

function addViewedSkillName(out: Set<string>, value: unknown) {
  if (typeof value !== 'string') {
    return;
  }
  const skillName = value.trim();
  if (skillName) {
    out.add(skillName);
  }
}

function addViewedSkillNameFromArgs(out: Set<string>, args: Record<string, unknown> | null | undefined) {
  if (!args) {
    return;
  }
  addViewedSkillName(out, args.skill_name);
  addViewedSkillName(out, args.skillName);
}

function addViewedSkillNameFromText(out: Set<string>, value: string | undefined) {
  const text = String(value || '').trim();
  if (!text) {
    return;
  }

  try {
    const parsed = JSON.parse(text);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      addViewedSkillNameFromArgs(out, parsed as Record<string, unknown>);
      return;
    }
  } catch {
    // formatted_args is often a display string, not JSON.
  }

  const match = text.match(/["']?skill[_-]?name["']?\s*[:=]\s*["']?([^"',}\]\s]+)/i);
  addViewedSkillName(out, match?.[1]);
}

export function collectViewedSkillIds(executions: ToolExecution[]): string[] {
  const out = new Set<string>();
  executions.forEach((execution) => {
    if (!isSkillToolName(execution.toolCall.name)) {
      return;
    }
    addViewedSkillNameFromArgs(out, execution.toolCall.arguments);
    addViewedSkillNameFromText(out, execution.toolCall.formatted_args);
  });
  return Array.from(out);
}

/** 行内下拉展开的工具详情：工具名 + 参数 + 结果（替代原弹窗）。 */
function ToolExecutionDetails({ execution }: { execution: ToolExecution }) {
  const { t } = useTranslation();
  const { toolCall, result, status } = execution;
  const isTimeout = status === 'timeout' || Boolean(result?.timedOut);
  const isPending = Boolean(result?.pending);
  const failed = isToolExecutionFailed(execution);
  const resultSuccess = Boolean(result) && !failed && !isPending;
  // Keep raw answers available to tools; display sensitive answers only through the safe summary card.
  const questions = Array.isArray(toolCall.arguments.questions) ? toolCall.arguments.questions : [];
  const useAnswerSummary = toolCall.name === 'ask_user' && result?.success && !isPending && !isTimeout && (
    (typeof toolCall.arguments.query === 'string' && isSensitiveQuestion(toolCall.arguments.query)) ||
    questions.some((question) => typeof question?.question === 'string' && isSensitiveQuestion(question.question))
  );
  const rawResult = result?.result || '';
  const remappedAskUserResult =
    toolCall.name === 'ask_user' && rawResult
      ? remapAskUserDispositionResult(rawResult, t)
      : rawResult;
  const displayedResult = useAnswerSummary
    ? t('chatUi.toolResult.answersInSummary')
    : remappedAskUserResult;
  const hasArguments = Object.keys(toolCall.arguments).length > 0;
  const toolNameLabel = toolCall.name?.trim() || result?.toolName || 'tool';
  const resultWordCount = isSymphonyCommandTool(toolCall.name) && result
    ? countResultWords(result.result)
    : null;
  const isSymphonyComposeGraph = toolCall.name === 'symphony_compose_graph' || result?.toolName === 'symphony_compose_graph';
  const mermaid = isSymphonyComposeGraph ? result?.mermaid : undefined;
  const reviewer = result?.reviewer ?? toolCall.reviewer;

  return (
    <div className="tool-tree-item__detail" data-testid="chat-panel-tool-execution-details">
      <div className="tool-tree-item__detail-block" data-testid="chat-panel-tool-execution-details-name">
        <div className="tool-tree-item__detail-label" data-testid="chat-panel-tool-execution-details-label">
          {t('chatUi.toolResult.toolName')}
        </div>
        <pre className="tool-tree-item__detail-pre tool-tree-item__detail-pre--name">
          {toolNameLabel}
        </pre>
      </div>
      {toolCall.source_skill && (
        <div className="tool-tree-item__detail-block" data-testid="chat-panel-tool-execution-details-source-skill">
          <div className="tool-tree-item__detail-label">{t('chatUi.toolResult.sourceSkill')}</div>
          <pre className="tool-tree-item__detail-pre tool-tree-item__detail-pre--name">{toolCall.source_skill}</pre>
        </div>
      )}
      <AutoReviewerDetails reviewer={reviewer} />
      {hasArguments && (
        <div className="tool-tree-item__detail-block" data-testid="chat-panel-tool-execution-details-arguments">
          <div className="tool-tree-item__detail-label">
            {t('chatUi.toolResult.arguments')}
          </div>
          <pre className="tool-tree-item__detail-pre">
            {formatToolArguments(toolCall.arguments)}
          </pre>
        </div>
      )}

      {result && (
        <div className="tool-tree-item__detail-block" data-testid="chat-panel-tool-execution-details-result">
          <div className="tool-tree-item__detail-label">
            {t('chatUi.toolResult.result')}
            {failed && (
              <span
                data-testid="chat-panel-tool-execution-details-badge"
                data-variant={isTimeout ? 'timeout' : 'failed'}
                className={clsx(
                  'tool-tree-item__detail-badge',
                  'is-error',
                  isTimeout && 'is-timeout'
                )}
              >
                {isTimeout ? t('chatUi.toolResult.timeout') : t('chatUi.toolResult.failed')}
              </span>
            )}
            {isPending && (
              <span className="tool-tree-item__detail-badge is-pending">
                {t('chatUi.toolResult.pending')}
              </span>
            )}
            {resultSuccess && (
              <span className="tool-tree-item__detail-badge is-success" data-testid="chat-panel-tool-execution-details-badge" data-variant="success">
                {t('chatUi.toolResult.success')}
              </span>
            )}
            {resultWordCount !== null && (
              <span className="tool-tree-item__detail-badge">
                {t('chatUi.toolGroup.symphony.resultWords', {
                  count: resultWordCount,
                })}
              </span>
            )}
          </div>
          {result.skillTree && <SkillTreePath tree={result.skillTree} stepIntervalMs={0} />}
          {mermaid ? (
            <>
              <pre
                className={clsx(
                  'tool-tree-item__detail-pre',
                  failed && 'is-failed',
                  result.skillTree && 'mt-2'
                )}
              >
                {formatToolResult(displayedResult)}
              </pre>
              <div className="tool-tree-item__detail-raw" data-testid="chat-panel-tool-result-mermaid">
                <div className="tool-tree-item__detail-label">
                  {t('chatUi.toolResult.flowchart')}
                </div>
                <MarkdownRenderer
                  content={`\`\`\`mermaid\n${mermaid}\n\`\`\``}
                  mermaidCanvasMinHeight={TOOL_FLOWCHART_CANVAS_MIN_HEIGHT}
                  testId="chat-panel-tool-result-mermaid-renderer"
                />
              </div>
            </>
          ) : (!result.skillTree || result.result) && (
            <pre
              className={clsx(
                'tool-tree-item__detail-pre',
                failed && 'is-failed',
                result.skillTree && 'mt-2'
              )}
            >
              {formatToolResult(displayedResult)}
            </pre>
          )}
        </div>
      )}

      {!result && isTimeout && (
        <div className="tool-tree-item__detail-status is-error" data-testid="chat-panel-tool-execution-details-status" data-variant="timeout">
          <ToolStatusIcon tone="error" />
          <span>{t('chatUi.toolResult.timeout')}</span>
        </div>
      )}

      {!result && !isTimeout && status === 'pending' && (
        <div className="tool-tree-item__detail-status is-pending" data-testid="chat-panel-tool-execution-details-status" data-variant="running">
          <ToolStatusIcon tone="pending" />
          <span>{t('chatUi.toolResult.running')}</span>
        </div>
      )}

      {!result && !isTimeout && status === 'completed' && (
        <div className="tool-tree-item__detail-status" data-testid="chat-panel-tool-execution-details-status" data-variant="success">
          <ToolStatusIcon tone="success" />
          <span>{t('chatUi.toolResult.success')}</span>
        </div>
      )}

      {!result && !isTimeout && status === 'error' && (
        <div className="tool-tree-item__detail-status is-error" data-testid="chat-panel-tool-execution-details-status" data-variant="failed">
          <ToolStatusIcon tone="error" />
          <span>{t('chatUi.toolResult.failed')}</span>
        </div>
      )}
    </div>
  );
}

/**
 * 是否按「执行中」展示。已完成/失败/超时，或已有结果，一律不当作执行中，
 * 避免 tool_update / 思考整理后重渲染把旧工具误显示成执行中。
 */
function isDisplayRunning(execution: ToolExecution): boolean {
  if (
    execution.status === 'completed' ||
    execution.status === 'error' ||
    execution.status === 'timeout'
  ) {
    return false;
  }
  if (execution.result?.pending) {
    return true;
  }
  if (execution.result) {
    return false;
  }
  return execution.status === 'pending';
}

interface GroupHeaderLine {
  key: string;
  category: ToolCategory;
  iconKey: ToolIconKey;
  text: string;
  goal?: string;
  running: boolean;
  failed: boolean;
  executions: ToolExecution[];
}

/**
 * 每条工具单独一行展示前端 i18n 标题，call_goal 作可选副标题。
 */
function buildGroupLines(
  executions: ToolExecution[],
  t: (key: string, options?: Record<string, unknown>) => string
): GroupHeaderLine[] {
  const sessionCompletedLabel = t('chatUi.toolGroup.sessionCompleted');
  return executions.map((execution) => {
    const category = classifyToolCall(execution.toolCall.name);
    const iconKey = getToolIconKey(execution.toolCall.name);
    const running = isDisplayRunning(execution);
    const failed = !running && isToolExecutionFailed(execution);
    const label = getExecutionLabel(execution, sessionCompletedLabel, t);
    const goal = execution.toolCall.call_goal?.trim() || undefined;
    return {
      key: execution.toolCallId,
      category,
      iconKey,
      running,
      failed,
      executions: [execution],
      goal,
      text: running
        ? t('chatUi.toolGroup.running', { label })
        : failed
          ? t('chatUi.toolGroup.failed', { label })
          : t('chatUi.toolGroup.completed', { label }),
    };
  });
}

/** 工具动作图标——委托给共享的 ToolActionIcon，className 与 data-testid 保持 chat-panel 约定。 */
function CategoryIcon({ iconKey }: { iconKey: ToolIconKey }) {
  return (
    <ToolActionIcon
      iconKey={iconKey}
      className="tool-tree__cat-icon"
      testId="chat-panel-tool-tree-cat-icon"
    />
  );
}

export { formatDurationPrecise, useNow } from './chatTimelineClock';

export function ToolGroupDisplay({
  executions,
  sessionId = null,
  notices = [],
  showAvatar = true,
  teamLayout = false,
  agentTemplateName,
  teamLeaderIdentity,
  collapseSkillTreeWhenContentStarts = false,
  viewedSkillIds: turnViewedSkillIds = [],
}: ToolGroupDisplayProps) {
  const { t, i18n } = useTranslation();
  const [openKeys, setOpenKeys] = useTimelineRowState<Record<string, boolean>>('tool-open-keys', {});
  const toggleLine = useCallback((key: string) => {
    setOpenKeys((current) => ({ ...current, [key]: !current[key] }));
  }, [setOpenKeys]);
  const visibleExecutions = teamLayout
    ? executions.filter((execution) => !execution.toolCall.memberName)
    : executions;

  const ptcSessionState = usePtcStore((s) => (sessionId ? s.bySession[sessionId] : undefined));
  const ptcRunsToRender: PtcRunRecord[] = [];
  const seenPtcRunIds = new Set<string>();
  const nonPtcExecutions: ToolExecution[] = [];

  for (const execution of visibleExecutions) {
    const toolName = execution.toolCall.name;
    if (toolName !== 'run_code' && toolName !== 'wait_code') {
      nonPtcExecutions.push(execution);
      continue;
    }
    const argRunId =
      typeof execution.toolCall.arguments?.run_id === 'string'
        ? execution.toolCall.arguments.run_id.trim()
        : '';
    const resultText =
      typeof execution.result?.result === 'string' ? execution.result.result : '';
    const runId =
      ptcSessionState?.runIdByToolCallId[execution.toolCallId] ||
      argRunId ||
      parseRunIdFromOuterText(resultText) ||
      execution.toolCallId;

    if (seenPtcRunIds.has(runId)) {
      continue;
    }
    seenPtcRunIds.add(runId);

    const storeRun = ptcSessionState?.runsById[runId];
    if (storeRun) {
      ptcRunsToRender.push(storeRun);
    } else if (toolName === 'run_code') {
      const code =
        typeof execution.toolCall.arguments?.code === 'string'
          ? execution.toolCall.arguments.code
          : '';
      const description =
        typeof execution.toolCall.arguments?.description === 'string'
          ? execution.toolCall.arguments.description
          : '';
      ptcRunsToRender.push({
        runId,
        anchorToolCallId: execution.toolCallId,
        toolCallIds: [execution.toolCallId],
        description,
        code,
        status:
          execution.status === 'completed'
            ? 'completed'
            : execution.status === 'error'
              ? 'failed'
              : 'running',
        subCalls: [],
        consoleChunks: [],
        outerResultText: resultText || undefined,
      });
    }
  }

  const headerLines = buildGroupLines(nonPtcExecutions, t);
  const skillTreeExecutions = visibleExecutions.filter(
    (execution) => execution.result?.skillTree
  );
  const skillTrees = skillTreeExecutions
    .map((execution) => execution.result?.skillTree)
    .filter((tree): tree is NonNullable<typeof tree> => Boolean(tree));
  const beamSearch = [...visibleExecutions]
    .reverse()
    .find((execution) => execution.result?.beamSearch)
    ?.result?.beamSearch;
  const mcpAppExecutions = visibleExecutions.filter((execution) => execution.result?.mcpApp);
  const viewedSkillIds = Array.from(new Set([
    ...turnViewedSkillIds,
    ...collectViewedSkillIds(executions),
  ]));
  if (visibleExecutions.length === 0) {
    return null;
  }

  return (
    <div
      className={clsx(
        'tool-group-frame',
        teamLayout && 'tool-group-frame--team',
        !showAvatar && 'tool-group-frame--no-avatar'
      )}
      data-testid="chat-panel-tool-group"
    >
      {showAvatar ? (
        <div className="pt-0.5 tool-group-frame__avatar" data-testid="chat-panel-tool-group-avatar">
          {!teamLayout && agentTemplateName ? (
            <AgentAvatar agentId={agentTemplateName} alt="" />
          ) : teamLeaderIdentity ? (
            <div className="flex items-center gap-3">
              <TeamLeaderAvatar originalFace={<AgentAvatar identityOverride={teamLeaderIdentity} alt="" />} />
              <span className="chat-avatar-name">
                {resolveTeamLeaderDisplayName(teamLeaderIdentity, i18n.language)}
              </span>
            </div>
          ) : (
            <TeamLeaderAvatar />
          )}
        </div>
      ) : null}
      <div className="min-w-0">
        {beamSearch && (
          <BeamSearchTree
            progress={beamSearch}
            autoCollapse={collapseSkillTreeWhenContentStarts}
          />
        )}
        <div className="tool-tree" data-testid="chat-panel-tool-tree">
          {notices.length > 0 && (
            <div className="tool-tree__notices" data-testid="chat-panel-tool-tree-notices">
              {notices.map((notice) => (
                <div key={notice} className="tool-tree__notice" data-testid="chat-panel-tool-tree-notice" data-variant={notice}>
                  {notice}
                </div>
              ))}
            </div>
          )}
          {headerLines.map((line) => {
            const open = Boolean(openKeys[line.key]);
            const sourceSkill = line.executions[0]?.toolCall.source_skill;
            return (
              <div key={line.key} className="tool-tree__section" data-testid="chat-panel-tool-tree-section" data-variant={line.key}>
                <button
                  type="button"
                  className="tool-tree__header"
                  onClick={() => toggleLine(line.key)}
                  aria-expanded={open}
                  data-testid="chat-panel-tool-tree-header"
                >
                  <span className="tool-tree__header-line" data-testid="chat-panel-tool-tree-header-line">
                    <CategoryIcon iconKey={line.iconKey} />
                    <span className="tool-tree__header-text">
                      <span
                        className={clsx(
                          'tool-tree__header-line-text',
                          line.running && 'is-running',
                          line.failed && 'is-failed'
                        )}
                        data-testid="chat-panel-tool-tree-header-line-text"
                        data-variant={line.running ? 'running' : line.failed ? 'failed' : 'completed'}
                      >
                        {line.text}
                      </span>
                      {sourceSkill && <ToolSkillBadge name={sourceSkill} />}
                      {line.goal ? (
                        <span
                          className="tool-tree__header-goal"
                          data-testid="chat-panel-tool-tree-header-goal"
                        >
                          {line.goal}
                        </span>
                      ) : null}
                    </span>
                    <span
                      className={clsx('tool-tree-item__disclosure', open && 'is-open')}
                      aria-hidden="true"
                    >
                      <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.8">
                        <path strokeLinecap="round" strokeLinejoin="round" d="m8 6 4 4-4 4" />
                      </svg>
                    </span>
                  </span>
                </button>

                <div className={clsx('tool-tree-item__collapse', open && 'is-open')} data-testid="chat-panel-tool-tree-item-collapse">
                  <div className="tool-tree-item__collapse-inner">
                    {line.executions[0] ? (
                      <div className="tool-tree-item__detail-wrap">
                        <ToolExecutionDetails execution={line.executions[0]} />
                      </div>
                    ) : null}
                  </div>
                </div>
              </div>
            );
          })}
        </div>

        {ptcRunsToRender.map((run) => (
          <PtcRunCard key={run.runId} run={run} />
        ))}

        {mcpAppExecutions.map((execution) => (
          <McpAppView
            key={execution.toolCallId}
            app={execution.result!.mcpApp!}
            sessionId={sessionId}
            appInstanceId={execution.toolCallId}
          />
        ))}

        {skillTrees.length > 0 && (
          <SkillTreePath
            trees={skillTrees}
            viewedSkillIds={viewedSkillIds}
            autoCollapse={collapseSkillTreeWhenContentStarts}
          />
        )}
      </div>
    </div>
  );
}
