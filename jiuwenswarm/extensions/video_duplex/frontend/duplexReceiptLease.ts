import { DuplexFailureState, type DuplexFailure } from './duplexFailure';

/** Report each failed lease episode once; recovery permits a later episode to be reported. */
export function startDuplexReceiptLease(
  request: (action: 'start' | 'renew' | 'stop') => Promise<unknown>,
  onFailure: (failure: DuplexFailure) => void,
  timers: Pick<typeof globalThis, 'setInterval' | 'clearInterval'> = globalThis,
): () => void {
  const state = new DuplexFailureState(undefined,onFailure);
  let stopped = false;
  let pending = false;
  let failed = false;
  const run = async (action: 'start' | 'renew') => {
    if (stopped || pending) return;
    pending = true;
    state.transition('receipt', action === 'start' ? 'subscribing' : 'renewing');
    try {
      await request(action);
      if (stopped) return;
      failed = false;
      state.transition('receipt', 'ready');
    } catch (error) {
      if (stopped) return;
      if (!failed) onFailure(state.failure('receipt', action === 'start' ? 'subscribe' : 'renew', error, 'unconfirmed'));
      else state.transition('receipt','unconfirmed');
      failed = true;
    } finally {
      pending = false;
    }
  };
  void run('start');
  const timer = timers.setInterval(() => { void run('renew'); }, 20_000);
  return () => {
    stopped = true;
    state.transition('receipt','stopped');
    timers.clearInterval(timer);
    // Cleanup is best effort; a failed stop cannot affect an already closed UI.
    void request('stop').catch(() => undefined);
  };
}
