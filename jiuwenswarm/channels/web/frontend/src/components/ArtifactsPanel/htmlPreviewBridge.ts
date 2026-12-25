/**
 * Host-opened external links for the sandboxed HTML artifact preview.
 *
 * The preview iframe keeps ``HTML_PREVIEW_SANDBOX`` (opaque origin, no escaping
 * popups). A tab opened from inside the frame inherits that sandbox, so an
 * intranet page opened from an artifact link cannot use its own cookies or
 * submit an SSO login form. The preview document therefore asks the host page
 * to open http(s) links instead; the host validates the request and opens the
 * link as an ordinary, unsandboxed top-level tab without an opener.
 */

/**
 * Same directives as the ``/file-api`` inline document policy. ``sandbox`` is
 * not supported in a ``<meta>`` policy; the iframe ``sandbox`` attribute
 * (``HTML_PREVIEW_SANDBOX``) supplies it, so both together match the header.
 */
export const HTML_PREVIEW_DOCUMENT_CSP =
  "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; base-uri 'none'; form-action 'none'";

export const HTML_PREVIEW_OPEN_LINK_MESSAGE = 'jiuwenswarm:artifact-html-open-link';

/** Clicks older than this no longer count as the reason for a ``window.open`` call. */
const USER_CLICK_WINDOW_MS = 500;

/**
 * Accept only absolute http(s) URLs on another origin. Relative URLs are
 * rejected rather than resolved, because the srcdoc document would resolve them
 * against the host page and turn them into same-origin requests.
 */
export function resolveAllowedExternalLink(rawHref: string, hostOrigin: string): string | null {
  let url: URL;
  let host: string;
  try {
    url = new URL(rawHref);
    host = new URL(hostOrigin).origin;
  } catch {
    return null;
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
  if (url.origin === host) return null;
  return url.href;
}

export function createPreviewBridgeToken(): string {
  const cryptoApi = globalThis.crypto;
  if (typeof cryptoApi?.randomUUID === 'function') return cryptoApi.randomUUID();
  if (typeof cryptoApi?.getRandomValues === 'function') {
    const bytes = cryptoApi.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}

function scriptLiteral(value: string): string {
  // JSON keeps the value a plain string; escaping "<" keeps "</script>" out of the inline script.
  return JSON.stringify(value).replace(/</g, '\\u003c');
}

function bridgeScript(bridgeToken: string): string {
  return `(function () {
  var MESSAGE_TYPE = ${scriptLiteral(HTML_PREVIEW_OPEN_LINK_MESSAGE)};
  var TOKEN = ${scriptLiteral(bridgeToken)};
  var CLICK_WINDOW_MS = ${USER_CLICK_WINDOW_MS};
  var XLINK_NS = 'http://www.w3.org/1999/xlink';
  var UrlCtor = window.URL;
  var host = window.parent;
  var nativeOpen = window.open;
  var lastTrustedClickAt = -Infinity;
  if (document.currentScript) document.currentScript.remove();

  function externalHref(raw) {
    if (raw === null || raw === undefined) return null;
    var text = String(raw).trim();
    if (!text) return null;
    var parsed;
    try {
      parsed = new UrlCtor(text);
    } catch (error) {
      return null;
    }
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null;
  }

  function isAbsolute(text) {
    try {
      new UrlCtor(text);
      return true;
    } catch (error) {
      return false;
    }
  }

  function askHostToOpen(href) {
    host.postMessage({ type: MESSAGE_TYPE, token: TOKEN, href: href }, '*');
  }

  function isPlainPrimaryClick(event) {
    return !event.defaultPrevented && event.button === 0 &&
      !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;
  }

  function linkHref(event) {
    var node = event.target;
    if (node && node.nodeType !== 1) node = node.parentElement;
    var anchor = node && typeof node.closest === 'function' ? node.closest('a') : null;
    if (!anchor || anchor.hasAttribute('download')) return null;
    var rawHref = anchor.getAttribute('href');
    if (rawHref === null) rawHref = anchor.getAttributeNS(XLINK_NS, 'href');
    return rawHref === null ? null : rawHref.trim();
  }

  document.addEventListener('click', function (event) {
    if (event.isTrusted !== true) return;
    lastTrustedClickAt = Date.now();
    if (!isPlainPrimaryClick(event)) return;
    var rawHref = linkHref(event);
    if (!rawHref || rawHref.charAt(0) === '#') return;
    var href = externalHref(rawHref);
    if (!href) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    askHostToOpen(href);
  }, true);

  // A srcdoc document resolves relative URLs against the host page, so a native
  // click on "#section" or "page.html" would load the host app inside the frame.
  // Runs last so that the artifact's own link handlers still take precedence.
  window.addEventListener('click', function (event) {
    if (!isPlainPrimaryClick(event)) return;
    var rawHref = linkHref(event);
    if (rawHref === null) return;
    if (rawHref.charAt(0) === '#') {
      event.preventDefault();
      location.hash = rawHref.slice(1);
    } else if (!isAbsolute(rawHref)) {
      event.preventDefault();
    }
  });

  window.open = function (url) {
    var href = Date.now() - lastTrustedClickAt <= CLICK_WINDOW_MS ? externalHref(url) : null;
    if (!href) return nativeOpen.apply(window, arguments);
    askHostToOpen(href);
    return null;
  };
})();`;
}

function insertAt(source: string, index: number, value: string): string {
  return source.slice(0, index) + value + source.slice(index);
}

/**
 * Prepend the document policy and the link bridge to artifact HTML so both take
 * effect before any artifact script runs. The original markup is kept as is.
 */
export function buildSandboxedHtmlPreviewDocument(rawHtml: string, bridgeToken: string): string {
  const injection =
    `<meta http-equiv="Content-Security-Policy" content="${HTML_PREVIEW_DOCUMENT_CSP}">` +
    `<script>${bridgeScript(bridgeToken)}</script>`;
  const head = /<head(?=[\s/>])[^>]*>/i.exec(rawHtml);
  if (head) return insertAt(rawHtml, head.index + head[0].length, injection);
  const html = /<html(?=[\s/>])[^>]*>/i.exec(rawHtml);
  if (html) return insertAt(rawHtml, html.index + html[0].length, `<head>${injection}</head>`);
  const doctype = /^\s*<!doctype[^>]*>/i.exec(rawHtml);
  return insertAt(rawHtml, doctype ? doctype[0].length : 0, `<head>${injection}</head>`);
}
