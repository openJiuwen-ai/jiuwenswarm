import { useTranslation } from 'react-i18next';
import type { PptSlideInfo } from '../../pptRsiApi';

interface SlideThumbRailProps {
  slides: PptSlideInfo[];
  activeIndex: number;
  onSelect: (index: number) => void;
}

export function SlideThumbRail({ slides, activeIndex, onSelect }: SlideThumbRailProps) {
  const { t } = useTranslation();

  return (
    <aside className="rsi-ppt-rail" aria-label={t('rsi.pptWorkbench.slides')}>
      <div className="rsi-ppt-rail__label">{t('rsi.pptWorkbench.slides')}</div>
      <div className="rsi-ppt-rail__list">
        {slides.map((slide) => {
          const active = slide.index === activeIndex;
          return (
            <button
              key={slide.index}
              type="button"
              className={'rsi-ppt-thumb' + (active ? ' is-active' : '')}
              onClick={() => onSelect(slide.index)}
            >
              <div className="rsi-ppt-thumb__preview">
                {slide.thumb_url ? (
                  <img src={slide.thumb_url} alt="" />
                ) : (
                  <span>{slide.title}</span>
                )}
              </div>
              <div className="rsi-ppt-thumb__meta">
                <div className="rsi-ppt-thumb__idx">{slide.index + 1}</div>
                <div className="rsi-ppt-thumb__name">{slide.title}</div>
                {slide.locked ? (
                  <div className="rsi-ppt-thumb__lock">{t('rsi.pptWorkbench.accepted')}</div>
                ) : null}
              </div>
            </button>
          );
        })}
      </div>
    </aside>
  );
}
