import { useLayoutEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AudioLines, LoaderCircle, Square } from 'lucide-react';
import { useAdaptiveTooltip } from '../../hooks/useAdaptiveTooltip';
import type { JiuwenDiveBridge } from '../../types/electron';
import { JiuwenDiveSession, type JiuwenDiveStatus } from './session';
import './JiuwenDiveButton.css';

interface Props {
  bridge: JiuwenDiveBridge;
  configured: boolean;
  onActive: (active: boolean) => void;
  onError: (message: string) => void;
}

type Activity = { phase: JiuwenDiveStatus | 'stopping'; command?: string };

export function JiuwenDiveButton({ bridge, configured, onActive, onError }: Props) {
  const { t } = useTranslation();
  const { tooltip, handlers } = useAdaptiveTooltip();
  const session = useRef<JiuwenDiveSession | null>(null);
  const [activity, setActivity] = useState<Activity | null>(null);
  const active = activity !== null;
  const label = active ? t('chat.jiuwendive.stop') : t('chat.jiuwendive.open');

  useLayoutEffect(() => {
    const stop = () => void session.current?.stop();
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.isComposing) stop();
    };
    // On macOS simply bringing the target application to the front can occlude
    // the entire composer. Electron handles actual hide and minimize events.
    window.addEventListener('keydown', escape, true);
    window.addEventListener('pagehide', stop);
    return () => {
      window.removeEventListener('keydown', escape, true);
      window.removeEventListener('pagehide', stop);
      if (session.current) {
        stop();
        session.current = null;
        onActive(false);
      }
    };
  }, [onActive, bridge]);

  useLayoutEffect(() => {
    if (!configured) void session.current?.stop('setup');
  }, [configured]);

  function toggle() {
    if (session.current) {
      setActivity({ phase: 'stopping' });
      void session.current.stop();
      return;
    }
    if (!configured) return onError(t('chat.jiuwendive.errors.setup'));
    const current = new JiuwenDiveSession(
      bridge,
      (phase, command) => {
        setActivity({ phase, command });
        bridge.status?.(current.id, phase, command);
      },
      error => {
        if (session.current !== current) return;
        session.current = null;
        setActivity(null);
        onActive(false);
        if (error) onError(t(`chat.jiuwendive.errors.${error}`));
      },
    );
    session.current = current;
    onActive(true);
    setActivity({ phase: 'starting' });
    void current.start();
  }

  const busy = activity && ['starting', 'transcribing', 'stopping'].includes(activity.phase);
  const status = activity ? t(`chat.jiuwendive.${activity.phase}`, { command: activity.command }) : '';
  return (
    <>
      {activity && (
        <span className="jiuwendive-status" role="status" data-testid="chat-panel-jiuwendive-status">
          {busy ? <LoaderCircle size={14} className="chat-input-btn-icon--spin" aria-hidden /> :
            <AudioLines size={14} aria-hidden />}
          <span title={status}>{status}</span>
        </span>
      )}
      <button
        type="button"
        className={active ? 'chat-input-btn chat-input-btn--recording' : 'chat-input-btn jiuwendive-open'}
        aria-label={label}
        aria-pressed={active}
        data-tooltip={label}
        data-testid="chat-panel-input-jiuwendive"
        {...handlers}
        onClick={toggle}
      >
        {active
          ? <Square className="chat-input-btn-icon" fill="currentColor" aria-hidden />
          : (
            <svg className="chat-input-btn-icon" viewBox="0 0 24 24" fill="currentColor" aria-hidden>
              <path fillRule="evenodd" d="M5.1 3.8a6.6 6.6 0 0 1 9.5-1.1 6.6 6.6 0 0 1 6.2 8.4 6.6 6.6 0 0 1-5.6 9.7A6.6 6.6 0 0 1 5 18.6a6.6 6.6 0 0 1-2.3-9.3 6.6 6.6 0 0 1 2.4-5.5Zm4.1 5.4v5.6c0 1.2 1.2 1.9 2.2 1.3l5-2.8c1-.6 1-2 0-2.6l-5-2.8c-1-.6-2.2.1-2.2 1.3Z" />
            </svg>
          )}
      </button>
      {tooltip}
    </>
  );
}
