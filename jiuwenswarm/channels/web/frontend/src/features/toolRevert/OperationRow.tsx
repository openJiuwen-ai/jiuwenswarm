import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { Tag } from '../../components/ui/Tag/Tag';
import type { OperationView } from './toolRevertApi';

// Existing rounds only carry changed paths and the short action descriptions from core's planning.summary.
// Use the recorded effects for the title, including when a shell command changed several things.
function operationTitle(op: OperationView, t: TFunction): string {
  if (op.revert_of.length) {
    return t('toolRevert.revertOf', { ids: op.revert_of.map((id) => `#${id}`).join(', ') });
  }
  for (const [prefix, label] of [
    ['delete the environment ', 'createdEnvironment'],
    ['restore the packages of ', 'changedPackages'],
    ['put back ', 'changedPath'],
    ['stop background process ', 'startedProcess'],
  ] as const) {
    const effect = op.revert.find((line) => line.startsWith(prefix));
    // "restore the packages of .venv: foo 1.1 → 1.0" names the environment before the colon.
    if (effect) return t(`toolRevert.summary.${label}`, { path: effect.slice(prefix.length).split(': ')[0] });
  }
  if (op.files.length === 1) {
    const path = op.files[0];
    return t(op.revert.includes(`delete ${path}`) ? 'toolRevert.summary.createdPath' : 'toolRevert.summary.changedPath', { path });
  }
  if (op.files.length > 1) {
    return t('toolRevert.summary.changedPaths', { path: op.files[0], count: op.files.length });
  }
  // A file tool's own path, when no workspace path was recorded (it wrote outside the workspace).
  if ((op.tool_name === 'write_file' || op.tool_name === 'edit_file') && op.args_summary) {
    return t('toolRevert.summary.changedPath', { path: op.args_summary });
  }
  if (op.tool_name === 'bash') {
    const program = /^\s*(?:[\w./-]+\/)?([\w][\w.+-]*)(?:\s|$)/.exec(op.args_summary)?.[1];
    return program ? t('toolRevert.summary.program', { program }) : t('toolRevert.summary.shell');
  }
  if (op.tool_name === 'code') return t('toolRevert.summary.code');
  return t('toolRevert.summary.tool', { tool: op.tool_name });
}

export function OperationRow({ op, checked, disabled, onToggle }: {
  op: OperationView;
  checked: boolean;
  disabled: boolean;
  onToggle: (checked: boolean) => void;
}) {
  const { t } = useTranslation();
  // A call without an outcome either still runs or was interrupted; then what it changed is unknown.
  const running = op.status === 'intended' && !op.interrupted;
  let note: string | null = null;
  if (op.interrupted) note = t('toolRevert.interruptedReason', { tool: op.tool_name });
  else if (running) note = t('toolRevert.runningReason');
  else if (!op.revertible && !op.reverted_by && op.reason) note = t('toolRevert.reason', { reason: op.reason });
  // Revertible in part: what core cannot undo (e.g. a package manager whose list could not be read) stays.
  else if (op.revertible && op.reason) note = t('toolRevert.partlyReason', { reason: op.reason });
  return (
    <li className={`tool-revert-op ${op.revertible ? '' : 'tool-revert-op--greyed'}`} data-testid="tool-revert-op" data-variant={op.op_id}>
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled || !op.revertible}
        data-testid="tool-revert-op-checkbox"
        data-variant={op.op_id}
        aria-label={`#${op.op_id}`}
        onChange={(event) => onToggle(event.target.checked)}
      />
      <div className="tool-revert-op__body">
        <details>
          <summary className="tool-revert-op__title" data-testid="tool-revert-op-summary">
            #{op.op_id} {operationTitle(op, t)}
            {op.reverted_by && (
              <Tag variant={op.reverted_partly ? 'warning' : 'success'}>
                {t(op.reverted_partly ? 'toolRevert.revertedPartlyBy' : 'toolRevert.revertedBy', { id: op.reverted_by })}
              </Tag>
            )}
            {op.interrupted && <Tag variant="warning">{t('toolRevert.interrupted')}</Tag>}
            {running && <Tag variant="info">{t('toolRevert.running')}</Tag>}
            {!op.reverted_by && !op.revertible && !op.interrupted && !running && <Tag>{t('toolRevert.cannotRevert')}</Tag>}
            {op.revert_of.length > 0 && (
              <Tag variant="info">{op.initiator === 'model' ? t('toolRevert.byModel') : t('toolRevert.byHuman')}</Tag>
            )}
          </summary>
          {!op.revert_of.length && (
            <pre className="tool-revert-op__arguments"><code>{op.tool_name}: {op.args_summary}</code></pre>
          )}
          {op.files.length > 0 && <div className="tool-revert-op__line">{t('toolRevert.files', { files: op.files.join(', ') })}</div>}
          {op.revertible && op.revert.length > 0 && <div className="tool-revert-op__line">{t('toolRevert.how', { how: op.revert.join('; ') })}</div>}
        </details>
        {note && <div className="tool-revert-op__line" data-testid="tool-revert-op-note">{note}</div>}
      </div>
    </li>
  );
}
