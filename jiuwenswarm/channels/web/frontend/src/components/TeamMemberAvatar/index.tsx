import { useOrganizationConversationKey } from '../../features/teamOrganization/conversation';
import clsx from 'clsx';
import { createContext, useContext, useMemo, useState } from 'react';
import { parseConversationKey, useChatStore } from '../../stores/chatStore';
import { useTeamSelectorStore } from '../../stores/teamSelectorStore';
import { useSessionStore } from '../../stores/sessionStore';
import { useAgentGroupVisualIdentity } from '../../features/agentManagement/useAgentGroupAvatars';
import { resolveAgentGroupMember } from '../../utils/agentGroupAvatars';
import {
  avatarForState,
  isTeamLeaderMember,
  memberAvatarProfile,
  resolveTeamMemberAvatar,
  type TeamMemberIdentity,
} from '../../utils/teamMemberAvatar';
import { useAppearancePart } from '../../features/webui/react/appearanceBrand';
import type { TeamAvatarState, WebUIReplyAvatar } from '../../features/webui/appearance/appearance';
import { getMemberStatusKey } from '../teamArea/shared';

export type ReplyState = Exclude<keyof WebUIReplyAvatar, 'default'>;
export const TimelineAvatar = createContext<{ team: boolean; state: ReplyState; conversationId: string } | null>(null);

interface TeamMemberAvatarProps {
  memberId?: string | null;
  avatarRole?: 'team' | 'subagent' | 'host';
  avatarState?: TeamAvatarState;
  conversationId?: string;
  member?: string;
  className?: string;
  imageClassName?: string;
  alt?: string;
  avatarUrl?: string;
  originalFace?: JSX.Element;
  /**
   * 显式指定成员身份，覆盖名册查询。给"上下文本身已经确定了身份、但成员未必在
   * 名册里"的场景用（如人类成员邀请卡——邀请指令只对 human_agent 存在），
   * 免得受名册到达时序影响。
   */
  identity?: TeamMemberIdentity;
}

/**
 * 从当前会话的成员名册里取该成员的身份（人类 / 外部 CLI / 专家团成员）。
 *
 * 调用方手上只有 member_id，身份信息在名册里；在组件里订阅而不是让工具函数直接
 * 读 store，是为了名册更新时头像能跟着重渲染——成员刚建出来时 cli_agent 可能还没到。
 */
function useRosterMember(member?: string, conversationId?: string) {
  const activeSessionId = useOrganizationConversationKey(useChatStore((s) => s.activeSessionId));
  const teamMembers = useSessionStore((s) => s.runtimes[conversationId ?? activeSessionId ?? '']?.teamMembers);
  const departedMembers = useSessionStore(
    (s) => s.runtimes[conversationId ?? activeSessionId ?? '']?.teamDepartedMembers,
  );
  return useMemo(() => {
    const id = member?.trim();
    if (!id) return undefined;
    // 离队成员做过的任务卡片仍要显示它的头像身份（CLI 品牌脸 / 专家等）。
    return teamMembers?.find((item) => item.member_id === id) ?? departedMembers?.find((item) => item.member_id === id);
  }, [member, teamMembers, departedMembers]);
}

/**
 * 会话绑定了专家团时，判断这个成员是否来自该包：专家节点按 agent_template，
 * 预定义成员按 member_id。是包成员 → 带 ★ 的插画外观。
 */
function useIsAgentGroupMember(
  member: string | undefined,
  identity: TeamMemberIdentity | undefined,
  conversationId?: string,
): boolean {
  const activeSessionId = useOrganizationConversationKey(useChatStore((s) => s.activeSessionId));
  const groupId = useSessionStore(
    (s) => s.runtimes[conversationId ?? activeSessionId ?? '']?.agentGroupBinding ?? null,
  );
  const group = useAgentGroupVisualIdentity(groupId);
  return resolveAgentGroupMember(group, { agentTemplate: identity?.agentTemplate, memberId: member?.trim() });
}

// Some reply rows carry only the leader role. Resolve its actual ID from the same team's data.
export function TeamLeaderAvatar(props: Omit<TeamMemberAvatarProps, 'member' | 'memberId'>): JSX.Element {
  const activeKey = useOrganizationConversationKey(useChatStore((s) => s.activeSessionId));
  const timeline = useContext(TimelineAvatar);
  const key = props.conversationId ?? timeline?.conversationId ?? activeKey;
  const { sessionId, teamId } = parseConversationKey(key);
  const leaderId = useTeamSelectorStore(
    (s) => s.runtimes[sessionId]?.teams.find((team) => (teamId ? team.team_id === teamId : team.is_owner))?.leader_id,
  );
  const rosterId = useSessionStore((s) => {
    const members = s.runtimes[key]?.teamMembers;
    return (members?.find((m) => m.role === 'leader') ?? members?.find((m) => isTeamLeaderMember(m.member_id)))
      ?.member_id;
  });
  return (
    <TeamMemberAvatar {...props} conversationId={key} member="team_leader" memberId={leaderId ?? rosterId ?? null} />
  );
}

