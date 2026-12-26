import { useMemo } from 'react';
import type { Session } from '../../types';
import { WebUIHost } from '../../features/webui/react/WebUIHost';
import { useWebUIExtensionViews } from '../../features/webuiExtensionsV2/WebUIExtensionRoot';
import type { ConversationListItemContext } from '../../features/webuiExtensionsV2/extensionSdkTypes';

interface DecorationProps {
  session: Session;
  processing: boolean;
  position: 'prefix' | 'suffix';
}

export function ConversationDecoration({ session, processing, position }: DecorationProps) {
  const slotId = 'conversation.list.item.' + position;
  const views = useWebUIExtensionViews();
  const { session_id, project_id, type, mode, work_mode, pinned, cron_id } = session;
  const item = useMemo<ConversationListItemContext>(
    () =>
      Object.freeze({
        sessionId: session_id,
        projectId: project_id,
        type: type ?? 'chat',
        mode,
        ...(work_mode ? { workMode: work_mode } : {}),
        pinned: !!pinned,
        scheduled: !!cron_id,
        processing,
      }),
    [session_id, project_id, type, mode, work_mode, pinned, cron_id, processing],
  );
  if (!views.some((view) => view.declaration?.slot === slotId)) return null;
  // A new snapshot retires the previous frames even when the next ready handler draws nothing.
  return (
    <WebUIHost
      key={JSON.stringify(item)}
      slotId={slotId}
      sessionId={session_id}
      workMode={work_mode}
      listItem={item}
      className="conversation-list-item__decoration"
    />
  );
}
