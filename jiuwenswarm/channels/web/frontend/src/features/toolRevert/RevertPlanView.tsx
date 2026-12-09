/**
 * 撤销单（确认前）和撤销结果（执行后）的正文。
 * 确认前说明每项为什么在单上（已选 / 连带及原因）、会覆盖哪些人为改动（或无法确认有没有）、撤不回的外部效果；
 * 执行后逐项写明已撤掉的（及覆盖了的人为改动）和仍然有效的部分，不把没执行的动作算作完成。
 */
import type { TFunction } from 'i18next';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Tag } from '../../components/ui/Tag/Tag';
import type { PlannedOperation, RevertAction, RevertPlan, RevertResult } from './toolRevertApi';

// A permission action reads "恢复 work/archive/ 权限：0700 → 0755"; the others are a verb and a target.
function modeText(action: RevertAction, t: TFunction, done: boolean, path = action.target): string {
  return t(done ? 'toolRevert.mode.done' : 'toolRevert.mode.plan', { path: `${path}/`, change: action.detail });
}

function shortPath(path: string): string {
  const chars = Array.from(path);
  return chars.length <= 40 ? path : `${chars.slice(0, 18).join('')}…${chars.slice(-14).join('')}`;
}

function CompactText({ text, preview }: { text: string; preview: string }) {
  const [expanded, setExpanded] = useState(false);
  if (text === preview) return <>{text}</>;
  return (
    <button type="button" className="tool-revert-plan__compact-text" data-testid="tool-revert-path-toggle" title={text} aria-label={text}
      aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      {expanded ? text : preview}
    </button>
  );
}

// "out/drafts（新加）、.venv 中的包 y（新加）": what someone changed after the agent, in the interface language.
function laterChanges(action: RevertAction, t: TFunction, compact = false): string {
  return Object.entries(action.overwrites ?? {})
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([key, kind]) => {
      const [env, name] = key.split('::');
      const path = compact ? shortPath(env) : env;
      const what = name === undefined ? path : t('toolRevert.later.package', { env: path, name });
      return t('toolRevert.later.item', { what, kind: t(`toolRevert.later.${kind}`) });
    })
    .join(t('toolRevert.later.separator'));
}

function LaterNote({ action, done }: { action: RevertAction; done: boolean }) {
  const { t } = useTranslation();
  const changes = laterChanges(action, t);
  if (!changes) return null;
  const key = done ? 'toolRevert.result.overwrote' : 'toolRevert.plan.changedAfter';
  return (
    <span className="tool-revert-plan__warning tool-revert-plan__changed-path" data-testid="tool-revert-plan-changed-after">
      <CompactText text={t(key, { changes })} preview={t(key, { changes: laterChanges(action, t, true) })} />
    </span>
  );
}

// An outside path not recorded after the call: whether someone changed it later cannot be told, so say that.
function UncheckedNote({ action, done }: { action: RevertAction; done: boolean }) {
  const { t } = useTranslation();
  if (!action.unchecked) return null;
  return (
    <span className="tool-revert-plan__warning tool-revert-plan__changed-path" data-testid="tool-revert-plan-unchecked">
      {t(done ? 'toolRevert.result.unchecked' : 'toolRevert.plan.unchecked')}
    </span>
  );
}

function pulledInReason(op: PlannedOperation, t: TFunction, key: 'plan.pulledInBy' | 'result.pulledInBy'): string {
  if (op.pulled_by == null) return key === 'plan.pulledInBy' ? t('toolRevert.plan.pulledIn') : '';
  return t(`toolRevert.${key}`, { id: op.pulled_by, objects: (op.shared ?? []).join(', ') });
}

