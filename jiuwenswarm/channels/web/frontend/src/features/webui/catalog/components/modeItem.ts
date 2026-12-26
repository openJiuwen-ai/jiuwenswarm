import { bool, component, noData, token } from './shared.ts';
import { hasNonEmptyLocalizedText, localizedTextRule } from './localizedText.ts';
import { WEBUI_ICON_NAMES } from '../../icons/names.ts';

function exceedsByteLimit(value: unknown, maxBytes: number): boolean {
  const texts = typeof value === 'string' ? [value] : Object.values(value as Record<string, string>);
  return texts.some((entry) => new TextEncoder().encode(entry).byteLength > maxBytes);
}

/** Structured root declaration for task.mode.menu; rendered directly by the host menu. */
export const modeItemRule = component(
  'ModeItem',
  {
    title: localizedTextRule,
    description: localizedTextRule,
    icon: token(...WEBUI_ICON_NAMES),
    disabled: bool,
    openPage: bool,
  },
  {
    required: ['title'],
    events: { 'ui.click': noData },
    validate(props) {
      if (!hasNonEmptyLocalizedText(props.title)) return 'ModeItem title is required';
      if (exceedsByteLimit(props.title, 200)) return 'ModeItem title is too long';
      if (props.description !== undefined) {
        if (!hasNonEmptyLocalizedText(props.description)) return 'ModeItem description must be non-empty';
        if (exceedsByteLimit(props.description, 400)) return 'ModeItem description is too long';
      }
      return null;
    },
  },
);
