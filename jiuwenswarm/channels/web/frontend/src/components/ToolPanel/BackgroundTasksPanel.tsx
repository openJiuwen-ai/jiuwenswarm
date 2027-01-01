import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronRight, CircleCheck, CircleSlash, CircleX, Clock, LoaderCircle, Terminal } from 'lucide-react';
import { useBackgroundTaskStore, type BackgroundTask } from '../../stores/backgroundTaskStore';
import { formatDurationPrecise } from '../ChatPanel/chatTimelineClock';
import { Button } from '../ui/Button/Button';
import { CollapsibleSection } from './CollapsibleSection';

const statusStyle = {
  running: [LoaderCircle, 'animate-spin text-info'],
  completed: [CircleCheck, 'text-ok'],
  failed: [CircleX, 'text-danger'],
  timed_out: [Clock, 'text-warn'],
  cancelled: [CircleSlash, 'text-text-muted'],
} as const;

function TaskRow({ task }: { task: BackgroundTask }) {
  const { t, i18n } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const pending = useBackgroundTaskStore(s => s.pending.includes(task.task_id));
  const control = useBackgroundTaskStore(s => s.control);
  const title = task.command || task.tool_name;
  const running = task.status === 'running';
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setNow(performance.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running]);
  const elapsed = task.elapsed_ms + (running ? Math.max(0, now - task.observedAt) : 0);
  const [Icon, color] = statusStyle[task.status];
  const status = t('backgroundTasks.' + task.status);
  const details = [
    [t('backgroundTasks.taskId'), task.task_id],
    [t('backgroundTasks.tool'), task.tool_name],
    [t('backgroundTasks.command'), task.command],
    [t('backgroundTasks.started'), task.started_at == null ? null : new Date(task.started_at).toLocaleString(i18n.language)],
    [t('backgroundTasks.exitCode'), task.exit_code],
    [t('backgroundTasks.error'), task.error],
    [t('backgroundTasks.output'), task.output_excerpt],
  ] as const;
  return (
    <div
      className={expanded ? 'my-1 rounded-lg bg-bg-muted' : 'my-1 rounded-lg hover:bg-bg-hover focus-within:bg-bg-hover'}
      data-testid="tool-panel-background-task"
      data-variant={task.task_id}
      data-status={task.status}
    >
      <div className="flex min-w-0 items-center gap-1 pr-2">
        <button
          className="flex min-w-0 flex-1 items-center gap-2 rounded-lg px-1 py-2 text-left"
          data-testid="tool-panel-background-task-details"
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded(value => !value)}
        >
          <ChevronRight className={expanded ? 'shrink-0 rotate-90' : 'shrink-0'} size={12} aria-hidden="true" />
          <Icon className={'shrink-0 ' + color} size={14} aria-hidden="true" />
          <span className="min-w-0 flex-1">
            <span className="block truncate text-sm text-text" title={title}>{title}</span>
            <span className="flex flex-wrap gap-x-2 text-xs text-text-muted">
              <span data-testid="tool-panel-background-status">{status}</span>
              <span className="tabular-nums" data-testid="tool-panel-background-duration">
                {formatDurationPrecise(elapsed)}
              </span>
            </span>
          </span>
        </button>
        <Button
          size="sm"
          variant={running ? 'danger' : 'secondary'}
          className="w-16 shrink-0"
          loading={pending}
          data-testid={running ? 'tool-panel-background-cancel' : 'tool-panel-background-remove'}
          aria-label={t(running ? 'backgroundTasks.cancelLabel' : 'backgroundTasks.removeLabel', { name: title })}
          onClick={() => void control(running ? 'cancel' : 'remove', task.task_id)}
        >
          {running ? t('backgroundTasks.cancel') : t('backgroundTasks.remove')}
        </Button>
      </div>
      {expanded && (
        <dl className="mx-3 grid min-w-0 grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-2 border-t border-border py-3 text-xs">
          {details.map(([label, value]) => value != null && (
            <div className="contents" key={label}>
              <dt className="text-text-muted">{label}</dt>
              <dd className="max-h-40 overflow-auto whitespace-pre-wrap break-all font-mono text-text">{value}</dd>
            </div>
          ))}
          {task.truncated && <dd className="col-span-2 text-warn">{t('backgroundTasks.truncated')}</dd>}
        </dl>
      )}
    </div>
  );
}

function TaskGroup({ group, tasks }: { group: 'running' | 'finished'; tasks: BackgroundTask[] }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(true);
  return (
    <section data-testid={'tool-panel-background-' + group} className="pb-2">
      <button
        type="button"
        data-testid={'tool-panel-background-toggle-' + group}
        className="flex items-center gap-2 py-2 text-xs font-medium text-text-muted"
        aria-expanded={open}
        onClick={() => setOpen(value => !value)}
      >
        <ChevronRight size={12} className={open ? 'rotate-90' : ''} aria-hidden="true" />
        {t('backgroundTasks.' + group)}
        <span className="rounded-full bg-secondary px-2 tabular-nums">{tasks.length}</span>
      </button>
      {open && tasks.map(task => <TaskRow task={task} key={task.task_id} />)}
    </section>
  );
}

function TaskList() {
  const tasks = useBackgroundTaskStore(s => s.tasks);
  const refresh = useBackgroundTaskStore(s => s.refreshTasks);
  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 20_000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const finished = tasks.filter(task => task.status !== 'running');
  finished.sort((a, b) => (b.finished_at ?? 0) - (a.finished_at ?? 0));
  return (
    <div className="max-h-[48vh] overflow-y-auto pr-1">
      <TaskGroup group="running" tasks={tasks.filter(task => task.status === 'running')} />
      <TaskGroup group="finished" tasks={finished} />
    </div>
  );
}

export function BackgroundTasksPanel() {
  const { t } = useTranslation();
  const tasks = useBackgroundTaskStore(s => s.tasks);
  return (
    <CollapsibleSection
      title={t('backgroundTasks.title')}
      dataTestId="tool-panel-background"
      icon={<Terminal size={16} aria-hidden="true" />}
      childCount={tasks.length}
      maxCollapsedCount={Infinity}
      defaultCollapsed
      unmountOnCollapse
      autoExpandOnContent
      showExpandButton={false}
    >
      <TaskList />
    </CollapsibleSection>
  );
}
