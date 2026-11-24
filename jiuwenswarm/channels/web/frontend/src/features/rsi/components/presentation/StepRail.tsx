export type PptStep = 'brief' | 'outline' | 'content' | 'optimize';

const STEPS: { id: PptStep; label: string }[] = [
  { id: 'brief', label: '问卷' },
  { id: 'outline', label: '大纲' },
  { id: 'content', label: '内容' },
  { id: 'optimize', label: '优化' },
];

export function stepRank(step: PptStep): number {
  return STEPS.findIndex(item => item.id === step);
}

export function serverStep(input: {
  waitReason?: string | null;
  flowStatus?: string | null;
  insightPending?: boolean;
  hasDeck?: boolean;
}): PptStep {
  const waitReason = input.waitReason ?? '';
  const flowStatus = input.flowStatus ?? '';
  if (waitReason === 'outline' || flowStatus === 'OUTLINE') return 'outline';
  if (waitReason === 'content' || flowStatus === 'CONTENT') return 'content';
  if (input.insightPending || waitReason === 'brief_questions' || flowStatus === 'BRIEF_ALIGN') return 'brief';
  if (!flowStatus && !waitReason && !input.hasDeck) return 'brief';
  return 'optimize';
}

function StepIcon({ id }: { id: PptStep }) {
  if (id === 'brief') {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M7 4.5h7.2L19 9.2V19.5H7z" />
        <path d="M14 4.8V9h4.2" />
        <path d="M9.5 13h5M9.5 16h3.5" />
      </svg>
    );
  }
  if (id === 'outline') {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M8 7h9M8 12h9M8 17h6" />
        <path d="M5.5 7h.01M5.5 12h.01M5.5 17h.01" />
      </svg>
    );
  }
  if (id === 'content') {
    return (
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M6 6.5h12v11H6z" />
        <path d="M8.5 10h7M8.5 13h7M8.5 16h4" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d="M12 5.5 13.8 10h4.7l-3.8 2.8 1.5 4.7L12 14.8 7.8 17.5l1.5-4.7L5.5 10h4.7z" />
    </svg>
  );
}

export function StepRail({
  step,
  viewing = null,
  onSelect,
}: {
  step: PptStep;
  viewing?: PptStep | null;
  onSelect?: (step: PptStep) => void;
}) {
  const current = stepRank(step);
  return (
    <nav className="rsi-ppt-steps" aria-label="演示文稿步骤">
      <ol>
        {STEPS.map((item, index) => {
          const state = index < current ? 'is-done' : index === current ? 'is-current' : 'is-upcoming';
          const looking = viewing === item.id;
          const openable = index <= current && Boolean(onSelect);
          const body = (
            <>
              <span className="rsi-ppt-steps__icon">
                <StepIcon id={item.id} />
              </span>
              <span className="rsi-ppt-steps__label">{item.label}</span>
            </>
          );
          return (
            <li
              key={item.id}
              className={`${state}${looking ? ' is-viewing' : ''}`}
              aria-current={index === current ? 'step' : undefined}
            >
              {openable ? (
                <button
                  type="button"
                  className="rsi-ppt-steps__button"
                  aria-pressed={looking || (index === current && !viewing)}
                  onClick={() => onSelect?.(item.id)}
                >
                  {body}
                </button>
              ) : body}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
