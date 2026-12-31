import { createPortal } from 'react-dom';

interface BatchResultDialogProps {
  title: string;
  summary?: string;
  guide: string;
  items: Array<{ id: string; text: string }>;
  closeLabel: string;
  onClose: () => void;
}

/** Shows the failed items of a batch action so the user can retry them manually. */
export function BatchResultDialog({
  title,
  summary,
  guide,
  items,
  closeLabel,
  onClose,
}: BatchResultDialogProps) {
  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-overlay-cron-dialog"
      data-testid="connector-market-batch-result-dialog"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="w-[420px] max-w-[calc(100vw-32px)] rounded-2xl bg-popover p-6 shadow-xl"
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <h2
          className="mb-2 text-[15px] font-semibold text-text"
          data-testid="connector-market-batch-result-title"
        >
          {title}
        </h2>
        {summary && (
          <p
            className="mb-1 text-[13px] leading-5 text-text-muted"
            data-testid="connector-market-batch-result-summary"
          >
            {summary}
          </p>
        )}
        <p
          className="mb-3 text-[13px] leading-5 text-text-muted"
          data-testid="connector-market-batch-result-guide"
        >
          {guide}
        </p>
        <ul
          className="mb-5 max-h-52 overflow-y-auto rounded-lg border border-border px-3 py-2 text-[13px] leading-5 text-text"
          data-testid="connector-market-batch-result-list"
        >
          {items.map((item, index) => (
            <li
              key={`${item.id}-${index}`}
              className="break-words py-0.5"
              data-testid="connector-market-batch-result-item"
              data-variant={item.id}
            >
              {item.text}
            </li>
          ))}
        </ul>
        <div className="flex items-center justify-end">
          <button
            type="button"
            onClick={onClose}
            className="flex h-8 items-center justify-center rounded-lg bg-text px-3 text-[13px] text-text-inverse hover:opacity-90"
            data-testid="connector-market-batch-result-close"
          >
            {closeLabel}
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
