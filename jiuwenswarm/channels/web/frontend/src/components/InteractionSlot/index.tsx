/**
 * InteractionSlot — 输入框正上方的交互吸附槽
 *
 * 读取当前会话 pendingQuestion，按 source 分流：
 *  - authorization → AuthorizationPrompt（授权条）
 *  - A4P authorization → A4PAuthorizationCard（意图令牌授权卡）
 *  - interaction   → InteractionPrompt（交互卡）
 *  - experience    → InteractionPrompt（复用交互卡外观，使用技能包直接操作）
 *  - legacy/none   → 不渲染（演进/计划审批仍由消息流内的 InlineQuestionCard 处理）
 *
 * 不参与消息滚动，紧贴输入框顶部。
 */

import { useChatStore, useSessionStore } from '../../stores';
import { useOrganizationConversationKey, useQuestionConversation } from '../../features/teamOrganization/conversation';
import { A4PAuthorizationCard } from '../../features/A4PAuthorizationModal';
import type { UserAnswer } from '../../types';
import { AuthorizationPrompt } from './AuthorizationPrompt';
import { InteractionPrompt } from './InteractionPrompt';
import { classifyPrompt } from './promptRouting';
import './InteractionSlot.css';

interface InteractionSlotProps {
  onSubmit: (requestId: string, answers: UserAnswer[], source?: string) => Promise<boolean>;
}

export function InteractionSlot({ onSubmit }: InteractionSlotProps) {
  const activeSessionId = useChatStore((s) => s.activeSessionId);
  const selected = useOrganizationConversationKey(activeSessionId);
  const { key: conversationId, pending, origin } = useQuestionConversation(activeSessionId, selected);
  const pendingA4P = useChatStore(
    (s) => s.runtimes[activeSessionId ?? '']?.pendingA4PAuthorization ?? null,
  );
  // Team-mode ask_user keeps the legacy in-stream card anchors on the prompt so
  // existing team automation can drive the same interaction surface the agent
  // channel exposes through InlineQuestionCard.
  const isTeamMode = useSessionStore(
    (s) => (s.runtimes[activeSessionId ?? '']?.mode ?? 'agent') === 'team',
  );

  if (pendingA4P) {
    return (
      <div
        className="interaction-slot interaction-slot--attached"
        data-testid="interaction-slot-root"
        data-variant="a4p-authorization"
      >
        <A4PAuthorizationCard />
      </div>
    );
  }

  const kind = classifyPrompt(pending);
  if (!pending || kind === 'none' || kind === 'legacy') {
    // Keep the recovery probe mounted even without a visible card so a fresh
    // connection can recover a pending A4P request from the backend.
    return <A4PAuthorizationCard />;
  }

  // 授权条：页签式吸附输入框顶部；交互卡：独立浮卡。
  const isAuth = kind === 'authorization';
  const variant = isAuth ? 'auth' : kind;
  return (
    <>
      <A4PAuthorizationCard />
      <div
        className={`interaction-slot${isAuth ? ' interaction-slot--attached' : ''}`}
        data-testid="interaction-slot-root"
        data-variant={variant}
      >
        {isAuth ? (
          <AuthorizationPrompt pending={pending} onSubmit={onSubmit} />
        ) : (
          <InteractionPrompt
            key={`${conversationId}:${pending.request_id}`}
            conversationId={conversationId}
            teamLabel={origin?.display_name || origin?.team_name || origin?.team_id}
            pending={pending}
            onSubmit={onSubmit}
            legacyCardAnchors={isTeamMode}
          />
        )}
      </div>
    </>
  );
}
