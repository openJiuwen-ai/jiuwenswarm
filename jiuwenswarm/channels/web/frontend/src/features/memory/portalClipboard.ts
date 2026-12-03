import { writeClipboardFallback } from '../../utils/writeClipboard';

const installedDocuments = new WeakSet<Document>();

/** Add a write-only compatibility layer to the same-origin Portal document. */
export function installPortalClipboard(frame: HTMLIFrameElement, failureMessage: string): void {
  const targetDocument = frame.contentDocument;
  if (!targetDocument || installedDocuments.has(targetDocument)) return;
  if (targetDocument.location.origin !== frame.ownerDocument.location.origin) return;
  if (!['/portal', '/portal/'].includes(targetDocument.location.pathname)) return;
  const targetNavigator = targetDocument.defaultView?.navigator;
  if (!targetNavigator) return;

  try {
    const clipboard = targetNavigator.clipboard;
    const nativeWrite = clipboard?.writeText?.bind(clipboard);
    const writeText = async (text: string): Promise<void> => {
      if (nativeWrite) {
        try {
          await nativeWrite(text);
          return;
        } catch {
          // Match Swarm's host copy controls when the native API is denied.
        }
      }
      if (!writeClipboardFallback(text, targetDocument)) {
        throw new DOMException(failureMessage, 'NotAllowedError');
      }
    };
    if (clipboard) {
      Object.defineProperty(clipboard, 'writeText', { configurable: true, value: writeText });
    } else {
      Object.defineProperty(targetNavigator, 'clipboard', { configurable: true, value: { writeText } });
    }
    installedDocuments.add(targetDocument);
  } catch {
    // A browser may expose immutable APIs; leave Portal's own error handling intact.
  }
}
