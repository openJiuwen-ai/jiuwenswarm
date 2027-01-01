import { WEBUI_ICON_NAMES } from '../../icons/names.ts';
import { hasNonEmptyLocalizedText, localizedTextRule, type LocalizedText } from './localizedText.ts';
import { bool, component, number, object, text, token, union } from './shared.ts';

export type SelectItemOption = {
  label: LocalizedText;
  value: string | number;
  description?: LocalizedText;
  icon?: string;
  disabled?: boolean;
  order?: number;
};

const props = {
  label: localizedTextRule,
  value: union(text, number),
  description: localizedTextRule,
  icon: token(...WEBUI_ICON_NAMES),
  disabled: bool,
  order: number,
};
const required = ['value', 'label'];

function validateLabel(option: Readonly<Record<string, unknown>>) {
  return hasNonEmptyLocalizedText(option.label) ? null : 'SelectItem label is required';
}

/** A declaration consumed by a host selector. The new option can belong to a different provider. */
export const selectItemRule = component('SelectItem', props, {
  required,
  events: { 'ui.change': object({ value: props.value, option: object(props, required) }, ['value', 'option']) },
  validate: validateLabel,
  validateEvent(_type, data) {
    const option = data.option as Record<string, unknown>;
    return option.value === data.value ? validateLabel(option) : 'SelectItem value does not match the selected option';
  },
});
