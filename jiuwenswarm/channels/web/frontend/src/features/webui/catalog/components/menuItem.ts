import type { WebUIPropRule } from '../types.ts';
import { array, bool, component, noData, number, nil, object, text, token, unique } from './shared.ts';
import { hasNonEmptyLocalizedText, localizedTextRule } from './localizedText.ts';
import { WEBUI_ICON_NAMES } from '../../icons/names.ts';
import { utf8ByteLength } from '../../protocol/utils.ts';

function exceedsByteLimit(value: unknown, maxBytes: number): boolean {
  const texts = typeof value === 'string' ? [value] : Object.values(value as Record<string, string>);
  return texts.some((entry) => utf8ByteLength(entry) > maxBytes);
}

const orderRule: WebUIPropRule = { kind: 'number', integer: true, min: -10000, max: 10000 };

const menuPolicyRule = object({
  enableOverflow: bool,
  maxVisible: { kind: 'number', integer: true, min: 1, max: 20 },
  orderOverrides: array(object(
    {
      builtin: { kind: 'string', maxBytes: 200 },
      order: orderRule,
    },
    ['builtin', 'order'],
  )),
  priority: orderRule,
});

const jsonValueRule: WebUIPropRule = {
  kind: 'lazy',
  get: () => ({
    kind: 'union',
    choices: [
      nil,
      bool,
      number,
      text,
      { kind: 'array', item: jsonValueRule },
      { kind: 'record', value: jsonValueRule },
    ],
  }),
};

/** Structured root declaration for application.menu; rendered directly by the host navigation rail. */
export const menuItemRule = component(
  'MenuItem',
  {
    title: localizedTextRule,
    icon: token(...WEBUI_ICON_NAMES),
    order: orderRule,
    disabled: bool,
    opensMainPage: bool,
    menuPolicy: menuPolicyRule,
    extra: { kind: 'record', value: jsonValueRule },
  },
  {
    required: ['title', 'icon'],
    events: { 'ui.click': noData },
    validate(props) {
      if (!hasNonEmptyLocalizedText(props.title)) return 'MenuItem title is required';
      if (exceedsByteLimit(props.title, 200)) return 'MenuItem title is too long';
      const menuPolicy = props.menuPolicy as Record<string, unknown> | undefined;
      const overrides = menuPolicy?.orderOverrides;
      if (Array.isArray(overrides)) {
        const builtins = overrides.map((entry) => (entry as Record<string, unknown>).builtin);
        if (
          builtins.some(
            (name) =>
              typeof name !== 'string'
              || !name.trim()
              || name.trim() !== name
              || utf8ByteLength(name) > 200
              || name === '__proto__'
              || name === 'constructor'
              || name === 'prototype',
          )
          || !unique(builtins)
        ) {
          return 'MenuItem menuPolicy.orderOverrides is invalid';
        }
      }
      return null;
    },
  },
);
