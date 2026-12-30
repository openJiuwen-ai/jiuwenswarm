/** The Portal document inside the frame, or null while it is another page or another origin. */
export function getPortalDocument(frame: HTMLIFrameElement): Document | null {
  const portal = frame.contentDocument;
  if (!portal || portal.location.origin !== frame.ownerDocument.location.origin) return null;
  return ['/portal', '/portal/'].includes(portal.location.pathname) ? portal : null;
}