export function TeamMemberAvatar({
  member,
  className,
  imageClassName,
  alt,
  avatarUrl,
  memberId: declaredId = member,
  originalFace,
  avatarRole = 'team',
  avatarState,
  conversationId: explicitConversation,
  identity,
}: TeamMemberAvatarProps): JSX.Element {
  const [failedAvatarUrl, setFailedAvatarUrl] = useState<string>();
  const timeline = useContext(TimelineAvatar);
  const conversationId = explicitConversation ?? timeline?.conversationId;
  const memberId = declaredId ?? undefined;
  const known = useRosterMember(memberId, conversationId);
  const effectiveIdentity =
    identity ??
    (known && {
      role: known.role,
      mode: known.mode,
      cliAgent: known.cli_agent,
      agentTemplate: known.agent_template,
    });
  const packageMember = useIsAgentGroupMember(memberId, effectiveIdentity, conversationId);
  const avatar = resolveTeamMemberAvatar(
    member,
    packageMember ? { ...effectiveIdentity, packageMember: true } : effectiveIdentity,
  );
  const members = useAppearancePart('teamMemberAvatars');
  const subagent = useAppearancePart('subagentAvatar');
  const reply = useAppearancePart('replyAvatar');
  const memberStatus = known && getMemberStatusKey(known);
  const rosterState =
    memberStatus === 'running' ||
    memberStatus === 'error' ||
    memberStatus === 'restarting' ||
    memberStatus === 'dormant' ||
    memberStatus === 'shutdown'
      ? memberStatus
      : 'default';
  const kind = known?.role === 'leader' || effectiveIdentity?.role === 'leader' ? 'leader' : avatar.kind;
  const [failedTheme, setFailedTheme] = useState<string>();
  let themed: string | undefined;
  if (avatarRole === 'subagent') {
    themed = avatarForState(subagent, avatarState ?? 'default');
  } else if (avatarRole === 'team') {
    if (timeline && !timeline.team) {
      if (kind === 'leader' && !originalFace) themed = reply?.[timeline.state] ?? reply?.default;
    } else {
      const profile = memberAvatarProfile(members, memberId, kind);
      const state =
        kind === 'leader' && timeline
          ? timeline.state === 'generating'
            ? 'running'
            : timeline.state
          : (avatarState ?? rosterState);
      themed = avatarForState(profile, state);
    }
  }
  const themedSrc = themed === failedTheme ? undefined : themed;
  const defaultImageRadius = avatar.kind === 'user' ? 'rounded-xl' : 'rounded-2xl';
  const label = alt ?? `${member || 'Unknown'} avatar`;
  const customAvatar = avatarUrl && avatarUrl !== failedAvatarUrl ? avatarUrl : undefined;

  if (!themedSrc && originalFace) return originalFace;

  const face = (
    <div
      className={clsx(
        className ? null : 'h-8 w-8',
        'relative shrink-0 overflow-hidden rounded-xl bg-transparent',
        className
      )}
      style={
        !customAvatar && !themedSrc && avatar.backgroundColor ? { backgroundColor: avatar.backgroundColor } : undefined
      }
      data-avatar-kind={avatar.kind}
    >
      <img
        src={themedSrc ?? customAvatar ?? avatar.src}
        alt={label}
        onError={
          themedSrc
            ? () => setFailedTheme(themedSrc)
            : customAvatar
              ? () => setFailedAvatarUrl(customAvatar)
              : undefined
        }
        data-testid="team-member-avatar-image"
        data-reply-state={themedSrc && timeline && !timeline.team && avatarRole === 'team' ? timeline.state : undefined}
        className={clsx(
          'h-full w-full object-cover',
          defaultImageRadius,
          // 品牌图标是方形 logo，铺满会裁掉边角，缩进留白后按原比例居中。
          !themedSrc && avatar.kind === 'cli' && 'scale-[0.72] object-contain',
          imageClassName
        )}
      />
    </div>
  );

  if (avatar.badge !== 'expert') return face;
  // 角标挂在裁切圆的外层：圆形容器 overflow-hidden 会把贴角的角标切掉大半。
  return (
    <span className="relative inline-flex shrink-0" data-testid="team-member-avatar-expert">
      {face}
      <span
        aria-hidden="true"
        data-testid="team-member-avatar-expert-badge"
        className="pointer-events-none absolute -bottom-0.5 -right-0.5 flex h-[11px] w-[11px] items-center justify-center rounded-full bg-warn text-[7px] leading-none text-text-inverse ring-1 ring-card"
      >
        ★
      </span>
    </span>
  );
}
