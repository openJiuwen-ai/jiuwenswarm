import { WebUIHost, type WebUIStyleOverrides } from '../../features/webui';

const pluginHeaderActionStyles: WebUIStyleOverrides = {
  Button: { className: 'chat-panel-header__plugin-action shrink-0' },
  Box: { unstyled: true, className: 'flex min-w-0 items-center gap-2' },
};

export function ConversationHeaderPluginActions({ sessionId }: { sessionId: string | null }) {
  return (
    <WebUIHost
      slotId="conversation.header.actions"
      sessionId={sessionId}
      layout="row"
      className="chat-panel-header__plugin-actions"
      instanceClassName="flex min-w-0 items-center gap-2"
      styles={pluginHeaderActionStyles}
    />
  );
}
