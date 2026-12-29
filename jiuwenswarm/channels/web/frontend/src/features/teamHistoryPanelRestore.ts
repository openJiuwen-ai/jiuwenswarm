import { webClient } from '../services/webClient';
import i18n from '../i18n';
import { isEnterprise } from '../edition';
import { isTeamAgentMode } from './planMode/wireMode';
import type { Message } from '../types';
import { mergeUniqueMessages, toOwnerTeamMessage } from '../components/ChatPanel/teamEventUtils';
import type {
  HumanShareCommand,
  TeamMember,
  TeamTask,
  TeamMemberExecutionEvent,
  TeamTaskStatus,
} from '../stores/sessionStore';
import { normalizeFinalContent } from '../utils/finalContent';
import { normalizeToolCallPayload, normalizeToolResultPayload } from './tool-events/toolEventNormalizer';
import { memberToolCallFields, memberToolResultFields } from './teamMemberExecutionMerge';
import { ownerTeamId, ownerTeamSnapshotId } from './teamOrganization/conversation';
import { isTeamOrganizationUiEnabled } from './teamOrganization/featureConfig';
import {
  isDepartedTeamMemberStatus,
  readSnapshotRoster,
  reconcileSnapshotRoster,
  type TeamRosterSnapshot,
} from './teamMemberDeparture';
import { mergeTeamTaskProgress, normalizeTeamTaskProgress } from '../stores/teamTaskNormalize';
import {
  mergeTaskTimeline,
  toTaskTimelineEntry,
  type TeamTaskTimelineEntry,
} from '../components/teamArea/groupChatTimeline';
import {
  findOverlappingFileExecutionEvent,
  mergeFileDownloadItems,
} from '../utils/fileDownloadDedup';

interface TeamTaskEvent {
  id: string;
  type: string;
  team_id: string;
  task_id: string;
  status: string;
  timestamp: number;
  member_id?: string;
  assignee?: string;
  team_name?: string;
  title?: string;
  content?: string;
  // Truncation observability flags — kept aligned with TeamTaskEvent in
  // stores/sessionStore.ts and components/teamArea/shared.tsx.
  title_truncated?: boolean;
  title_original_size?: number;
  content_truncated?: boolean;
  content_original_size?: number;
  updated_at?: number | string | null;
}

export interface TeamHistoryPanelState {
  runtimeAvailable?: boolean | null;
  rosterSnapshotSource?: 'live' | 'db';
  snapshotDepartedIds?: string[];
  memberRegisteredAt?: Record<string, number>;
  members: TeamMember[];
  /** 回放结束时已离队的成员：不进名册，只供按 member_id 查名字 / 头像。 */
  departedMembers: TeamMember[];
  tasks: TeamTask[];
  taskEvents: TeamTaskEvent[];
  /** 子话题时间线用的任务流转事件，按时间升序、逐条保留。 */
  taskTimeline: TeamTaskTimelineEntry[];
  executionEvents: TeamMemberExecutionEvent[];
  organizationExecutionEvents?: Record<string, TeamMemberExecutionEvent[]>;
  organizationTeamStates?: Record<string, TeamHistoryPanelState>;
  messages: Message[];
  humanShareCommands: HumanShareCommand[];
}

interface TeamHistoryGetResponse {
  records: Record<string, unknown>[];
  session_id: string;
  next_cursor?: number | string | null;
  has_more?: boolean;
}

const TEAM_TASK_STATUSES = new Set<TeamTaskStatus>([
  'pending',
  'blocked',
  'planning',
  'in_progress',
  'in_review',
  'completed',
  'cancelled',
]);

const TEAM_STATE_EVENT_TYPES = new Set([
  'team.message',
  'team.event',
  'team.member',
  'team.task',
]);

const HISTORY_RECORD_META_KEYS = new Set([
  'id',
  'role',
  'request_id',
  'channel_id',
  'session_id',
  'timestamp',
  'event_type',
  'event_payload',
  'mode',
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function pickString(input: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const value = input[key];
    if (typeof value === 'string' && value.trim()) {
      return value.trim();
    }
  }
  return '';
}

function stringList(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) {
    return undefined;
  }
  const items = value.filter(
    (item): item is string => typeof item === 'string' && item.trim().length > 0
  );
  return items.length ? items : undefined;
}

function recordTimestamp(record: Record<string, unknown>): number {
  return normalizeTimestamp(record.timestamp, Date.now());
}

function normalizeTimestamp(value: unknown, fallback: number): number {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value > 1_000_000_000_000 ? value : value * 1000;
  }
  if (typeof value === 'string') {
    const parsed = Date.parse(value);
    if (!Number.isNaN(parsed)) {
      return parsed;
    }
  }
  return fallback;
}

function taskTimestamp(rawTask: Record<string, unknown>, fallback: number): number {
  return normalizeTimestamp(rawTask.updated_at, fallback);
}

function extractTeamEvent(record: Record<string, unknown>): Record<string, unknown> | null {
  if (isRecord(record.event)) {
    return record.event;
  }
  if (isRecord(record.event_payload)) {
    if (isRecord(record.event_payload.event)) {
      return record.event_payload.event;
    }
    return record.event_payload;
  }

  const payload: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(record)) {
    if (!HISTORY_RECORD_META_KEYS.has(key)) {
      payload[key] = value;
    }
  }
  if (isRecord(payload.event)) {
    return payload.event;
  }
  return Object.keys(payload).length > 0 ? payload : null;
}

