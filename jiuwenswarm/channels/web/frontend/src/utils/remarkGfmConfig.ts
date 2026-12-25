import type { Options } from 'remark-gfm';
import type { PluggableList } from 'unified';
import remarkGfm from 'remark-gfm';

export const REMARK_GFM_OPTIONS = { singleTilde: false } satisfies Options;
export const REMARK_GFM_PLUGINS: PluggableList = [[remarkGfm, REMARK_GFM_OPTIONS]];
