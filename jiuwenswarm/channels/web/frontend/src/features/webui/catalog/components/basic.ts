import formButton from '@webui-resources/components/form-button.json';
import type { WebUIComponentRule } from '../types.ts';
import { bool, component, number, object, presetColors, size, text, token, union, validURL } from './shared.ts';
import { WEBUI_ICON_NAMES } from '../../icons/names.ts';
import { hasNonEmptyLocalizedText, localizedTextRule } from './localizedText.ts';

/** Text and button rules for the component protocol. */
export const basicComponentRules: readonly WebUIComponentRule[] = [
  component('Text', {
    value: localizedTextRule,
    type: token('secondary', 'success', 'warning', 'danger'),
    size,
    strong: bool,
    italic: bool,
    underline: bool,
    delete: bool,
    code: bool,
    mark: bool,
    keyboard: bool,
    disabled: bool,
    ellipsis: bool,
  }),
  component(
    'Button',
    {
      // The host maps the protocol text value to Ant Design children.
      value: localizedTextRule,
      type: token('default', 'primary', 'dashed', 'link', 'text'),
      color: token('default', 'primary', 'danger', ...presetColors),
      variant: token('outlined', 'dashed', 'solid', 'filled', 'text', 'link'),
      shape: token('default', 'circle', 'round', 'square'),
      size,
      danger: bool,
      ghost: bool,
      disabled: bool,
      block: bool,
      loading: union(bool, object({ delay: number })),
      href: text,
      target: token('_self', '_blank'),
      icon: token(...WEBUI_ICON_NAMES),
      iconPlacement: token('start', 'end'),
      'aria-label': localizedTextRule,
      ...(formButton.props as WebUIComponentRule['props']),
      openPanel: { kind: 'string', maxBytes: 128 },
    },
    {
      events: formButton.events as WebUIComponentRule['events'],
      validate: (props) => {
        if (props.href !== undefined && (props.form !== undefined || props.htmlType !== undefined)) {
          return 'link buttons do not support form actions';
        }
        if (props.form !== undefined && !String(props.form).trim()) return 'form reference is required';
        if (props.openPanel !== undefined && !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(props.openPanel as string)) {
          return 'invalid panel instance key';
        }
        const label = hasNonEmptyLocalizedText(props.value);
        const accessible = hasNonEmptyLocalizedText(props['aria-label']);
        if (props.icon && !label && !accessible) return 'icon-only buttons require a non-empty aria-label';
        if (props.href !== undefined && !validURL(props.href)) return 'invalid button URL';
        return props.target !== undefined && props.href === undefined ? 'button target requires href' : null;
      },
      validateEvent: (_event, data, props) =>
        !submitsForm(props) && Object.keys(data).length > 0 ? 'ordinary Button does not accept form data' : null,
    },
  ),
];

export function submitsForm(props: Readonly<Record<string, unknown>>): boolean {
  return props.htmlType === 'submit' || (props.htmlType === undefined && props.form !== undefined);
}
