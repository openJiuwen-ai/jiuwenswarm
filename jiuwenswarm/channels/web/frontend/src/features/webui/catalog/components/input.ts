import input from '@webui-resources/components/input.json';
import password from '@webui-resources/components/input-password.json';
import textArea from '@webui-resources/components/textarea.json';
import type { WebUIComponentRule } from '../types.ts';
import { prepareSize } from './shared.ts';

export const inputRule: WebUIComponentRule = {
  ...(input as WebUIComponentRule),
  prepare: prepareSize,
  validateEvent: validateTextEvent,
};

export const passwordRule: WebUIComponentRule = {
  ...(password as WebUIComponentRule),
  prepare: prepareSize,
  validateEvent: validateTextEvent,
};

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
