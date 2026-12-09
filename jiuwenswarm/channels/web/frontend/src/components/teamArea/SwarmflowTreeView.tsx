/**
 * SwarmFlow 树视图组件。
 *
 * 将 WorkflowRun → Phase → Agent 树结构渲染为可折叠的缩进树或组织架构图。
 * 参考 TUI 的 workflows.ts 渲染逻辑，适配 web 端 Tailwind 样式。
 *
 * 功能：
 * - 缩进树 / 组织架构图 两种布局可切换
 * - 状态图标、进度条、模型信息
 * - Session 节点可展开显示各轮次（Turn 0/1/2...）
 * - 点击 waiting_for_human agent 重新打开 ask-user 对话框
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useState, type ReactElement } from 'react';
import {
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleX,
  CircleDot,
  Circle,
  Square,
  Smile,
  Loader2,
  Pause,
  Play,
  RefreshCw,
  GitBranch,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  type WorkflowRun,
  type WorkflowPhase,
  type WorkflowAgent,
  type WorkflowStatus,
  type WorkflowVerifyGroup,
  formatBudgetK,
  groupWorkflowAgentsByName,
  childPhasesOf,
  findWorkflowAgent,
  countWaitingForHuman,
  parseTurnFromCorrelationId,
  detectAgentLoops,
  detectPhaseLoops,
  sortPhasesByExecution,
  computeLoopStatus,
  computeSessionStatus,
  findActiveIterationIndex,
  isWorkflowRunEnded,
  orderRunsForTreeView,
  workflowAgentIdentity,
  workflowAgentAvatarName,
  isForkSessionNode,
  forkParentDisplay,
  parseVerifyOutcome,
  verifyVoteText,
  verifyRoundText,
  summarizeVerifyVotes,
  partitionAgentsByVerifyGroups,
  compactTokenLabel,
  sessionMembersAcrossPhases,
  workflowAgentFullName,
  workflowAgentProgressPercent,
  workflowAgentProgressLabel,
  workflowPhaseDisplayStatus,
} from './workflowTypes';
import { useChatStore } from '../../stores/chatStore';
import { useSessionStore } from '../../stores/sessionStore';
import { webRequest } from '../../services/webClient';
import type { AskUserQuestionPayload, WebError } from '../../types/websocket';
import {
  AgentDetailModal,
  buildDetailSections,
  formatCharCount,
  accentChipClass,
  type AgentModalState,
  type DetailSection,
} from './AgentDetailModal';
import { TeamMemberAvatar } from '../TeamMemberAvatar';
import { Toast } from '../ConnectorMarket/Toast';
import './SwarmflowTreeView.css';

// ── 状态图标映射 ──────────────────────────────────────────

function StatusIcon({ status, className }: { status: WorkflowStatus; className?: string }) {
  const cls = className ?? 'w-4 h-4 shrink-0';
  switch (status) {
    case 'completed':
      return <CircleCheck className={`${cls} text-emerald-500`} />;
    case 'failed':
      return <CircleX className={`${cls} text-red-500`} />;
    case 'running':
      return <Loader2 className={`${cls} text-blue-500 animate-spin`} />;
    case 'paused':
      return <Pause className={`${cls} text-violet-500`} />;
    case 'pending':
    case 'planned':
      return <CircleDot className={`${cls} text-gray-400`} />;
    case 'stopped':
      return <Square className={`${cls} text-gray-400`} />;
    case 'waiting_for_human':
      return <Smile className={`${cls} text-amber-500`} />;
    default:
      return <Circle className={`${cls} text-gray-400`} />;
  }
}

// 控制 RPC 失败时服务端带回的权威 status → toast 文案 key 映射。
// 服务端在 controller miss 时会把 run 的真实状态（终态/暂停态）附在失败
// payload 里，前端据此提示并纠正陈旧卡片。
const CONTROL_STATUS_KEY: Record<string, string> = {
  completed: 'swarmflow.controlAlreadyCompleted',
  stopped: 'swarmflow.controlAlreadyStopped',
  failed: 'swarmflow.controlAlreadyFailed',
  paused: 'swarmflow.controlAlreadyPaused',
  running: 'swarmflow.controlUnavailable',
};

// ── 状态文本 ──────────────────────────────────────────────

function statusText(status: WorkflowStatus, t: (k: string) => string): string {
  const map: Record<WorkflowStatus, string> = {
    planned: t('swarmflow.statusPlanned'),
    pending: t('swarmflow.statusPending'),
    running: t('swarmflow.statusRunning'),
    paused: t('swarmflow.statusPaused'),
    completed: t('swarmflow.statusCompleted'),
    failed: t('swarmflow.statusFailed'),
    stopped: t('swarmflow.statusStopped'),
    waiting_for_human: t('swarmflow.statusWaitingForHuman'),
  };
  return map[status] ?? status;
}

// ── 进度条 ────────────────────────────────────────────────

function ProgressBar({ completed, total, status, runStatus }: {
  completed: number;
  total: number;
  status: WorkflowStatus;
  runStatus?: WorkflowStatus;
}) {
  const pct = workflowAgentProgressPercent(completed, total, status, runStatus);
  return (
    <div className="flex items-center gap-2 shrink-0 whitespace-nowrap">
      <div className="swarmflow-run-progress-track w-16 h-1.5 shrink-0 rounded-full bg-secondary overflow-hidden">
        <div
          className="h-full rounded-full bg-blue-500 transition-all"
          style={{ width: `${pct}%` }}
        />
      </div>
      <span className="text-xs text-text-muted tabular-nums">
        {workflowAgentProgressLabel(completed, total, status, runStatus)}
      </span>
    </div>
  );
}

// ── 迭代进度条 ────────────────────────────────────────────

function statusDotColor(status: WorkflowStatus): string {
  switch (status) {
    case 'completed': return 'bg-emerald-500';
    case 'running': return 'bg-blue-500 animate-pulse';
    case 'paused': return 'bg-violet-500';
    case 'failed': return 'bg-red-500';
    case 'waiting_for_human': return 'bg-amber-500';
    case 'pending':
    case 'planned': return 'bg-gray-400';
    case 'stopped': return 'bg-gray-600';
    default: return 'bg-gray-400';
  }
}

function IterationStrip<T extends { status: WorkflowStatus }>({
  members,
  selectedIndex,
  onSelect,
}: {
  members: T[];
  selectedIndex: number;
  onSelect: (index: number) => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex items-center gap-1 shrink-0">
      {members.map((member, i) => (
        <button
          key={i}
          type="button"
          className={`w-2.5 h-2.5 rounded-full transition-all hover:scale-125 ${statusDotColor(member.status)} ${
            i === selectedIndex ? 'ring-2 ring-blue-400 ring-offset-1 ring-offset-card' : ''
          }`}
          title={t('swarmflow.iterationDotTitle', { index: i + 1, status: member.status })}
          data-testid="team-area-swarmflow-iteration-dot"
          data-variant={i}
          onClick={(e) => {
            e.stopPropagation();
            onSelect(i);
          }}
        />
      ))}
    </div>
  );
}

// ── Agent 循环节点（场景 A：同名 agent 迭代） ─────────────

function AgentLoopNode({
  name,
  members,
  depth,
  runId,
  sessionId,
}: {
  name: string;
  members: WorkflowAgent[];
  depth: number;
  runId: string;
  sessionId: string;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(true);
  const [selectedIdx, setSelectedIdx] = useState(() => findActiveIterationIndex(members));
  const loopStatus = useMemo(() => computeLoopStatus(members), [members]);
  const completedCount = members.filter(
    (m) => m.status === 'completed' || m.status === 'failed' || m.status === 'stopped',
  ).length;

  return (
    <div>
      {/* 循环头部 */}
      <div
        className="flex items-center gap-2 px-2 py-1.5 rounded-md hover:bg-secondary/50 transition-colors cursor-pointer"
        style={{ paddingLeft: `${depth * 20 + 8}px` }}
        onClick={() => setExpanded((v) => !v)}
        data-testid="team-area-swarmflow-loop-header"
        data-variant={name}
      >
        {expanded ? (
          <ChevronDown className="w-4 h-4 text-text-muted shrink-0" />
        ) : (
          <ChevronRight className="w-4 h-4 text-text-muted shrink-0" />
        )}
        <RefreshCw className={`w-4 h-4 shrink-0 text-purple-500 ${loopStatus === 'running' ? 'animate-spin' : ''}`} />
        <span className="text-sm font-medium text-text break-words" title={name}>{name}</span>
        <span className="text-xs text-text-muted shrink-0">{t('swarmflow.iterationCount', { count: members.length })}</span>
        <span className="text-xs text-text-muted shrink-0">
          {completedCount}/{members.length}
        </span>
        <IterationStrip
          members={members}
          selectedIndex={selectedIdx}
          onSelect={setSelectedIdx}
        />
      </div>

      {/* 展开内容 */}
      {expanded && (
        <div>
          {members.map((member, i) =>
            i === selectedIdx ? (
              <AgentNode
                key={member.id}
                agent={member}
                phaseAgents={members}
                depth={depth + 1}
                runId={runId}
                sessionId={sessionId}
              />
            ) : (
              <div
                key={member.id}
                className="flex items-center gap-2 px-2 py-1 rounded-md hover:bg-secondary/30 transition-colors cursor-pointer"
                style={{ paddingLeft: `${(depth + 1) * 20 + 8}px` }}
                onClick={(e) => {
                  e.stopPropagation();
                  setSelectedIdx(i);
                }}
                data-testid="team-area-swarmflow-iteration-row"
                data-variant={i}
              >
                <div className="w-[18px] shrink-0" />
                <StatusIcon status={member.status} className="w-3.5 h-3.5" />
                <span className="text-xs text-text-muted">
                  {t('swarmflow.iterationRound', { index: i + 1 })}
                </span>
                {(member.outcome ?? member.outcome_preview) && (
                  <span className="text-xs text-text-muted/70 truncate flex-1">
                    {member.outcome ?? member.outcome_preview}
                  </span>
                )}
              </div>
            ),
          )}
        </div>
      )}
    </div>
  );
}

