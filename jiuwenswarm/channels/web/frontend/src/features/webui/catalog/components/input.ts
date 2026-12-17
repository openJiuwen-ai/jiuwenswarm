import textArea from '@webui-resources/components/textarea.json';
import type { WebUIComponentRule } from '../types.ts';
import { bool, component, inputProps, integer, object, text, token, valueData } from './shared.ts';
import { localizedTextRule } from './localizedText.ts';

export const inputRule = component('Input', {
  ...inputProps, ariaLabel: localizedTextRule, value: text, defaultValue: text, placeholder: text, maxLength: integer(),
  allowClear: bool, showCount: bool, type: token('text', 'email', 'tel', 'url', 'password'), readOnly: bool,
  autoComplete: text,
}, {
  defaults: { defaultValue: '', size: 'medium', variant: 'outlined', type: 'text' },
  events: {
    'ui.click': valueData(text),
    'ui.change': object({ value: text, isComposing: bool }, ['value', 'isComposing']),
    'ui.press_enter': valueData(text),
  },
  validateEvent: validateTextEvent,
});

export const textAreaRule: WebUIComponentRule = {
  ...(textArea as WebUIComponentRule),
  validate: (props) => {
    const autoSize = props.autoSize;
    if (autoSize && typeof autoSize === 'object') {
      const { minRows, maxRows } = autoSize as { minRows?: number; maxRows?: number };
      if (minRows !== undefined && maxRows !== undefined && minRows > maxRows) return 'minRows exceeds maxRows';
    }
    return null;
  },
  validateEvent: validateTextEvent,
};

function validateTextEvent(
  event: string,
  _data: Readonly<Record<string, unknown>>,
  props: Readonly<Record<string, unknown>>,
) {
  return props.readOnly && event === 'ui.change' ? 'input value is not allowed' : null;
}
