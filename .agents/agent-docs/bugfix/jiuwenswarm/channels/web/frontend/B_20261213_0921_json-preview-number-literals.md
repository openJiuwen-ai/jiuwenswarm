---
id: B_20261213_0921_json-preview-number-literals
title: 成果和文件预览保留 JSON 中的原始数字
type: B
author: xiaoxd16
author_email: xiaoxundong@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel
files:
  - jiuwenswarm/channels/web/frontend/src/utils/jsonPreview.ts
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/filePreviewModel.ts
  - jiuwenswarm/channels/web/frontend/src/components/ui/FilePreviewPanel/filePreviewShared.ts
  - jiuwenswarm/channels/web/frontend/tests/artifactCopy.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/filePreviewCopy.test.mjs
designs: []
design_note: 沿用已有 JSON 缩进、JSON Lines 数组预览和复制行为，保留源文件中的数字。
---

## 复现与影响

在成果详情中打开内容为 `{"id":9007199254740993}` 的 JSON 文件，点击复制。开发分支和已发布的 `v0.2.10` 都将编号显示为 `9007199254740992`，复制出的编号也差一。把同一份文件放进通用文件预览面板，编号也会改变。用户据此到其他系统查询记录时会用错编号。[GitCode openJiuwen/jiuwenswarm Bug #7277](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7277)

![成果详情中同一份文件的预览和复制结果，左侧为修复前，右侧为修复后](json-preview-number-literals.png)

## 根因与处理

两个面板原先都把源文本解析为 JavaScript 值，再序列化为缩进后的文本。不能精确表示为 JavaScript Number 的整数在解析后已经发生舍入。现在用原生解析器验证语法，再对源文本中的标点和空白排版。数字和引号内的文本按原样输出。成果详情的 JSON Lines 文件仍按行验证，再显示和复制为数组。无效内容沿用各面板已有的回退行为。

## 回归验证

- 在开发分支和发行标签上分别运行新增断言，两处均可复现三个失败用例。修复后 `test:artifact-copy` 7/7、`test:file-preview-copy` 5/5，覆盖长整数、负零、指数写法、JSON Lines、字符串及无效输入。
- `test:artifact-text-preview` 3/3、`test:artifact-text-decode` 13/13、`test:artifact-collection` 4/4。前端 TypeScript 编译通过。
- 在本地浏览器里加载成果详情组件，用固定的文件列表和文件内容选择 JSON 与 JSON Lines 文件并点击复制。JSON 编号保持为 `9007199254740993`。JSON Lines 中的 `9223372036854775807` 和 `-0` 均保持原样；浏览器复制接口收到的文本与面板显示一致。
