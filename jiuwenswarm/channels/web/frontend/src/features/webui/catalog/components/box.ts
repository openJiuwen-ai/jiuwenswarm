import boxDefinition from '@webui-resources/components/box.json';
import type { WebUIComponentRule } from '../types.ts';
import { validDimension, validURL } from './shared.ts';

export const boxRule: WebUIComponentRule = {
  ...(boxDefinition as WebUIComponentRule),
  validate: (props) => {
    for (const source of [props, props.style as Record<string, unknown> | undefined]) {
      if (!source) continue;
      const sizes = [source.width, source.height];
      const bounds = [source.minWidth, source.maxWidth, source.minHeight, source.maxHeight];
      if (
        sizes.some((value) => value !== undefined && !validDimension(value)) ||
        bounds.some((value) => value !== undefined && (value === 'auto' || !validDimension(value)))
      ) {
        return 'invalid Box dimension';
      }
      if (source.marginInline !== undefined && !validDimension(source.marginInline)) return 'invalid Box inline margin';
      if (source.backgroundImage !== undefined && !validURL(source.backgroundImage)) return 'invalid background URL';
    }
    return null;
  },
};
