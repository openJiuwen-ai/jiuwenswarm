import { useEffect, useRef, useState } from 'react';
import { AppWindow } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { webRequest } from '../../services/webClient';
import type { AppMarketPreview } from '../../stores/sessionStore';
import { Button } from '../ui/Button/Button';
import { toast } from '../ui/Toast/toastStore';
import { appMarketStartTimeoutMs, openAppMarketView, type InstanceInfo } from './appMarketViews';
import './AppMarketPanel.css';

type EditorApp = {
  app_id: string;
  name: string;
  startup_timeout_seconds?: number;
};

export function AppMarketEditorAction({ sessionId, onOpen }: {
  sessionId: string;
  onOpen: (preview: AppMarketPreview) => void;
}) {
  const { t } = useTranslation();
  const [app, setApp] = useState<EditorApp | null>(null);
  const [loading, setLoading] = useState(false);
  const active = useRef(false);
  useEffect(() => {
    active.current = true;
    let current = true;
    void webRequest<{ app: EditorApp | null }>('app_market.editor_app', { editor_session_id: sessionId }).then(({ app }) => {
      if (current) setApp(app);
    }).catch(() => undefined);
    return () => { current = false; active.current = false; };
  }, [sessionId]);

  if (!app) return null;
  return <div className="flex min-w-0 flex-wrap items-center gap-2" data-testid="app-market-editor-actions">
    <Button variant="quiet" size="sm" icon={<AppWindow size={16} aria-hidden="true" />}
    className="app-market-editor-open-preview"
    data-testid="app-market-editor-open-preview" disabled={loading}
    title={t('appMarket.openPreview')} onClick={() => {
      if (loading) return;
      setLoading(true);
      void (async () => {
        const { instances } = await webRequest<{ instances: InstanceInfo[] }>('app_market.instances');
        let instance = instances.find(item => item.app_id === app.app_id && item.state === 'running');
        if (!instance) {
          const options = { timeoutMs: appMarketStartTimeoutMs(app.startup_timeout_seconds) };
          try {
            instance = await webRequest<InstanceInfo>('app_market.start', { app_id: app.app_id }, options);
          } catch (error) {
            const code = (error as { code?: string }).code;
            const sha = (error as { payload?: { artifact_sha256?: string } }).payload?.artifact_sha256;
            if (code !== 'app_run_consent_required' || !sha) throw error;
            if (!window.confirm(t('appMarket.runConsentConfirm', { name: app.name }))) {
              throw new Error(t('appMarket.runConsentDeclined'));
            }
            instance = await webRequest<InstanceInfo>(
              'app_market.start',
              { app_id: app.app_id, run_consent: { artifact_sha256: sha } },
              options,
            );
          }
        }
        if (!active.current) return;
        if (instance.state !== 'running' || !await openAppMarketView(instance, app.name, true)) throw new Error('Preview unavailable');
        if (active.current) onOpen({ appId: app.app_id, name: app.name, instanceId: instance.instance_id });
      })().catch(error => {
        const key = error?.code === 'app_env_check_required' ? 'appMarket.envCheckRequired' : 'appMarket.openFailed';
        if (active.current) toast.open({ content: t(key), variant: 'error' });
      }).finally(() => { if (active.current) setLoading(false); });
    }}>{t('appMarket.openPreview')}</Button>
  </div>;
}