function getRecordSessionId(record: Record<string, unknown>): string {
  if (isRecord(record.event_payload)) {
    const payloadSessionId = pickString(record.event_payload, ['session_id']);
    if (payloadSessionId) {
      return payloadSessionId;
    }
  }
  return pickString(record, ['session_id']);
}

function normalizeTaskStatus(status: unknown): TeamTaskStatus {
  return typeof status === 'string' && TEAM_TASK_STATUSES.has(status as TeamTaskStatus)
    ? status as TeamTaskStatus
    : 'pending';
}

function normalizeTaskStatusWithFallback(
  status: unknown,
  fallback: TeamTaskStatus
): TeamTaskStatus {
  return typeof status === 'string' && TEAM_TASK_STATUSES.has(status as TeamTaskStatus)
    ? status as TeamTaskStatus
    : fallback;
}

// Task status is resolved server-side (swarm layer) and carried on the event,
// so restore reads it directly instead of re-deriving it from the event type.
// Records persisted before the convergence may lack a status; those fall back
// to 'pending' via normalizeTaskStatus.

function shouldKeepMember(memberId: string): boolean {
  return Boolean(memberId) && memberId !== 'user' && memberId !== 'team_leader';
}

function isTeamTeammateRecord(record: Record<string, unknown>): boolean {
  return typeof record.role === 'string' && record.role.trim().toLowerCase() === 'teammate';
}

function eventId(...parts: unknown[]): string {
  return parts
    .map((part) => String(part ?? '').trim())
    .filter(Boolean)
    .join(':')
    .replace(/[^a-zA-Z0-9:_-]+/g, '-')
    .slice(0, 180);
}

function compactString(value: unknown): string {
  if (typeof value === 'string') {
    return value;
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value ?? '');
  }
}

function resolveTaskStatus(
  rawStatus: unknown,
  existing: TeamTask | undefined,
  fallbackStatus: TeamTaskStatus
): TeamTaskStatus {
  const nextStatus = normalizeTaskStatusWithFallback(
    rawStatus,
    existing?.status || fallbackStatus
  );
  if (existing?.status === 'completed' && nextStatus !== 'completed') {
    return 'completed';
  }
  return nextStatus;
}

