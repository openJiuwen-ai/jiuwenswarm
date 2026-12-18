/**
 * Host clipboard write shared by Web UI copy controls. Success feedback stays
 * with each control; this helper only reports whether the host accepted a write.
 */

/**
 * Write text to the host clipboard, preferring the async Clipboard API and
 * falling back to `execCommand('copy')` on hosts (jsdom, insecure contexts)
 * that omit it.
 * @param text - the exact text to place on the clipboard.
 * @param options.preferSync - try the copy command within the click gesture before awaiting permission.
 * @returns true only when the host accepted a write.
 */
export async function writeClipboard(text: string, options: { preferSync?: boolean } = {}): Promise<boolean> {
  const { preferSync = false } = options;
  if (preferSync && writeClipboardFallback(text)) return true;

  // lib.dom types clipboard non-optional, but insecure contexts omit it —
  // that runtime gap is exactly what this guard detects.
  /* oxlint-disable-next-line typescript/no-unnecessary-condition */
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Denied after a native dialog (common in Electron) — fall through.
    }
  }
  return !preferSync && writeClipboardFallback(text);
}

/** Copy within the owning document, keeping modal focus and reporting the actual result. */
export function writeClipboardFallback(text: string, targetDocument: Document = document): boolean {
  // Best-effort when the async API is missing or rejected; deprecated but retained.
  /* oxlint-disable typescript/no-deprecated */
  const exec = typeof targetDocument.execCommand === 'function'
    ? targetDocument.execCommand.bind(targetDocument)
    : undefined;
  if (exec === undefined) return false;
  const focused = targetDocument.activeElement as HTMLElement | null;
  const container = focused?.closest('dialog[open]') ?? targetDocument.body;
  const el = targetDocument.createElement('textarea');
  el.value = text;
  el.setAttribute('readonly', '');
  el.style.position = 'fixed';
  el.style.left = '-9999px';
  container.appendChild(el);
  try {
    el.focus({ preventScroll: true });
    el.select();
    return exec('copy');
  } catch {
    return false;
  } finally {
    el.remove();
    focused?.focus?.({ preventScroll: true });
  }
  /* oxlint-enable typescript/no-deprecated */
}
