---
id: B_20261227_0617_quoted-mermaid-fences
title: Markdown 引用块内已闭合的 Mermaid 图只显示源码
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/components/MarkdownRenderer/codeBlocks/fencedCode.ts
  - jiuwenswarm/channels/web/frontend/tests/markdownRenderer.test.mjs
designs: []
design_note: 修复现有 Markdown 图表渲染器对围栏闭合状态的判断，沿用原有分派规则，无独立设计。
---

# Markdown 引用块内已闭合的 Mermaid 图只显示源码

## 复现与原因

在同一条助手回复中放两段相同的 Mermaid 流程图，第二段每行加上 Markdown 引用标记。

````markdown
```mermaid
flowchart LR
    A[提交] --> B[测试] --> C[发布]
```

> ```mermaid
> flowchart LR
>     A[提交] --> B[测试] --> C[发布]
> ```
````

在 WorkSwarm 0.2.11 的前端资源和 develop `3419d4f96` 上，只有第一段显示图表。
React Markdown 已从代码正文中去掉引用标记，但 `isCompleteCodeFence` 按节点行号读取的原文仍带有 `>`。
开头匹配失败，`getFencedCodeAdapter` 按未闭合代码块处理，引用内无法切换到图片。

## 修复与边界

仅在判断围栏时逐层匹配首尾行的引用标记。按四列制表位计算引用缩进，随后沿用围栏字符、长度及缩进检查。
不能把两端所有 `>` 独立删掉，否则代码正文中多出的 `>` 也会被当成引用标记，可能提前渲染。
保留传给图表组件的代码、未闭合 Mermaid 的源码显示和 SVG 的流式预览策略。中英文对话指南同步说明视图切换。

## 验证

Windows 10、Node.js 24.14.1、Chrome 159。用同一组模拟会话历史加载安装版资源、基线和修复后的 Vite 构建。
修复后出现两幅流程图，引用块可切换到原始代码并切回图片。未连接模型或启动桌面外壳。

- `npm run test:markdown-renderer` 原有 37 项通过。只加测试时 38 项通过、1 项失败，修复后 39 项通过。
- `test:final-content`、`test:a2ui-feature-config`、`test:tool-event-normalizer` 共 42 项通过。
- `test:share-image` 在干净基线与修复版均为 49 项通过、15 项失败。
  失败都发生在 `shareImageUpload.test.mjs` 的任务初始化，夹具在 `agent/sessions` 写入历史，开发服务从 `profile/agent/sessions` 读取。
  后端 `tests/unit_tests/channels/web/test_share_image_export.py` 76 项通过。

升级 Markdown 解析器或调整图表分派规则时，复验引用层级、流式未闭合、额外引用符及制表符缩进。
