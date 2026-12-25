import contract from '@webui-resources/components/presentation.json';
import type { WebUIComponentRule, WebUIPropRule } from './types.ts';
import { boxRule } from './components/box.ts';
import { number, object, text, union, validURL } from './components/shared.ts';

const presentation = contract.components;

function usesScopeClass(value: unknown): boolean {
  if (typeof value === 'string') return value.split(/\s+/).some((token) => token.startsWith(contract.scopeClassPrefix));
  return !!value && typeof value === 'object' && Object.values(value).some(usesScopeClass);
}

interface Presentation {
  regions?: string[];
  popup?: string[];
  semanticOnly?: boolean;
  serviceStyles?: object;
}

const pageStyle: WebUIPropRule = { kind: 'record', value: union(text, number) };
const boxStyle = boxRule.props.style;
if (boxStyle.kind !== 'object') throw new Error('Expected the shared Box style fields');
const { backgroundImage: _image, ...safeFields } = boxStyle.fields;
const serviceStyle = object(safeFields);

function regions(spec: Presentation, value: WebUIPropRule) {
  const fields = (names: string[]) => Object.fromEntries(names.map((name) => [name, value]));
  return object({ ...fields(spec.regions ?? []), ...(spec.popup && { popup: object(fields(spec.popup)) }) });
}

function checkDimensions(props: Readonly<Record<string, unknown>>) {
  const { popup, ...styles } = (props.styles ?? {}) as Record<string, object>;
  for (const style of [props.style, ...Object.values(styles), ...Object.values(popup ?? {})]) {
    if (style && boxRule.validate?.({ style })) return 'invalid style dimension';
  }
  return null;
}

/** Only the page source selects the page catalog. A field in a wire payload cannot opt into it. */
export function withPresentation(rule: WebUIComponentRule, page: boolean): WebUIComponentRule {
  if (!Object.hasOwn(presentation, rule.name)) return rule;
  const spec: Presentation = presentation[rule.name as keyof typeof presentation];
  const style = page ? pageStyle : serviceStyle;
  const props = { ...rule.props };
  if (!spec.semanticOnly) {
    props.className = text;
    if (page || !props.style) props.style = style;
  }
  if (spec.regions) {
    props.classNames = regions(spec, text);
    props.styles = !page && spec.serviceStyles ? (spec.serviceStyles as WebUIPropRule) : regions(spec, style);
  }
  return {
    ...rule,
    props,
    validate(values) {
      if (usesScopeClass(values.className) || usesScopeClass(values.classNames)) return 'reserved view scope class';
      if (!page) {
        const error = rule.validate?.(values);
        // Existing style declarations already validate their own dimensions and formats.
        if (error || rule.props.style) return error ?? null;
        return checkDimensions(values);
      }
      const { style: inline, styles: _styles, ...other } = values;
      if (rule.name === 'Box') {
        const image = (inline as Record<string, unknown> | undefined)?.backgroundImage;
        if (image !== undefined && !validURL(image)) return 'invalid Box background URL';
      }
      return rule.validate?.(other) ?? null;
    },
  };
}
