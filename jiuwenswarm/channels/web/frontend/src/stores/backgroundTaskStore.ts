import { create } from 'zustand';
import { webClient, webRequest } from '../services/webClient';
import { toast } from '../components/ui/Toast/toastStore';
import i18n from '../i18n';

type Identity = { session_id: string; agent_id: string; run_generation: number };
type Candidate = {
  turn_id: string;
  tool_call_id: string;
  tool_name: string;
  elapsed_ms?: number;
  background_hint_after_ms?: number | null;
};
const taskStatuses = ['running', 'completed', 'failed', 'timed_out', 'cancelled'] as const;
type Task = {
  task_id: string;
  tool_name: string;
  label: string;
  command: string | null;
  status: (typeof taskStatuses)[number];
  started_at: number | null;
  finished_at: number | null;
  elapsed_ms: number;
  exit_code: number | null;
  error: string | null;
  output_excerpt: string | null;
  truncated: boolean;
};
export type BackgroundTask = Task & { observedAt: number };
type Snapshot = Identity & { tasks: Task[]; candidates?: Candidate[] };
type Operation = 'cancel' | 'remove' | 'move_to_background';
type State = Identity & {
  tasks: BackgroundTask[];
  candidates: (Candidate & { observedAt: number })[];
  pending: string[];
  refreshTasks: () => Promise<void>;
  control: (operation: Operation, taskId?: string) => Promise<void>;
};

const empty: State = {
  session_id: '', agent_id: '', run_generation: 0,
  tasks: [], candidates: [], pending: [], refreshTasks: async () => {}, control: async () => {},
};
export const useBackgroundTaskStore = create<State>(() => empty);
const { getState, setState } = useBackgroundTaskStore;

// Each connection owns its requests, even when reconnecting to the same session.
export function bindBackgroundTasks(sessionId: string) {
  let closed = false;
  let reading: Promise<void> | undefined;
  let readAgain = false;
  let failed = false;

  function replaceSnapshot(snapshot: Snapshot) {
    const current = getState();
    if (snapshot.session_id !== sessionId || !Number.isSafeInteger(snapshot.run_generation)) return;
    if (snapshot.run_generation && snapshot.run_generation < current.run_generation) return;
    const rebound = snapshot.run_generation !== current.run_generation;
    // Generation zero can acquire the history owner before a live agent is bound.
    if (!rebound && snapshot.run_generation !== 0 && snapshot.agent_id !== current.agent_id) return;
    const observedAt = performance.now();
    setState({
      agent_id: snapshot.agent_id,
      run_generation: snapshot.run_generation,
      tasks: snapshot.tasks
        .filter(task => taskStatuses.includes(task.status))
        .map(task => ({ ...task, observedAt })),
      candidates: (snapshot.candidates ?? []).map(candidate => ({ ...candidate, observedAt })),
      pending: rebound ? [] : current.pending,
    });
    failed = false;
  }

  async function readSnapshots() {
    try {
      do {
        readAgain = false;
        try {
          const snapshot = await webRequest<Snapshot>('background_task.list', { session_id: sessionId });
          // A concurrent change has already made this reply potentially obsolete.
          if (!closed && !readAgain) replaceSnapshot(snapshot);
        } catch {
          if (!closed && !readAgain && !failed) {
            failed = true;
            toast.open({ content: i18n.t('backgroundTasks.refreshFailed'), variant: 'error' });
          }
        }
      } while (!closed && readAgain);
    } finally {
      reading = undefined;
    }
  }

  function refreshTasks() {
    if (closed) return Promise.resolve();
    if (reading) readAgain = true;
    else reading = readSnapshots();
    return reading;
  }

  function onTasksChanged(change: Identity) {
    if (closed || change?.session_id !== sessionId || !change.agent_id ||
        !Number.isSafeInteger(change.run_generation) || change.run_generation <= 0) return;
    const current = getState();
    if (current.agent_id && current.agent_id !== change.agent_id) return;
    if (change.run_generation < current.run_generation) return;
    // A newer instance must also be confirmed by a read. Pushes never mutate rows.
    void refreshTasks();
  }

  async function control(operation: Operation, taskId?: string) {
    const { agent_id, run_generation, candidates, pending } = getState();
    const key = taskId ?? operation;
    if (closed || !agent_id || pending.includes(key)) return;
    const identity = { session_id: sessionId, agent_id, run_generation };
    const turn = candidates[candidates.length - 1]?.turn_id;
    if (operation === 'move_to_background' ? !turn : !taskId) return;
    setState({ pending: [...pending, key] });
    const active = () => !closed && getState().run_generation === run_generation;
    function notify(message: string, variant: 'warning' | 'error', count?: number) {
      if (active()) toast.open({ content: i18n.t('backgroundTasks.' + message, { count }), variant });
    }
    try {
      if (operation === 'cancel') {
        const { status } = await webRequest<{ status: string }>('background_task.cancel', { ...identity, task_id: taskId });
        if (status !== 'cancelled') notify(status === 'already_terminal' ? 'alreadyFinished' : 'notFound', 'warning');
      } else if (operation === 'remove') {
        await webRequest('background_task.remove', { ...identity, task_id: taskId });
      } else {
        const { results } = await webRequest<{ results: { status: string }[] }>('background_task.move_to_background', {
          ...identity, turn_id: turn,
          tool_call_ids: candidates.filter(c => c.turn_id === turn).map(c => c.tool_call_id),
        });
        const full = results.filter(r => r.status === 'at_capacity').length;
        const unavailable = results.filter(r => !['backgrounded', 'already_backgrounded', 'at_capacity'].includes(r.status)).length;
        if (full) notify('capacity', 'warning', full);
        if (unavailable) notify('unavailable', 'warning', unavailable);
      }
    } catch (error) {
      const code = (error as { code?: string })?.code;
      const message = code === 'NOT_FOUND' ? 'sessionChanged'
        : code === 'WS_CLOSED' || code === 'REQUEST_TIMEOUT' ? 'connectionFailed' : 'controlFailed';
      notify(message, 'error');
    } finally {
      if (active()) await refreshTasks();
      if (active()) setState(state => ({ pending: state.pending.filter(item => item !== key) }));
    }
  }

  setState({ ...empty, session_id: sessionId, refreshTasks, control });
  const offTasks = webClient.on<Identity>('background_task.changed', ({ payload }) => {
    if (payload.session_id !== sessionId) return;
    // The WebSocket gateway wraps custom event data in content.
    if (typeof payload.content !== 'string') return onTasksChanged(payload);
    try {
      onTasksChanged(JSON.parse(payload.content));
    } catch {
      // Ignore malformed or unscoped events. An open panel periodically rechecks the list.
    }
  });
  const offTools = webClient.on<Identity>('chat.tool_update', ({ payload }) => {
    if (typeof payload.can_move_to_background === 'boolean') onTasksChanged(payload);
  });
  const offDeleted = webClient.on('session.deleted', ({ payload }) => {
    if (payload.session_id === sessionId) dispose();
  });
  function dispose() {
    if (closed) return;
    closed = true;
    offTasks();
    offTools();
    offDeleted();
    setState(empty);
  }
  void refreshTasks();
  return dispose;
}
