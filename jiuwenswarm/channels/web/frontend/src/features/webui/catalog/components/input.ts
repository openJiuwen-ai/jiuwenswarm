import { bool, component, inputProps, integer, object, text, token, validURL, valueData } from './shared.ts';
import { localizedTextRule } from './localizedText.ts';

export const inputRule = component('Input', {
  ...inputProps, ariaLabel: localizedTextRule, value: text, defaultValue: text, placeholder: text, maxLength: integer(),
  allowClear: bool, showCount: bool, type: token('text', 'email', 'tel', 'url', 'password'), readOnly: bool,
  passwordIcons: object({ visible: text, hidden: text }, ['visible', 'hidden']),
  autoComplete: text, autoFocus: bool,
}, {
  defaults: { defaultValue: '', size: 'medium', variant: 'outlined', type: 'text' },
  events: {
    'ui.click': valueData(text),
    'ui.change': object({ value: text, isComposing: bool }, ['value', 'isComposing']),
    'ui.press_enter': valueData(text),
  },
  validate: (p) => {
    const icons = p.passwordIcons as { visible: string; hidden: string } | undefined;
    if (icons && (p.type !== 'password' || !validURL(icons.visible) || !validURL(icons.hidden))) {
      return 'password icons require a password input and valid URLs';
    }
    return p.maxLength !== undefined && [p.value, p.defaultValue].some(
      (value) => typeof value === 'string' && value.length > (p.maxLength as number),
    ) ? 'initial text exceeds maxLength' : null;
  },
  validateEvent: (event, data, p) => (p.readOnly && event !== 'ui.click')
    || (p.maxLength !== undefined && (data.value as string).length > (p.maxLength as number))
    ? 'input value is not allowed' : null,
});
