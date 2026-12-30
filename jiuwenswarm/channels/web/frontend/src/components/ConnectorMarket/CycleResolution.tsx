import { useState, type Ref } from 'react';
import { useTranslation } from 'react-i18next';

import type { PluginDependencyCycle, SystemPluginConflict } from '../../services/extensionsV2Api';

interface Props {
  issue: SystemPluginConflict;
  cycle: PluginDependencyCycle;
  connected: boolean;
  busy: boolean;
  error: string;
  confirmRef: Ref<HTMLButtonElement>;
  onResolve: (uninstall: string[]) => void;
}

/** An alphabetical list of members is not necessarily a dependency path. */
function dependencyPath(cycle: PluginDependencyCycle, first: string): string[] {
  const members = new Set(cycle.members);
  const result = [members.has(first) ? first : cycle.members[0]];
  const seen = new Set(result);
  while (result.length <= members.size) {
    const targets = cycle.dependencies[result[result.length - 1]].filter((id) => members.has(id));
    if (targets.length !== 1) return [];
    const [next] = targets;
    if (seen.has(next)) {
      if (next !== result[0] || seen.size !== members.size) return [];
      return members.size === 2 ? result : [...result, next];
    }
    result.push(next);
    seen.add(next);
  }
  return [];
}

export function CycleResolution({ issue, cycle, connected, busy, error, confirmRef, onResolve }: Props) {
  const { t } = useTranslation();
  const [choosing, setChoosing] = useState(false);
  const [uninstall, setUninstall] = useState<string[]>([]);
  const locked = busy || !connected;
  const nameOf = (id: string) => (issue.package_names && Object.hasOwn(issue.package_names, id)
    ? issue.package_names[id] : '') || id;
  const bundleOf = (id: string) => issue.bundles && Object.hasOwn(issue.bundles, id) ? issue.bundles[id] : null;
  const [first] = issue.options;
  const path = dependencyPath(cycle, first);
  const members = path.length ? path.slice(0, cycle.members.length) : cycle.members;
  const affected = issue.packages.filter((id) => !members.includes(id));
  const single = issue.options.length === 1;
  // One checkbox per exact container. A staged upload never shares an action with an installed copy.
  const containers = new Map<string, string>();
  const representative = new Map<string, string>();
  for (const id of issue.options) {
    const bundle = bundleOf(id);
    const key = bundle ? JSON.stringify([bundle.id, bundle.version, !!bundle.staged]) : id;
    const owner = containers.get(key) ?? id;
    containers.set(key, owner);
    representative.set(id, owner);
  }
  const remaining = [...representative.values()].filter((id) => !uninstall.includes(id)).length;
  const hasBundle = uninstall.some((id) => bundleOf(id));
  const closeText = single
    ? cycle.states[first] === 'enabling' ? t('connectorMarket.systemPlugin.cycleKeepOff')
      : t('connectorMarket.systemPlugin.conflictConfirm')
    : t('connectorMarket.systemPlugin.cycleDisableAll', { total: issue.options.length });
  const removeText = !uninstall.length || remaining === 0
    ? t('connectorMarket.systemPlugin.cycleRemoveSelected')
    : hasBundle ? t('connectorMarket.systemPlugin.cycleRemoveWithBundle', { remaining })
      : t('connectorMarket.systemPlugin.cycleRemoveSome', { total: uninstall.length, remaining });

  function row(id: string) {
    const owner = representative.get(id);
    const checked = !!owner && uninstall.includes(owner);
    const selectable = choosing && owner === id;
    const bundle = bundleOf(id);
    const name = nameOf(id);
    const showLinks = !path.length || !cycle.members.includes(id);
    const Row = selectable ? 'label' : 'div';
    return (
      <Row key={id} className={`system-conflict-option system-cycle-row${checked ? ' is-selected' : ''}`}
        data-testid="connector-market-conflict-cycle-package" data-variant={id}>
        <span className="system-conflict-plugin-mark" aria-hidden="true">{name.slice(0, 1).toUpperCase()}</span>
        <span className="system-conflict-option-copy">
          <strong title={id}>{name}</strong>
          <small data-testid="connector-market-conflict-cycle-version" data-variant={id}>
            {cycle.versions[id]}
            {showLinks && t('connectorMarket.systemPlugin.cycleDepends', {
              names: cycle.dependencies[id].map(nameOf).join(t('connectorMarket.systemPlugin.cycleSeparator')),
            })}
          </small>
          {Object.hasOwn(cycle.retained, id) && (
            <small data-testid="connector-market-conflict-cycle-retained" data-variant={id}>
              {t('connectorMarket.systemPlugin.cycleRetained', { version: cycle.retained[id] })}
            </small>
          )}
          {bundle && (
            <small className="system-conflict-bundle" data-testid="connector-market-conflict-bundle" data-variant={id}>
              {t('connectorMarket.systemPlugin.conflictBundle', {
                name: bundle.name || bundle.id, version: bundle.version,
              })}{' '}
              {owner === id && (bundle.staged ? t('connectorMarket.systemPlugin.conflictStagedBundleHint')
                : t('connectorMarket.systemPlugin.conflictBundleHint'))}
            </small>
          )}
        </span>
        <span className="system-cycle-state" data-testid="connector-market-conflict-cycle-state" data-variant={id}>
          {checked ? t('connectorMarket.systemPlugin.cycleWillRemove')
            : t(`connectorMarket.systemPlugin.cycleState.${cycle.states[id]}`)}
        </span>
        {selectable && (
          <input type="checkbox" checked={checked} disabled={locked} value={id}
            aria-label={t('connectorMarket.systemPlugin.cycleSelect', { name: bundle?.name || name })}
            data-testid="connector-market-conflict-cycle-remove" data-variant={id}
            onChange={() => setUninstall((ids) => checked ? ids.filter((key) => key !== id) : [...ids, id])} />
        )}
      </Row>
    );
  }

  return (
    <div className="system-cycle-body" data-testid="connector-market-conflict-cycle">
      <div className="system-cycle-list" data-testid="connector-market-conflict-cycle-list">
        {path.length > 0 && (
          <div className="system-cycle-path" data-testid="connector-market-conflict-cycle-path">
            {path.map(nameOf).join(path.length === 2 ? ' ↔ ' : ' → ')}
          </div>
        )}
        <div className="system-conflict-options" data-testid="connector-market-conflict-cycle-members">
          {members.map(row)}
        </div>
        {affected.length > 0 && (
          <>
            <div className="system-conflict-section-label" data-testid="connector-market-conflict-cycle-affected-label">
              {t('connectorMarket.systemPlugin.cycleAffected')}
            </div>
            <div className="system-conflict-options" data-testid="connector-market-conflict-cycle-affected">
              {affected.map(row)}
            </div>
          </>
        )}
      </div>
      {choosing && (
        <p className="system-cycle-selection" data-testid="connector-market-conflict-cycle-hint">
          {t('connectorMarket.systemPlugin.cycleSelectHint')}
        </p>
      )}
      {error && (
        <p className="system-conflict-error" role="alert" data-testid="connector-market-conflict-error">{error}</p>
      )}
      <div className="system-conflict-actions system-cycle-actions">
        <button type="button" className="system-conflict-uninstall" disabled={locked}
          data-testid="connector-market-conflict-uninstall" onClick={() => {
            if (single) onResolve([first]);
            else {
              setChoosing(!choosing);
              setUninstall([]);
            }
          }}>
          {single ? bundleOf(first) ? t('connectorMarket.systemPlugin.conflictUninstallBundle')
            : t('connectorMarket.systemPlugin.cycleUninstallOne')
            : choosing ? t('connectorMarket.systemPlugin.cycleBack') : t('connectorMarket.systemPlugin.cycleChoose')}
        </button>
        <button type="button" ref={confirmRef} disabled={locked || (choosing && !uninstall.length)}
          onClick={() => onResolve(uninstall)} data-testid="connector-market-conflict-confirm">
          {busy ? t('connectorMarket.systemPlugin.conflictProcessing') : choosing ? removeText : closeText}
        </button>
      </div>
    </div>
  );
}
