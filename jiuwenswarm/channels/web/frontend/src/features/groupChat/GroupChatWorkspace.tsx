import { generateUuidV4 } from '../../utils/uuid';
import { colleaguePortrait, customAvatarHue } from '../jiuwenmate/colleaguePortraits';
import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import {
  AtSign, Bot, ChevronLeft, Folder, MessagesSquare, PencilLine, Plus, Search, Send, Settings, UserMinus, UserRound, X,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { webClient, webRequest, type WsEvent } from '../../services/webClient';
import { attachTeamSession } from '../../services/teamAttach';
import ChatModelSelector from '../../components/ChatPanel/ChatModelSelector';
import { TeamMemberAvatar } from '../../components/TeamMemberAvatar';
import { useSessionStore } from '../../stores/sessionStore';
import { useWorkspaceStore } from '../../stores/workspaceStore';
import type { UserAnswer } from '../../types';
import { parseModelSelection } from '../settings/modules/models/modelGroupAdapters';
import { GroupMessageContent } from './GroupMessageContent';
import { Dialog } from '../../components/ui/Dialog/Dialog';
import type { GroupDirectory } from './useGroupDirectory';
import { FileDownloadList } from '../../components/ChatPanel/MessageItem';
import { getFileIdentityKey } from '../../utils/fileDownloadDedup';
import { groupChatClient, type GroupAutoReply, type GroupExecution, type GroupInfo, type GroupMember, type GroupMessage, type GroupQuestion, type GroupTaskControlAction } from './client';
import { AutoReplySettings } from './AutoReplySettings';
import { MemberPicker } from './MemberPicker';
import { createAgentGroupManagementClient } from '../agentManagement/groupClient';
import type { AgentGroupCatalogItem } from '../agentManagement/types';
import { ExecutionCard } from './ExecutionCard';
import { useWebUIPanels } from '../webui';
import { webUIPluginPanelIcon } from '../webui/react/webuiPanelIcon';
import { GroupFilePreviewPanel, GroupFileRow, groupFileTarget, type GroupFile } from './GroupFileRow';
import { AuthorizationPrompt } from '../../components/InteractionSlot/AuthorizationPrompt';
import { InteractionPrompt } from '../../components/InteractionSlot/InteractionPrompt';
import '../../components/InteractionSlot/InteractionSlot.css';
import { FINISHED_EXECUTIONS, autoReplyNotice, filterGroupMembers, groupModelLocked, groupSessionSentIds, executionResult, groupTimeline, isGroupPermissionQuestion, isGroupQuestionEvent, matchesMemberQuery, memberHasActiveWork, mentionExecutionPhase, pendingMentionReplies, type PendingMentionReply, renameAttachment, updateAttachments, isBackgroundRefreshTimeout, isGroupNotFoundError, mergeExecutions, mergeMessages, selectedMentions } from './state';
import './groupChat.css';

function Attachment({ file, onPreview }: { file: GroupFile; onPreview: (file: GroupFile) => void }) {
  const { t } = useTranslation();
  const { path, name, url } = groupFileTarget(file, t('groupChat.attachment'));
  return <div className="group-chat-file" data-testid="group-chat-file">
    <FileDownloadList files={[{
      name, path, download_url: url ?? '',
      size: typeof file.size === 'number' ? file.size : 0,
      mime_type: typeof file.mime_type === 'string' ? file.mime_type : '',
      download_token: typeof file.download_token === 'string' ? file.download_token : '',
    }]} onPreview={() => onPreview(file)} />
  </div>;
}

type GroupPanel = 'members' | 'files' | `plugin:${string}`;

/** One open group conversation with its member and file panels; the group list lives in the chat sidebar. */
export function GroupChatWorkspace({ groupId, directory, onBack }: {
  groupId: string; directory: GroupDirectory; onBack?: () => void;
}) {
  const { t, i18n } = useTranslation();
  const [group, setGroup] = useState<GroupInfo | null>(null);
  const [expertTeams, setExpertTeams] = useState<AgentGroupCatalogItem[]>([]);
  const expertTeamIds = JSON.stringify(group?.members
    .filter((member) => member.kind === 'agent_group').map((member) => member.id).sort() ?? []);

  useEffect(() => {
    let active = true;
    setExpertTeams([]);
    if (expertTeamIds === '[]') return;
    void createAgentGroupManagementClient().listGroups({ filter: 'local' }).then((teams) => {
      if (active) setExpertTeams(teams);
    }).catch(() => {
      // Keep the original member description if the optional catalog cannot be loaded.
    });
    return () => { active = false; };
  }, [expertTeamIds, i18n.language]);
  const [messages, setMessages] = useState<GroupMessage[]>([]);
  const [executions, setExecutions] = useState<GroupExecution[]>([]);
  const [pendingControls, setPendingControls] = useState<Map<string, GroupTaskControlAction>>(() => new Map());
  const [questions, setQuestions] = useState<GroupQuestion[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [fileError, setFileError] = useState('');
  const [refreshError, setRefreshError] = useState('');
  const [addingMembers, setAddingMembers] = useState(false);
  const [removingMember, setRemovingMember] = useState<GroupMember | null>(null);
  const [removeBusy, setRemoveBusy] = useState(false);
  const [removeError, setRemoveError] = useState('');
  const removeAttempt = useRef<{ memberName: string; token: string } | null>(null);
  const [panel, setPanel] = useState<GroupPanel | null>('members');
  // The group id is the session id, so plugins contribute through the regular right-panel slot.
  const pluginPanels = useWebUIPanels({
    slotId: 'conversation.panel.right',
    sessionId: group ? groupId : null,
    autoOpenEnabled: false,
  });
  const pluginPanel = panel?.startsWith('plugin:')
    ? pluginPanels.panels.find((item) => `plugin:${item.panelId}` === panel) ?? null : null;
  const sidePanel = panel?.startsWith('plugin:') && !pluginPanel ? null : panel;
  const [preview, setPreview] = useState<GroupFile | null>(null);
  const [panelWidth, setPanelWidth] = useState(400);
  const panelResizeRef = useRef<{ pointerId: number; startX: number; startWidth: number } | null>(null);
  const handlePanelResizeStart = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || panelResizeRef.current) return;
    event.preventDefault();
    document.body.classList.add('workspace-resize-active');
    event.currentTarget.setPointerCapture(event.pointerId);
    panelResizeRef.current = { pointerId: event.pointerId, startX: event.clientX, startWidth: panelWidth };
  };
  const handlePanelResizeMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = panelResizeRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const next = drag.startWidth - (event.clientX - drag.startX);
    setPanelWidth(Math.min(720, Math.max(280, next)));
  };
  const handlePanelResizeEnd = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (panelResizeRef.current?.pointerId !== event.pointerId) return;
    panelResizeRef.current = null;
    document.body.classList.remove('workspace-resize-active');
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  };
  // 卸载时兜底：拖拽中途组件被卸载（如切换会话）时清掉全局拖拽态。
  useEffect(() => () => {
    if (panelResizeRef.current) {
      panelResizeRef.current = null;
      document.body.classList.remove('workspace-resize-active');
    }
  }, []);
  const [memberSearch, setMemberSearch] = useState(false);
  const [memberQuery, setMemberQuery] = useState('');
  const [input, setInput] = useState('');
  const [mentions, setMentions] = useState<string[]>([]);
  const [mentionMenu, setMentionMenu] = useState(false);
  const [mentionIndex, setMentionIndex] = useState(0);
  const mentionOptions = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (mentionMenu) {
      mentionOptions.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
    }
  }, [mentionMenu, mentionIndex]);
  const mentionToggle = useRef<HTMLButtonElement>(null);
  // Clicking anywhere outside the menu closes it; the @ button keeps its own toggle.
  useEffect(() => {
    if (!mentionMenu) return undefined;
    const close = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (target && (mentionOptions.current?.contains(target) || mentionToggle.current?.contains(target))) return;
      setMentionMenu(false);
    };
    document.addEventListener('pointerdown', close);
    return () => document.removeEventListener('pointerdown', close);
  }, [mentionMenu]);
  const [sending, setSending] = useState(false);
  const [autoReplies, setAutoReplies] = useState<Record<string, GroupAutoReply>>({});
  const [modelReady, setModelReady] = useState(false);
  const [fileAction, setFileAction] = useState<{ kind: 'rename' | 'delete'; path: string; name: string } | null>(null);
  const [fileName, setFileName] = useState('');
  const [fileBusy, setFileBusy] = useState(false);
  const [clearOpen, setClearOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [olderOffset, setOlderOffset] = useState(0);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [connected, setConnected] = useState(webClient.getState() === 'ready');
  const request = useRef<{ signature: string; token: string } | null>(null);
  const alive = useRef(true);
  const refreshing = useRef(false);
  const pendingReconnectRefresh = useRef(false);
  const missingGroupId = useRef<string | null>(null);
  const historyStart = useRef<number | null>(null);
  const historyTotal = useRef<number | null>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const nextMentionCaret = useRef<number | null>(null);
  useLayoutEffect(() => {
    // Restore the caret after React commits the controlled draft value.
    const caret = nextMentionCaret.current;
    if (caret === null) return;
    nextMentionCaret.current = null;
    textarea.current?.focus();
    textarea.current?.setSelectionRange(caret, caret);
  }, [input, mentionMenu]);
  const scroll = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const knownMessages = useRef(new Set<string>());
  const animatedMessages = useRef(new Set<string>());
  // Preserve sent-message eligibility when switching conversations remounts this workspace.
  const sessionSentIds = groupSessionSentIds(groupId);
  const trackMessages = useCallback((incoming: GroupMessage[], animate: boolean) => {
    for (const message of incoming) {
      if (animate && !knownMessages.current.has(message.message_id) && message.sender !== 'user') {
        animatedMessages.current.add(message.message_id);
      }
      knownMessages.current.add(message.message_id);
    }
  }, []);
  const answeredQuestions = useRef(new Set<string>());

  const report = useCallback((reason: unknown) => {
    if (alive.current) setError(reason instanceof Error ? reason.message : String(reason));
  }, []);

  const loadedGroupId = group?.group_id ?? '';
  useEffect(() => {
    let cancelled = false;
    setModelReady(false);
    if (!connected || loadedGroupId !== groupId) return;
    const store = useSessionStore.getState();
    const runtime = store.ensureRuntime(groupId);
    if (runtime.mode !== 'team') store.setMode(groupId, 'team');
    // Keep unsent choices when the workspace is remounted for another group.
    if (runtime.selectedModelSelection || runtime.selectedModelName) {
      setModelReady(true);
      return;
    }
    void webRequest<{ model_selection?: unknown; model?: string }>('session.get_metadata', {
      session_id: groupId,
    }).then((metadata) => {
      if (cancelled) return;
      const current = useSessionStore.getState();
      const latest = current.getRuntime(groupId);
      // A late restore must not replace a newer local choice.
      if (!latest?.selectedModelSelection && !latest?.selectedModelName) {
        const selection = parseModelSelection(metadata.model_selection);
        if (selection) current.setSelectedModelSelection(groupId, selection);
        else if (metadata.model) current.setSelectedModelName(groupId, metadata.model);
        else {
          const defaultGroup = current.availableModelGroups.find(
            (item) => item.enabled !== false && item.is_default && Boolean(item.model_group_id),
          );
          if (defaultGroup?.model_group_id) {
            current.setSelectedModelSelection(groupId, { type: 'model_group', id: defaultGroup.model_group_id });
          } else {
            current.initializeDefaultModel(groupId);
          }
        }
      }
      setModelReady(true);
    }).catch((reason: unknown) => {
      if (!cancelled) report(reason);
    });
    return () => { cancelled = true; };
  }, [groupId, connected, loadedGroupId, report]);

  const attachVerifiedGroup = useCallback(async () => {
    if (!groupId || missingGroupId.current === groupId) return;
    try {
      await groupChatClient.get(groupId);
      if (!alive.current) return;
      missingGroupId.current = null;
      await attachTeamSession(groupId, 'team');
    } catch (reason) {
      if (isGroupNotFoundError(reason)) {
        missingGroupId.current = groupId;
        pendingReconnectRefresh.current = false;
        if (alive.current) {
          setGroup(null);
          setRefreshError(reason instanceof Error ? reason.message : String(reason));
        }
        return;
      }
      report(reason);
    }
  }, [groupId, report]);

  const refresh = useCallback(async () => {
    if (!groupId || refreshing.current) return;
    refreshing.current = true;
    try {
      do {
        pendingReconnectRefresh.current = false;
        try {
          const info = await groupChatClient.get(groupId);
          if (!alive.current) return;
          missingGroupId.current = null;
          void attachTeamSession(groupId, 'team').catch(report);
          const head = await groupChatClient.history(groupId, { limit: 1 });
          const offset = historyTotal.current === null ? Math.max(0, head.total - 50) : Math.max(0, historyTotal.current - 1);
          const history: GroupMessage[] = [];
          let messageOffset = offset;
          while (messageOffset < head.total) {
            const page = await groupChatClient.history(groupId, { limit: 200, offset: messageOffset });
            history.push(...page.messages);
            messageOffset += page.messages.length;
            if (!page.messages.length) break;
          }
          let executionOffset = 0;
          const snapshots: GroupExecution[] = [];
          while (true) {
            const page = await groupChatClient.executions(groupId, { limit: 200, offset: executionOffset });
            snapshots.push(...page.executions);
            executionOffset += page.executions.length;
            if (!page.executions.length || executionOffset >= page.total) break;
          }
          if (!alive.current) return;
          trackMessages(history, historyTotal.current !== null);
          historyTotal.current = head.total;
          setRefreshError('');
          setGroup(info);
          // Every history page carries the whole decision map; the head page is the freshest read.
          // A decision pushed while this request was in flight is newer than its pending snapshot.
          setAutoReplies((current) => Object.fromEntries(Object.entries(head.auto_replies ?? {}).map(([id, item]) =>
            [id, item.status === 'pending' && current[id] && current[id].status !== 'pending' ? current[id] : item])));
          setQuestions((info.pending_questions ?? []).filter((item) => !answeredQuestions.current.has(item.request_id)));
          setMessages((current) => mergeMessages(current, history));
          setExecutions((current) => mergeExecutions(current, snapshots));
          if (historyStart.current === null) {
            historyStart.current = offset;
            setOlderOffset(offset);
          }
        } catch (reason) {
          if (isGroupNotFoundError(reason)) {
            missingGroupId.current = groupId;
            pendingReconnectRefresh.current = false;
            if (alive.current) setGroup(null);
          }
          const backgroundTimeout = isBackgroundRefreshTimeout(reason, historyTotal.current !== null);
          if (!backgroundTimeout && alive.current) {
            setRefreshError(reason instanceof Error ? reason.message : String(reason));
          }
        }
      } while (alive.current && pendingReconnectRefresh.current && missingGroupId.current !== groupId);
    } finally {
      refreshing.current = false;
      pendingReconnectRefresh.current = false;
      if (alive.current) setLoading(false);
    }
  }, [groupId, report, trackMessages]);

  useEffect(() => {
    alive.current = true;
    if (missingGroupId.current !== groupId) void refresh();
    const onEvent = (event: WsEvent) => {
      const payload = event.payload;
      if ((payload.group_id ?? payload.session_id) !== groupId || !groupId) return;
      const type = payload.event_type ?? event.event;
      if (type === 'team.runtime_ready') {
        void refresh();
        return;
      }
      if (type === 'chat.ask_user_question' && isGroupQuestionEvent(payload, groupId)) {
        const pending = payload as unknown as GroupQuestion;
        if (answeredQuestions.current.has(pending.request_id)) return;
        setQuestions((current) => [...current.filter((item) => item.request_id !== pending.request_id), pending]);
        return;
      }
      if (type === 'chat.ask_user_answer') {
        if (typeof payload.request_id === 'string') answeredQuestions.current.add(payload.request_id);
        setQuestions((current) => current.filter((item) => item.request_id !== payload.request_id));
        return;
      }
      if (['chat.error', 'team.error', 'team.interact.failed'].includes(String(type))) {
        report(payload.error || payload.message || t('groupChat.sendFailed'));
        return;
      }
      if (type === 'group.auto_reply.updated') {
        // The gateway forwards only the event identity, so the decision itself is read from the history head.
        // This read is independent of refresh(), which skips while another refresh is in flight.
        void groupChatClient.history(groupId, { limit: 1 }).then((head) => {
          if (alive.current && head.auto_replies) setAutoReplies(head.auto_replies);
        }).catch(() => undefined);
        return;
      }
      if (type === 'team.group_message.accepted') {
        const message = payload.message as GroupMessage | undefined;
        if (message?.message_id) {
          trackMessages([message], true);
          setMessages((current) => mergeMessages(current, [message]));
        }
        return;
      }
      if (payload.event_type === 'group.message' || event.event === 'group.message') {
        const message = payload.message as GroupMessage | undefined;
        if (message?.message_id) {
          trackMessages([message], true);
          setMessages((current) => mergeMessages(current, [{
            ...message,
            execution_id: typeof payload.execution_id === 'string' ? payload.execution_id : null,
          }]));
        }
      } else if (String(payload.event_type ?? event.event).startsWith('group.execution.')) {
        if (typeof payload.execution_id === 'string' && typeof payload.revision === 'number') {
          setExecutions((current) => mergeExecutions(current, [payload as unknown as GroupExecution]));
        }
      } else if (payload.event_type === 'group.route.updated' || event.event === 'group.route.updated') {
        void refresh();
      } else if (payload.event_type === 'group.member.added' || event.event === 'group.member.added'
        || payload.event_type === 'group.member.removed' || event.event === 'group.member.removed') {
        void refresh();
      }
    };
    const stops = ['group.route.updated', 'group.auto_reply.updated', 'group.message', 'group.execution.created', 'group.execution.updated',
      'chat.ask_user_question', 'chat.ask_user_answer', 'group.member.added', 'group.member.removed', 'team.runtime_ready', 'team.group_message.accepted', 'chat.final', 'chat.error', 'team.error', 'team.interact.failed'].map((name) => webClient.on(name, onEvent));
    const stopState = webClient.onStateChange((state) => {
      setConnected(state === 'ready');
      if (state !== 'ready' || missingGroupId.current === groupId) return;
      if (refreshing.current) {
        pendingReconnectRefresh.current = true;
        void attachVerifiedGroup();
        return;
      }
      void refresh();
    });
    const timer = window.setInterval(() => {
      if (missingGroupId.current !== groupId && webClient.getState() === 'ready' && document.visibilityState === 'visible') {
        void refresh();
      }
    }, 10_000);
    return () => {
      alive.current = false;
      stops.forEach((stop) => stop());
      stopState();
      window.clearInterval(timer);
    };
  }, [attachVerifiedGroup, groupId, refresh, report, t, trackMessages]);

  useEffect(() => {
    if (directory.lastUpdated?.group_id === groupId) setGroup(directory.lastUpdated);
  }, [directory.lastUpdated, groupId]);

  useEffect(() => {
    const list = scroll.current;
    if (!list) return;
    const follow = () => {
      if (atBottom.current) list.scrollTop = list.scrollHeight;
    };
    follow();
    const observer = new ResizeObserver(follow);
    for (const child of list.children) observer.observe(child);
    return () => observer.disconnect();
  }, [messages, executions, loading]);

  async function answerQuestion(requestId: string, answers: UserAnswer[]) {
    if (!groupId) return false;
    try {
      await groupChatClient.answer(groupId, requestId, answers);
      answeredQuestions.current.add(requestId);
      if (alive.current) setQuestions((current) => current.filter((item) => item.request_id !== requestId));
      return true;
    } catch (reason) { report(reason); return false; }
  }

  async function loadOlder() {
    if (!groupId || loadingOlder) return;
    setLoadingOlder(true);
    const offset = Math.max(0, olderOffset - 50);
    const before = scroll.current?.scrollHeight ?? 0;
    try {
      const page = await groupChatClient.history(groupId, { limit: olderOffset - offset, offset });
      if (!alive.current) return;
      atBottom.current = false;
      setMessages((current) => mergeMessages(current, page.messages));
      historyStart.current = offset;
      setOlderOffset(offset);
      requestAnimationFrame(() => {
        if (scroll.current) scroll.current.scrollTop += scroll.current.scrollHeight - before;
      });
    } catch (reason) { report(reason); }
    finally { if (alive.current) setLoadingOlder(false); }
  }

  async function send() {
    if (!group || !input.trim() || sending || !connected || !modelReady) return;
    const recipients = selectedMentions(input, mentions, group.members);
    const body = {
      query: input.trim(), mentions: recipients, intent: 'chat' as const,
      ...useSessionStore.getState().getOutgoingModelParams(groupId),
    };
    const signature = JSON.stringify(body);
    if (request.current?.signature !== signature) request.current = { signature, token: generateUuidV4() };
    const token = request.current.token;
    sessionSentIds.add(token);
    const draft = input;
    const draftMentions = mentions;
    const pendingId = `pending-${token}`;
    atBottom.current = true;
    setMessages((current) => mergeMessages(current, [{
      message_id: pendingId, client_message_id: token, sender: 'user', sender_name: '',
      content: body.query, timestamp: Date.now(), mentions: recipients, attachments: [], pending: true,
    }]));
    setInput('');
    setMentions([]);
    setSending(true);
    setError('');
    try {
      await groupChatClient.send(group.group_id, { ...body, client_message_id: token });
      if (!alive.current) return;
      request.current = null;
      atBottom.current = true;
      await refresh();
    } catch (reason) {
      setMessages((current) => current.filter((message) => message.message_id !== pendingId));
      setInput((current) => current || draft);
      setMentions((current) => current.length ? current : draftMentions);
      report(reason);
    }
    finally { if (alive.current) setSending(false); }
  }

  function mention(memberName: string) {
    const member = group?.members.find((item) => item.member_name === memberName);
    const composer = textarea.current;
    if (!member || !composer) return;
    const { selectionStart, selectionEnd } = composer;
    const start = input[selectionStart - 1] === '@' ? selectionStart - 1 : selectionStart;
    const insertion = `@${member.display_name || member.member_name} `;
    nextMentionCaret.current = start + insertion.length;
    setInput(input.slice(0, start) + insertion + input.slice(selectionEnd));
    setMentions((value) => [...new Set([...value, member.member_name])]);
    setMentionMenu(false);
  }

  async function handleControlTask(executionId: string, action: GroupTaskControlAction) {
    if (pendingControls.has(executionId)) return;
    setError('');
    setPendingControls((current) => {
      const next = new Map(current);
      next.set(executionId, action);
      return next;
    });
    try {
      const response = await groupChatClient.controlTask(groupId, {
        execution_id: executionId,
        action,
      });
      if (alive.current && response?.execution) {
        setExecutions((current) => mergeExecutions(current, [response.execution]));
      }
    } catch (reason) {
      if (alive.current) {
        setError(reason instanceof Error && reason.message ? reason.message : t('groupChat.taskActions.failed'));
      }
    } finally {
      if (alive.current) {
        setPendingControls((current) => {
          const next = new Map(current);
          next.delete(executionId);
          return next;
        });
      }
    }
  }

  function quoteFile(reference: string) {
    setInput((value) => `${value}${value && !/\s$/.test(value) ? ' ' : ''}${reference} `);
    requestAnimationFrame(() => textarea.current?.focus());
  }

  function openFileAction(kind: 'rename' | 'delete', path: string, currentName: string) {
    setError(''); setFileError(''); setFileName(currentName); setFileAction({ kind, path, name: currentName });
  }

  async function submitFileAction() {
    if (!groupId || !fileAction || fileBusy) return;
    const nextName = fileAction.kind === 'rename' ? fileName.trim() : null;
    const diskName = fileAction.path.split(/[\\/]/).pop();
    const nameUnchanged = nextName === fileAction.name && nextName === diskName;
    if (fileAction.kind === 'rename' && (!nextName || nameUnchanged)) {
      setFileAction(null);
      return;
    }
    setFileBusy(true);
    setFileError('');
    try {
      let nextPath = fileAction.path;
      if (nextName === null) await groupChatClient.deleteFile(groupId, fileAction.path);
      else nextPath = (await groupChatClient.renameFile(groupId, fileAction.path, nextName)).path;
      if (!alive.current) return;
      setMessages((current) => updateAttachments(current, fileAction.path, nextName, nextPath));
      setExecutions((current) => updateAttachments(current, fileAction.path, nextName, nextPath));
      setPreview((current) => current?.path !== fileAction.path ? current
        : nextName === null ? null : renameAttachment(current, nextName, nextPath));
      setFileAction(null);
    } catch (reason) {
      if (fileAction.kind === 'rename') {
        const code = (reason as { code?: string })?.code;
        const messages: Record<string, string> = {
          FILE_EXISTS: t('groupChat.renameFileExists'),
          NOT_FOUND: t('groupChat.renameFileMissing'),
          PERMISSION_DENIED: t('groupChat.renameFilePermission'),
          FILE_RENAME_FORBIDDEN: t('groupChat.renameFileForbidden'),
        };
        const detail = messages[code ?? ''] || (reason instanceof Error ? reason.message : String(reason));
        if (alive.current) setFileError(t('groupChat.renameFileFailed', { reason: detail }));
      } else report(reason);
    }
    finally { if (alive.current) setFileBusy(false); }
  }

  async function clearHistory() {
    if (!groupId || clearing) return;
    setClearing(true);
    try {
      await groupChatClient.clearHistory(groupId);
      if (!alive.current) return;
      // Restart pagination from the (now shorter) server-side history.
      historyTotal.current = null;
      historyStart.current = null;
      setOlderOffset(0);
      sessionSentIds.clear();
      setAutoReplies({});
      setMessages([]);
      setExecutions((current) => current.filter((item) => !FINISHED_EXECUTIONS.has(item.status)));
      setPreview(null);
      setClearOpen(false);
      await refresh();
    } catch (reason) { report(reason); }
    finally { if (alive.current) setClearing(false); }
  }

  async function confirmRemoveMember() {
    if (!group || !removingMember || removeBusy) return;
    setRemoveBusy(true);
    setRemoveError('');
    try {
      const targetName = removingMember.member_name;
      if (removeAttempt.current?.memberName !== targetName) {
        removeAttempt.current = { memberName: targetName, token: generateUuidV4() };
      }
      await groupChatClient.removeMember(group.group_id, targetName, removeAttempt.current.token);
      removeAttempt.current = null;
      if (!alive.current) return;
      setMentions((current) => current.filter((name) => name !== targetName));
      setQuestions((current) => current.filter((item) => item.member_name !== targetName));
      setRemovingMember(null);
      const latest = await groupChatClient.get(group.group_id);
      if (alive.current) setGroup(latest);
      void useWorkspaceStore.getState().refreshWorkspaceData();
      void directory.reload();
      void refresh();
    } catch (reason) {
      if (alive.current) setRemoveError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      if (alive.current) setRemoveBusy(false);
    }
  }

  const files = new Map<string, Record<string, unknown>>();
  for (const message of messages) {
    for (const file of message.attachments ?? []) files.set(getFileIdentityKey(file), file);
  }
  for (const execution of executions) {
    for (const file of execution.attachments ?? []) files.set(getFileIdentityKey(file), file);
  }
  const timeline = groupTimeline(messages, executions);

  const historyMembers = group ? [...group.members, ...(group.former_members ?? [])] : [];
  const visibleMembers = filterGroupMembers(group?.members ?? [], memberQuery);
  const showSelf = matchesMemberQuery(t('groupChat.you'), memberQuery);
  const memberAvatar = (member: string) => {
    const colleague = historyMembers.find((item) => item.member_name === member && item.kind === 'colleague');
    if (colleague) {
      const portrait = { id: colleague.id, name: colleague.display_name || member,
        category: colleague.colleague_category || 'custom' as const, avatarUrl: colleague.avatar_url,
        isDefault: colleague.is_default };
      const hue = customAvatarHue(portrait);
      return <img src={colleaguePortrait(portrait)} className="group-chat-assignee-avatar" alt=""
        style={hue === null ? undefined : { filter: `hue-rotate(${hue}deg)` }} />;
    }
    return <TeamMemberAvatar member={member} className="group-chat-assignee-avatar" alt="" />;
  };
  const agentCount = group?.members.length ?? 0;

  // 每条带 @ 的用户消息，各自记录尚未回音的被 @ 成员：
  // 消息下方独立挂「弹动三点」占位气泡（文案随成员当前执行阶段实时变化），谁回复谁的占位消失，
  // 多条提问互不顶替。本页面发出的消息立即占位（切换会话保留）；被 @ 成员有未完成执行时也占位，
  // 刷新后据服务端执行恢复；乐观 pending 阶段不弹。
  const modelLocked = groupModelLocked(messages, executions, olderOffset > 0);
  const pendingMentionsByMessage = group
    ? pendingMentionReplies(messages, executions, group.members, sessionSentIds, group.organization_routes, autoReplies)
    : new Map<string, PendingMentionReply[]>();

  return <section className="group-chat-workspace has-conversation" data-testid="group-chat-workspace">
    <div className="group-chat-main" data-testid="group-chat-main">
    <header className="group-chat-header">
      {onBack && <button type="button" className="group-chat-back" onClick={onBack} aria-label={t('groupChat.back')}
        data-testid="group-chat-back"><ChevronLeft size={19} /></button>}
      <h1 data-testid="group-chat-title">{group?.name || t('groupChat.open')}</h1>
      {group && <span className="group-chat-header-counts" data-testid="group-chat-member-count">
        <span title={t('groupChat.humanCount', { count: 1 })} aria-label={t('groupChat.humanCount', { count: 1 })}
          data-testid="group-chat-human-count"><UserRound size={12} aria-hidden />1</span>
        <span title={t('groupChat.agentCount', { count: agentCount })} aria-label={t('groupChat.agentCount', { count: agentCount })}
          data-testid="group-chat-agent-count"><Bot size={12} aria-hidden />{agentCount}</span>
      </span>}
      <div className="group-chat-header-actions">
        {group ? <>
          <button type="button" className="group-chat-icon-button" aria-label={t('groupChat.files')} aria-pressed={!preview && panel === 'files'}
            title={t('groupChat.files')} onClick={() => { setPreview(null); setPanel(panel === 'files' && !preview ? null : 'files'); }}
            data-testid="group-chat-toggle-files"><Folder size={18} /></button>
          {pluginPanels.panels.map((item) => {
            const key: GroupPanel = `plugin:${item.panelId}`;
            return <button type="button" className="group-chat-icon-button" key={item.key} aria-label={item.title}
              aria-pressed={!preview && sidePanel === key} title={item.title}
              onClick={() => { setPreview(null); setPanel(sidePanel === key && !preview ? null : key); }}
              data-testid="group-chat-toggle-plugin" data-variant={item.panelId}>{webUIPluginPanelIcon(item)}</button>;
          })}
          <button type="button" className="group-chat-icon-button" aria-label={t('groupChat.settings')} aria-pressed={!preview && panel === 'members'}
            title={t('groupChat.settings')} onClick={() => { setPreview(null); setPanel(panel === 'members' && !preview ? null : 'members'); }}
            data-testid="group-chat-toggle-members"><Settings size={18} /></button>
        </> : null}
      </div>
    </header>
    {(error || refreshError) && <div className="group-chat-error" role="alert" data-testid="group-chat-error">
      <span>{error || refreshError}</span>
      <button type="button" onClick={() => {
        setError(''); setRefreshError(''); void refresh();
      }} data-testid="group-chat-retry">{t('groupChat.retry')}</button>
    </div>}
    {!connected && <p className="group-chat-notice" role="status" data-testid="group-chat-offline">{t('groupChat.offline')}</p>}
    {loading ? <div className="group-chat-empty" data-testid="group-chat-loading">{t('groupChat.loading')}</div> : group ? <div className="group-chat-body">
      <div className="group-chat-conversation">
        <div className="group-chat-messages" ref={scroll} data-testid="group-chat-messages" onScroll={() => {
          const node = scroll.current;
          if (node) atBottom.current = node.scrollHeight - node.scrollTop - node.clientHeight < 80;
        }}>
          {olderOffset > 0 && <button type="button" className="group-chat-text-button" disabled={loadingOlder}
            onClick={() => void loadOlder()} data-testid="group-chat-load-older">{t('groupChat.older')}</button>}
          {!timeline.length && <div className="group-chat-empty group-chat-start" data-testid="group-chat-empty">
            <span className="group-chat-avatar-stack" data-testid="group-chat-start-avatars">
              {(group.members.length ? group.members.slice(0, 4).map((member) => member.member_name) : ['user'])
                .map((member) => <TeamMemberAvatar key={member} member={member} className="group-chat-stack-avatar" alt="" />)}
            </span>
            <h2>{t('groupChat.start')}</h2><p>{t('groupChat.startHint')}</p>
          </div>}
          {timeline.map((item) => item.execution ? <ExecutionCard key={item.id} execution={item.execution}
            result={executionResult(item.execution, messages)} renderAvatar={memberAvatar}
            onControlTask={(executionId, action) => { void handleControlTask(executionId, action); }}
            pendingControls={pendingControls} /> : item.message && (
            <Fragment key={item.id}>
              <article id={`group-chat-message-${item.id}`} className={`group-chat-message${item.message.sender === 'user' ? ' is-user' : ''}`}
                data-testid="group-chat-message" data-variant={item.id}>
                {item.message.sender !== 'user' && <header data-testid="group-chat-message-header">
                  <TeamMemberAvatar member={item.message.sender} className="group-chat-message-avatar" alt="" />
                  <strong>{item.message.sender_name || item.message.sender}</strong>
                  <time dateTime={new Date(item.at).toISOString()}>{new Date(item.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</time>
                </header>}
                <GroupMessageContent message={item.message} animate={animatedMessages.current.has(item.id)} members={historyMembers} />
                {item.message.pending && <small className="group-chat-muted" data-testid="group-chat-message-pending">
                  {t('groupChat.sending')}
                </small>}
                {(item.message.attachments ?? []).map((file, index) => <Attachment key={index} file={file} onPreview={setPreview} />)}
                {item.message.sender === 'user' && autoReplies[item.id] && <small className="group-chat-muted group-chat-auto-reply"
                  role="status" data-testid="group-chat-auto-reply" data-variant={autoReplies[item.id].status}>
                  {((notice) => t(notice.key, notice.values))(
                    autoReplyNotice(autoReplies[item.id], historyMembers, t('groupChat.autoReply.separator')))}
                </small>}
              </article>
              {(pendingMentionsByMessage.get(item.id) ?? []).map(({ memberName, execution, organization, route }) => {
                const member = group.members.find((item2) => item2.member_name === memberName);
                const phase = mentionExecutionPhase(execution, organization, route);
                const phaseLabel = phase.key === 'executing' && phase.total
                  ? t('groupChat.mentionPhase.executingProgress', { completed: phase.completed ?? 0, total: phase.total })
                  : t(`groupChat.mentionPhase.${phase.key}`);
                return <article key={`mention-pending-${item.id}-${memberName}`}
                  className="group-chat-message group-chat-mention-pending"
                  data-testid="group-chat-mention-pending" data-variant={memberName}>
                  <header data-testid="group-chat-mention-pending-header">
                    <TeamMemberAvatar member={memberName} className="group-chat-message-avatar" alt="" />
                    <strong>{member?.display_name || memberName}</strong>
                  </header>
                  <div className="group-chat-mention-pending__bubble">
                    {route?.status !== 'failed' && <span className="group-chat-mention-pending__dots" aria-hidden="true"><i /><i /><i /></span>}
                    <span className="group-chat-mention-pending__stack">
                      <span>{phaseLabel}</span>
                    </span>
                  </div>
                </article>;
              })}
            </Fragment>
          ))}
        </div>
        <div className="group-chat-composer-area">
          {questions[0] && <div className="interaction-slot" data-testid="group-chat-question">
            <p className="group-chat-question-owner" data-testid="group-chat-question-owner">
              {t('groupChat.questionFrom', { name: group.members.find(
                (member) => member.member_name === questions[0].member_name,
              )?.display_name || questions[0].member_name || group.name })}
            </p>
            {isGroupPermissionQuestion(questions[0])
              ? <AuthorizationPrompt key={questions[0].request_id} pending={questions[0]} onSubmit={answerQuestion} />
              : <InteractionPrompt key={questions[0].request_id} pending={questions[0]} echoAnswer={false} variant="composer"
                onSubmit={answerQuestion} />}
          </div>}
          {!questions[0] && <form className="group-chat-composer" data-testid="group-chat-composer" onSubmit={(event) => { event.preventDefault(); void send(); }}>
            <textarea ref={textarea} value={input} maxLength={20000}
              aria-label={t('groupChat.message')} placeholder={t('groupChat.placeholder')} data-testid="group-chat-input"
              aria-controls={mentionMenu ? 'group-chat-mention-list' : undefined}
              aria-activedescendant={mentionMenu ? `group-chat-mention-${mentionIndex}` : undefined}
              onChange={(event) => {
                const { value, selectionStart, selectionEnd } = event.currentTarget;
                setInput(value);
                setMentionIndex(0);
                setMentionMenu(selectionStart === selectionEnd && value[selectionStart - 1] === '@');
              }}
              onKeyDown={(event) => {
                if (event.nativeEvent.isComposing) return;
                if (mentionMenu) {
                  if (event.key === 'Escape') {
                    event.preventDefault(); setMentionMenu(false); return;
                  }
                  if (group.members.length && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
                    event.preventDefault();
                    const direction = event.key === 'ArrowDown' ? 1 : -1;
                    setMentionIndex((index) => (index + direction + group.members.length) % group.members.length);
                    return;
                  }
                  if (event.key === 'Enter' && !event.shiftKey && group.members[mentionIndex]) {
                    event.preventDefault(); mention(group.members[mentionIndex].member_name); return;
                  }
                }
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && !mentionMenu) {
                  event.preventDefault(); void send();
                }
              }} />
            {mentionMenu && <div ref={mentionOptions} id="group-chat-mention-list" role="listbox"
              aria-label={t('groupChat.mention')} className="group-chat-mention-menu" data-testid="group-chat-mention-menu">
              {!group.members.length && <p>{t('groupChat.noMembers')}</p>}
              {group.members.map((member, index) => <button type="button" key={member.member_name}
                id={`group-chat-mention-${index}`} role="option" aria-selected={index === mentionIndex}
                onMouseEnter={() => setMentionIndex(index)}
                disabled={sending} onClick={() => mention(member.member_name)}
                data-testid="group-chat-mention-option" data-variant={member.member_name}>
                {memberAvatar(member.member_name)}<span>{member.display_name || member.member_name}</span>
                {member.kind === 'colleague' && <small className="group-chat-tag" data-testid="group-chat-colleague-tag">{t('groupChat.colleague')}</small>}
                {member.kind === 'agent_group' && <small className="group-chat-tag is-team">{t('groupChat.team')}</small>}
              </button>)}
            </div>}
            <footer>
              <button ref={mentionToggle} type="button" className="group-chat-icon-button" disabled={sending} onClick={() => {
                setMentionIndex(0); setMentionMenu(!mentionMenu); textarea.current?.focus();
              }}
                aria-label={t('groupChat.mention')} title={t('groupChat.mention')} aria-expanded={mentionMenu}
                data-testid="group-chat-mention"><AtSign size={17} /></button>
              <span className="group-chat-muted" data-testid="group-chat-send-hint">{t('groupChat.sendHint')}</span>
              {modelReady && <ChatModelSelector sessionId={groupId} includeModelGroups={true}
                disabled={sending || !connected} locked={modelLocked} lockedTitle={t('groupChat.modelLocked')}
                testIdPrefix="group-chat-model" />}
              <button type="submit" className="group-chat-send" disabled={!input.trim() || sending || !connected || !modelReady}
                aria-label={t('groupChat.send')} data-testid="group-chat-send"><Send size={16} /></button>
            </footer>
          </form>}
          <p className="group-chat-ai-notice" data-testid="group-chat-ai-notice">{t('groupChat.aiNotice')}</p>
        </div>
      </div>
    </div> : <div className="group-chat-empty" data-testid="group-chat-unavailable">{t('groupChat.unavailable')}</div>}
    </div>
    {group && (preview || sidePanel) && (
      <div
        className="resize-divider resize-divider--workspace touch-none select-none"
        role="separator"
        aria-orientation="vertical"
        onPointerDown={handlePanelResizeStart}
        onPointerMove={handlePanelResizeMove}
        onPointerUp={handlePanelResizeEnd}
        onPointerCancel={handlePanelResizeEnd}
        data-testid="group-chat-resize-divider"
      />
    )}
    {group && preview && <aside className="group-chat-panel is-preview" data-testid="group-chat-panel" data-variant="preview" style={{ width: panelWidth, flexShrink: 0 }}>
      <GroupFilePreviewPanel file={preview} onBack={() => setPreview(null)} />
    </aside>}
    {group && sidePanel && !preview && <aside className={`group-chat-panel${pluginPanel ? ' is-plugin' : ''}`} data-testid="group-chat-panel" data-variant={pluginPanel ? 'plugin' : sidePanel} style={{ width: panelWidth, flexShrink: 0 }}>
      <button type="button" className="group-chat-icon-button group-chat-panel-close" aria-label={t('common.close')}
        onClick={() => setPanel(null)} data-testid="group-chat-panel-close"><X size={18} /></button>
      {pluginPanel ? <>
        <header><h2>{pluginPanel.title}</h2></header>
        <div className="group-chat-plugin-body" data-testid="group-chat-plugin-body">
          {pluginPanels.renderPanel(pluginPanel.key)}
        </div>
      </> : sidePanel === 'files' ? <>
        <header><h2>{t('groupChat.files')}</h2></header>
        <div className="group-chat-file-list" data-testid="group-chat-file-list">
          {!files.size && <p className="group-chat-muted" data-testid="group-chat-no-files">{t('groupChat.noFiles')}</p>}
          {olderOffset > 0 && <button type="button" className="group-chat-text-button" disabled={loadingOlder}
            onClick={() => void loadOlder()} data-testid="group-chat-files-older">{t('groupChat.olderFiles')}</button>}
          {[...files.entries()].map(([id, file]) => <GroupFileRow key={id} file={file} onPreview={setPreview} onQuote={quoteFile}
            onRename={(path, current) => openFileAction('rename', path, current)}
            onDelete={(path, current) => openFileAction('delete', path, current)} />)}
        </div>
      </> : <>
        <div className="group-chat-group-info">
          <span className="group-chat-avatar group-chat-group-avatar"><MessagesSquare size={28} aria-hidden /></span>
          <h3 data-testid="group-chat-info-name">
            <span>{group.name}</span>
            <button type="button" className="group-chat-icon-button" aria-label={t('groupChat.edit')} title={t('groupChat.edit')}
              onClick={() => directory.openEdit(group)} data-testid="group-chat-edit"><PencilLine size={14} /></button>
          </h3>
          {group.description && <p data-testid="group-chat-info-description">{group.description}</p>}
        </div>
        <div className="group-chat-panel-heading"><h3 data-testid="group-chat-members-title">
          {t('groupChat.members')} ({agentCount + 1})
        </h3>
          <span>
            <button type="button" className="group-chat-icon-button" onClick={() => setAddingMembers(true)}
              aria-label={t('groupChat.addMembers')} title={t('groupChat.addMembers')}
              data-testid="group-chat-add-members"><Plus size={18} /></button>
            <button type="button" className="group-chat-icon-button" aria-label={t('groupChat.searchMembers')}
              title={t('groupChat.searchMembers')} aria-pressed={memberSearch} onClick={() => {
                setMemberSearch(!memberSearch); setMemberQuery('');
              }} data-testid="group-chat-search-members"><Search size={16} /></button>
          </span>
        </div>
        {memberSearch && <label className="group-chat-search group-chat-member-search">
          <Search size={14} aria-hidden />
          <input autoFocus value={memberQuery} placeholder={t('groupChat.searchMembers')} aria-label={t('groupChat.searchMembers')}
            onChange={(event) => setMemberQuery(event.target.value)} data-testid="group-chat-member-search-input" />
        </label>}
        <div className="group-chat-member-list" data-testid="group-chat-member-list">
          {showSelf && <div className="group-chat-member-row" data-testid="group-chat-self">
            <TeamMemberAvatar member="user" className="group-chat-member-avatar" alt="" />
            <span>{t('groupChat.you')}</span>
          </div>}
          {visibleMembers.map((member) => {
            const team = member.kind === 'agent_group' ? expertTeams.find((item) =>
              item.id === member.id || item.name === member.id) : undefined;
            const expertNames = team?.members.map((expert) => expert.displayName.trim()
              || expert.agentTemplateId || expert.id) ?? [];
            const description = member.description || team?.description || '';
            const tooltip = expertNames.length ? [
              description,
              `${t('groupChat.teamMembers', { count: expertNames.length })}\n${expertNames.join('\n')}`,
            ].filter(Boolean).join('\n\n') : description || t('groupChat.mention');
            return <div className="group-chat-member-row is-removable" key={member.member_name}
              data-testid="group-chat-member-item" data-variant={member.member_name}>
              <button type="button" className="group-chat-member-main"
                disabled={sending} onClick={() => mention(member.member_name)} title={tooltip}
                data-testid="group-chat-member" data-variant={member.member_name}>
                <TeamMemberAvatar member={member.member_name} className="group-chat-member-avatar" alt="" />
                <span>{member.display_name || member.member_name}</span>
                {member.cli_agent && <small className="group-chat-provider" data-testid="group-chat-member-provider">
                  {member.cli_agent === 'claude' ? 'Claude Code' : 'Codex'}
                </small>}
                {member.kind === 'colleague' && <small className="group-chat-tag" data-testid="group-chat-colleague-tag">{t('groupChat.colleague')}</small>}
                {member.kind === 'agent_group' && <small className="group-chat-tag is-team">{t('groupChat.team')}</small>}
              </button>
              <button type="button" className="group-chat-icon-button group-chat-member-remove"
                disabled={!connected || removeBusy}
                aria-label={t('groupChat.removeMember')} title={t('groupChat.removeMember')}
                onClick={() => { setRemoveError(''); setRemovingMember(member); }}
                data-testid="group-chat-remove-member" data-variant={member.member_name}>
                <UserMinus size={15} />
              </button>
            </div>;
          })}
          {!showSelf && !visibleMembers.length && <p className="group-chat-muted" data-testid="group-chat-no-member-match">
            {t('groupChat.noMemberMatch')}</p>}
        </div>
        {group && <AutoReplySettings group={group} disabled={!connected} onSaved={setGroup} onError={report} />}
        {/* 清空聊天记录 / 删除会话入口暂时不暴露；恢复时把下面的 JSX 注释解开即可。 */}
        {/* <footer className="group-chat-panel-footer">
          <button type="button" className="group-chat-outline-button" disabled={clearing}
            onClick={() => { setError(''); setClearOpen(true); }} data-testid="group-chat-clear-history">
            {t('groupChat.clearHistory')}</button>
          <button type="button" className="group-chat-delete" onClick={() => directory.openDelete(group)}
            data-testid="group-chat-delete">{t('groupChat.deleteConversation')}</button>
        </footer> */}
      </>}
    </aside>}
    {addingMembers && group && <MemberPicker group={group} onClose={() => setAddingMembers(false)} onSaved={(saved) => {
      setAddingMembers(false);
      void useWorkspaceStore.getState().refreshWorkspaceData();
      setGroup(saved);
      void directory.reload();
    }} />}
    <Dialog open={fileAction?.kind === 'rename'} titleId="group-chat-file-rename-title" className="group-chat-small-dialog"
      closeDisabled={fileBusy} onCancel={() => setFileAction(null)}>
      {fileError && <p role="alert" className="group-chat-error" data-testid="group-chat-file-rename-error">{fileError}</p>}
      <form data-testid="group-chat-file-rename-form" onSubmit={(event) => { event.preventDefault(); void submitFileAction(); }}>
        <h2 id="group-chat-file-rename-title">{t('groupChat.renameFile')}</h2>
        <label>{t('groupChat.fileName')}<input value={fileName} maxLength={255} disabled={fileBusy} autoFocus
          onChange={(event) => setFileName(event.target.value)} data-testid="group-chat-file-rename-input" /></label>
        <footer className="group-chat-dialog-footer"><button type="button" className="btn" disabled={fileBusy}
          onClick={() => setFileAction(null)} data-testid="group-chat-file-rename-cancel">{t('common.cancel')}</button>
          <button type="submit" className="btn primary" disabled={fileBusy || !fileName.trim() || /[\\/]/.test(fileName)}
            data-testid="group-chat-file-rename-save">{t('common.save')}</button></footer>
      </form>
    </Dialog>
    <Dialog open={fileAction?.kind === 'delete'} titleId="group-chat-file-delete-title" className="group-chat-small-dialog"
      closeDisabled={fileBusy} onCancel={() => setFileAction(null)}>
      <div data-testid="group-chat-file-delete-dialog"><h2 id="group-chat-file-delete-title">{t('groupChat.deleteFile')}</h2>
        {error && <p role="alert" className="group-chat-error" data-testid="group-chat-file-delete-error">{error}</p>}
        <p className="group-chat-delete-name" data-testid="group-chat-file-delete-name">{fileAction?.name}</p>
        <p data-testid="group-chat-file-delete-warning">{t('groupChat.deleteFileWarning')}</p>
        <footer className="group-chat-dialog-footer"><button type="button" className="btn" disabled={fileBusy}
          onClick={() => setFileAction(null)} data-testid="group-chat-file-delete-cancel">{t('common.cancel')}</button>
          <button type="button" className="btn group-chat-delete" disabled={fileBusy} onClick={() => void submitFileAction()}
            data-testid="group-chat-file-delete-confirm">{t('groupChat.deleteShort')}</button></footer>
      </div>
    </Dialog>
    <Dialog open={removingMember !== null} titleId="group-chat-member-remove-title" className="group-chat-small-dialog"
      closeDisabled={removeBusy} onCancel={() => { setRemoveError(''); setRemovingMember(null); }}>
      <div data-testid="group-chat-member-remove-dialog"><h2 id="group-chat-member-remove-title">{t('groupChat.removeMember')}</h2>
        {removeError && <p role="alert" className="group-chat-error" data-testid="group-chat-member-remove-error">{removeError}</p>}
        <p className="group-chat-delete-name" data-testid="group-chat-member-remove-name">
          {removingMember?.display_name || removingMember?.member_name}
        </p>
        <p data-testid="group-chat-member-remove-warning">
          {t(removingMember && memberHasActiveWork(removingMember.member_name, executions, group?.organization_routes)
            ? 'groupChat.removeMemberActiveWarning'
            : 'groupChat.removeMemberWarning')}
        </p>
        <footer className="group-chat-dialog-footer"><button type="button" className="btn" disabled={removeBusy}
          onClick={() => { setRemoveError(''); setRemovingMember(null); }}
          data-testid="group-chat-member-remove-cancel">{t('common.cancel')}</button>
          <button type="button" className="btn group-chat-delete" disabled={removeBusy}
            onClick={() => void confirmRemoveMember()} data-testid="group-chat-member-remove-confirm">
            {t(removeBusy ? 'groupChat.removingMember' : 'groupChat.removeMemberConfirm')}
          </button></footer>
      </div>
    </Dialog>
    <Dialog open={clearOpen} titleId="group-chat-clear-title" className="group-chat-small-dialog"
      closeDisabled={clearing} onCancel={() => setClearOpen(false)}>
      <div data-testid="group-chat-clear-dialog"><h2 id="group-chat-clear-title">{t('groupChat.clearHistory')}</h2>
        {error && <p role="alert" className="group-chat-error" data-testid="group-chat-clear-error">{error}</p>}
        <p data-testid="group-chat-clear-warning">{t('groupChat.clearHistoryWarning')}</p>
        <footer className="group-chat-dialog-footer"><button type="button" className="btn" disabled={clearing}
          onClick={() => setClearOpen(false)} data-testid="group-chat-clear-cancel">{t('common.cancel')}</button>
          <button type="button" className="btn group-chat-delete" disabled={clearing} onClick={() => void clearHistory()}
            data-testid="group-chat-clear-confirm">{t('groupChat.clearHistoryConfirm')}</button></footer>
      </div>
    </Dialog>
  </section>;
}