function parseJsonRecord(value: unknown): Record<string, unknown> | null {
  if (isRecord(value)) {
    return value;
  }
  if (typeof value !== 'string' || !value.trim()) {
    return null;
  }
  try {
    const parsed = JSON.parse(value);
    return isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function isTeamModeRecord(record: Record<string, unknown>): boolean {
  const mode = typeof record.mode === 'string' ? record.mode.trim().toLowerCase() : '';
  if (!isEnterprise()) return mode === 'team';
  return isTeamAgentMode(mode);
}

function extractToolCallInput(record: Record<string, unknown>): {
  name: string;
  args: Record<string, unknown>;
} | null {
  if (record.event_type !== 'chat.tool_call' || !isTeamModeRecord(record)) {
    return null;
  }
  if (!isRecord(record.tool_call)) {
    return null;
  }
  const name = pickString(record.tool_call, ['name']);
  if (!name) {
    return null;
  }
  return {
    name,
    args: parseJsonRecord(record.tool_call.arguments) || {},
  };
}

function parseShutdownMemberName(value: unknown): string {
  if (typeof value !== 'string') {
    return '';
  }
  const match = value.match(/Member shutdown:\s*member_name=([^\s,]+)/);
  return match?.[1]?.trim() || '';
}

function extractShutdownMemberFromToolResult(record: Record<string, unknown>): string {
  if (record.event_type !== 'chat.tool_result' || !isTeamModeRecord(record)) {
    return '';
  }
  const payload = extractTeamEvent(record) || record;
  const toolResult = isRecord(payload.tool_result) ? payload.tool_result : payload;
  const toolName = pickString(toolResult, ['tool_name', 'name']) || pickString(payload, ['tool_name', 'name']);
  // The member name is in the text the model read (`rendered_result`); `result`
  // is the compatibility string kept for records written before that field.
  const text = parseShutdownMemberName(toolResult.rendered_result) || parseShutdownMemberName(toolResult.result);
  if (toolName !== 'shutdown_member') {
    return text;
  }
  return text || parseShutdownMemberName(toolResult.summary);
}

function extractTracerInput(record: Record<string, unknown>): {
  name: string;
  args: Record<string, unknown>;
} | null {
  if (record.event_type !== 'chat.tracer_agent' || !isTeamModeRecord(record)) {
    return null;
  }
  const name = pickString(record, ['name']);
  if (!name || !isRecord(record.inputs)) {
    return null;
  }
  const args = isRecord(record.inputs.inputs) ? record.inputs.inputs : record.inputs;
  return { name, args };
}

function extractTracerData(record: Record<string, unknown>): {
  name: string;
  data: Record<string, unknown>;
  args: Record<string, unknown>;
} | null {
  if (record.event_type !== 'chat.tracer_agent' || !isTeamModeRecord(record)) {
    return null;
  }
  if (record.status !== 'finish') {
    return null;
  }
  const name = pickString(record, ['name']);
  if (!name || !isRecord(record.outputs) || !isRecord(record.outputs.outputs)) {
    return null;
  }
  if (record.outputs.outputs.success === false) {
    return null;
  }
  const args = isRecord(record.inputs)
    ? isRecord(record.inputs.inputs)
      ? record.inputs.inputs
      : record.inputs
    : {};
  const data = record.outputs.outputs.data;
  return isRecord(data) ? { name, data, args } : null;
}

function collectTeamState(records: Record<string, unknown>[], sessionId: string): TeamHistoryPanelState {
  const members = new Map<string, TeamMember>();
  const taskEvents = new Map<string, TeamTaskEvent>();
  const taskTimeline: TeamTaskTimelineEntry[] = [];
  const tasks = new Map<string, TeamTask>();
  const executionEvents = new Map<string, TeamMemberExecutionEvent>();
  const humanShareCommands = new Map<string, HumanShareCommand>();
  const messages: Message[] = [];
  const shutdownMembers = new Set<string>();
  const memberRegisteredAt = new Map<string, number>();
  // 被移出名册的成员快照：旧历史里休眠退场也只记了 shutdown，
  // 随后的 status_changed → dormant 要靠它找回展示名 / mode / role。
  const retiredMembers = new Map<string, TeamMember>();

  const addMember = (memberId: string, timestamp: number) => {
    if (!shouldKeepMember(memberId)) {
      return;
    }
    if (shutdownMembers.has(memberId)) {
      return;
    }
    // 镜像 worker 的工具帧（chat.tool_call / chat.tool_result）也是 teammate 角色，
    // 同样会走到这里。重建记录时必须把已知字段原样带回去——尤其是 workflow_run_id，
    // 它是成员列表按 run 分组的唯一依据，丢了就会掉到"未分组"、连组头都没有。
    const existing = members.get(memberId);
    members.set(memberId, {
      id: `hist-member-${memberId}`,
      member_id: memberId,
      status: existing?.status || 'idle',
      timestamp: Math.max(existing?.timestamp || 0, timestamp),
      name: existing?.name,
      execution_status: existing?.execution_status,
      mode: existing?.mode,
      role: existing?.role,
      cli_agent: existing?.cli_agent,
      workflow_run_id: existing?.workflow_run_id,
      agent_template: existing?.agent_template,
      display_name: existing?.display_name,
    });
  };

  const applyMemberShutdown = (memberId: string, shutdownAt: number) => {
    if (!shouldKeepMember(memberId)) {
      return;
    }
    shutdownMembers.add(memberId);
    memberRegisteredAt.delete(memberId);
    const retired = retiredMembers.get(memberId);
    const known = members.get(memberId) ?? retired;
    retiredMembers.set(memberId, {
      ...known,
      id: known?.id ?? `hist-member-${memberId}`,
      member_id: memberId,
      status: 'shut_down',
      timestamp: Math.max(retired?.timestamp ?? 0, shutdownAt),
    });
    members.delete(memberId);
  };

  const upsertHumanShareCommand = (
    memberName: string,
    patch: Partial<HumanShareCommand>,
    timestamp: number
  ) => {
    if (!memberName) {
      return;
    }
    const existing = humanShareCommands.get(memberName);
    const teamName = patch.teamName || existing?.teamName || '';
    const sessionRef =
      patch.sessionRef ||
      existing?.sessionRef ||
      (teamName ? `team_${teamName}_session_${sessionId}` : '');
    humanShareCommands.set(memberName, {
      memberName,
      displayName: patch.displayName || existing?.displayName,
      sessionId,
      teamName,
      sessionRef,
      joinCommand:
        patch.joinCommand ||
        existing?.joinCommand ||
        (sessionRef ? `/join ${sessionRef} as ${memberName}` : ''),
      exitCommand:
        patch.exitCommand ||
        existing?.exitCommand ||
        (sessionRef ? `/exit ${sessionRef}` : ''),
      status:
        patch.status === 'pending' && existing?.status && existing.status !== 'pending'
          ? existing.status
          : patch.status || existing?.status || 'pending',
      sourceChannel: patch.sourceChannel || existing?.sourceChannel,
      userId: patch.userId || existing?.userId,
      updatedAt: Math.max(existing?.updatedAt || 0, timestamp),
    });
  };

  const upsertTask = (
    rawTask: Record<string, unknown>,
    timestamp: number,
    fallbackStatus: TeamTaskStatus,
    allowCreate = true
  ) => {
    // Card identity is the DB `task_id` only. Never fall back to LLM `id` —
    // that mismatch is what produced duplicate cards historically.
    const taskId = pickString(rawTask, ['task_id']);
    if (!taskId) {
      return;
    }
    const existing = tasks.get(taskId);
    if (!existing && !allowCreate) {
      return;
    }
    const nextTimestamp = taskTimestamp(rawTask, timestamp);
    const title = pickString(rawTask, ['title', 'name', 'description']);
    const content = pickString(rawTask, ['content']);
    const assignee = pickString(rawTask, ['assignee', 'member_id', 'claimed_by', 'claimedBy', 'from_member']);
    const teamId = pickString(rawTask, ['team_id']);
    const skills = stringList(rawTask.skills);
    const files = stringList(rawTask.files);
    const existingTimestamp = existing?.timestamp || 0;
    const isStaleTaskVersion = nextTimestamp < existingTimestamp;
    let status: TeamTaskStatus;
    if (isStaleTaskVersion) {
      status = existing?.status || fallbackStatus;
    } else {
      status = resolveTaskStatus(rawTask.status, existing, fallbackStatus);
    }

    tasks.set(taskId, {
      task_id: taskId,
      title: title || existing?.title || i18n.t('team.taskFallback', { id: taskId }),
      content: content || existing?.content,
      status,
      assignee: assignee || existing?.assignee,
      team_id: teamId || existing?.team_id,
      timestamp: Math.max(existing?.timestamp || 0, nextTimestamp),
      skills: skills || existing?.skills,
      files: files || existing?.files,
      workflow_run_id: pickString(rawTask, ['workflow_run_id']) || existing?.workflow_run_id,
      // Truncation flags: read raw with explicit guards so a status-only
      // record (no flags) falls back to `existing?` — never resets to false.
      // Mirrors the title/content `|| existing?` pattern above.
      title_truncated:
        rawTask.title_truncated === true ? true : existing?.title_truncated,
      title_original_size:
        typeof rawTask.title_original_size === 'number' &&
        Number.isFinite(rawTask.title_original_size)
          ? rawTask.title_original_size
          : existing?.title_original_size,
      content_truncated:
        rawTask.content_truncated === true ? true : existing?.content_truncated,
      content_original_size:
        typeof rawTask.content_original_size === 'number' &&
        Number.isFinite(rawTask.content_original_size)
          ? rawTask.content_original_size
          : existing?.content_original_size,
      ...mergeTeamTaskProgress(normalizeTeamTaskProgress(rawTask, timestamp), existing),
    });
    addMember(assignee, timestamp);
  };

  // Member lifecycle from tool_call only. Task cards are NEVER built from
  // tool_call arguments (LLM `id` like bubble-sort-task ≠ DB task_id).
  const applyToolInput = (
    name: string,
    args: Record<string, unknown>,
    timestamp: number,
    memberId: string
  ) => {
    if (name === 'shutdown_member') {
      applyMemberShutdown(pickString(args, ['member_name', 'member_id', 'name']) || memberId, timestamp);
      return;
    }
    if (name === 'spawn_member') {
      const spawnedMemberId = pickString(args, ['member_name', 'member_id', 'name']) || memberId;
      shutdownMembers.delete(spawnedMemberId);
      addMember(spawnedMemberId, timestamp || Date.now());
    }
  };

  // Tool *results* may carry the DB task_id + title (create_task brief()).
  // Old history `team.task` events often have no title/content; without this
  // path (and when team.snapshot is empty because the monitor is down) the
  // board would only show UUID placeholder cards. Never read args.tasks —
  // those carry the LLM `id`.
  const applyToolData = (
    name: string,
    data: Record<string, unknown>,
    _args: Record<string, unknown>,
    timestamp: number
  ) => {
    if (name !== 'create_task') {
      return;
    }
    if (Array.isArray(data.tasks)) {
      data.tasks.forEach((item) => {
        if (isRecord(item) && pickString(item, ['task_id'])) {
          upsertTask(item, timestamp, 'pending');
        }
      });
      return;
    }
    if (pickString(data, ['task_id'])) {
      upsertTask(data, timestamp, 'pending');
    }
  };

  const orderedRecords = [...records].sort((a, b) => recordTimestamp(a) - recordTimestamp(b));

  for (const record of orderedRecords) {
    const recordTime = normalizeTimestamp(record.timestamp, 0);
    const timestamp = recordTime || Date.now();
    const eventType = typeof record.event_type === 'string' ? record.event_type : '';
    const recordSessionId = getRecordSessionId(record);
    if (eventType === 'chat.final') {
      const actionPayload = isRecord(record.event_payload)
        ? { ...record, ...record.event_payload }
        : record;
      const memberAction = pickString(actionPayload, ['member_action']);
      const actionMemberName = pickString(actionPayload, ['member_name']);
      if (actionMemberName && (memberAction === 'joined' || memberAction === 'left')) {
        upsertHumanShareCommand(
          actionMemberName,
          {
            displayName: pickString(actionPayload, ['display_name']) || undefined,
            status: memberAction,
            sourceChannel: pickString(actionPayload, ['source_channel']) || undefined,
            userId: pickString(actionPayload, ['user_id']) || undefined,
          },
          timestamp
        );
      }
    }
    if (
      isTeamTeammateRecord(record) &&
      (!recordSessionId || recordSessionId === sessionId)
    ) {
      const memberId = pickString(record, ['member_name', 'member_id', 'source_member']);
      if (memberId) {
        addMember(memberId, timestamp);
        const payload = extractTeamEvent(record) || record;

        if (eventType === 'chat.final') {
          const content = normalizeFinalContent(payload);
          if (content.trim()) {
            const id = eventId('hist-final', record.id, memberId, timestamp, executionEvents.size, content.slice(0, 48));
            executionEvents.set(id, {
              id,
              member_id: memberId,
              kind: 'final',
              timestamp,
              title: i18n.t('team.process.execution.final'),
              content,
            });
          }
        } else if (eventType === 'chat.tool_call') {
          const toolCall = isRecord(payload.tool_call) ? payload.tool_call : payload;
          const toolName = pickString(toolCall, ['name', 'tool_name']) || pickString(payload, ['tool_name']) || 'unknown';
          const toolCallId = pickString(toolCall, ['tool_call_id', 'toolCallId', 'id']) || pickString(payload, ['tool_call_id', 'toolCallId']);
          const content = pickString(toolCall, ['description', 'formatted_args']) || compactString(toolCall.arguments);
          const id = eventId('hist-tool-call', record.id, memberId, toolCallId, timestamp);
          executionEvents.set(id, {
            id,
            member_id: memberId,
            kind: 'tool_call',
            timestamp,
            title: i18n.t('team.process.execution.toolCallTitle', { tool: toolName }),
            content,
            tool_name: toolName,
            tool_call_id: toolCallId || undefined,
            ...memberToolCallFields({ ...record, ...payload }, normalizeToolCallPayload(payload)),
          });
        } else if (eventType === 'chat.tool_result') {
          const toolResult = isRecord(payload.tool_result) ? payload.tool_result : payload;
          const toolName = pickString(toolResult, ['tool_name', 'name']) || pickString(payload, ['tool_name', 'name']) || 'unknown';
          const toolCallId = pickString(toolResult, ['tool_call_id', 'toolCallId']) || pickString(payload, ['tool_call_id', 'toolCallId']);
          const content =
            pickString(toolResult, ['summary', 'rendered_result', 'result', 'data', 'error']) ||
            compactString(toolResult.result);
          const id = eventId('hist-tool-result', record.id, memberId, toolCallId, timestamp);
          executionEvents.set(id, {
            id,
            member_id: memberId,
            kind: 'tool_result',
            timestamp,
            title: i18n.t('team.process.execution.toolResultTitle', { tool: toolName }),
            content,
            tool_name: toolName,
            tool_call_id: toolCallId || undefined,
            ...memberToolResultFields({ ...record, ...payload }, normalizeToolResultPayload(payload)),
            ...(toolName === 'send_message' ? {
              tool_output: toolResult.raw_output ?? toolResult.rawOutput ?? toolResult.result,
            } : {}),
          });
        } else if (eventType === 'chat.file') {
          const files = Array.isArray(payload.files)
            ? payload.files.filter(isRecord).map((file) => ({
                name: pickString(file, ['name']) || 'file',
                size: typeof file.size === 'number' ? file.size : undefined,
                mime_type: pickString(file, ['mime_type']) || undefined,
                download_url: pickString(file, ['download_url']) || undefined,
                path: pickString(file, ['path']) || undefined,
              }))
            : [];
          if (files.length > 0) {
            const existing = findOverlappingFileExecutionEvent(
              Array.from(executionEvents.values()),
              files,
              (event) => event.member_id === memberId && event.kind === 'file'
            );
            const mergedFiles = mergeFileDownloadItems(existing?.files, files);
            const id = existing?.id || eventId('hist-file', record.id, memberId, timestamp, files.map((file) => file.name).join(','));
            executionEvents.set(id, {
              id,
              member_id: memberId,
              kind: 'file',
              timestamp,
              title: i18n.t('team.process.execution.sentFile'),
              content: mergedFiles.map((file) => file.name).join('\n'),
              files: mergedFiles,
            });
          }
        }
      }
    }
    const memberId = pickString(record, ['member_name', 'member_id']);
    const toolCall = extractToolCallInput(record);
    if (toolCall) {
      applyToolInput(toolCall.name, toolCall.args, recordTime, memberId);
      continue;
    }
    const shutdownMember = extractShutdownMemberFromToolResult(record);
    if (shutdownMember) {
      applyMemberShutdown(shutdownMember, recordTime);
      continue;
    }
    const tracerInput = extractTracerInput(record);
    if (tracerInput) {
      applyToolInput(tracerInput.name, tracerInput.args, recordTime, memberId);
    }
    const tracerData = extractTracerData(record);
    if (tracerData) {
      applyToolData(tracerData.name, tracerData.data, tracerData.args, timestamp);
      continue;
    }

    if (!TEAM_STATE_EVENT_TYPES.has(eventType)) {
      continue;
    }
    const event = extractTeamEvent(record);
    if (!event) {
      continue;
    }
    if (getRecordSessionId(record) !== sessionId) {
      continue;
    }

    const eventTimestamp = typeof event.timestamp === 'number' ? event.timestamp : timestamp;
    if (eventType === 'team.message' || eventType === 'team.event') {
      const fromMember = pickString(event, ['from_member']);
      const toMember = pickString(event, ['to_member']);
      addMember(fromMember, eventTimestamp);
      addMember(toMember, eventTimestamp);
      messages.push({
        id: pickString(event, ['message_id', 'id']) || `hist-team-message-${eventTimestamp}`,
        role: 'system',
        content: `team.event:${JSON.stringify({ event })}`,
        timestamp: new Date(eventTimestamp).toISOString(),
      });
      continue;
    }

    if (eventType === 'team.member') {
      const lifecycleTime = normalizeTimestamp(event.timestamp, recordTime);
      const memberId = pickString(event, ['member_id']);
      if (!memberId) {
        continue;
      }
      if (pickString(event, ['mode']) === 'human') {
        const teamName = pickString(event, ['team_id']);
        const sessionRef = teamName ? `team_${teamName}_session_${sessionId}` : '';
        upsertHumanShareCommand(
          memberId,
          {
            displayName: pickString(event, ['name']) || undefined,
            teamName,
            sessionRef,
            joinCommand: sessionRef ? `/join ${sessionRef} as ${memberId}` : '',
            exitCommand: sessionRef ? `/exit ${sessionRef}` : '',
            status: 'pending',
          },
          eventTimestamp
        );
      }
      if (pickString(event, ['type']) === 'team.member.shutdown') {
        // 休眠退场不离队，状态由随后的 status_changed → dormant 落定。
        if (pickString(event, ['target_status']) !== 'dormant') {
          applyMemberShutdown(memberId, lifecycleTime);
        }
        continue;
      }
      if (!shouldKeepMember(memberId)) {
        continue;
      }
      const memberStatus = pickString(event, ['new_status', 'status']);
      if (isDepartedTeamMemberStatus(memberStatus)) {
        applyMemberShutdown(memberId, lifecycleTime);
        continue;
      }
      const memberEventType = pickString(event, ['type']);
      const isExecutionChanged = memberEventType === 'team.member.execution_changed';
      const registered = memberEventType === 'team.member.registered' ||
        memberEventType === 'team.member.spawned' || memberEventType === 'team.member.restarted';
      if (
        shutdownMembers.has(memberId) &&
        !registered &&
        // 旧历史的 shutdown 事件不带 target_status，休眠成员已被提前移出；
        // 终态 dormant 说明它仍在名册上，要恢复回来。
        memberStatus !== 'dormant'
      ) {
        continue;
      }
      if (registered && lifecycleTime > 0) memberRegisteredAt.set(memberId, lifecycleTime);
      shutdownMembers.delete(memberId);
      // 回放是逐条覆盖同一个 member 记录的，而只有部分事件带 name / mode
      // （registered 带，spawned / status_changed 不带）。后到的事件不能把先前
      // 学到的展示名冲掉，否则恢复出来的面板会退回显示 member_id。
      const knownMember = members.get(memberId) ?? retiredMembers.get(memberId);
      retiredMembers.delete(memberId);
      members.set(memberId, {
        id: `hist-member-${memberId}`,
        member_id: memberId,
        // execution_changed 的 new_status 是执行态，不能覆盖成员生命周期状态；
        // 否则取消/中途退出后回放会把成员永久恢复成 running。
        status: pickString(event, isExecutionChanged ? ['status'] : ['status', 'new_status'])
          || knownMember?.status || 'idle',
        timestamp: eventTimestamp,
        name: pickString(event, ['name']) || knownMember?.name || undefined,
        execution_status: pickString(event, isExecutionChanged
          ? ['execution_status', 'new_status'] : ['execution_status']) || knownMember?.execution_status || undefined,
        mode: pickString(event, ['mode']) || knownMember?.mode || undefined,
        role: pickString(event, ['role']) || knownMember?.role || undefined,
        cli_agent: pickString(event, ['cli_agent']) || knownMember?.cli_agent || undefined,
        // 镜像 worker 的头像键与专家身份都靠这两个字段；丢了就退回 run 作用域 id 的哈希插画
        workflow_run_id: pickString(event, ['workflow_run_id']) || knownMember?.workflow_run_id || undefined,
        agent_template: pickString(event, ['agent_template']) || knownMember?.agent_template || undefined,
        display_name: pickString(event, ['display_name']) || knownMember?.display_name || undefined,
      });
      continue;
    }

    const taskId = pickString(event, ['task_id']);
    if (!taskId) {
      continue;
    }
    const type = pickString(event, ['type']);
    const status = normalizeTaskStatus(event.status);
    const assignee = pickString(event, ['assignee', 'member_id', 'claimed_by', 'claimedBy', 'from_member']);
    const title = pickString(event, ['title', 'name', 'description']);
    const content = pickString(event, ['content']);
    const teamId = pickString(event, ['team_id']);

    const timelineEntry = toTaskTimelineEntry(event, eventTimestamp);
    if (timelineEntry) {
      taskTimeline.push(timelineEntry);
    }

    taskEvents.set(taskId, {
      id: `hist-task-${taskId}-${timestamp}`,
      type,
      team_id: teamId,
      task_id: taskId,
      status,
      timestamp: eventTimestamp,
      member_id: pickString(event, ['member_id']) || undefined,
      assignee: assignee || undefined,
      team_name: pickString(event, ['team_name']) || undefined,
      title: title || undefined,
      content: content || undefined,
      updated_at: (event.updated_at as number | string | null | undefined) ?? eventTimestamp,
    });
    upsertTask(event, eventTimestamp, status);
  }

  return {
    members: Array.from(members.values()),
    ...(memberRegisteredAt.size ? { memberRegisteredAt: Object.fromEntries(memberRegisteredAt) } : {}),
    departedMembers: Array.from(retiredMembers.values(), (member) => ({ ...member, status: 'shut_down' })),
    tasks: Array.from(tasks.values()),
    taskEvents: Array.from(taskEvents.values()),
    taskTimeline: mergeTaskTimeline([], taskTimeline),
    executionEvents: Array.from(executionEvents.values()),
    messages,
    humanShareCommands: Array.from(humanShareCommands.values()),
  };
}

export function parseTeamHistoryPanelRecords(records: unknown[], sessionId: string): TeamHistoryPanelState {
  return collectTeamState(records.filter(isRecord), sessionId);
}

function historyRecordTeamId(record: Record<string, unknown>): string {
  const payload = isRecord(record.event_payload) ? record.event_payload : {};
  const teamId = String(payload.team_id || record.team_id || payload.team_name || record.team_name || '').trim();
  if (teamId) return teamId;

  const event = extractTeamEvent(record);
  if (!event) return '';
  // team_helpers mirrors phases and workers as <run_id>:<local_id> with the
  // workflow name as team_id. Replay must not depend on when team.list arrives.
  const runId = pickString(event, ['workflow_run_id']);
  if (runId) {
    const type = pickString(event, ['type']);
    if (type.startsWith('team.task.') && pickString(event, ['task_id']).startsWith(`${runId}:`)) return '';
    if (type.startsWith('team.member.') && pickString(event, ['member_id']).startsWith(`${runId}:`)) return '';
  }
  return pickString(event, ['team_id', 'team_name']);
}

/** Restore each Team's complete panel state into its own conversation projection. */
export function parseOrganizationHistoryPanelRecords(records: unknown[], sessionId: string): TeamHistoryPanelState {
  const state = parseTeamHistoryPanelRecords(records, sessionId);
  if (!isTeamOrganizationUiEnabled()) return state;
  const ownerRecords: Record<string, unknown>[] = [];
  const teams = new Map<string, Record<string, unknown>[]>();
  const ownerId = ownerTeamSnapshotId(sessionId);
  if (!ownerId) return state;
  for (const record of records.filter(isRecord)) {
    const teamId = historyRecordTeamId(record);
    if (!teamId || teamId === ownerId) {
      ownerRecords.push(record);
      continue;
    }
    const teamRecords = teams.get(teamId) ?? [];
    teamRecords.push(record);
    teams.set(teamId, teamRecords);
  }
  if (!teams.size) return state;
  const ownerState = parseTeamHistoryPanelRecords(ownerRecords, sessionId);
  const organizationTeamStates = Object.fromEntries([...teams].map(([teamId, teamRecords]) => [
    teamId, parseTeamHistoryPanelRecords(teamRecords, sessionId),
  ]));
  const userMessages = Object.entries(organizationTeamStates).flatMap(([teamId, teamState]) =>
    teamState.messages.flatMap((message) => {
      const ownerMessage = toOwnerTeamMessage({ ...message, teamId });
      return ownerMessage ? [ownerMessage] : [];
    }),
  );
  return {
    // Mirror only user-directed messages; boards, timelines and collaboration remain isolated.
    ...ownerState,
    messages: mergeUniqueMessages([...ownerState.messages, ...userMessages])
      .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp)),
    organizationTeamStates,
    organizationExecutionEvents: Object.fromEntries(Object.entries(organizationTeamStates).map(([teamId, teamState]) => [
      teamId, teamState.executionEvents,
    ])),
  };
}

