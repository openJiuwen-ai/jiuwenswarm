import form from '@webui-resources/components/form.json';
import item from '@webui-resources/components/form-item.json';
import fields from '@webui-resources/components/form-fields.json';
import type { WebUIComponentRule } from '../types.ts';
import { checkPropValue } from '../../protocol/checkPropValue.ts';
import { DEFAULT_WEBUI_LIMITS } from '../../protocol/limits.ts';
import { boxRule } from './box.ts';
import { hasNonEmptyLocalizedText } from './localizedText.ts';

export function fieldBinding(component: string) {
  return Object.hasOwn(fields, component) ? fields[component as keyof typeof fields] : undefined;
}

function validatePresentation(props: Readonly<Record<string, unknown>>) {
  if (props.validateTrigger === true) return 'invalid validateTrigger';
  const styles = [props.style, ...Object.values(props.styles ?? {})];
  for (const style of styles) {
    if (style === undefined) continue;
    if (
      Object.hasOwn(style as object, 'backgroundImage') ||
      checkPropValue(boxRule.props.style, style, DEFAULT_WEBUI_LIMITS) ||
      boxRule.validate?.({ style })
    ) {
      return 'invalid form style';
    }
  }
  return null;
}

export const formRule: WebUIComponentRule = {
  ...(form as WebUIComponentRule),
  validate(props) {
    if ([props.name, props.id].some((value) => typeof value === 'string' && !value.trim()))
      return 'invalid form identifier';
    return validatePresentation(props);
  },
};

export const formItemRule: WebUIComponentRule = {
  ...(item as WebUIComponentRule),
  validate(props) {
    const name = props.name;
    if (typeof name === 'string' && (!name.trim() || ['__proto__', 'constructor', 'prototype'].includes(name))) {
      return 'invalid field name';
    }
    for (const rule of (props.rules ?? []) as Record<string, unknown>[]) {
      if (
        !Object.keys(rule).some((key) => key !== 'message' && key !== 'warningOnly') ||
        (rule.message !== undefined && !hasNonEmptyLocalizedText(rule.message))
      )
        return 'invalid form rule';
      if (typeof rule.min === 'number' && typeof rule.max === 'number' && rule.min > rule.max) {
        return 'minimum exceeds maximum';
      }
      if (typeof rule.pattern === 'string') {
        try {
          new RegExp(rule.pattern);
        } catch {
          return 'invalid regular expression';
        }
      }
    }
    return validatePresentation(props);
  },
};
