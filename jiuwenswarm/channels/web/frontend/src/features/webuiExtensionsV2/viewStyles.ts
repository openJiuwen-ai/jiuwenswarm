import postcss, { type AtRule, type Declaration } from 'postcss';
import nested from 'postcss-nested';
import selectorParser from 'postcss-selector-parser';
import parseValue from 'postcss-value-parser';

import { scopeClassPrefix } from '@webui-resources/components/presentation.json';

const boundary = scopeClassPrefix + 'boundary';
let sequence = 0;

function scopeSelectors(source: string, scope: string): string {
  // Limit the subject itself, even in a sibling selector. A portal can be inside its own view.
  const root = '.' + scope;
  const child = root + ' .' + boundary + ':not(' + root + ')';
  const guard = ':where(' + root + ',' + root + ' *):not(:where(' + child + ',' + child + ' *))';
  const list = selectorParser().astSync(source, { lossless: false });
  list.walkPseudos((node) => {
    if (node.value === ':scope') node.replaceWith(selectorParser.className({ value: scope }));
  });
  return list.nodes
    .map((selector) => {
      const pseudo = selector.nodes.findIndex((node) => selectorParser.isPseudoElement(node));
      const parts = selector.nodes.map((node) => node.toString());
      if (pseudo !== -1 && selector.nodes.slice(pseudo).some((node) => node.type === 'combinator')) {
        throw new Error('Invalid view pseudo-element selector');
      }
      parts.splice(pseudo === -1 ? parts.length : pseudo, 0, guard);
      return parts.join('');
    })
    .join(',');
}

function keyframes(rule: AtRule) {
  return /^(?:-webkit-)?keyframes$/i.test(rule.name);
}

function resolveAsset(node: parseValue.Node | undefined, assetUrl: (path: string) => string) {
  if (!node || (node.type !== 'word' && node.type !== 'string')) throw new Error('Invalid CSS asset');
  if (/^(?:#|\/|[a-z][\w+.-]*:)/i.test(node.value)) return;
  const [file, suffix = ''] = node.value.split(/([?#].*)/);
  node.value = assetUrl(file.replace(/^\.\//, '')) + suffix;
}

function prepareDeclaration(decl: Declaration, names: Map<string, string>, assetUrl: (path: string) => string) {
  const animation = /^(?:-webkit-)?animation(?:-name)?$/i.test(decl.prop);
  if (!animation && !/(?:url|image-set)\(/i.test(decl.value)) return;
  // Let the browser disambiguate a keyframe called "linear" from a timing function.
  // Shorthands containing var() have no resolved longhands until computed-value time.
  const shorthand = animation && !decl.prop.endsWith('-name') ? document.createElement('span').style : undefined;
  if (shorthand) shorthand.animation = decl.value;
  const value = parseValue(shorthand?.animationName || decl.value);
  value.walk((node, index, siblings) => {
    if (node.type === 'function') {
      const call = node.value.toLowerCase();
      if (call === 'url') {
        resolveAsset(node.nodes[0], assetUrl);
        return false;
      }
      if (call === 'image-set' || call === '-webkit-image-set') {
        for (const child of node.nodes) {
          if (child.type === 'string') resolveAsset(child, assetUrl);
        }
      }
      // Only var() fallbacks can name keyframes inside an animation function.
      return !animation || call === 'var';
    }
    if (animation && (node.type === 'string' || node.type === 'word')) {
      if (
        siblings !== value.nodes &&
        !siblings.slice(0, index).some((part) => part.type === 'div' && part.value === ',')
      )
        return;
      node.value = names.get(node.value) ?? node.value;
    }
  });
  const result = value.toString();
  if (shorthand?.animationName) {
    if (result !== shorthand.animationName) {
      shorthand.animationName = result;
      decl.value = shorthand.animation;
    }
  } else {
    decl.value = result;
  }
}

/** Compile once per registered view. The returned closure belongs to this activation only. */
export function prepareViewStyles(css: string, assetUrl: (path: string) => string) {
  if (typeof css !== 'string') throw new Error('Expected view CSS text');
  const scope = scopeClassPrefix + sequence++;
  const tree = postcss([nested()]).process(css, { from: undefined }).root;
  const names = new Map<string, string>();
  tree.walkAtRules((rule) => {
    if (keyframes(rule)) {
      const value = parseValue(rule.params);
      const name = value.nodes[0];
      if (value.nodes.length !== 1 || (name.type !== 'word' && name.type !== 'string'))
        throw new Error('Invalid animation name');
      if (!names.has(name.value)) names.set(name.value, scope + '-animation-' + names.size);
      rule.params = names.get(name.value)!;
    } else if (!['media', 'supports', 'container'].includes(rule.name.toLowerCase()) || !rule.nodes) {
      throw new Error('Unsupported view at-rule: ' + rule.name);
    }
  });
  tree.walkRules((rule) => {
    if (rule.parent?.type === 'atrule' && keyframes(rule.parent)) return;
    rule.selector = scopeSelectors(rule.selector, scope);
  });
  tree.walkDecls((decl) => prepareDeclaration(decl, names, assetUrl));
  const content = tree.toString();
  let element: HTMLStyleElement | undefined;
  let references = 0;
  return (signal: AbortSignal) => {
    signal.throwIfAborted();
    if (!element) {
      element = document.createElement('style');
      element.textContent = content;
      document.head.append(element);
    }
    references += 1;
    signal.addEventListener(
      'abort',
      () => {
        if (--references === 0) {
          element?.remove();
          element = undefined;
        }
      },
      { once: true },
    );
    return scope + ' ' + boundary;
  };
}