interface TeamSnapshotResponse extends TeamRosterSnapshot {
  tasks?: unknown;
  runtime_available?: boolean | null;
}

function readSnapshotSize(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function snapshotItemToTask(item: Record<string, unknown>, fallbackTimestamp: number): TeamTask | null {
  const taskId = pickString(item, ['task_id']);
  if (!taskId) {
    return null;
  }
  const title = pickString(item, ['title', 'name', 'description']);
  const content = pickString(item, ['content']);
  const status = normalizeTaskStatus(item.status);
  const assignee = pickString(item, ['assignee', 'member_id', 'claimed_by', 'claimedBy']);
  const teamId = pickString(item, ['team_id']);
  const timestamp = taskTimestamp(item, fallbackTimestamp);
  return {
    task_id: taskId,
    title: title || i18n.t('team.taskFallback', { id: taskId }),
    content: content || undefined,
    status,
    assignee: assignee || undefined,
    team_id: teamId || undefined,
    timestamp,
    skills: stringList(item.skills),
    files: stringList(item.files),
    title_truncated: item.title_truncated === true ? true : undefined,
    title_original_size: readSnapshotSize(item.title_original_size),
    content_truncated: item.content_truncated === true ? true : undefined,
    content_original_size: readSnapshotSize(item.content_original_size),
  };
}

/** Snapshot wins identity/body/status; history keeps progress_frozen across refresh. */
export function mergeTeamSnapshotTaskWithHistory(
  fromSnap: TeamTask,
  existing: TeamTask | undefined,
): TeamTask {
  return {
    ...fromSnap,
    skills: fromSnap.skills || existing?.skills,
    files: fromSnap.files || existing?.files,
    ...mergeTeamTaskProgress({}, existing),
    timestamp: Math.max(existing?.timestamp || 0, fromSnap.timestamp || 0),
  };
}

/**
 * Reconcile members and tasks independently, including rosters with no tasks.
 *
 * History events alone can leave:
 * - placeholder-body cards (`任务 <task_id>`) in the waiting column, or
 * - orphan cards keyed by LLM `id` that were merged in from a prior live store.
 *
 * When `team.snapshot` returns tasks, it is the authoritative board (DB
 * `task_id` + title/content + status): replace the list so wrong-id / stale
 * waiting cards are refreshed to the correct ones. When the monitor is
 * inactive (empty snapshot) or the RPC fails, keep the history-derived state.
 */
async function reconcilePanelFromSnapshot(
  state: TeamHistoryPanelState,
  sessionId: string,
  ownerId: string | undefined,
  signal?: AbortSignal
): Promise<TeamHistoryPanelState> {
  try {
    const response = await webClient.request<TeamSnapshotResponse>(
      'team.snapshot',
      { session_id: sessionId, ...(ownerId ? { team_name: ownerId } : {}) },
      // Enterprise snapshots also restore unanswered approvals. Use the history request budget.
      { signal, timeoutMs: isEnterprise() ? 30_000 : 5000 }
    );
    const snapshotTasks = Array.isArray(response?.tasks) ? response.tasks : [];
    const snapshotState: TeamHistoryPanelState = { ...state, runtimeAvailable: response?.runtime_available };
    const roster = response && readSnapshotRoster(response, state.members, state.departedMembers);
    if (roster) {
      const authoritative = roster.source === 'live';
      const departedIds = new Set(roster.departedMembers.map(member => member.member_id));
      const reconciled = reconcileSnapshotRoster(roster.members, departedIds, state.members, new Set(), { authoritative });
      if (reconciled) {
        const observedIds = new Set(reconciled.reconciledMemberIds);
        snapshotState.members = reconciled.members;
        snapshotState.departedMembers = [
          ...roster.departedMembers,
          ...state.departedMembers.filter(member => !observedIds.has(member.member_id)),
        ];
        snapshotState.rosterSnapshotSource = roster.source;
        if (!authoritative) snapshotState.snapshotDepartedIds = roster.reportedDepartedIds;
      }
    }
    if (snapshotTasks.length === 0) {
      return snapshotState;
    }

    const existingById = new Map(state.tasks.map((task) => [task.task_id, task]));
    const now = Date.now();
    const tasks: TeamTask[] = [];
    for (const item of snapshotTasks) {
      if (!isRecord(item)) {
        continue;
      }
      const fromSnap = snapshotItemToTask(item, now);
      if (!fromSnap) {
        continue;
      }
      const existing = existingById.get(fromSnap.task_id);
      tasks.push(mergeTeamSnapshotTaskWithHistory(fromSnap, existing));
    }
    return { ...snapshotState, tasks };
  } catch {
    return state;
  }
}

export async function loadTeamHistoryPanelState(
  sessionId: string,
  signal?: AbortSignal
): Promise<TeamHistoryPanelState> {
  const records: Record<string, unknown>[] = [];
  let cursor: number | string | null | undefined = 0;
  let hasMore = true;
  let guard = 0;

  while (hasMore && guard < 10_000) {
    guard += 1;
    const result: TeamHistoryGetResponse = await webClient.request<TeamHistoryGetResponse>(
      'team.history.get',
      {
        session_id: sessionId,
        cursor,
        limit: 500,
        max_bytes: 1024 * 1024,
      },
      { signal, timeoutMs: 30_000 }
    );
    if (Array.isArray(result?.records)) {
      records.push(...result.records.filter(isRecord));
    }
    hasMore = Boolean(result?.has_more);
    const nextCursor: number | string | null | undefined = result?.next_cursor;
    if (!hasMore || nextCursor === undefined || nextCursor === null || nextCursor === cursor) {
      break;
    }
    cursor = nextCursor;
  }

  const getOwner = isTeamOrganizationUiEnabled() ? ownerTeamSnapshotId : ownerTeamId;
  let ownerId = getOwner(sessionId);
  let state = parseOrganizationHistoryPanelRecords(records, sessionId);
  // A concurrent team.list can correct stale session metadata. Reuse the history
  // pages and retry the snapshot once for the corrected owner.
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const reconciled = await reconcilePanelFromSnapshot(state, sessionId, ownerId, signal);
    const currentOwner = getOwner(sessionId);
    if (currentOwner === ownerId) return reconciled;
    if (!currentOwner) {
      // The old owner's snapshot and tagged history can belong to another team.
      return parseTeamHistoryPanelRecords(records.filter(record => !historyRecordTeamId(record)), sessionId);
    }
    ownerId = currentOwner;
    state = parseOrganizationHistoryPanelRecords(records, sessionId);
    if (signal?.aborted) break;
  }
  return state;
}
