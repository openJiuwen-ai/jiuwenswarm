import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import CloseCircleIcon from '../../assets/designer/close_circle.svg?react';
import { DesignerTextEditor } from './DesignerTextEditor';
import { useUserPlaneResourceGate } from '../webui/client/GatewayResources';
import {
  classifyDesignerOutput,
  isEditableDesignerMaterial,
  resolveDesignerViewerMaterial,
  type DesignerMaterial,
} from './designerMaterials';

/** Left and right paging buttons stay hidden in this preview version. */
const SHOW_VIEWER_PAGING = false;

type DesignerMaterialViewerProps = {
  materials: DesignerMaterial[];
  selectedId: string;
  startEditKey?: number;
  onSelect: (id: string) => void;
  onClose: () => void;
};

export function viewableDesignerMaterials(materials: DesignerMaterial[]): DesignerMaterial[] {
  return materials.filter((item) => {
    const kind = classifyDesignerOutput(item);
    return kind !== 'placeholder' && Boolean(item.previewUrl || item.textUrl);
  });
}

export function DesignerMaterialViewer({
  materials,
  selectedId,
  startEditKey = 0,
  onSelect,
  onClose,
}: DesignerMaterialViewerProps) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [editKey, setEditKey] = useState(0);
  const viewable = useMemo(() => viewableDesignerMaterials(materials), [materials]);
  const current = resolveDesignerViewerMaterial(viewable, selectedId);
  const index = current ? viewable.findIndex((item) => item.id === current.id) : -1;
  const kind = current ? classifyDesignerOutput(current) : 'placeholder';
  const canEdit = Boolean(current && isEditableDesignerMaterial(current));
  const previewGate = useUserPlaneResourceGate(current?.previewUrl ?? undefined);
  const previewSrc = previewGate.src;

  useEffect(() => {
    setEditKey(0);
  }, [current?.id]);

  useEffect(() => {
    if (!startEditKey) return;
    setEditKey((value) => value + 1);
  }, [startEditKey]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const typing =
        event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLInputElement;
      if (event.key === 'Escape') {
        if (editing || typing) return;
        onClose();
        return;
      }
      if (editing || typing || viewable.length < 2 || index < 0) return;
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        const next = viewable[(index - 1 + viewable.length) % viewable.length];
        if (next) onSelect(next.id);
      }
      if (event.key === 'ArrowRight') {
        event.preventDefault();
        const next = viewable[(index + 1) % viewable.length];
        if (next) onSelect(next.id);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [editing, index, onClose, onSelect, viewable]);

  if (!current) return null;

  const go = (offset: number) => {
    const next = viewable[(index + offset + viewable.length) % viewable.length];
    if (next) onSelect(next.id);
  };

  return (
    <div className="designer-material-viewer" role="dialog" aria-modal="true" data-testid="designer-material-viewer">
      <button
        type="button"
        className="designer-material-viewer__backdrop"
        aria-label={t('designer.materials.closeViewer')}
        onClick={onClose}
      />
      {canEdit && !editing ? (
        <button
          type="button"
          className="designer-material-viewer__edit btn"
          onClick={() => setEditKey((value) => value + 1)}
          data-testid="designer-material-viewer-edit"
        >
          {t('designer.materials.edit')}
        </button>
      ) : null}
      <button
        type="button"
        className="designer-material-viewer__close"
        onClick={onClose}
        data-testid="designer-material-viewer-close"
        aria-label={t('designer.materials.closeViewer')}
      >
        <CloseCircleIcon className="designer-material-viewer__close-icon" aria-hidden />
      </button>
      <div className="designer-material-viewer__panel">
        <div className="designer-material-viewer__stage" data-testid="designer-material-viewer-stage">
          {SHOW_VIEWER_PAGING && viewable.length > 1 ? (
            <button
              type="button"
              className="designer-material-viewer__nav designer-material-viewer__nav--prev"
              onClick={() => go(-1)}
              aria-label={t('designer.materials.previous')}
            >
              ‹
            </button>
          ) : null}
          <div
            className={
              kind === 'text' || current.kind === 'table'
                ? 'designer-material-viewer__body designer-material-viewer__body--text'
                : 'designer-material-viewer__body'
            }
          >
            {previewGate.pending ? null : kind === 'image' && previewSrc ? (
              <img src={previewSrc} alt={current.label} />
            ) : kind === 'video' && previewSrc ? (
              <video key={current.uri} src={previewSrc} controls playsInline autoPlay />
            ) : kind === 'audio' && previewSrc ? (
              <audio key={current.uri} src={previewSrc} controls />
            ) : (kind === 'text' || current.kind === 'table') && current.textUrl ? (
              <DesignerTextEditor
                key={current.id}
                material={current}
                showStartButton={false}
                startEditKey={editKey}
                onEditingChange={setEditing}
              />
            ) : kind === 'file' && previewSrc ? (
              <a href={previewSrc} target="_blank" rel="noreferrer">
                {t('designer.materials.openFile')}
              </a>
            ) : (
              <p>{t('designer.materials.placeholderHint')}</p>
            )}
          </div>
          {SHOW_VIEWER_PAGING && viewable.length > 1 ? (
            <button
              type="button"
              className="designer-material-viewer__nav designer-material-viewer__nav--next"
              onClick={() => go(1)}
              aria-label={t('designer.materials.next')}
            >
              ›
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
