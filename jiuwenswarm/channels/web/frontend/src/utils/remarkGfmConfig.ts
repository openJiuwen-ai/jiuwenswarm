// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import remarkGfm from 'remark-gfm';
import type { Options as RemarkGfmOptions } from 'remark-gfm';
import type { Options as ReactMarkdownOptions } from 'react-markdown';

/**
 * GFM parse options: disable single-tilde strikethrough.
 *
 * remark-gfm defaults to `singleTilde: true`, which parses paired single `~`
 * in ranges like `FS-001~012`, `34~39`, `2.3~2.8` as `<del>` strikethrough
 * (the range marker disappears and the text between is struck through).
 * Disabling it keeps single `~` literal while `~~strikethrough~~` still works.
 * All ReactMarkdown / micromark `gfm()` call sites share this config so new
 * entry points do not miss it.
 */
export const REMARK_GFM_OPTIONS: RemarkGfmOptions = { singleTilde: false };

export const REMARK_GFM_PLUGINS: NonNullable<ReactMarkdownOptions['remarkPlugins']> = [
  [remarkGfm, REMARK_GFM_OPTIONS],
];
