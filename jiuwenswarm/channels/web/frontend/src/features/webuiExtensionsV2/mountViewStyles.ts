import selectorParser from 'postcss-selector-parser';
import type { ViewStyles } from './viewStyles';

export const viewStyleBoundary = 'webui-extension-style-boundary';

/** Constrain the matched element itself, even for a selector such as ":scope + button". */
function scopeSelector(selectorText: string, scope: string): string {
  const root = '.' + CSS.escape(scope);
  const nested = root + ' .' + viewStyleBoundary;
  const guard = ':where(' + root + ',' + root + ' *):not(:where(' + nested + ',' + nested + ' *))';
  const list = selectorParser().astSync(selectorText);
  list.walkPseudos((pseudo) => {
    if (pseudo.value === ':scope') pseudo.replaceWith(selectorParser.className({ value: scope }));
  });
  return list.nodes.map((selector) => {
    const element = selector.nodes.findIndex((node) => selectorParser.isPseudoElement(node));
    if (element === -1) return selector.toString() + guard;
    // A pseudo-element's subject is its originating element. Insert the guard before ::before, etc.
    if (selector.nodes.slice(element).some((node) => node.type === 'combinator')) {
      throw new Error('A WebUI view selector may end only in a pseudo-element of its subject');
    }
    const parts = selector.nodes.map((node) => node.toString());
    parts.splice(element, 0, guard);
    return parts.join('');
  }).join(',');
}

function scopeRules(rules: CSSRuleList, scope: string): string {
  return Array.from(rules, (rule) => {
    if (rule instanceof CSSStyleRule) {
      if (rule.cssRules?.length) throw new Error('Nested style selectors are not supported in WebUI views');
      return scopeSelector(rule.selectorText, scope) + '{' + rule.style.cssText + '}';
    }
    if (rule instanceof CSSMediaRule || rule instanceof CSSSupportsRule) {
      const prefix = rule instanceof CSSMediaRule ? '@media ' : '@supports ';
      return prefix + rule.conditionText + '{' + scopeRules(rule.cssRules, scope) + '}';
    }
    throw new Error('A WebUI view stylesheet may contain style, media and supports rules');
  }).join('\n');
}

/** Only this mount and its portals share a scope and aliases for the package's font families. */
export async function mountViewStyles(styles: ViewStyles, scope: string, signal: AbortSignal): Promise<void> {
  signal.throwIfAborted();
  const sheet = new CSSStyleSheet();
  const fontFamily = (family: string) => scope + '-font-' + family;
  const variables = [...new Set(styles.fonts.map(({ family }) => family))]
    .map((family) => '--webui-font-' + family + ': "' + fontFamily(family) + '";').join('');
  // Let the browser parse one group into its CSSOM, then emit only checked and scoped rules.
  // The parsing sheet is never adopted. Chromium 107 supports these selectors and constructable sheets.
  const input = new CSSStyleSheet();
  input.insertRule('@media all {:scope {' + variables + '}' + styles.css + '}');
  sheet.replaceSync(scopeRules((input.cssRules[0] as CSSMediaRule).cssRules, scope));
  const faces = styles.fonts.map(({ family, url, weight }) =>
    new FontFace(fontFamily(family), 'url(' + JSON.stringify(url) + ') format("woff2")', { weight: String(weight) }));
  await Promise.all(faces.map((face) => face.load()));
  signal.throwIfAborted();
  faces.forEach((face) => document.fonts.add(face));
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  signal.addEventListener('abort', () => {
    document.adoptedStyleSheets = document.adoptedStyleSheets.filter((other) => other !== sheet);
    faces.forEach((face) => document.fonts.delete(face));
  }, { once: true });
}
