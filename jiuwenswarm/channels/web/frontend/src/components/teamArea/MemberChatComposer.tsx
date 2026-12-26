// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useState, type KeyboardEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { ArrowUp } from 'lucide-react';

/**
 * 成员对话模式底部的输入栏。
 *
 * 只负责收集文本；发出去的消息等同于在团队里 @ 该成员（见 buildMemberMentionQuery），
 * 由调用方经主会话的发送通道投递。发送失败时保留草稿。
 */
export function MemberChatComposer({
  memberName,
  disabled = false,
  disabledReason,
  onSend,
}: {
  memberName: string;
  disabled?: boolean;
  disabledReason?: string;
  onSend: (text: string) => Promise<boolean>;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  const canSend = !disabled && !sending && draft.trim().length > 0;

  const submit = async () => {
    if (!canSend) return;
    const text = draft;
    setSending(true);
    try {
      const sent = await onSend(text);
      if (sent) setDraft('');
    } finally {
      setSending(false);
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // 输入法组字期间的回车用于上屏，不触发发送。
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    void submit();
  };

  return (
    <div className="px-6 pb-4 pt-3" data-testid="team-area-member-chat-composer">
      <div className="flex items-end gap-2 rounded-xl border border-border bg-card px-3 py-2 shadow-sm focus-within:border-[var(--color-accent,#3b82f6)]">
        <textarea
          value={draft}
          rows={1}
          disabled={disabled}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={handleKeyDown}
          placeholder={disabled && disabledReason ? disabledReason : t('team.memberChat.placeholder', { member: memberName })}
          className="max-h-40 min-h-[36px] flex-1 resize-none bg-transparent py-1.5 text-sm leading-6 text-text outline-none placeholder:text-text-muted disabled:cursor-not-allowed"
          data-testid="team-area-member-chat-input"
        />
        <button
          type="button"
          onClick={() => void submit()}
          disabled={!canSend}
          aria-label={t('team.memberChat.send')}
          title={t('team.memberChat.send')}
          className="mb-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-text text-card transition-opacity disabled:cursor-not-allowed disabled:opacity-30"
          data-testid="team-area-member-chat-send"
        >
          <ArrowUp size={16} />
        </button>
      </div>
      <div className="mt-1.5 px-1 text-xs text-text-muted" data-testid="team-area-member-chat-hint">
        {t('team.memberChat.hint', { member: memberName })}
      </div>
    </div>
  );
}
