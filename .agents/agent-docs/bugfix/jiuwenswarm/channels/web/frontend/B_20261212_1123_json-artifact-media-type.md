---
id: B_20261212_1123_json-artifact-media-type
title: 带字符集参数的聊天文件可以打开 JSON 预览
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel
files:
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/filePreviewModel.ts
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/codeLanguages.ts
  - jiuwenswarm/channels/web/frontend/tests/artifactTextPreviewDom.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/artifactCopy.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 沿用产物面板已有的 JSON 与 JSON Lines 预览和复制行为。
---

## 复现与影响

打开聊天消息附带的 `result.data`。文件内容为 `{"total":3}`，消息的媒体类型为 `application/json; charset=utf-8`。Web 产物面板提示下载后查看。相同文件使用 `application/json` 时可以打开并显示排版后的 JSON。在官方 `develop` 和已发布标签 `v0.2.10` 均能观察到该差异。[GitCode openJiuwen/jiuwenswarm Bug #8004](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8004)

![同一份消息附件在真实 FilePreview 组件中的修复前后对照](json-artifact-media-type-preview.png)

## 根因与处理

`buildArtifacts` 将聊天文件的 `mime_type` 传给产物预览。`previewKind` 原先把完整字符串与已知类型逐字比较。这个问题也影响其他已有预览器。例如，带参数的 Markdown 附件会直接显示 `# Quarterly report`。现在在预览器选择入口统一读取首个分号前的媒体类型，清除两侧空白并转成小写，供各个已有的类型判断使用。正文解码和渲染仍通过各自已有的入口。

代码附件还要加载对应的语言模块。例如，没有扩展名的 `script` 使用 `application/javascript; charset=utf-8` 时，可以选中代码预览器，但原先在加载 JavaScript 模块时仍会匹配失败。现在 `loadCodeLanguage` 和 `previewKind` 共用 `normalizePreviewMimeType`，保留已知代码扩展名优先的规则。

## 回归验证

- `npm run test:artifact-text-preview` 从消息文件构建产物并挂载预览。两份上游源码均为 3/4，首版修复后 JSON 可以预览；用相同路径打开 Markdown 仍无法看到标题。统一修正后 4/4，覆盖无扩展名提示的文件、带字符集参数的媒体类型和大小写混用的 `text/json`。
- `npm run test:artifact-copy` 通过 6/6，覆盖 JSON Lines 格式化复制，并对照 Markdown、HTML、PDF、PNG、JavaScript、Word、纯文本和二进制回退的带参与不带参结果。
- `npm run test:artifact-text-decode` 通过 13/13，`npm run test:file-preview-copy` 通过 4/4。前端 TypeScript 编译通过。
- 对无扩展名的 JavaScript 附件和使用未知扩展名的 TypeScript 附件，`npm run test:artifact-text-preview` 直接检查编辑器中的代码正文。修订前 JavaScript 正文缺失，修订后两个附件均能显示原文。
