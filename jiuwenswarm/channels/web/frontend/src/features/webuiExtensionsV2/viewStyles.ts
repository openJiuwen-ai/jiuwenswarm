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

// In a shorthand each non-name component takes its first matching token.
// For example, "ease linear" uses ease for timing and linear as the name.
function animationComponent(node: parseValue.Node) {
  if (node.type === 'function') {
    if (/^(linear|steps|cubic-bezier)$/i.test(node.value)) return 'timing';
    return;
  }
  if (node.type !== 'word') return;
  const word = node.value.toLowerCase();
  if (['linear', 'ease', 'ease-in', 'ease-out', 'ease-in-out', 'step-start', 'step-end'].includes(word)) return 'timing';
  if (['normal', 'reverse', 'alternate', 'alternate-reverse'].includes(word)) return 'direction';
  if (['none', 'forwards', 'backwards', 'both'].includes(word)) return 'fill';
  if (word === 'running' || word === 'paused') return 'play';
  const dimension = parseValue.unit(word);
  if (word === 'infinite' || (dimension && !dimension.unit)) return 'iterations';
  if (word === 'auto' || (dimension && ['s', 'ms'].includes(dimension.unit))) return 'duration';
}

function scopeAnimationNames(nodes: parseValue.Node[], names: Map<string, string>, occupied?: Set<string>) {
  for (const node of nodes) {
    if (node.type === 'div' && node.value === ',') {
      occupied?.clear();
      continue;
    }
    if (node.type === 'function' && node.value.toLowerCase() === 'var') {
      // The variable is resolved at runtime. Only its fallback is part of the stylesheet.
      const comma = node.nodes.findIndex((part) => part.type === 'div' && part.value === ',');
      if (comma !== -1) scopeAnimationNames(node.nodes.slice(comma + 1), names, occupied);
      continue;
    }
    const component = occupied && animationComponent(node);
    if (occupied && component && !occupied.has(component)) {
      occupied.add(component);
    } else if (node.type === 'word' || node.type === 'string') {
      node.value = names.get(node.value) ?? node.value;
    }
  }
}

function prepareAnimation(decl: Declaration, names: Map<string, string>) {
  // Prefer the browser's parsed names. Shorthands with var() have no longhands until computed-value time.
  const shorthand = decl.prop.toLowerCase().endsWith('-name') ? undefined : document.createElement('span').style;
  if (shorthand) shorthand.animation = decl.value;
  const value = parseValue(shorthand?.animationName || decl.value);
  scopeAnimationNames(value.nodes, names, shorthand && !shorthand.animationName ? new Set() : undefined);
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

function prepareDeclaration(decl: Declaration, names: Map<string, string>, assetUrl: (path: string) => string) {
  if (/^(?:-webkit-)?animation(?:-name)?$/i.test(decl.prop)) {
    if (names.size) prepareAnimation(decl, names);
    return;
  }
  if (!/(?:url|image-set)\(/i.test(decl.value)) return;
  const value = parseValue(decl.value);
  value.walk((node) => {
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
    }
  });
  decl.value = value.toString();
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
