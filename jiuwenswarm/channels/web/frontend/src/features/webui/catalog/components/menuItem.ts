import type { WebUIPropRule } from '../types.ts';
import { array, bool, component, noData, number, nil, object, text, token, unique } from './shared.ts';
import { hasNonEmptyLocalizedText, localizedTextRule } from './localizedText.ts';
import { WEBUI_ICON_NAMES } from '../../icons/names.ts';
import { utf8ByteLength } from '../../protocol/utils.ts';

function exceedsByteLimit(value: unknown, maxBytes: number): boolean {
  const texts = typeof value === 'string' ? [value] : Object.values(value as Record<string, string>);
  return texts.some((entry) => utf8ByteLength(entry) > maxBytes);
}

export function isValidMenuBuiltinKey(value: unknown): value is string {
  return (
    typeof value === 'string'
    && Boolean(value.trim())
    && value.trim() === value
    && utf8ByteLength(value) <= 200
    && value !== '__proto__'
    && value !== 'constructor'
    && value !== 'prototype'
  );
}

function hasValidBuiltinOverrides(overrides: unknown[]): boolean {
  const builtins = overrides.map((entry) => (entry as Record<string, unknown>).builtin);
  return builtins.every(isValidMenuBuiltinKey) && unique(builtins);
}

const orderRule: WebUIPropRule = { kind: 'number', integer: true, min: -10000, max: 10000 };
const appModeRule: WebUIPropRule = token('personal', 'team');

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
  visibilityOverrides: array(object(
    {
      builtin: { kind: 'string', maxBytes: 200 },
      visible: bool,
    },
    ['builtin', 'visible'],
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
    appModes: array(appModeRule),
    visible: bool,
    title: localizedTextRule,
    icon: token(...WEBUI_ICON_NAMES),
    order: orderRule,
    disabled: bool,
    opensMainPage: bool,
    menuPolicy: menuPolicyRule,
    extra: { kind: 'record', value: jsonValueRule },
  },
  {
    required: [],
    events: { 'ui.click': noData },
    validate(props) {
      if (props.appModes !== undefined) {
        const appModes = props.appModes as unknown[];
        if (appModes.length === 0 || !unique(appModes)) {
          return 'MenuItem appModes is invalid';
        }
      }
      const visible = props.visible !== false;
      if (visible && (props.title === undefined || props.icon === undefined)) {
        return 'MenuItem title and icon are required';
      }
      if (props.title !== undefined) {
        if (!hasNonEmptyLocalizedText(props.title)) return 'MenuItem title is required';
        if (exceedsByteLimit(props.title, 200)) return 'MenuItem title is too long';
      }
      const menuPolicy = props.menuPolicy as Record<string, unknown> | undefined;
      for (const fieldName of ['orderOverrides', 'visibilityOverrides'] as const) {
        const overrides = menuPolicy?.[fieldName];
        if (Array.isArray(overrides) && !hasValidBuiltinOverrides(overrides)) {
          return `MenuItem menuPolicy.${fieldName} is invalid`;
        }
      }
      if (!visible) {
        const hasEffectivePolicy = Boolean(menuPolicy) && (
          menuPolicy!.enableOverflow !== undefined
          || menuPolicy!.maxVisible !== undefined
          || (Array.isArray(menuPolicy!.orderOverrides) && menuPolicy!.orderOverrides.length > 0)
          || (Array.isArray(menuPolicy!.visibilityOverrides) && menuPolicy!.visibilityOverrides.length > 0)
        );
        if (!hasEffectivePolicy) {
          return 'Hidden MenuItem requires at least one effective menuPolicy field';
        }
      }
      return null;
    },
  },
);
