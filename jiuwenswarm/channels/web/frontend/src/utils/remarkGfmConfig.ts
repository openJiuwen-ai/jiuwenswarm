import type { Options } from 'react-markdown';
import remarkGfm from 'remark-gfm';

export const REMARK_GFM_OPTIONS = { singleTilde: false };
export const REMARK_GFM_PLUGINS: NonNullable<Options['remarkPlugins']> = [
  [remarkGfm, REMARK_GFM_OPTIONS],
];
