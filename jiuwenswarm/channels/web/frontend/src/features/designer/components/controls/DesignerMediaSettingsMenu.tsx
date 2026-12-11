import { ChevronUp, Plus } from 'lucide-react';
import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { useTranslation } from 'react-i18next';
import { requestSettingsModule } from '../../../settings/settingsNavigation';
import { designerGraphClient } from '../../designerGraphClient';
import { DESIGNER_ASPECT_RATIO_ICONS } from '../../designerIcons';
import {
  effectiveImageSettings,
  effectiveVideoDuration,
  effectiveVideoSettings,
  generatesTimedVideo,
  generationModelLabel,
} from '../../designerMediaSettings';
import { useDesignerGraphEditingLocked } from '../../useDesignerGraphEditingLocked';
import { useDesignerRunStore } from '../../designerRunStore';
import { useDesignerStore } from '../../designerStore';
import { useDesignerModelConfiguration, DESIGN_GENERATION_CHANGED_EVENT } from '../../useDesignerModelConfiguration';
import DesignGenerationModelList from '../DesignGenerationModelList';
import type { DesignerMediaCapabilities, DesignerMediaSettingsPatch } from '../../executionGraphTypes';
import type { DesignGenerationSlot } from '../../designerModelConfiguration';

type DesignerMediaSettingsMenuProps = {
  nodeId: string;
  nodeType: 'image' | 'video';
};

type ChoiceGroupProps = {
  label: string;
  options: string[];
  value: string;
  disabled: boolean;
  testId: string;
  onSelect: (value: string) => void;
  /** Show rectangular glyph before each option (aspect-ratio choices only). */
  showAspectIcons?: boolean;
};

function ChoiceGroup({ label, options, value, disabled, testId, onSelect, showAspectIcons }: ChoiceGroupProps) {
  return (
    <div className="designer-media-settings__field" role="radiogroup" aria-label={label} data-testid={testId}>
      <span className="designer-media-settings__label">{label}</span>
      <div className="designer-media-settings__choices">
        {options.map((option) => {
          const AspectIcon = showAspectIcons ? DESIGNER_ASPECT_RATIO_ICONS[option] : undefined;
          return (
            <button
              key={option}
              type="button"
              role="radio"
              aria-checked={option === value}
              className={`designer-media-settings__choice${option === value ? ' is-selected' : ''}`}
              disabled={disabled}
              onClick={() => {
                if (option !== value) onSelect(option);
              }}
            >
              {AspectIcon ? (
                <AspectIcon className="designer-media-settings__choice-icon" aria-hidden />
              ) : null}
              {option}
            </button>
          );
        })}
      </div>
    </div>
  );
}

function clampDuration(raw: string, min: number, max: number): number | null {
  const parsed = Number.parseInt(raw.trim(), 10);
  if (!Number.isFinite(parsed)) return null;
  return Math.min(max, Math.max(min, parsed));
}

/**
 * Composer-row controls: a summary button that opens the canvas-wide ratio / resolution
 * (plus this video node's own length), and an upward menu for this node's modality.
 */
