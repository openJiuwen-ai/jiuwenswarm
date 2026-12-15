import { Laptop } from 'lucide-react';
import type { Locale, SourceAppearance } from './extensionSdkTypes';

const localLabel = { zh: '本地会话', en: 'Local conversation' };

export function ConversationSourceIcon({ appearance, locale }: { appearance?: SourceAppearance; locale: Locale }) {
  const label = (appearance?.label ?? localLabel)[locale];
  return (
    <span
      className="web-extensions-conversation-source inline-flex size-[15px] shrink-0"
      role="img"
      aria-label={label}
      title={label}
      data-testid="web-extensions-conversation-source"
    >
      {appearance ? (
        <img className="size-full object-contain" src={appearance.icon} alt="" width="15" height="15" />
      ) : (
        <Laptop size={15} aria-hidden />
      )}
    </span>
  );
}
