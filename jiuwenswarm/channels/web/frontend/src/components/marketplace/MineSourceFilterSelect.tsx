import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { normalizeEquipmentSource } from '../../features/equipmentMarketplace';
import { FilterDropdown } from '../SkillPanel/SkillPanelWidgets';

/** Mine-list source filter: 全部 | 预置 | 自定义 | 市场安装 */
export type MineSourceFilter = 'all' | 'preset' | 'custom' | 'hub';

export function matchesMineSource(source: string | undefined, filter: MineSourceFilter): boolean {
  if (filter === 'all') return true;
  const normalized = normalizeEquipmentSource(source, 'local');
  // Enterprise-only filter: preset = mcp_template cards, custom = customize, hub = market installs.
  if (filter === 'preset') return normalized === 'preset';
  if (filter === 'custom') return normalized === 'local';
  return normalized === 'hub';
}

export function MineSourceFilterSelect({
  value,
  onChange,
}: {
  value: MineSourceFilter;
  onChange: (value: MineSourceFilter) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const options = [
    { value: 'all' as const, label: t('connectorMarket.mineSourceFilter.all') },
    { value: 'preset' as const, label: t('connectorMarket.mineSourceFilter.preset') },
    { value: 'custom' as const, label: t('connectorMarket.mineSourceFilter.custom') },
    { value: 'hub' as const, label: t('connectorMarket.mineSourceFilter.hub') },
  ];
  return (
    <FilterDropdown
      open={open}
      onToggle={setOpen}
      onClose={() => setOpen(false)}
      value={value}
      onChange={(next) => {
        onChange(next as MineSourceFilter);
        setOpen(false);
      }}
      options={options}
      testId="marketplace-mine-source-filter"
    />
  );
}