export function DesignerMediaSettingsMenu({ nodeId, nodeType }: DesignerMediaSettingsMenuProps) {
  const { t } = useTranslation();
  const graphId = useDesignerStore((state) => state.domainGraph?.graph_id ?? '');
  const metadata = useDesignerStore((state) => state.domainGraph?.metadata);
  const durationSec = useDesignerStore(
    (state) => state.domainGraph?.nodes.find((node) => node.id === nodeId)?.config?.duration_sec,
  );
  const timed = useDesignerStore((state) => nodeType === 'video' && generatesTimedVideo(state.domainGraph, nodeId));
  const updateNodeConfig = useDesignerStore((state) => state.updateNodeConfig);
  // A finished storyboard run can change clip lengths, so refetch with the run.
  const runVersion = useDesignerRunStore((state) => `${state.run?.run_id ?? ''}:${state.run?.updated_at ?? ''}`);
  const patchMediaSettings = useDesignerStore((state) => state.patchMediaSettings);
  const editingLocked = useDesignerGraphEditingLocked();
  const [caps, setCaps] = useState<DesignerMediaCapabilities | null>(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(false);
  const [modelOpen, setModelOpen] = useState(false);
  const [selectionRevision, setSelectionRevision] = useState(0);
  const [durationDraft, setDurationDraft] = useState('');
  const rootRef = useRef<HTMLDivElement>(null);
  const modelRootRef = useRef<HTMLDivElement>(null);
  const generation = useDesignerModelConfiguration();

  useEffect(() => {
    if (!graphId) return undefined;
    let cancelled = false;
    setError('');
    designerGraphClient
      .mediaCapabilities(graphId)
      .then((result) => {
        if (!cancelled) setCaps(result);
      })
      .catch((reason: unknown) => {
        if (!cancelled) {
          setError(
            t('designer.mediaSettings.loadError', {
              message: reason instanceof Error ? reason.message : String(reason),
            }),
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [graphId, runVersion, selectionRevision, t]);

  useEffect(() => {
    const bump = () => setSelectionRevision((value) => value + 1);
    window.addEventListener(DESIGN_GENERATION_CHANGED_EVENT, bump);
    return () => window.removeEventListener(DESIGN_GENERATION_CHANGED_EVENT, bump);
  }, []);

  useEffect(() => {
    setOpen(false);
    setModelOpen(false);
  }, [nodeId]);

  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  useEffect(() => {
    if (!modelOpen) return undefined;
    const onPointerDown = (event: PointerEvent) => {
      if (!modelRootRef.current?.contains(event.target as Node)) setModelOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setModelOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [modelOpen]);

  const apply = (patch: DesignerMediaSettingsPatch) => {
    setSaving(true);
    setError('');
    patchMediaSettings(patch)
      .catch((reason: unknown) => {
        setError(
          t('designer.mediaSettings.saveError', {
            message: reason instanceof Error ? reason.message : String(reason),
          }),
        );
      })
      .finally(() => setSaving(false));
  };

  const isVideo = nodeType === 'video';
  const video = caps ? effectiveVideoSettings(metadata, caps) : null;
  const image = caps ? effectiveImageSettings(metadata, caps) : null;
  const seconds = caps && timed ? effectiveVideoDuration(nodeId, durationSec, caps) : null;
  const current = isVideo ? video : image;
  const summary = current
    ? [
        current.aspect_ratio,
        current.resolution,
        seconds !== null ? t('designer.mediaSettings.durationValue', { seconds }) : '',
      ]
        .filter(Boolean)
        .join(' · ')
    : error || t('designer.mediaSettings.loading');
  const modelSlot: DesignGenerationSlot = isVideo ? 'video_gen' : 'visual_gen';
  const selectedGeneration = generation.snapshot?.models.find((model) => model.model_id === generation.selection[modelSlot]);
  const modelLabel = selectedGeneration?.display_name
    || (caps ? generationModelLabel(isVideo ? caps.video : caps.image) : '')
    || t('designer.models.notSelected');

  useEffect(() => {
    if (seconds === null) {
      setDurationDraft('');
      return;
    }
    setDurationDraft(String(seconds));
  }, [seconds]);

  const commitDuration = (raw: string) => {
    if (!caps || editingLocked || seconds === null) return;
    const parsed = clampDuration(raw, caps.video.min_sec, caps.video.max_sec);
    if (parsed === null) {
      setDurationDraft(String(seconds));
      return;
    }
    const next = effectiveVideoDuration(nodeId, parsed, caps);
    setDurationDraft(String(next));
    if (next !== seconds) {
      updateNodeConfig(nodeId, (config) => ({ ...config, duration_sec: next }));
    }
  };

  const durationOptions = caps?.video.supported_durations ?? [];
  const indexed = durationOptions.length > 0;
  const sliderMin = indexed ? 0 : (caps?.video.min_sec ?? 0);
  const sliderMax = indexed ? durationOptions.length - 1 : (caps?.video.max_sec ?? 0);
  const sliderValue = seconds === null ? sliderMin : indexed ? durationOptions.indexOf(seconds) : seconds;
  const sliderPct = 100 * (sliderValue - sliderMin) / Math.max(1, sliderMax - sliderMin);

  return (
    <>
      <div
        className={`designer-media-settings${editingLocked ? ' designer-edit-control' : ''}`}
        ref={rootRef}
        data-media-type={nodeType}
      >
        <button
          type="button"
          className={`designer-media-settings__trigger${open ? ' is-open' : ''}`}
          data-testid="designer-media-settings-trigger"
          aria-haspopup="dialog"
          aria-expanded={open}
          title={isVideo ? t('designer.mediaSettings.videoTitle') : t('designer.mediaSettings.imageTitle')}
          disabled={!caps || editingLocked}
          onClick={() => {
            if (editingLocked) return;
            setOpen((prev) => !prev);
          }}
        >
          <span className="designer-media-settings__summary">{summary}</span>
          <ChevronUp size={14} aria-hidden />
        </button>
        {open && caps && video && image ? (
          <div
            className="designer-media-settings__popover"
            role="dialog"
            aria-label={isVideo ? t('designer.mediaSettings.videoTitle') : t('designer.mediaSettings.imageTitle')}
            data-testid="designer-media-settings"
          >
            <ChoiceGroup
              label={t('designer.toolbar.aspectRatio')}
              options={isVideo ? caps.video.ratios : caps.image.ratios}
              value={isVideo ? video.aspect_ratio : image.aspect_ratio}
              disabled={saving || editingLocked}
              testId={isVideo ? 'designer-media-settings-video-ratio' : 'designer-media-settings-image-ratio'}
              showAspectIcons
              onSelect={(aspect_ratio) =>
                apply(isVideo ? { video_settings: { aspect_ratio } } : { image_settings: { aspect_ratio } })
              }
            />
            <ChoiceGroup
              label={t('designer.toolbar.resolution')}
              options={isVideo ? caps.video.resolutions : caps.image.resolutions}
              value={isVideo ? video.resolution : image.resolution}
              disabled={saving || editingLocked}
              testId={isVideo ? 'designer-media-settings-video-resolution' : 'designer-media-settings-image-resolution'}
              onSelect={(resolution) =>
                apply(isVideo ? { video_settings: { resolution } } : { image_settings: { resolution } })
              }
            />
            {seconds !== null ? (
              <div className="designer-media-settings__field" data-testid="designer-media-settings-video-duration">
                <span className="designer-media-settings__label">{t('designer.toolbar.duration')}</span>
                <div className="designer-media-settings__duration-row">
                  <input
                    type="range"
                    className="designer-media-settings__slider"
                    style={{ '--designer-slider-pct': `${sliderPct}%` } as CSSProperties}
                    min={sliderMin}
                    max={sliderMax}
                    step={1}
                    value={sliderValue}
                    aria-valuetext={String(seconds)}
                    disabled={editingLocked}
                    aria-label={t('designer.toolbar.duration')}
                    onChange={(event) => {
                      if (editingLocked) return;
                      const value = Number(event.target.value);
                      const next = indexed ? durationOptions[value] : value;
                      updateNodeConfig(nodeId, (config) => ({ ...config, duration_sec: next }));
                    }}
                  />
                  <label className="designer-media-settings__duration-value">
                    <input
                      type="text"
                      inputMode="numeric"
                      className="designer-media-settings__duration-input"
                      value={durationDraft}
                      disabled={editingLocked}
                      data-testid="designer-media-settings-video-duration-input"
                      aria-label={t('designer.toolbar.duration')}
                      onChange={(event) => setDurationDraft(event.target.value)}
                      onBlur={() => commitDuration(durationDraft)}
                      onKeyDown={(event: ReactKeyboardEvent<HTMLInputElement>) => {
                        if (event.key === 'Enter') {
                          event.preventDefault();
                          commitDuration(durationDraft);
                          event.currentTarget.blur();
                        }
                      }}
                    />
                    <span className="designer-media-settings__duration-unit">
                      {t('designer.mediaSettings.durationUnit')}
                    </span>
                  </label>
                </div>
              </div>
            ) : null}
            {error ? (
              <p className="designer-media-settings__error" data-testid="designer-media-settings-error">
                {error}
              </p>
            ) : null}
          </div>
        ) : null}
      </div>
      <div className="designer-media-settings__model-menu" ref={modelRootRef}>
        <button
          type="button"
          className={`designer-media-settings__trigger${modelOpen ? ' is-open' : ''}`}
          data-testid="designer-media-settings-model"
          aria-haspopup="dialog"
          aria-expanded={modelOpen}
          title={modelLabel}
          disabled={editingLocked}
          onClick={() => {
            if (editingLocked) return;
            setModelOpen((prev) => !prev);
          }}
        >
          <span className="designer-media-settings__summary">{modelLabel}</span>
          <ChevronUp size={14} aria-hidden />
        </button>
        {modelOpen ? (
          <div
            className="designer-media-settings__model-popover"
            role="dialog"
            aria-label={t(`designer.modelConfiguration.${modelSlot}`)}
            data-testid="designer-node-model-menu"
          >
            <DesignGenerationModelList
              slot={modelSlot}
              models={generation.snapshot?.models ?? []}
              selectedId={generation.selection[modelSlot]}
              loading={generation.loading}
              failed={generation.failed}
              disabled={editingLocked}
              selectError={generation.selectError}
              onSelect={(modelId) => { void generation.select(modelSlot, modelId); }}
              onRetry={() => { void generation.reload(); }}
              testIdPrefix="designer-node-model"
            />
            <button
              type="button"
              className="model-select__add-btn"
              data-testid="designer-node-model-add"
              onClick={() => {
                setModelOpen(false);
                requestSettingsModule('models', 'multimodal');
              }}
            >
              <Plus size={14} aria-hidden />
              {t('designer.modelConfiguration.addModel')}
            </button>
          </div>
        ) : null}
      </div>
    </>
  );
}
