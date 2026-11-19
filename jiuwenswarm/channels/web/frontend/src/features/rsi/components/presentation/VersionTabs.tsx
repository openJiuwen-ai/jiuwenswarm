import { useTranslation } from 'react-i18next';
import type { PptVersionInfo } from '../../pptRsiApi';

interface VersionTabsProps {
  versions: PptVersionInfo[];
  activeArtifactId: string;
  onSelect: (version: PptVersionInfo) => void;
  onOpenProcessTree: () => void;
}

export function VersionTabs({ versions, activeArtifactId, onSelect, onOpenProcessTree }: VersionTabsProps) {
  const { t } = useTranslation();

  return (
    <div className="rsi-ppt-versions" role="tablist" aria-label={t('rsi.pptWorkbench.versions')}>
      <span className="rsi-ppt-versions__label">{t('rsi.pptWorkbench.versions')}</span>
      {versions.map((version) => {
        const active = version.artifact_id === activeArtifactId;
        return (
          <button
            key={version.artifact_id}
            type="button"
            role="tab"
            aria-selected={active}
            className={'rsi-ppt-vtab' + (active ? ' is-active' : '')}
            onClick={() => onSelect(version)}
          >
            {version.version || version.label || version.artifact_id}
          </button>
        );
      })}
      <button type="button" className="rsi-ppt-vtab rsi-ppt-vtab--tree" onClick={onOpenProcessTree}>
        {t('rsi.pptWorkbench.processTree')}
      </button>
    </div>
  );
}
