import { useLayoutEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Button } from '../../components/ui/Button/Button';
import { reportPainted } from '../webui/splash/launch';

export type EntryIssue = 'entryCleared' | 'entryTimeout' | 'entryUnavailable';

export function EntryRecovery({ issue }: { issue: EntryIssue }) {
  const { t } = useTranslation();
  useLayoutEffect(reportPainted, []);
  return (
    <main className="web-extensions-recovery" data-testid="web-extensions-recovery" data-variant={issue}>
      <p data-testid="web-extensions-recovery-message">{t('webuiExtensions.' + issue)}</p>
      <Button data-testid="web-extensions-retry-entry" onClick={() => window.location.reload()}>
        {t('webuiExtensions.retry')}
      </Button>
    </main>
  );
}
