import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { QRCodeSVG } from 'qrcode.react';
import { X } from 'lucide-react';
import { usePersonalContextStore } from '../../stores/personalContextStore';
import bilibiliIcon from '../../assets/pcs-bilibili.svg';

export function BilibiliAuthorization({ isConnected }: { isConnected: boolean }) {
  const { t } = useTranslation();
  const { authByProvider, pendingWrites, authorizeProvider, loadAuthStatus } = usePersonalContextStore();
  const auth = authByProvider.bilibili;
  const [open, setOpen] = useState(false);
  const [error, setError] = useState(false);
  const [showPreparation, setShowPreparation] = useState(false);
  const active = useRef(false);
  const generation = useRef(0);
  const fileInput = useRef<HTMLInputElement>(null);
  const autoScan = useRef(false);
  const preparation = auth?.transcription;
  const coreUpgradeRequired = auth?.error_reason === 'core_upgrade_required';
  const legacyHost = !!auth && !preparation;
  const preparing = ['downloading', 'importing', 'verifying'].includes(preparation?.state || '');
  const canScan = legacyHost || preparation?.state === 'ready' || (!showPreparation && (auth?.state === 'authorized' || !!auth?.connection_exists));
  const busy = !!pendingWrites['auth:bilibili'];

  useEffect(() => () => {
    generation.current += 1;
    if (active.current) {
      void authorizeProvider('bilibili', { cancel: true }).catch(() => {});
    }
  }, [authorizeProvider]);

  useEffect(() => {
    if (!open || !isConnected || (!preparing && auth?.state !== 'authorizing')) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      await loadAuthStatus('bilibili');
      if (!cancelled) timer = setTimeout(() => void poll(), 3000);
    };
    timer = setTimeout(() => void poll(), 1500);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [open, isConnected, auth?.state, preparing, loadAuthStatus]);

  useEffect(() => {
    if (open && active.current && autoScan.current && !coreUpgradeRequired && preparation?.state === 'ready') {
      const current = generation.current;
      autoScan.current = false;
      void authorizeProvider('bilibili', undefined, true).catch(() => { if (active.current && current === generation.current) setError(true); });
    }
  }, [open, preparation?.state, coreUpgradeRequired, authorizeProvider]);

  const close = () => {
    generation.current += 1;
    active.current = false;
    autoScan.current = false;
    setOpen(false);
    setShowPreparation(false);
    // Invalidate the challenge even when its generation request is still in flight.
    void authorizeProvider('bilibili', { cancel: true }).catch(() => {});
  };
  const connect = async () => {
    const current = ++generation.current;
    active.current = true;
    setOpen(true);
    setShowPreparation(false);
    setError(false);
    try {
      await loadAuthStatus('bilibili');
      if (!active.current || current !== generation.current) return;
      const latest = usePersonalContextStore.getState().authByProvider.bilibili;
      if (latest?.error_reason === 'core_upgrade_required') return;
      if ((latest && !latest.transcription) || latest?.state === 'authorized' || latest?.connection_exists || latest?.transcription?.state === 'ready') {
        await authorizeProvider('bilibili', undefined, true);
      }
    }
    catch { if (active.current && current === generation.current) setError(true); }
  };
  const install = async () => {
    const current = generation.current;
    setError(false);
    autoScan.current = auth?.state !== 'authorized' && !auth?.connection_exists;
    try { await authorizeProvider('bilibili', { action: 'install' }); }
    catch { if (active.current && current === generation.current) setError(true); }
  };
  const importModel = async (file?: File) => {
    if (!file) return;
    const current = generation.current;
    const isActive = () => active.current && current === generation.current;
    autoScan.current = auth?.state !== 'authorized' && !auth?.connection_exists;
    setError(false);
    try {
      const result = await authorizeProvider('bilibili', { action: 'import_begin' });
      if (!isActive()) return;
      const importId = result.transcription?.import_id;
      const expectedSize = result.transcription?.total_bytes;
      if (!importId || !Number.isSafeInteger(expectedSize) || file.size !== expectedSize) {
        throw new Error('invalid model');
      }
      for (let offset = 0; offset < file.size && isActive(); offset += 192 * 1024) {
        const bytes = new Uint8Array(await file.slice(offset, offset + 192 * 1024).arrayBuffer());
        let binary = '';
        for (const value of bytes) binary += String.fromCharCode(value);
        await authorizeProvider('bilibili', { action: 'import_chunk', import_id: importId, offset: String(offset), data: btoa(binary) });
      }
      if (isActive()) await authorizeProvider('bilibili', { action: 'import_finish', import_id: importId });
    } catch {
      if (isActive()) {
        autoScan.current = false;
        setError(true);
        void authorizeProvider('bilibili', { action: 'cancel_install' }).catch(() => {});
      }
    }
  };
  const reason = auth?.error_reason;
  const errorKey = reason === 'expired' ? 'expired'
    : reason === 'verification_required' ? 'verificationRequired'
      : reason === 'core_upgrade_required' ? 'coreUpgradeRequired' : 'failed';

  return <>
    <div className="pc-settings__auth-card" data-testid="personal-context-bilibili-connection">
      <div className="pc-settings__auth-icon"><img src={bilibiliIcon} alt="" /></div>
      <span className="pc-settings__auth-name" data-testid="personal-context-bilibili-name">{t('personalContext.provider.bilibili')}</span>
      {auth?.state === 'authorized' && <span className="pc-settings__auth-hint" data-testid="personal-context-bilibili-account">{auth.account || t('personalContext.bilibili.connected')}</span>}
      {auth?.state === 'authorized' && preparation && preparation.state !== 'ready' && <button type="button"
        className="pc-settings__auth-action" disabled={!isConnected || busy} data-testid="personal-context-bilibili-prepare"
        onClick={() => { generation.current += 1; active.current = true; setShowPreparation(true); setOpen(true); setError(false); }}>
        {t('personalContext.bilibili.prepareLocal')}</button>}
      <button type="button" className="pc-settings__auth-action" disabled={!isConnected || busy}
        data-testid="personal-context-bilibili-connect" onClick={() => void connect()}>
        {t(auth?.state === 'authorized' ? 'personalContext.authorization.reauthorize' : 'personalContext.authorization.authorize')}
      </button>
    </div>
    {open && <div className="pc-settings__modal-overlay" onClick={(event) => { if (event.target === event.currentTarget) close(); }}>
      <div className="pc-settings__modal pc-settings__bilibili-modal" role="dialog" aria-modal="true"
        aria-labelledby="personal-context-bilibili-title" data-testid="personal-context-bilibili-dialog"
        onKeyDown={(event) => { if (event.key === 'Escape') close(); }}>
        <div className="pc-settings__modal-head">
          <h3 className="pc-settings__modal-title" id="personal-context-bilibili-title" data-testid="personal-context-bilibili-title">{t(canScan ? 'personalContext.bilibili.scanTitle' : 'personalContext.bilibili.prepareTitle')}</h3>
          <button type="button" className="pc-settings__modal-close" onClick={close} aria-label={t('personalContext.bilibili.close')}
            data-testid="personal-context-bilibili-close" autoFocus><X size={18} /></button>
        </div>
        {coreUpgradeRequired ? <p role="alert" data-testid="personal-context-bilibili-state">{t('personalContext.bilibili.coreUpgradeRequired')}</p> : !canScan && <div data-testid="personal-context-bilibili-preparation">
          <p data-testid="personal-context-bilibili-prepare-hint">{t('personalContext.bilibili.prepareHint')}</p>
          {preparing ? <>
            <p role="status" data-testid="personal-context-bilibili-download-state">{t(preparation?.state === 'verifying' ? 'personalContext.bilibili.verifying' : 'personalContext.bilibili.downloading')}</p>
            <progress data-testid="personal-context-bilibili-progress" aria-label={t('personalContext.bilibili.downloadProgress')}
              max={preparation?.total_bytes || 1} value={preparation?.downloaded_bytes || 0} />
            {!!preparation?.total_bytes && <p data-testid="personal-context-bilibili-download-size">{t('personalContext.bilibili.downloadSize', {
              downloaded: ((preparation?.downloaded_bytes || 0) / 1000000).toFixed(1), total: (preparation.total_bytes / 1000000).toFixed(1),
            })}</p>}
            <button type="button" className="pc-settings__auth-action" data-testid="personal-context-bilibili-download-cancel"
              onClick={() => { autoScan.current = false; void authorizeProvider('bilibili', { action: 'cancel_install' }).catch(() => setError(true)); }}>
              {t('personalContext.bilibili.cancelDownload')}</button>
          </> : <>
            {(error || preparation?.state === 'failed' || preparation?.state === 'unavailable') && <p role="alert" data-testid="personal-context-bilibili-download-error">{t('personalContext.bilibili.downloadFailed')}</p>}
            <div className="pc-settings__modal-actions" data-testid="personal-context-bilibili-download-actions">
              <button type="button" className="pc-settings__auth-action" disabled={busy || !isConnected}
                data-testid="personal-context-bilibili-import" onClick={() => fileInput.current?.click()}>{t('personalContext.bilibili.importModel')}</button>
              <button type="button" className="pc-settings__auth-action" disabled={busy || !isConnected}
                data-testid="personal-context-bilibili-download" onClick={() => void install()}>{t('personalContext.bilibili.downloadContinue')}</button>
            </div>
          </>}
          <input ref={fileInput} type="file" accept=".bin" hidden data-testid="personal-context-bilibili-model-file"
            aria-label={t('personalContext.bilibili.importModel')} onChange={(event) => { void importModel(event.target.files?.[0]); event.target.value = ''; }} />
        </div>}
        {!coreUpgradeRequired && canScan && auth?.state === 'authorizing' && auth.verification_url && <>
          <div className="pc-settings__bilibili-qr" data-testid="personal-context-bilibili-qr"><QRCodeSVG value={auth.verification_url} size={176} /></div>
          <p data-testid="personal-context-bilibili-scan-hint">{t('personalContext.bilibili.scanHint')}</p>
        </>}
        {!coreUpgradeRequired && canScan && (auth?.state === 'authorized' ? <p role="status" data-testid="personal-context-bilibili-state">{t('personalContext.bilibili.connected')}</p>
          : (error || auth?.state === 'authorization_failed') ? <p role="alert" data-testid="personal-context-bilibili-state">{t(`personalContext.bilibili.${errorKey}`)}</p>
            : busy ? <p role="status" data-testid="personal-context-bilibili-state">{t('personalContext.authorization.authorizing')}</p> : null)}
        {!coreUpgradeRequired && canScan && (error || auth?.state === 'authorization_failed') && <button type="button" disabled={busy || !isConnected}
          className="pc-settings__auth-action" data-testid="personal-context-bilibili-retry" onClick={() => void connect()}>{t('personalContext.bilibili.retry')}</button>}
        <p className="pc-settings__field-hint" data-testid="personal-context-bilibili-connection-hint">{t('personalContext.bilibili.connectionHint')}</p>
      </div>
    </div>}
  </>;
}