export function PlanBody({
  plan,
  cancelled,
  onCancel,
  verified,
  onVerify,
  disabled,
}: {
  plan: RevertPlan;
  cancelled: Set<string>;
  verified: Set<string>;
  onVerify: (actionId: string, checked: boolean) => void;
  onCancel: (actionId: string, run: boolean) => void;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  return (
    <div className="tool-revert-plan" data-testid="tool-revert-plan-body">
      <p className="tool-revert-plan__muted">{t('toolRevert.plan.hint')}</p>
      {plan.operations.map((op) => (
        <section key={op.op_id} className="tool-revert-plan__section" data-testid="tool-revert-plan-op" data-variant={op.op_id}>
          <h3>
            <span className="tool-revert-plan__op-title" title={op.args_summary}>#{op.op_id} {op.tool_name}: {op.args_summary}</span>
            {op.pulled_in ? (
              <Tag variant="warning" data-testid="tool-revert-plan-op-tag">{t('toolRevert.plan.pulledInTag')}</Tag>
            ) : (
              <Tag variant="info" data-testid="tool-revert-plan-op-tag">{t('toolRevert.plan.selectedTag')}</Tag>
            )}
          </h3>
          {op.pulled_in ? <p className="tool-revert-plan__warning" data-testid="tool-revert-plan-pulled-in">{pulledInReason(op, t, 'plan.pulledInBy')}</p> : null}
          <ul className="tool-revert-plan__effects">
            {op.actions.map((action) => {
              const label = `${t(`toolRevert.action.${action.kind}`)} `;
              if (action.kind === 'command' && action.requires_verification) {
                return <li key={action.action_id}>
                  <code>{action.target}</code>
                  <label>
                    <input type="checkbox" disabled={disabled} checked={verified.has(action.action_id)}
                      onChange={(event) => onVerify(action.action_id, event.target.checked)} />
                    {t('toolRevert.plan.verified')}
                  </label>
                </li>;
              }
              if (action.kind === 'command') {
                return (
                  <li key={action.action_id}>
                    <label>
                      <input
                        type="checkbox"
                        checked={!cancelled.has(action.action_id)}
                        disabled={disabled}
                        data-testid="tool-revert-plan-command"
                        data-variant={action.action_id}
                        onChange={(event) => onCancel(action.action_id, event.target.checked)}
                      />
                      <span className="tool-revert-plan__effect">
                        <span>{label}</span>
                        <code>{action.target}</code>
                        {action.detail ? <span className="tool-revert-plan__muted">{action.detail}</span> : null}
                      </span>
                    </label>
                  </li>
                );
              }
              if (action.kind === 'mode') {
                return (
                  <li key={action.action_id} data-testid="tool-revert-plan-action" data-variant={action.action_id}>
                    · <CompactText text={modeText(action, t, false)} preview={modeText(action, t, false, shortPath(action.target))} />
                    <LaterNote action={action} done={false} />
                  </li>
                );
              }
              return (
                <li key={action.action_id} data-testid="tool-revert-plan-action" data-variant={action.action_id}>
                  · {label}
                  <code><CompactText text={action.target} preview={shortPath(action.target)} /></code>
                  {action.detail ? <span className="tool-revert-plan__muted"> {action.detail}</span> : null}
                  <LaterNote action={action} done={false} />
                  <UncheckedNote action={action} done={false} />
                </li>
              );
            })}
          </ul>
          {op.irreversible ? (
            <p className="tool-revert-plan__error" data-testid="tool-revert-plan-irreversible">
              {t('toolRevert.plan.irreversible')}
            </p>
          ) : null}
          {op.blockers.map((blocker) => (
            <p key={blocker} className="tool-revert-plan__error">
              {t('toolRevert.plan.blocker', { reason: blocker })}
            </p>
          ))}
        </section>
      ))}
    </div>
  );
}

function operationStatus(op: PlannedOperation, t: TFunction): string {
  if (!op.reverted) return t('toolRevert.result.notReverted');
  return op.partial ? t('toolRevert.result.partlyReverted') : t('toolRevert.result.reverted');
}

// Done actions say what was done ("已删除 x"); the others say which listed action did not happen and why.
function ActionResult({ action }: { action: RevertAction }) {
  const { t } = useTranslation();
  if (action.kind === 'mode') {
    const done = action.outcome === 'reverted';
    return (
      <li
        className={done ? undefined : action.outcome === 'failed' ? 'tool-revert-plan__error' : 'tool-revert-plan__warning'}
        data-testid="tool-revert-result-action"
        data-variant={action.outcome ?? 'none'}
      >
        <CompactText text={modeText(action, t, done)} preview={modeText(action, t, done, shortPath(action.target))} />
        {!done && action.outcome
          ? t('toolRevert.result.modeOutcome', { outcome: t(`toolRevert.outcome.${action.outcome}`) })
          : ''}
        {!done && action.message ? t('toolRevert.result.message', { message: action.message }) : ''}
        {done ? <LaterNote action={action} done /> : null}
      </li>
    );
  }
  const target = action.kind === 'command' || action.kind === 'stop'
    ? action.target
    : <CompactText text={action.target} preview={shortPath(action.target)} />;
  if (action.outcome === 'reverted') {
    // A revert tool's confirmation, e.g. "status = deleted: gateway confirmed the job was deleted".
    return (
      <li data-testid="tool-revert-result-action" data-variant={action.outcome}>
        {t(action.requires_verification ? 'toolRevert.result.verified' : `toolRevert.done.${action.kind}`)} <code>{target}</code>
        {action.detail ? ` ${action.detail}` : ''}
        {action.message ? t('toolRevert.result.message', { message: action.message }) : ''}
        <LaterNote action={action} done />
        <UncheckedNote action={action} done />
      </li>
    );
  }
  return (
    <li
      className={action.outcome === 'failed' ? 'tool-revert-plan__error' : 'tool-revert-plan__warning'}
      data-testid="tool-revert-result-action"
      data-variant={action.outcome ?? 'none'}
    >
      {t(`toolRevert.action.${action.kind}`)} <code>{target}</code>
      {/* What it would have run, e.g. the job a cron delete names, so the person can look it up. */}
      {action.detail ? ` ${action.detail}` : ''}
      {action.outcome ? t('toolRevert.result.actionOutcome', { outcome: t(`toolRevert.outcome.${action.outcome}`) }) : ''}
      {action.message ? t('toolRevert.result.message', { message: action.message }) : ''}
    </li>
  );
}

export function ResultBody({ result }: { result: RevertResult }) {
  const { t } = useTranslation();
  return (
    <div className="tool-revert-plan" data-testid="tool-revert-result-body">
      <p className="tool-revert-plan__summary">
        <Tag variant={result.status === 'completed' ? 'success' : 'warning'} data-testid="tool-revert-result-status">
          {t(`toolRevert.result.${result.status === 'completed' ? 'completed' : 'partial'}`)}
        </Tag>
      </p>
      {result.operations.map((op) => (
        <section key={op.op_id} className="tool-revert-plan__section" data-testid="tool-revert-result-op" data-variant={op.op_id}>
          <h3>
            #{op.op_id} {op.tool_name}: {operationStatus(op, t)}
            {op.pulled_in ? pulledInReason(op, t, 'result.pulledInBy') : ''}
          </h3>
          <ul className="tool-revert-plan__paths">
            {op.actions.map((action) => <ActionResult key={action.action_id} action={action} />)}
          </ul>
          {op.blockers.length > 0 ? (
            <p className="tool-revert-plan__error" data-testid="tool-revert-result-left">
              {t(op.irreversible ? 'toolRevert.result.irreversible' : 'toolRevert.result.blocker', {
                reason: op.blockers.join(t('toolRevert.result.reasonSeparator')),
              })}
            </p>
          ) : null}
        </section>
      ))}
      <p className="tool-revert-plan__muted">{t('toolRevert.result.noteTitle')}</p>
      <pre className="tool-revert-plan__note" data-testid="tool-revert-result-note">
        {result.note}
      </pre>
    </div>
  );
}
