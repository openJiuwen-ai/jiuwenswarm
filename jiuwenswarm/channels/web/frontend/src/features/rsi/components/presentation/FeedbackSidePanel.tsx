import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { PptEvaluationSummary } from '../../pptRsiApi';

export interface PptFeedbackItem {
  id: string;
  title: string;
  text: string;
  createdAt: string;
  slideIndex?: number;
}

interface FeedbackSidePanelProps {
  evaluation: PptEvaluationSummary | null;
  openIssueCount: number;
  slideFeedback: PptFeedbackItem[];
  globalFeedback: PptFeedbackItem[];
  activeSlideIndex: number;
  focusTarget?: 'slide' | 'global' | null;
  toastMessage?: string | null;
  onSubmitSlideFeedback: (text: string) => void;
  onSubmitGlobalFeedback: (text: string) => void;
}

export function FeedbackSidePanel({
  evaluation,
  openIssueCount,
  slideFeedback,
  globalFeedback,
  activeSlideIndex,
  focusTarget = null,
  toastMessage = null,
  onSubmitSlideFeedback,
  onSubmitGlobalFeedback,
}: FeedbackSidePanelProps) {
  const { t } = useTranslation();
  const [slideDraft, setSlideDraft] = useState('');
  const [globalDraft, setGlobalDraft] = useState('');
  const slideRef = useRef<HTMLTextAreaElement>(null);
  const globalRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (focusTarget === 'slide') {
      document.getElementById('rsi-ppt-slide-feedback')?.scrollIntoView({
        behavior: 'smooth',
        block: 'nearest',
      });
      slideRef.current?.focus();
    } else if (focusTarget === 'global') {
      document.getElementById('rsi-ppt-global-feedback')?.scrollIntoView({
        behavior: 'smooth',
        block: 'nearest',
      });
      globalRef.current?.focus();
    }
  }, [focusTarget]);

  const submitSlide = () => {
    const text = slideDraft.trim();
    if (!text) return;
    onSubmitSlideFeedback(text);
    setSlideDraft('');
  };

  const submitGlobal = () => {
    const text = globalDraft.trim();
    if (!text) return;
    onSubmitGlobalFeedback(text);
    setGlobalDraft('');
  };

  return (
    <aside className="rsi-ppt-side" aria-label={t('rsi.pptWorkbench.pageFeedback')}>
      <section className="rsi-ppt-side__section">
        <div className="rsi-ppt-side__h">
          {t('rsi.pptWorkbench.pageIssues')}
          <span>{openIssueCount}</span>
        </div>
        <div className="rsi-ppt-side__empty">{t('rsi.pptWorkbench.noIssues')}</div>
      </section>

      <section
        className={'rsi-ppt-side__section' + (focusTarget === 'slide' ? ' is-focus' : '')}
        id="rsi-ppt-slide-feedback"
      >
        <div className="rsi-ppt-side__h">
          {t('rsi.pptWorkbench.pageFeedback')}
          <span>
            slide · {activeSlideIndex + 1}
          </span>
        </div>
        <label className="rsi-ppt-feedback-label" htmlFor="rsi-ppt-slide-feedback-input">
          {t('rsi.pptWorkbench.slideFeedbackInput')}
        </label>
        <textarea
          id="rsi-ppt-slide-feedback-input"
          ref={slideRef}
          className="rsi-ppt-feedback-input"
          rows={3}
          value={slideDraft}
          onChange={(event) => setSlideDraft(event.target.value)}
          placeholder={t('rsi.pptWorkbench.slideFeedbackPlaceholder')}
        />
        <button
          type="button"
          className="rsi-btn rsi-btn--primary rsi-ppt-feedback-submit"
          onClick={submitSlide}
          disabled={!slideDraft.trim()}
        >
          {t('rsi.pptWorkbench.submitFeedback')}
        </button>
        {slideFeedback.length === 0 ? (
          <div className="rsi-ppt-side__empty">{t('rsi.pptWorkbench.noSlideFeedback')}</div>
        ) : (
          <div className="rsi-ppt-feedback-list">
            {slideFeedback.map((item) => (
              <div key={item.id} className="rsi-ppt-feedback-item">
                <b>{item.title}</b>
                <span>{item.text}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="rsi-ppt-side__section">
        <div className="rsi-ppt-side__h">{t('rsi.pptWorkbench.scores')}</div>
        <div className="rsi-ppt-scores">
          <span>{t('rsi.pptWorkbench.totalScore')}</span>
          <b>{evaluation?.total_score ?? '—'}</b>
          <span>{t('rsi.pptWorkbench.scoreContent')}</span>
          <b>{evaluation?.content ?? '—'}</b>
          <span>{t('rsi.pptWorkbench.scoreVisual')}</span>
          <b>{evaluation?.visual ?? '—'}</b>
          <span>{t('rsi.pptWorkbench.scoreStory')}</span>
          <b>{evaluation?.story ?? '—'}</b>
        </div>
      </section>

      <section
        className={'rsi-ppt-side__section' + (focusTarget === 'global' ? ' is-focus' : '')}
        id="rsi-ppt-global-feedback"
      >
        <div className="rsi-ppt-side__h">
          {t('rsi.pptWorkbench.globalFeedback')}
          <span>global</span>
        </div>
        <label className="rsi-ppt-feedback-label" htmlFor="rsi-ppt-global-feedback-input">
          {t('rsi.pptWorkbench.globalFeedbackInput')}
        </label>
        <textarea
          id="rsi-ppt-global-feedback-input"
          ref={globalRef}
          className="rsi-ppt-feedback-input"
          rows={3}
          value={globalDraft}
          onChange={(event) => setGlobalDraft(event.target.value)}
          placeholder={t('rsi.pptWorkbench.globalFeedbackPlaceholder')}
        />
        <button
          type="button"
          className="rsi-btn rsi-btn--primary rsi-ppt-feedback-submit"
          onClick={submitGlobal}
          disabled={!globalDraft.trim()}
        >
          {t('rsi.pptWorkbench.submitFeedback')}
        </button>
        {globalFeedback.length === 0 ? (
          <div className="rsi-ppt-side__empty">{t('rsi.pptWorkbench.noGlobalFeedback')}</div>
        ) : (
          <div className="rsi-ppt-feedback-list">
            {globalFeedback.map((item) => (
              <div key={item.id} className="rsi-ppt-feedback-item">
                <b>{item.title}</b>
                <span>{item.text}</span>
              </div>
            ))}
          </div>
        )}
        {toastMessage ? <div className="rsi-ppt-side__toast">{toastMessage}</div> : null}
      </section>
    </aside>
  );
}