// ── Phase 循环节点（场景 B：前缀+数字后缀 phase） ──────────

function PhaseLoopNode({
  baseName,
  members,
  workflow,
  depth,
  runId,
  sessionId,
}: {
  baseName: string;
  members: WorkflowPhase[];
  workflow: WorkflowRun;
  depth: number;
  runId: string;
  sessionId: string;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(true);
  const [selectedIdx, setSelectedIdx] = useState(() => findActiveIterationIndex(members));
  const displayMembers = members.map((member) => ({
    ...member,
    status: workflowPhaseDisplayStatus(member, workflow.status),
  }));
  const loopStatus = useMemo(() => computeLoopStatus(displayMembers), [members, workflow.status]);
  const completedCount = displayMembers.filter(
    (member) => member.status === 'completed' || member.status === 'failed' || member.status === 'stopped',
  ).length;

  return (
    <div>
      <div
        className="flex items-center gap-2 px-2 py-1.5 rounded-md hover:bg-secondary/50 transition-colors cursor-pointer"
        style={{ paddingLeft: `${depth * 20 + 8}px` }}
        onClick={() => setExpanded((v) => !v)}
        data-testid="team-area-swarmflow-loop-header"
        data-variant={baseName}
      >
        {expanded ? (
          <ChevronDown className="w-4 h-4 text-text-muted shrink-0" />
        ) : (
          <ChevronRight className="w-4 h-4 text-text-muted shrink-0" />
        )}
        <RefreshCw className={`w-4 h-4 shrink-0 text-purple-500 ${loopStatus === 'running' ? 'animate-spin' : ''}`} />
        <span className="text-sm font-medium text-text break-words" title={baseName}>{baseName}</span>
        <span className="text-xs text-text-muted shrink-0">{t('swarmflow.iterationCount', { count: members.length })}</span>
        <span className="text-xs text-text-muted shrink-0">
          {completedCount}/{members.length}
        </span>
        <IterationStrip
          members={displayMembers}
          selectedIndex={selectedIdx}
          onSelect={setSelectedIdx}
        />
      </div>

      {expanded && (
        <div>
          {members.map((phase, i) =>
            i === selectedIdx ? (
              <PhaseNode
                key={phase.id}
                phase={phase}
                workflow={workflow}
                depth={depth + 1}
                runId={runId}
                sessionId={sessionId}
              />
            ) : (
              <div
                key={phase.id}
                className="flex items-center gap-2 px-2 py-1 rounded-md hover:bg-secondary/30 transition-colors cursor-pointer"
                style={{ paddingLeft: `${(depth + 1) * 20 + 8}px` }}
                onClick={(e) => {
                  e.stopPropagation();
                  setSelectedIdx(i);
                }}
                data-testid="team-area-swarmflow-iteration-row"
                data-variant={i}
              >
                <div className="w-[18px] shrink-0" />
                <StatusIcon status={workflowPhaseDisplayStatus(phase, workflow.status)} className="w-3.5 h-3.5" />
                <span className="text-xs text-text-muted">
                  {t('swarmflow.iterationRound', { index: phase.iteration ?? i + 1 })}
                </span>
                <span className="text-xs text-text-muted/70 shrink-0">
                  {workflowAgentProgressLabel(
                    phase.completed_agent_count ??
                      (phase.agents ?? []).filter(
                        (a) =>
                          a.status === 'completed' ||
                          a.status === 'failed' ||
                          a.status === 'stopped',
                      ).length,
                    phase.agent_count ?? (phase.agents ?? []).length,
                    phase.status,
                    workflow.status,
                  )}
                </span>
              </div>
            ),
          )}
        </div>
      )}
    </div>
  );
}

// ── Agent 节点 ────────────────────────────────────────────

// Detail chip badge: prompt/outcome counts are tokens and carry the `tok`
// unit; the remaining sections fall back to character counts, which stay
// bare (an unmarked count means characters).
function detailChipBadge(
  agent: WorkflowAgent,
  sec: DetailSection,
): { value: string; unit: string; cache: string | null } {
  if (sec.key === 'prompt') {
    const n = agent.input_token_count;
    const cache = agent.cache_token_count;
    const cacheRate =
      n != null && n > 0 && cache != null && cache > 0
        ? `${Math.round((cache / n) * 100)}%`
        : null;
    return { value: n != null && n > 0 ? compactTokenLabel(n) : '', unit: 'tok', cache: cacheRate };
  }
  if (sec.key === 'outcome') {
    const n = agent.output_token_count;
    return { value: n != null && n > 0 ? compactTokenLabel(n) : '', unit: 'tok', cache: null };
  }
  if (sec.key === 'activity') {
    // 工具活动对没有文本内容——徽章显示条目数。
    return { value: String(sec.activity?.length ?? 0), unit: '', cache: null };
  }
  return { value: formatCharCount(sec.content), unit: '', cache: null };
}

// Reviewer 行的 role 弱化标注配色：跟随行首状态图标同色系（与图标成组）。
function roleTagCls(status: WorkflowStatus): string {
  switch (status) {
    case 'completed':
      return 'text-emerald-600 dark:text-emerald-300';
    case 'failed':
      return 'text-red-600 dark:text-red-300';
    case 'running':
      return 'text-blue-600 dark:text-blue-300';
    case 'paused':
      return 'text-violet-600 dark:text-violet-300';
    case 'waiting_for_human':
      return 'text-amber-600 dark:text-amber-300';
    default:
      return 'text-text-muted';
  }
}

function AgentNode({
  agent,
  phaseAgents,
  depth,
  runId,
  sessionId,
  roleTag,
  voteBadge,
  workflow,
  avatarName,
}: {
  agent: WorkflowAgent;
  phaseAgents: WorkflowAgent[];
  depth: number;
  runId: string;
  sessionId: string;
  /** 评审员行展示的业务角色（verifier/inspector/challenger），纯展示。 */
  roleTag?: string | null;
  /** 评审员行票徽章（verify 面板传入；普通 agent 行自行解析 outcome）。 */
  voteBadge?: ReturnType<typeof parseVerifyOutcome>;
  /** 整个 run（跨 phase）：session 节点的跨轮聚合按 member_name 在全 run 收集，
   *  否则 analyst 分属基线/综合/裁决三个 phase 时每张卡只聚到本 phase 的轮次。 */
  workflow?: WorkflowRun;
  /** 头像键：展示名可被调用方裁剪（verify 面板剥前缀），但头像哈希必须用
   *  原名才能与成员列表同源，缺省即 workflowAgentAvatarName(agent)。 */
  avatarName?: string;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(agent.status === 'running');
  const [showDetail, setShowDetail] = useState(false);
  const [modalState, setModalState] = useState<AgentModalState | null>(null);
  // 弹窗当前展示的 agent（行 agent 或某个轮次 member）：决定弹窗标题与调用记录的
  // 过滤身份（member_id = run_id:agent_id）。null = 行 agent（详情 chip 入口）。
  const [modalTarget, setModalTarget] = useState<{ id: string; label: string } | null>(null);

  // 汇总当前 agent 可用的详情 section（标签与弹窗共用同一数据源）
  const detailSections = useMemo(() => buildDetailSections(t, agent), [t, agent]);

  // 行内工具提示：运行中的节点显示最近一条工具活动名；无活动的运行中节点保持原样。
  const latestToolName = useMemo(() => {
    if (agent.status !== 'running') return null;
    const acts = agent.activity ?? [];
    for (let i = acts.length - 1; i >= 0; i--) {
      if (acts[i].tool_name) return acts[i].tool_name;
    }
    return null;
  }, [agent.status, agent.activity]);

  const isSession = agent.node_type === 'agent_session'
    || agent.node_type === 'agent_session_fork'
    || agent.node_type === 'human_session';
  const isFork = isForkSessionNode(agent);
  // 票徽章：verify 面板传入（votes join，刷新后仍可见）；普通行解析自身 outcome。
  const verdict = voteBadge ?? parseVerifyOutcome(agent.outcome);
  // 收集该 session 的所有轮次（跨 phase，用于展开箭头判定与按 phase 过滤的种子）；
  // token Σ 与 turn 明细都只取本 phase 内的轮次（phaseSessionMembers）。
  // 优先用 member_name（跨 phase 唯一），旧 run 缺失时退回本 phase 的 label 分组。
  const sessionMembers = useMemo(() => {
    if (!isSession) return [];
    if (!workflow || !agent.member_name) {
      return groupWorkflowAgentsByName(phaseAgents).sessions.find(
        (s) => s.label === agent.name,
      )?.members ?? [];
    }
    return sessionMembersAcrossPhases(
      workflow,
      agent.member_name,
      agent.name,
      agent.node_type,
    );
  }, [isSession, workflow, agent.member_name, agent.name, agent.node_type, phaseAgents]);
  // 当前 phase 内的轮次（明细展示用，不跨 phase）。
  const phaseSessionMembers = useMemo(() => {
    const phaseIds = new Set(phaseAgents.map((a) => a.id));
    return sessionMembers.filter((m) => phaseIds.has(m.id));
  }, [sessionMembers, phaseAgents]);


  const hasSessionTree = isSession && sessionMembers.length >= 1;
  const hasPhaseSessionTree = isSession && phaseSessionMembers.length >= 1;

  // Session 节点的 representative 是 Turn 0 的条目（状态已按 members 聚合），
  // token 计费字段只累计本 phase 内的轮次：analyst 会跨 phase 复用（基线/综合/裁决
  // 各一轮），跨 phase 求和会让多个 phase 的同名节点显示同一总额，失去区分度；
  // turn 明细也按 phase 展示，chips 口径与之一致。任一轮都没报过值时保持 null（隐藏）。
  const displayAgent = useMemo(() => {
    if (!hasPhaseSessionTree) return agent;
    const sum = (pick: (m: WorkflowAgent) => number | null | undefined): number | null => {
      let total = 0;
      let seen = false;
      for (const m of phaseSessionMembers) {
        const v = pick(m);
        if (v != null) {
          total += v;
          seen = true;
        }
      }
      return seen ? total : null;
    };
    return {
      ...agent,
      token_count: sum((m) => m.token_count),
      input_token_count: sum((m) => m.input_token_count),
      output_token_count: sum((m) => m.output_token_count),
      cache_token_count: sum((m) => m.cache_token_count),
    };
  }, [hasPhaseSessionTree, agent, phaseSessionMembers]);

  // detail_pending=true 表示该 agent 仅含摘要（get_phase 下发），prompt/outcome 等
  // 大文本字段尚未拉取——展开详情或弹窗时按需调 get_agent 补全完整体（通用，不限 human）。
  // 按 agentId 参数化：行 agent 与 session 节点的各轮 member 共用同一条懒拉路径。
  const ensureAgentDetailFor = useCallback(async (agentId: string) => {
    const store = useSessionStore.getState();
    const lookup = findWorkflowAgent(
      store.runtimes[sessionId]?.workflowRuns ?? [],
      runId,
      agentId,
    );
    if (!lookup || lookup.agent.detail_pending !== true) return;
    await store
      .loadAgentDetail(sessionId, runId, lookup.phase.id, agentId)
      .catch(() => undefined);
  }, [runId, sessionId]);
  const agentDetailPending = agent.detail_pending === true;
  const ensureAgentDetail = useCallback(
    () => ensureAgentDetailFor(agent.id),
    [ensureAgentDetailFor, agent.id],
  );

  // 点开某一轮（agent_session / human_session / fork 的 Turn 行）：懒拉该轮完整体，
  // 弹窗身份切到该轮 member——弹窗的 liveAgent 按 run_id:agent_id 从 store 实时重建
  // sections，输入/输出/调用记录都按该轮过滤。
  const openTurnDetail = useCallback(
    (member: WorkflowAgent, turn: number | null) => {
      void ensureAgentDetailFor(member.id);
      setModalTarget({
        id: member.id,
        label: turn === null ? agent.name : `${agent.name} · Turn ${turn}`,
      });
      const sections = buildDetailSections(t, member);
      setModalState({ sections, activeKey: sections[0]?.key ?? 'prompt' });
    },
    [agent.name, ensureAgentDetailFor, t],
  );

  // 详情展开时懒拉完整 agent 主体（get_agent）。
  useEffect(() => {
    if (!showDetail || !agentDetailPending) return;
    void ensureAgentDetail();
  }, [showDetail, agentDetailPending, ensureAgentDetail]);

  const handleAgentClick = useCallback(() => {
    if (agent.status !== 'waiting_for_human') return;
    void (async () => {
      let question = agent.human_prompt?.trim();
      if (!question) {
        // Phase summary 可能未携带 prompt——按需拉单个 agent 完整体（get_agent）。
        await ensureAgentDetail();
        const refreshed = findWorkflowAgent(
          useSessionStore.getState().runtimes[sessionId]?.workflowRuns ?? [],
          runId,
          agent.id,
        );
        question = refreshed?.agent.human_prompt?.trim();
      }
      const corr = agent.correlation_id ?? agent.id;
      // Look up attribution and run name from the store (same pattern as
      // ensureAgentDetail): only the session-aggregation call site passes the
      // workflow prop down to AgentNode, relying on it would miss the others.
      const run = useSessionStore
        .getState()
        .runtimes[sessionId]?.workflowRuns.find((item) => item.id === runId);
      const payload: AskUserQuestionPayload = {
        request_id: `swarmflow:${runId}:${corr}`,
        source: 'swarmflow_human',
        questions: [
          {
            question: question || t('swarmflow.waitingForHumanFallback'),
            header: agent.name,
            options: [],
            multi_select: false,
          },
        ],
        swarmflowMeta: {
          run_id: runId,
          correlation_id: corr,
          agent_id: agent.id,
          agent_name: agent.name,
          // The attribution prefix is composed from meta at render time in
          // InteractionPrompt (i18n); pass the data through, keep the header plain.
          executor: run?.executor ?? null,
          workflow_name: run?.name ?? null,
        },
      };
      useChatStore.getState().enqueuePendingQuestion(sessionId, payload);
    })();
  }, [agent, runId, sessionId, ensureAgentDetail, t]);

  // 刷新页面等场景会清空 pendingQuestions（后端 chat.ask_user_question 只在状态
  // 首次跳转时推一次，无快照回放）——节点挂载时若已处于 waiting_for_human，按
  // 当前状态补一次弹窗，语义等同用户手动点击该行。
  useEffect(() => {
    handleAgentClick();
  }, [agent.status]);

  return (
    <div>
      <div
        className="flex items-center gap-2 px-2 py-1 rounded-md hover:bg-secondary/50 transition-colors"
        style={{ paddingLeft: `${depth * 20 + 8}px` }}
        onClick={handleAgentClick}
        role={agent.status === 'waiting_for_human' ? 'button' : undefined}
        title={agent.status === 'waiting_for_human' ? t('swarmflow.clickToReply') : undefined}
        data-testid="team-area-swarmflow-agent-row"
        data-variant={agent.id}
      >
        {hasSessionTree && (
          <button
            type="button"
            className="shrink-0 p-0.5 rounded hover:bg-secondary"
            onClick={(e) => {
              e.stopPropagation();
              setExpanded((v) => !v);
            }}
          >
            {expanded ? (
              <ChevronDown className="w-3.5 h-3.5 text-text-muted" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5 text-text-muted" />
            )}
          </button>
        )}
        {!hasSessionTree && <div className="w-[18px] shrink-0" />}
        {isFork ? (
          <>
            <GitBranch className="w-4 h-4 shrink-0 text-purple-500" />
            {/* fork 徽章紧跟分叉图标之后、label 之前，与图标同紫色成组 */}
            <span
              className="text-[10px] text-purple-500 shrink-0 bg-purple-500/10 px-1 rounded"
              title={agent.parent_session_id ? t('swarmflow.forkFromSession', { name: forkParentDisplay(agent.parent_session_id) }) : t('swarmflow.forkChildSession')}
            >
              fork{agent.parent_session_id ? `(${forkParentDisplay(agent.parent_session_id)})` : ''}
            </span>
            <span
              className="shrink-0"
              title={workflowAgentFullName(agent, runId)}
              data-testid="team-area-swarmflow-agent-avatar"
              data-variant={agent.id}
            >
              <TeamMemberAvatar
                member={avatarName ?? workflowAgentAvatarName(agent)}
                identity={workflowAgentIdentity(agent)}
                className="w-5 h-5 shrink-0 rounded-full"
                imageClassName="rounded-full"
                alt={avatarName ?? workflowAgentAvatarName(agent)}
              />
            </span>
          </>
        ) : (
          <>
            <StatusIcon status={agent.status} />
            {/* 评审员行 role 弱化标注：图标后、label 前，与图标同色系 */}
            {roleTag && (
              <span
                className={`shrink-0 text-[10px] font-medium ${roleTagCls(agent.status)}`}
                data-testid="team-area-swarmflow-agent-role"
                data-variant={agent.id}
              >
                {roleTag}
              </span>
            )}
            <span
              className="shrink-0"
              title={workflowAgentFullName(agent, runId)}
              data-testid="team-area-swarmflow-agent-avatar"
              data-variant={agent.id}
            >
              <TeamMemberAvatar
                member={avatarName ?? workflowAgentAvatarName(agent)}
                identity={workflowAgentIdentity(agent)}
                className="w-5 h-5 shrink-0 rounded-full"
                imageClassName="rounded-full"
                alt={avatarName ?? workflowAgentAvatarName(agent)}
              />
            </span>
          </>
        )}
        {/* 主文字永远是脚本给节点的 label（同一专家被多次调用时唯一可区分）；
            专家身份靠头像 ★ 与悬浮提示"专家：展示名（成员名）"，不占行内空间。 */}
        <span
          className="text-sm text-text break-words flex-1 inline-flex items-baseline gap-1.5 min-w-0"
          data-testid="team-area-swarmflow-agent-name"
          data-variant={agent.id}
          title={agent.agent_template
            ? `${agent.name}\n${t('swarmflow.expertIdentity', {
                name: agent.display_name ?? agent.agent_template,
                template: agent.agent_template,
              })}`
            : agent.name}
        >
          {agent.name}
        </span>
        {verdict && (
          <span className={`shrink-0 text-[11px] font-medium px-1.5 py-0.5 rounded-full ${
            verdict.type === 'pass'
              ? 'bg-emerald-100 dark:bg-emerald-900/30 text-emerald-700 dark:text-emerald-300'
              : verdict.type === 'fail'
              ? 'bg-red-100 dark:bg-red-900/30 text-red-700 dark:text-red-300'
              : 'bg-amber-100 dark:bg-amber-900/30 text-amber-700 dark:text-amber-300'
          }`}>
            {verifyVoteText(t, verdict)}
          </span>
        )}
        {agent.model && (
          <span className="text-xs text-text-muted shrink-0">{agent.model}</span>
        )}
        {latestToolName && (
          <span
            className="text-[10px] text-text-muted/60 shrink-0 max-w-[14ch] truncate"
            title={latestToolName}
            data-testid="team-area-swarmflow-agent-tool-hint"
            data-variant={agent.id}
          >
            {latestToolName}
          </span>
        )}
        {/* 展开 input/output 详情：完整体已就绪（有 prompt/outcome/error）或仅为摘要待拉取时均显示 */}
        {(agent.prompt || agent.outcome || agent.error || agentDetailPending) && (
          <button
            type="button"
            className="shrink-0 p-0.5 rounded hover:bg-secondary"
            data-testid="team-area-swarmflow-agent-detail-toggle"
            data-variant={agent.id}
            onClick={(e) => {
              e.stopPropagation();
              setShowDetail((v) => !v);
            }}
          >
            {showDetail ? (
              <ChevronDown className="w-3 h-3 text-text-muted" />
            ) : (
              <ChevronRight className="w-3 h-3 text-text-muted" />
            )}
          </button>
        )}
        {agent.status === 'waiting_for_human' && (
          <span className="text-xs text-amber-500 shrink-0 animate-pulse" data-testid="team-area-swarmflow-agent-waiting-hint">
            {t('swarmflow.clickToReply')}
          </span>
        )}
      </div>

      {/* Input / Output 详情：子标题标签，点击弹窗查看 */}
      {showDetail && detailSections.length > 0 && (
        <div
          className="mx-2 mb-1 flex flex-wrap items-center gap-1.5 rounded-lg border border-border/50 bg-card/50 px-2 py-1.5"
          style={{ marginLeft: `${depth * 20 + 28}px` }}
          data-testid="team-area-swarmflow-agent-detail-chips"
          data-variant={agent.id}
        >
          {/* Meta 信息 */}
          {(agent.model || displayAgent.token_count != null || agent.duration_ms != null || agent.started_at) && (
            <div className="flex items-center gap-2 text-[10px] text-text-muted/70 mr-auto pr-2">
              {agent.model && <span className="font-mono">{agent.model}</span>}
              {displayAgent.token_count != null && <span>{displayAgent.token_count} tok</span>}
              {agent.duration_ms != null && <span>{(agent.duration_ms / 1000).toFixed(1)}s</span>}
              {agent.started_at && <span>{new Date(agent.started_at).toLocaleTimeString()}</span>}
            </div>
          )}

          {detailSections.map((sec) => {
            const badge = detailChipBadge(displayAgent, sec);
            return (
              <button
                key={sec.key}
                type="button"
                aria-label={badge.value ? `${sec.label} (${badge.value} ${badge.unit || t('swarmflow.charUnit')})` : sec.label}
                data-testid="team-area-swarmflow-agent-detail-chip"
                data-variant={sec.key}
                onClick={(e) => {
                  e.stopPropagation();
                  setModalTarget(null);
                  setModalState({ sections: detailSections, activeKey: sec.key });
                }}
                className={`shrink-0 inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors ${accentChipClass[sec.accent]}`}
              >
                <span>{sec.icon} {sec.label}</span>
                {badge.value && (
                  <span className="ml-0.5 px-1 rounded bg-black/10 dark:bg-white/10 text-[9px] tabular-nums opacity-80">
                    {badge.unit ? `${badge.value} ${badge.unit}` : badge.value}
                  </span>
                )}
                {badge.cache && (
                  <span className="ml-0.5 px-1 rounded-full bg-cyan-500/10 text-cyan-600 dark:text-cyan-300 text-[9px] tabular-nums">
                    cache {badge.cache}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}

      {/* 内容弹窗：标题含 Agent 名 + Tab 切换不同 section（共享组件） */}
      <AgentDetailModal
        state={modalState}
        agentName={modalTarget?.label ?? agent.name}
        onClose={() => {
          setModalState(null);
          setModalTarget(null);
        }}
        onTabChange={(key) => setModalState((prev) => (prev ? { ...prev, activeKey: key } : prev))}
        callRecordsSource={{ sessionId, memberId: `${runId}:${modalTarget?.id ?? agent.id}` }}
      />

      {/* Outcome 副文本（详情展开时隐藏） */}
      {/* Outcome 副文本：完整体未就绪时用摘要预览兜底（恢复路径），展开详情时隐藏 */}
      {((agent.outcome || agent.outcome_preview) && !showDetail) && (
        <div
          className="flex items-start gap-1.5 px-2 pb-1 text-xs text-text-muted/60"
          style={{ paddingLeft: `${depth * 20 + 28}px` }}
          data-testid="team-area-swarmflow-agent-outcome-preview"
        >
          <span className="shrink-0 text-text-muted/40">└</span>
          <span className="min-w-0 flex-1 truncate">{agent.outcome ?? agent.outcome_preview}</span>
        </div>
      )}
      {((agent.error || agent.error_preview) && !showDetail) && (
        <div
          className="flex items-start gap-1.5 px-2 pb-1 text-xs text-red-400/80"
          style={{ paddingLeft: `${depth * 20 + 28}px` }}
          data-testid="team-area-swarmflow-agent-error-preview"
        >
          <span className="shrink-0 text-red-400/40">└</span>
          <span className="min-w-0 flex-1 truncate">{agent.error ?? agent.error_preview}</span>
        </div>
      )}

      {/* Session turns */}
      {hasPhaseSessionTree && expanded && (
        <div
          className="border-l border-border/30 ml-4"
          style={{ marginLeft: `${depth * 20 + 16}px` }}
          data-testid="team-area-swarmflow-agent-turns"
          data-variant={agent.id}
        >
          {phaseSessionMembers.map((member) => {
            const turn = parseTurnFromCorrelationId(member.correlation_id);
            return (
              <div key={member.id} className="relative pl-4">
                <div className="absolute left-0 top-1/2 -translate-y-1/2 w-3 border-t border-border/30" />
                <button
                  type="button"
                  className="flex w-full items-center gap-2 px-2 py-1 rounded-md hover:bg-secondary/50 text-left"
                  title={t('swarmflow.turnDetailHint')}
                  data-testid="team-area-swarmflow-agent-turn"
                  data-variant={member.id}
                  onClick={() => openTurnDetail(member, turn)}
                >
                  <StatusIcon status={member.status} className="w-3.5 h-3.5" />
                  <span className="text-xs text-text-muted">
                    Turn {turn ?? '?'}
                  </span>
                  {(member.outcome ?? member.outcome_preview) && (
                    <span className="text-xs text-text-muted/60 truncate flex-1">
                      {member.outcome ?? member.outcome_preview}
                    </span>
                  )}
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

// ── Phase 节点 ────────────────────────────────────────────

// ── verify 单层面板（一个 verify() = 一个面板；同 label 多轮靠圆点切换，无汇总层） ──

function verifyRoundDotCls(group: WorkflowVerifyGroup): string {
  if (group.status !== 'settled') return 'bg-blue-500 animate-pulse';
  if (group.verdict === 'pass') return 'bg-emerald-500';
  if (group.verdict === 'fail') return 'bg-red-500';
  return 'bg-amber-500';
}

// 评审员行 role：优先 votes[].role（按 name 精确 join）；旧 run 无 votes 时回退
// reviewer_roles 名册（与 reviewer_labels 对仗）。纯展示，不参与判定。
function reviewerRole(group: WorkflowVerifyGroup, agentName: string): string | null {
  const fromVotes = (group.votes ?? []).find((v) => v.name === agentName)?.role;
  if (fromVotes) return fromVotes;
  const idx = (group.reviewer_labels ?? []).indexOf(agentName);
  return idx >= 0 ? (group.reviewer_roles?.[idx] ?? null) : null;
}

// 评审员行票徽章：运行中直接解析 agent.outcome（结构化票 JSON）；刷新后 summary
// 不带 outcome（重文本走 get_agent 懒拉），回退 group.votes 按 name join——两条
// 路径同一文案/配色，行上始终可见，不用展开详情。
function voteBadgeFor(
  group: WorkflowVerifyGroup,
  agent: WorkflowAgent,
): ReturnType<typeof parseVerifyOutcome> {
  const fromOutcome = parseVerifyOutcome(agent.outcome, group.threshold ?? 0.85);
  if (fromOutcome) return fromOutcome;
  const vote = (group.votes ?? []).find((v) => v.name === agent.name);
  if (!vote) return null;
  if (vote.kind === 'verdict') {
    if (vote.decision === 'pass') return { type: 'pass' };
    if (vote.decision === 'fail') return { type: 'fail' };
    return { type: 'undecided' };
  }
  if (typeof vote.score === 'number') {
    return { type: 'score', score: vote.score };
  }
  return { type: 'undecided' };
}

// 面板整体输入/输出 token：verify 自身不跑模型，= 各 reviewer 之和（未落部分按 0，
// 数字随 settled 事件增量刷新）。cache 是 input 的子集，rate 分母仍为 input。
function verifyPanelTokens(reviewers: WorkflowAgent[]): {
  input: number;
  output: number;
  cacheRate: number | null;
} {
  let input = 0;
  let output = 0;
  let cache = 0;
  for (const r of reviewers) {
    input += r.input_token_count ?? 0;
    output += r.output_token_count ?? 0;
    cache += r.cache_token_count ?? 0;
  }
  const cacheRate = input > 0 && cache > 0 ? Math.round((cache / input) * 100) : null;
  return { input, output, cacheRate };
}

function VerifyPanel({
  rounds,
  phaseAgents,
  runId,
  sessionId,
  phaseId,
}: {
  rounds: Array<{ group: WorkflowVerifyGroup; reviewers: WorkflowAgent[] }>;
  phaseAgents: WorkflowAgent[];
  runId: string;
  sessionId: string;
  phaseId: string;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(true);
  // 默认选中最新未结算轮，全结算后停在最后一轮（同 AgentLoopNode 语义）
  const [selectedIdx, setSelectedIdx] = useState(() => {
    for (let i = rounds.length - 1; i >= 0; i--) {
      if (rounds[i].group.status !== 'settled') return i;
    }
    return rounds.length - 1;
  });
  const [modalState, setModalState] = useState<AgentModalState | null>(null);
  const current = rounds[selectedIdx] ?? rounds[rounds.length - 1];
  if (!current) return null;
  const { group, reviewers } = current;
  const settled = group.status === 'settled';
  const verdict = group.verdict;
  const { undecided } = summarizeVerifyVotes(group);
  const { input, output, cacheRate } = verifyPanelTokens(reviewers);
  // 整体输入 = 本轮交付物（reviewer 共同 prompt 源）；整体输出 = 引擎下发的
  // group.outcome（JSON 字符串，与 agent.outcome 同渲染通道），旧 run 无 outcome
  // 时回退本地按 _aggregate_feedback 同口径聚合 votes[].feedback
  const wholeInputText = reviewers.find((r) => r.prompt)?.prompt ?? '';
  const wholeOutputText =
    group.outcome && group.outcome.trim().length > 0
      ? group.outcome
      : (group.votes ?? [])
          .map((v) => ({ name: v.name || v.kind, fb: (v.feedback ?? '').trim() }))
          .filter((v) => v.fb.length > 0)
          .map((v) => `- ${v.name}: ${v.fb}`)
          .join('\n');
  // Border color encodes the round state; the panel body stays transparent
  // (no state tint) so only the outline distinguishes verify groups.
  const borderCls = !settled
    ? 'border-cyan-500/40'
    : verdict === 'fail'
      ? 'border-red-500/50'
      : verdict === 'pass'
        ? 'border-violet-500/40'
        : 'border-amber-500/50';
  const openWhole = (key: 'prompt' | 'outcome') => {
    const text = key === 'prompt' ? wholeInputText : wholeOutputText;
    if (text) {
      setModalState({
        sections: [
          key === 'prompt'
            ? { key: 'prompt', label: t('swarmflow.sectionInput'), icon: '▶', content: text, accent: 'blue' }
            : { key: 'outcome', label: t('swarmflow.sectionOutput'), icon: '◀', content: text, accent: 'emerald' },
        ],
        activeKey: key,
      });
      return;
    }
    // 刷新后 summary 不带 reviewer 完整文本（重文本走 get_agent 懒拉）：点击时拉
    // 第一个 detail_pending reviewer 的完整体，并入 store 后按 key 开弹窗。
    const pending = reviewers.find((r) => r.detail_pending === true);
    if (!pending) return;
    void useSessionStore
      .getState()
      .loadAgentDetail(sessionId, runId, phaseId, pending.id)
      .then(() => {
        const fresh = findWorkflowAgent(
          useSessionStore.getState().runtimes[sessionId]?.workflowRuns ?? [],
          runId,
          pending.id,
        );
        const content = (key === 'prompt' ? fresh?.agent.prompt : fresh?.agent.outcome) ?? '';
        if (!content) return;
        setModalState({
          sections:
            key === 'prompt'
              ? [{ key: 'prompt', label: t('swarmflow.sectionInput'), icon: '▶', content, accent: 'blue' }]
              : [{ key: 'outcome', label: t('swarmflow.sectionOutput'), icon: '◀', content, accent: 'emerald' }],
          activeKey: key,
        });
      })
      .catch(() => undefined);
  };

  return (
    <div
      className={`rounded-lg border ${borderCls} overflow-hidden`}
      data-testid="team-area-swarmflow-verify-panel"
      data-variant={group.id}
      title={
        settled && verdict == null
          ? t('swarmflow.verifyUndecidedHint')
          : undefined
      }
    >
      <div
        className="flex flex-wrap items-center gap-2 px-2 py-1 cursor-pointer select-none"
        onClick={() => setExpanded((v) => !v)}
        data-testid="team-area-swarmflow-verify-panel-header"
        data-variant={group.id}
      >
        {expanded ? (
          <ChevronDown className="w-3.5 h-3.5 text-text-muted shrink-0" />
        ) : (
          <ChevronRight className="w-3.5 h-3.5 text-text-muted shrink-0" />
        )}
        <span className="text-sm text-cyan-600 dark:text-cyan-300 shrink-0">▦</span>
        <span className="text-sm font-medium text-text" title={group.label}>{group.label}</span>
        {group.threshold != null && (
          <span className="text-xs text-text-muted shrink-0">{t('swarmflow.verifyThreshold', { count: group.threshold })}</span>
        )}
        {!settled ? (
          <span className="text-xs text-text-muted shrink-0">{t('swarmflow.verifyReviewing')}</span>
        ) : verdict === 'pass' ? (
          <span className="text-xs px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-600 dark:text-emerald-300 shrink-0" data-testid="team-area-swarmflow-verify-panel-verdict">
            {t('swarmflow.verifyPass')}
          </span>
        ) : verdict === 'fail' ? (
          <span className="text-xs px-1.5 py-0.5 rounded bg-red-500/15 text-red-600 dark:text-red-300 shrink-0" data-testid="team-area-swarmflow-verify-panel-verdict">
            {t('swarmflow.verifyFail')}
          </span>
        ) : (
          <span className="text-xs px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-300 shrink-0" data-testid="team-area-swarmflow-verify-panel-verdict">
            {t('swarmflow.verifyUndecided')}
          </span>
        )}
        {settled && verdict == null && undecided > 0 && (
          <span className="text-xs text-amber-500 shrink-0">
            {t('swarmflow.verifyVotesMissing', { count: undecided })}
          </span>
        )}
        {/* 多轮（同 label 并行 verify）圆点切换器：点击切换头部与身体的整体 */}
        {rounds.length > 1 && (
          <div className="flex items-center gap-1 shrink-0" onClick={(e) => e.stopPropagation()}>
            {rounds.map((r, i) => (
              <button
                key={r.group.id}
                type="button"
                className={`w-2.5 h-2.5 rounded-full transition-all hover:scale-125 ${verifyRoundDotCls(r.group)} ${
                  i === selectedIdx ? 'ring-2 ring-cyan-400 ring-offset-1 ring-offset-card' : ''
                }`}
                title={t('swarmflow.verifyRound', { count: i + 1, verdict: verifyRoundText(t, r.group) })}
                data-testid="team-area-swarmflow-verify-panel-dot"
                data-variant={i}
                onClick={(e) => {
                  e.stopPropagation();
                  setSelectedIdx(i);
                }}
              />
            ))}
          </div>
        )}
        {/* 整体输入/输出徽章（各 reviewer 聚合；cache 挂输入侧） */}
        <div className="flex items-center gap-1.5 shrink-0 ml-auto" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            className="shrink-0 inline-flex items-center gap-1 rounded-md border border-blue-500/40 bg-blue-500/10 px-2 py-0.5 text-[11px] font-medium text-blue-600 dark:text-blue-300 hover:bg-blue-500/20 transition-colors"
            data-testid="team-area-swarmflow-verify-panel-input"
            onClick={() => openWhole('prompt')}
          >
            <span>▶ {t('swarmflow.sectionInput')}</span>
            {input > 0 && (
              <span className="px-1 rounded bg-black/10 dark:bg-white/10 text-[9px] tabular-nums opacity-80">
                {compactTokenLabel(input)} tok
              </span>
            )}
            {cacheRate != null && (
              <span className="ml-0.5 px-1 rounded-full bg-cyan-500/10 text-cyan-600 dark:text-cyan-300 text-[9px] tabular-nums">
                cache {cacheRate}%
              </span>
            )}
          </button>
          <button
            type="button"
            className="shrink-0 inline-flex items-center gap-1 rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-600 dark:text-emerald-300 hover:bg-emerald-500/20 transition-colors"
            data-testid="team-area-swarmflow-verify-panel-output"
            onClick={() => openWhole('outcome')}
          >
            <span>◀ {t('swarmflow.sectionOutput')}</span>
            {output > 0 && (
              <span className="px-1 rounded bg-black/10 dark:bg-white/10 text-[9px] tabular-nums opacity-80">
                {compactTokenLabel(output)} tok
              </span>
            )}
          </button>
        </div>
      </div>
      {expanded && (
        <div className="border-t border-border/30 py-0.5">
          {reviewers.length > 0 ? (
            reviewers.map((agent) => {
              // 面板内显示名剥掉 verify 前缀（唯一 label 太长）：
              // `verify:V4-combo-2inspector-verdict-3` → `verdict-3`；非本组
              // 前缀（旧 run 数据）保持全名。纯展示裁剪，数据不变。
              const prefix = `${group.label}-`;
              const shortName =
                agent.name.startsWith(prefix) ? agent.name.slice(prefix.length) : agent.name;
              return (
                <AgentNode
                  key={agent.id}
                  agent={shortName === agent.name ? agent : { ...agent, name: shortName }}
                  avatarName={workflowAgentAvatarName(agent)}
                  phaseAgents={phaseAgents}
                  depth={0}
                  runId={runId}
                  sessionId={sessionId}
                  roleTag={reviewerRole(group, agent.name)}
                  voteBadge={voteBadgeFor(group, agent)}
                />
              );
            })
          ) : (
            // 名册已到但 reviewer 节点未落（运行中）——占位行
            <div
              className="flex items-center gap-2 px-3 py-1 text-xs text-text-muted"
              data-testid="team-area-swarmflow-verify-panel-pending"
              data-variant={group.id}
            >
              <Loader2 className="w-3.5 h-3.5 animate-spin text-blue-500" />
              <span>
                {t('swarmflow.verifyReviewersPending', {
                  names: (group.reviewer_labels ?? []).join('、') || `${group.reviewers ?? '?'}`,
                })}
              </span>
            </div>
          )}
        </div>
      )}
      <AgentDetailModal
        state={modalState}
        agentName={group.label}
        onClose={() => setModalState(null)}
        onTabChange={(key) => setModalState((prev) => (prev ? { ...prev, activeKey: key } : prev))}
      />
    </div>
  );
}

function PhaseNode({
  phase,
  workflow,
  depth,
  runId,
  sessionId,
}: {
  phase: WorkflowPhase;
  workflow: WorkflowRun;
  depth: number;
  runId: string;
  sessionId: string;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(true);
  const { sessions, oneShots } = useMemo(
    () => groupWorkflowAgentsByName(phase.agents ?? []),
    [phase.agents],
  );
  const verifyGroups = phase.verify_groups ?? [];
  // verify 容器归属：reviewer one-shot 收进容器（精确 label join），其余为 orphan
  const { containers, orphans } = useMemo(
    () => partitionAgentsByVerifyGroups(oneShots, verifyGroups),
    [oneShots, verifyGroups],
  );
  // 检测同名 agent 循环（场景 A）
  const { loops: agentLoops, unique: uniqueAgents } = useMemo(
    () => detectAgentLoops(orphans),
    [orphans],
  );
  const childPhases = useMemo(
    () => childPhasesOf(workflow, phase),
    [workflow, phase],
  );
  // 时间线排序：orphan agent / 循环 / session / verify 容器按 started_at 升序
  // 交错渲染（后端给的时间戳，纯展示排序——verify 之后发生的 re-check session
  // 不再跑到容器前面）。child phases 保持在末尾（独立子树，非时间线对等物）。
  const timeline = useMemo(() => {
    const items: Array<{ ts: string; el: ReactElement }> = [];
    for (const agent of uniqueAgents) {
      items.push({
        ts: agent.started_at ?? '',
        el: (
          <div key={agent.id} className="relative pl-4">
            <div className="absolute left-0 top-1/2 -translate-y-1/2 w-3 border-t border-border/30" />
            <AgentNode
              agent={agent}
              phaseAgents={phase.agents ?? []}
              depth={0}
              runId={runId}
              sessionId={sessionId}
            />
          </div>
        ),
      });
    }
    for (const loop of agentLoops) {
      const ts = loop.members.reduce(
        (min, m) => ((m.started_at ?? '') < min ? (m.started_at ?? '') : min),
        loop.members[0]?.started_at ?? '',
      );
      items.push({
        ts,
        el: (
          <div key={`loop-${loop.name}`} className="relative pl-4">
            <div className="absolute left-0 top-1/2 -translate-y-1/2 w-3 border-t border-border/30" />
            <AgentLoopNode
              name={loop.name}
              members={loop.members}
              depth={0}
              runId={runId}
              sessionId={sessionId}
            />
          </div>
        ),
      });
    }
    for (const session of sessions) {
      const representative = session.members[0];
      if (!representative) continue;
      // 代表节点状态按 members 聚合：Turn0 完成不代表整张卡完成。
      const status = computeSessionStatus(session.members);
      const node =
        status === representative.status ? representative : { ...representative, status };
      items.push({
        ts: representative.started_at ?? '',
        el: (
          <div key={representative.id} className="relative pl-4">
            <div className="absolute left-0 top-1/2 -translate-y-1/2 w-3 border-t border-border/30" />
            <AgentNode
              agent={node}
              phaseAgents={phase.agents ?? []}
              depth={0}
              runId={runId}
              sessionId={sessionId}
              workflow={workflow}
            />
          </div>
        ),
      });
    }
    // 同 label 多轮 verify 折成一个单层 VerifyPanel（圆点切换）；不同 label 各自一个面板
    const roundsByLabel = new Map<string, Array<{ group: WorkflowVerifyGroup; reviewers: WorkflowAgent[] }>>();
    for (const c of containers) {
      const arr = roundsByLabel.get(c.group.label) ?? [];
      arr.push(c);
      roundsByLabel.set(c.group.label, arr);
    }
    for (const rounds of roundsByLabel.values()) {
      const firstTs = rounds.reduce(
        (min, r) => ((r.group.started_at ?? '') < min ? (r.group.started_at ?? '') : min),
        rounds[0]?.group.started_at ?? '',
      );
      items.push({
        ts: firstTs,
        el: (
          <div key={`vpanel-${rounds[0].group.label}`} className="relative pl-4 py-0.5">
            <div className="absolute left-0 top-1/2 -translate-y-1/2 w-3 border-t border-cyan-500/30" />
            <VerifyPanel
              rounds={rounds}
              phaseAgents={phase.agents ?? []}
              runId={runId}
              sessionId={sessionId}
              phaseId={phase.id}
            />
          </div>
        ),
      });
    }
    items.sort((a, b) => a.ts.localeCompare(b.ts));
    return items.map((item) => item.el);
  }, [uniqueAgents, agentLoops, sessions, containers, phase.agents, runId, sessionId, workflow]);
  // Prefer backend aggregate counters: a parent phase's agent_count already
  // includes its child phases' agents (same behavior as the TUI); fall back
  // to counting direct agents when the fields are absent.
  const completedCount =
    phase.completed_agent_count ??
    (phase.agents ?? []).filter(
      (a) => a.status === 'completed' || a.status === 'failed' || a.status === 'stopped',
    ).length;
  const totalCount = phase.agent_count ?? phase.agents?.length ?? 0;
  const hasChildren =
    sessions.length > 0 || uniqueAgents.length > 0 || agentLoops.length > 0 || childPhases.length > 0 || verifyGroups.length > 0;

  // 历史恢复后 get_workflow 只给 phase 骨架（无 agents）——展开时按需拉完整 agents。
  const needsAgents = phase.agents === undefined && (phase.agent_count ?? 0) > 0;
  useEffect(() => {
    if (!expanded || !needsAgents) return;
    void useSessionStore
      .getState()
      .loadPhaseAgents(sessionId, runId, phase.id)
      .catch(() => undefined);
  }, [expanded, needsAgents, sessionId, runId, phase.id]);

  return (
    <div>
      <div
        className="flex items-center gap-2 px-2 py-1.5 rounded-md hover:bg-secondary/50 transition-colors cursor-pointer"
        style={{ paddingLeft: `${depth * 20 + 8}px` }}
        onClick={() => hasChildren && setExpanded((v) => !v)}
        data-testid="team-area-swarmflow-phase-header"
        data-variant={phase.id}
      >
        {hasChildren ? (
          expanded ? (
            <ChevronDown className="w-4 h-4 text-text-muted shrink-0" />
          ) : (
            <ChevronRight className="w-4 h-4 text-text-muted shrink-0" />
          )
        ) : (
          <div className="w-4 shrink-0" />
        )}
        <StatusIcon status={workflowPhaseDisplayStatus(phase, workflow.status)} />
        <span className="text-sm font-medium text-text break-words flex-1" title={phase.name} data-testid="team-area-swarmflow-phase-name" data-variant={phase.id}>
          {phase.name}
        </span>
        {phase.phase_type === 'child' && (
          <span className="text-xs px-1.5 py-0.5 rounded bg-purple-500/10 text-purple-500 shrink-0" data-testid="team-area-swarmflow-phase-sub-workflow-badge">
            {t('swarmflow.subWorkflow')}
          </span>
        )}
        <ProgressBar completed={completedCount} total={totalCount} status={phase.status} runStatus={workflow.status} />
      </div>

      {expanded && hasChildren && (
        <div
          className="border-l border-border/30 ml-4"
          style={{ marginLeft: `${depth * 20 + 16}px` }}
        >
          {/* 时间线：orphan agent / 循环 / session / verify 容器按 started_at 交错 */}
          {timeline}
          {/* Child phases (sub-workflows) */}
          {childPhases.map((child) => (
            <div key={child.id} className="relative pl-4">
              <div className="absolute left-0 top-1/2 -translate-y-1/2 w-3 border-t border-border/30" />
              <PhaseNode
                phase={child}
                workflow={workflow}
                depth={0}
                runId={runId}
                sessionId={sessionId}
              />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ── Run 根节点 ────────────────────────────────────────────

function RunNode({
  run,
  sessionId,
}: {
  run: WorkflowRun;
  sessionId: string;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(!isWorkflowRunEnded(run.status));
  const [runDetail, setRunDetail] = useState<AgentModalState | null>(null);
  // Terminal runs default to folded; live ones default to expanded. The card
  // also folds the moment a watched run finishes, and a script relaunch
  // (same run_id, back to running) re-opens it. Layout effect so the fold
  // lands in the same paint as the status flip — no full-card flash at the
  // card's new position below the divider. The dependency is the terminality
  // boolean only, so ordinary progress merges never re-run it and manual
  // expand/collapse in between is preserved.
  const ended = isWorkflowRunEnded(run.status);
  useLayoutEffect(() => {
    setExpanded(!ended);
  }, [ended]);
  // Folded terminal runs show only the header: the summary and the
  // result / error detail rows stay hidden until the card is expanded again.
  const compressed = ended && !expanded;
  // Control request in-flight flag: clicking pause/resume/stop immediately
  // spins and disables all three buttons until run.status flips to the target
  // state (progress event arrives). Backend abort can take seconds; a blocked
  // control channel longer (09-08 measured 80s before res returned, but the
  // event arrived with it). Disabling prevents repeat clicks (19:18:16: pause
  // then resume 4ms later, then 6 more resume clicks all ok=False). No timeout
  // fallback: buttons honor run.status only — if the event never arrives the
  // spinner stays. State follows events.
  const [pendingControl, setPendingControl] = useState<
    'pause' | 'resume' | 'stop' | null
  >(null);
  useEffect(() => {
    if (!pendingControl) return;
    if (pendingControl === 'pause' && run.status !== 'running') {
      setPendingControl(null);
    } else if (pendingControl === 'resume' && run.status === 'running') {
      setPendingControl(null);
    } else if (
      pendingControl === 'stop' &&
      (run.status === 'stopped' ||
        run.status === 'completed' ||
        run.status === 'failed')
    ) {
      setPendingControl(null);
    }
  }, [pendingControl, run.status]);
  const [controlError, setControlError] = useState<string | null>(null);
  // 控制 RPC 失败统一处理：服务端在 controller miss 时把权威 status 附在
  // 失败 payload 里带回，据此纠正停在 running/paused 的陈旧卡片并用 Toast
  // 明确提示——此前只 console.error，用户连点没反应还不知道原因
  // （17:06-17:07 对已完成 run 反复点暂停、前端只报 not found 的先例）。
  const applyControlFailure = useCallback(
    (err: unknown): boolean => {
      console.error('[swarmflow] control failed:', err);
      const webErr = err as WebError | undefined;
      const payload = webErr?.payload as
        | { status?: unknown }
        | undefined;
      const status = typeof payload?.status === 'string' ? payload.status : null;
      if (status && status !== run.status) {
        // 最小 delta：mergeWorkflowRun 只覆盖 incoming 携带的字段，
        // name/summary 等缺席字段保留 store 现值，不会用旧渲染快照回退。
        useSessionStore.getState().applyWorkflowUpdate(sessionId, {
          id: run.id,
          status: status as WorkflowStatus,
        } as WorkflowRun);
      }
      // 传输层错误（超时/断连，code 非空）没有权威 payload：如实显示其自带
      // 文案（如"请求超时"），不误报"未找到工作流运行"（16:0x 断连窗口点
      // resume 弹 controlNotFound 的先例）。返回是否服务端权威失败，供 pause
      // 在途态决定复位——传输层错误时转圈保持到事件到达，状态以事件为准。
      const transport = webErr?.code !== undefined;
      setControlError(
        status
          ? t(CONTROL_STATUS_KEY[status] || 'swarmflow.controlNotFound')
          : transport && webErr?.message
            ? webErr.message
            : t('swarmflow.controlNotFound'),
      );
      return !transport;
    },
    [run.id, run.status, sessionId, t],
  );
  const completedCount =
    run.completed_agent_count ??
    (run.phases ?? []).reduce(
      (sum, p) =>
        sum +
        (p.agents ?? []).filter(
          (a) => a.status === 'completed' || a.status === 'failed' || a.status === 'stopped',
        ).length,
      0,
    );
  const totalCount =
    run.agent_count ??
    (run.phases ?? []).reduce((sum, p) => sum + (p.agents ?? []).length, 0);
  const waitingCount = countWaitingForHuman(run);

  // 检测 phase 循环（场景 B：前缀+数字后缀）
  const { loops: phaseLoops, unique: uniquePhases } = useMemo(() => {
    const sorted = sortPhasesByExecution(run.phases ?? []);
    const topLevel = sorted.filter((p) => p.phase_type !== 'child');
    return detectPhaseLoops(topLevel);
  }, [run.phases]);

  // Exhaustion hint source: explicit failure scope first, then the ledgers.
  // A completed run can still finish over budget — its in-flight calls were
  // settled after the limit was crossed — so the pill must not be gated on
  // status === 'failed'. Session exhaustion is surfaced only when a team
  // ceiling is configured (run.budget.total != null).
  const budgetExhaustedScope =
    run.budget_exhausted_scope ??
    (run.workflow_budget?.exhausted
      ? 'workflow'
      : run.budget?.total != null && run.budget?.exhausted
        ? 'session'
        : null);
  // 机械按钮只在整队被暂停（输入框暂停按钮 → chat.interrupt intent=pause，
  // 前端唯一置 isPaused=true 的路径）或冷启动恢复（recovered = controller
  // 无票据）时不可用。不能用 !isProcessing 判：看板暂停单个 run 后后端会
  // 释放 held idle 把 isProcessing 置 false（小飞机变灰 = idle，团队在 pool
  // 里仍是 RUNNING、resume 闸门放行），拿它当判据会让看板暂停后按钮自我
  // 锁死，唯一的恢复入口就没了。
  const teamPaused = useChatStore((s) => s.runtimes[sessionId]?.isPaused ?? false);
  const controlsDisabled = teamPaused || run.recovered === true;
  // Two reasons to disable: team asleep / cold start (grey, not-allowed) or a
  // control request in flight (spinner, wait cursor). The in-flight look wins
  // while a request is pending.
  const controlBtnClass =
    `flex items-center justify-center w-7 h-7 rounded text-text-muted hover:bg-secondary transition-colors disabled:hover:bg-transparent disabled:hover:text-text-muted ${
      pendingControl !== null ? 'disabled:opacity-70 disabled:cursor-wait' : 'disabled:opacity-40 disabled:cursor-not-allowed'
    }`;

  return (
    <div className="team-area-swarmflow-run border border-border rounded-lg overflow-hidden bg-card/50" data-testid="team-area-swarmflow-run" data-variant={run.id}>
      <div
        className={`team-area-swarmflow-run-header px-3 ${compressed ? 'py-1' : 'py-2.5'} bg-secondary/30 cursor-pointer hover:bg-secondary/50 transition-colors`}
        onClick={() => setExpanded((v) => !v)}
        data-testid="team-area-swarmflow-run-header"
        data-variant={run.id}
      >
        {expanded ? (
          <ChevronDown className="swarmflow-run-header__chev w-4 h-4 text-text-muted shrink-0" />
        ) : (
          <ChevronRight className="swarmflow-run-header__chev w-4 h-4 text-text-muted shrink-0" />
        )}
        <StatusIcon status={run.status} className="swarmflow-run-header__status w-4 h-4 shrink-0" />
        {/* 名称轨：换行由 SwarmflowTreeView.css 的 grid 模板决定；overflow 裁切是
            止血——让 shrink-0 的状态文案与执行者徽章无法向右溢出绘制到指标簇之上。 */}
        <div className="swarmflow-run-nametrack">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="min-w-[5rem] flex-1 truncate text-sm font-semibold text-text-strong" title={run.name} data-testid="team-area-swarmflow-run-name" data-variant={run.id}>
              {run.name}
            </span>
            <span className="team-area-swarmflow-run-status-text text-xs text-text-muted shrink-0" data-testid="team-area-swarmflow-run-status" data-variant={run.id}>
              {statusText(run.status, t)}
            </span>
            {run.executor && (
              <span
                className="flex shrink-0 items-center gap-1 rounded-full bg-primary/10 px-1.5 py-0.5 text-[10px] text-text-muted"
                title={t('swarmflow.executorTooltip', { name: run.executor })}
                data-testid="team-area-swarmflow-run-executor"
                data-variant={run.id}
              >
                <TeamMemberAvatar
                  member={run.executor}
                  className="h-3.5 w-3.5 rounded-full"
                  imageClassName="rounded-full"
                  alt={run.executor}
                />
                <span className="swarmflow-run-executor-name max-w-24 truncate">{run.executor}</span>
              </span>
            )}
          </div>
          {!compressed && run.summary && (
            <p className="text-xs text-text-muted truncate mt-0.5" data-testid="team-area-swarmflow-run-summary" data-variant={run.id}>{run.summary}</p>
          )}
        </div>
        {/* 指标簇 + 控制按钮。整簇作为一个 grid item：宽档与名称同排贴右，窄档由
            grid 模板换到第二行、左沿对齐名称轨。 */}
        <div className="swarmflow-run-metrics flex min-w-0 items-center gap-x-2 gap-y-2" data-testid="team-area-swarmflow-run-metrics">
          {waitingCount > 0 && (
            <span className="text-xs px-2 py-0.5 rounded-full bg-amber-500/10 text-amber-500 shrink-0 animate-pulse" data-testid="team-area-swarmflow-run-waiting-badge" data-variant={run.id}>
              {t('swarmflow.waitingForHuman', { count: waitingCount })}
            </span>
          )}
          <ProgressBar completed={completedCount} total={totalCount} status={run.status} />
          {/* 两个预算徽章成组，避免被拆到两行 */}
          <div className="swarmflow-run-budgets">
            {run.budget && (
              <span
                className={`text-xs shrink-0 tabular-nums px-1.5 py-0.5 rounded-full ${
                  run.budget.exhausted
                    ? 'bg-red-500/10 text-red-500'
                    : 'bg-blue-500/10 text-blue-500'
                }`}
                title={t('swarmflow.sessionBudget')}
                data-testid="team-area-swarmflow-run-budget"
                data-variant="session"
              >
                {t('swarmflow.sessionBudgetShort')} {formatBudgetK(run.budget)}
                {run.budget.total == null && (
                  <span className="swarmflow-run-unbounded"> · {t('swarmflow.budgetUnlimited')}</span>
                )}
              </span>
            )}
            {run.workflow_budget && (
              <span
                className={`text-xs shrink-0 tabular-nums px-1.5 py-0.5 rounded-full ${
                  run.workflow_budget.exhausted
                    ? 'bg-red-500/10 text-red-500'
                    : 'bg-green-500/10 text-green-500'
                }`}
                title={t('swarmflow.runBudget')}
              >
                {t('swarmflow.runBudgetShort')} {formatBudgetK(run.workflow_budget)}
                {run.workflow_budget.total == null && (
                  <span className="swarmflow-run-unbounded"> · {t('swarmflow.budgetUnlimited')}</span>
                )}
              </span>
            )}
          </div>
          {budgetExhaustedScope && (
            <span className="text-xs px-2 py-0.5 rounded-full bg-red-500/10 text-red-500 shrink-0">
              {t(
                budgetExhaustedScope === 'session'
                  ? 'swarmflow.budgetExhaustedSession'
                  : 'swarmflow.budgetExhaustedWorkflow',
              )}
            </span>
          )}
          {(run.status === 'running' || run.status === 'paused') && (
            <div
              className="flex items-center gap-1 shrink-0"
              onClick={(e) => e.stopPropagation()}
            >
              <button
                type="button"
                title={t(controlsDisabled ? 'swarmflow.controlsDisabledHint' : 'swarmflow.pauseResumeHint')}
                className={`${controlBtnClass} hover:text-amber-500`}
                disabled={controlsDisabled || pendingControl !== null}
                data-testid="team-area-swarmflow-run-pause-btn"
                data-variant={run.status === 'running' ? 'pause' : 'resume'}
                onClick={() => {
                  if (run.status !== 'running') {
                    setPendingControl('resume');
                    void webRequest('swarmflow.resume', {
                      session_id: sessionId,
                      run_id: run.id,
                    }).catch((err) => {
                      if (applyControlFailure(err)) {
                        setPendingControl(null);
                      }
                    });
                    return;
                  }
                  setPendingControl('pause');
                  void webRequest('swarmflow.pause', {
                    session_id: sessionId,
                    run_id: run.id,
                  }).catch((err) => {
                    if (applyControlFailure(err)) {
                      setPendingControl(null);
                    }
                  });
                }}
              >
                {pendingControl === 'pause' || pendingControl === 'resume' ? (
                  <Loader2 className="w-4 h-4 animate-spin text-amber-500" />
                ) : run.status === 'running' ? (
                  <Pause className="w-4 h-4" />
                ) : (
                  <Play className="w-4 h-4" />
                )}
              </button>
              <button
                type="button"
                title={t(controlsDisabled ? 'swarmflow.controlsDisabledHint' : 'swarmflow.stopHint')}
                className={`${controlBtnClass} hover:text-red-500`}
                disabled={controlsDisabled || pendingControl !== null}
                data-testid="team-area-swarmflow-run-stop-btn"
                onClick={() => {
                  setPendingControl('stop');
                  void webRequest('swarmflow.stop', { session_id: sessionId, run_id: run.id }).catch(
                    (err) => {
                      if (applyControlFailure(err)) {
                        setPendingControl(null);
                      }
                    },
                  );
                }}
              >
                {pendingControl === 'stop' ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-red-500" />
                ) : (
                  <Square className="w-3.5 h-3.5" />
                )}
              </button>
            </div>
          )}
        </div>
      </div>

      {controlError && (
        <Toast message={controlError} onClose={() => setControlError(null)} variant="error" />
      )}
      {!compressed && run.error && (
        <button
          type="button"
          onClick={() =>
            setRunDetail({
              sections: [
                { key: 'error', label: t('swarmflow.sectionError'), icon: '✕', content: run.error!, accent: 'red' },
              ],
              activeKey: 'error',
            })
          }
          className="flex w-full items-start gap-1.5 px-3 py-1.5 text-left text-xs text-red-400/90 hover:bg-red-500/5"
          data-testid="team-area-swarmflow-run-error"
        >
          <CircleX className="w-3.5 h-3.5 shrink-0 mt-0.5 text-red-400/70" />
          <span className="flex-1 min-w-0 truncate">{run.error}</span>
        </button>
      )}
      {!compressed && run.result && (
        <button
          type="button"
          onClick={() =>
            setRunDetail({
              sections: [
                { key: 'result', label: t('swarmflow.sectionResult'), icon: '✓', content: run.result!, accent: 'emerald' },
              ],
              activeKey: 'result',
            })
          }
          className="flex w-full items-start gap-1.5 px-3 py-1.5 text-left text-xs text-text-muted hover:bg-emerald-500/5"
          data-testid="team-area-swarmflow-run-result"
        >
          <CircleCheck className="w-3.5 h-3.5 shrink-0 mt-0.5 text-emerald-500/70" />
          <span className="flex-1 min-w-0 truncate">{run.result}</span>
        </button>
      )}

      {expanded && (
        <div className="py-1 border-l border-border/30 ml-4">
          {/* 唯一 phase（非循环） */}
          {uniquePhases.map((phase) => (
            <div key={phase.id} className="relative pl-4">
              <div className="absolute left-0 top-1/2 -translate-y-1/2 w-3 border-t border-border/30" />
              <PhaseNode
                phase={phase}
                workflow={run}
                depth={0}
                runId={run.id}
                sessionId={sessionId}
              />
            </div>
          ))}
          {/* Phase 循环（场景 B：前缀+数字后缀） */}
          {phaseLoops.map((loop) => (
            <div key={`loop-${loop.baseName}`} className="relative pl-4">
              <div className="absolute left-0 top-1/2 -translate-y-1/2 w-3 border-t border-border/30" />
              <PhaseLoopNode
                baseName={loop.baseName}
                members={loop.members}
                workflow={run}
                depth={0}
                runId={run.id}
                sessionId={sessionId}
              />
            </div>
          ))}
        </div>
      )}

      <AgentDetailModal
        state={runDetail}
        agentName={run.name}
        onClose={() => setRunDetail(null)}
        onTabChange={(key) => setRunDetail((prev) => (prev ? { ...prev, activeKey: key } : prev))}
      />
    </div>
  );
}

// ── 主组件 ────────────────────────────────────────────────

export interface SwarmflowTreeViewProps {
  runs: WorkflowRun[];
  sessionId: string;
}

export function SwarmflowTreeView({ runs, sessionId }: SwarmflowTreeViewProps) {
  const { t } = useTranslation();
  // Active runs pin to the top, ended ones fold below a divider, both sections
  // keep the store's newest-first order. Rendered as ONE keyed list with the
  // divider as a keyed item: React preserves component state only among
  // siblings of the same list, so a run crossing the boundary keeps its
  // toast, agent-detail modal and phase-tree expand state.
  const { items, activeCount, endedCount } = useMemo(
    () => orderRunsForTreeView(runs),
    [runs],
  );

  if (runs.length === 0) {
    return (
      <div className="flex items-center justify-center h-full text-sm text-text-muted" data-testid="team-area-swarmflow-tree-empty">
        {t('swarmflow.noWorkflow')}
      </div>
    );
  }

  return (
    <div className="flex flex-col flex-1 min-h-0" data-testid="team-area-swarmflow-tree-view">
      <div className="flex-1 min-h-0 overflow-auto">
        <div className="flex flex-col gap-2 p-2">
          {items.map((item) =>
            item === 'divider' ? (
              <div
                key="run-fold-divider"
                className="flex items-center gap-2 px-1 select-none"
                data-testid="team-area-swarmflow-run-fold-divider"
              >
                <span className="h-px flex-1 bg-border" />
                <span className="whitespace-nowrap text-[10px] uppercase tracking-wide text-text-muted">
                  {t('swarmflow.runFoldDivider', { active: activeCount, ended: endedCount })}
                </span>
                <span className="h-px flex-1 bg-border" />
              </div>
            ) : (
              <RunNode key={item.id} run={item} sessionId={sessionId} />
            ),
          )}
        </div>
      </div>
    </div>
  );
}
