import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { FilterDropdown } from '../SkillPanel/SkillPanelWidgets';
import type { CatalogSortField } from '../../features/equipmentListParams';

/** Source/install-state filter shared by the connector and plugin catalogues. */
export type CatalogSourceFilter =
  | 'all'
  | 'builtin'
  | 'hub'
  | 'local'
  | 'preset'
  | 'installed'
  | 'uninstalled';

export function catalogSourceValues(filter: CatalogSourceFilter): string[] {
  return filter === 'all' || filter === 'installed' || filter === 'uninstalled'
    ? []
    : [filter];
}

export function catalogInstalledValue(filter: CatalogSourceFilter): boolean | undefined {
  if (filter === 'installed') return true;
  if (filter === 'uninstalled') return false;
  return undefined;
}

export function CatalogSourceFilterSelect({
  value,
  onChange,
  variant,
  showBuiltin = true,
  showPreset = false,
}: {
  value: CatalogSourceFilter;
  onChange: (value: CatalogSourceFilter) => void;
  /** plaza shows builtin/hub; mine shows local/hub (preset is enterprise-only). */
  variant: 'plaza' | 'mine';
  showBuiltin?: boolean;
  showPreset?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const mineOptions = [
    { value: 'all' as const, label: t('connectorMarket.mineSourceFilter.all') },
    ...(showBuiltin
      ? [{ value: 'builtin' as const, label: t('connectorMarket.sourceFilter.builtin') }]
      : []),
    { value: 'local' as const, label: t('connectorMarket.mineSourceFilter.custom') },
    { value: 'hub' as const, label: t('connectorMarket.mineSourceFilter.hub') },
    ...(showPreset
      ? [{ value: 'preset' as const, label: t('connectorMarket.mineSourceFilter.preset') }]
      : []),
  ];
  const plazaOptions = [
    { value: 'all' as const, label: t('connectorMarket.mineSourceFilter.all') },
    ...(showBuiltin
      ? [{ value: 'builtin' as const, label: t('connectorMarket.sourceFilter.builtin') }]
      : []),
    { value: 'hub' as const, label: t('connectorMarket.sourceFilter.hub') },
    { value: 'installed' as const, label: t('connectorMarket.sourceFilter.installed') },
    { value: 'uninstalled' as const, label: t('connectorMarket.sourceFilter.uninstalled') },
  ];
  const options = variant === 'mine' ? mineOptions : plazaOptions;
  return (
    <FilterDropdown
      open={open}
      onToggle={setOpen}
      onClose={() => setOpen(false)}
      value={value}
      onChange={(next) => {
        onChange(next as CatalogSourceFilter);
        setOpen(false);
      }}
      options={options}
      testId={`marketplace-source-filter-${variant}`}
    />
  );
}

export interface CatalogSortValue {
  sort_by: CatalogSortField;
  order: 'asc' | 'desc';
}

export function CatalogSortSelect({
  value,
  onChange,
  showRanking = true,
}: {
  value: CatalogSortValue;
  onChange: (value: CatalogSortValue) => void;
  /** Hot/download ranking only applies to the market catalogue. */
  showRanking?: boolean;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const options: Array<{ value: string; label: string; sort: CatalogSortValue }> = [
    ...(showRanking
      ? [
          {
            value: 'hot_score:desc',
            label: t('connectorMarket.sort.popular'),
            sort: { sort_by: 'hot_score' as const, order: 'desc' as const },
          },
          {
            value: 'install_count:desc',
            label: t('connectorMarket.sort.downloads'),
            sort: { sort_by: 'install_count' as const, order: 'desc' as const },
          },
        ]
      : []),
    {
      value: 'update_time:desc',
      label: t('connectorMarket.sort.updateDesc'),
      sort: { sort_by: 'update_time', order: 'desc' },
    },
    {
      value: 'update_time:asc',
      label: t('connectorMarket.sort.updateAsc'),
      sort: { sort_by: 'update_time', order: 'asc' },
    },
    {
      value: 'name:asc',
      label: t('connectorMarket.sort.nameAsc'),
      sort: { sort_by: 'name', order: 'asc' },
    },
    {
      value: 'name:desc',
      label: t('connectorMarket.sort.nameDesc'),
      sort: { sort_by: 'name', order: 'desc' },
    },
  ];
  const current = `${value.sort_by}:${value.order}`;
  return (
    <FilterDropdown
      open={open}
      onToggle={setOpen}
      onClose={() => setOpen(false)}
      value={current}
      onChange={(next) => {
        const option = options.find((entry) => entry.value === next);
        if (option) onChange(option.sort);
        setOpen(false);
      }}
      options={options.map(({ value: optionValue, label }) => ({ value: optionValue, label }))}
      testId="marketplace-sort-filter"
    />
  );
}
