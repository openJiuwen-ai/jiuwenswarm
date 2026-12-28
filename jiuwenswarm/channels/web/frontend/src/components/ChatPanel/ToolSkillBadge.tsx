import { useTranslation } from 'react-i18next';
import { Tag } from '../ui/Tag/Tag';

export function ToolSkillBadge({ name }: { name: string }) {
  const { t } = useTranslation();
  return (
    <Tag variant="info" className="tool-tree__source-skill" title={name} data-testid="chat-panel-tool-source-skill">
      <span className="truncate">{t('chatUi.toolResult.skillBadge', { name })}</span>
    </Tag>
  );
}
