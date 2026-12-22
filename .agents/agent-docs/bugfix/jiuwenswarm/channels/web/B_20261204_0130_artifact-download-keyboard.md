---
id: B_20261204_0130_artifact-download-keyboard
title: 产物列表下载按钮的键盘操作触发预览
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/artifactListDom.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 修复产物行的事件处理范围，沿用原生按钮动作和现有预览、下载流程。
---

# 产物列表下载按钮的键盘操作触发预览

在右侧「所有产物」列表中，聚焦行末下载按钮后按 Enter 或空格会打开产物预览，下载无法通过键盘触发。WorkSwarm 0.2.9 前端和 `develop@96e734d91` 均可复现。 [Issue #7741](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7741)

下载按钮的 `keydown` 会冒泡到产物行。行处理器调用 `preventDefault()`，取消原生按钮点击，然后打开预览。现在行处理器只响应以行本身为目标的按键。下载按钮的点击沿用现有下载流程。

## 回归证据

- `npm run test:artifact-list` 在基线上因下载按钮的按键被取消而失败，修复后通过。用例验证下载按钮的 Enter、空格保留默认动作，按钮点击只下载，文件行的两个按键仍打开预览。
- 安装版前端、基线构建和修复构建均通过环回服务加载同一仿真会话。Chrome 中聚焦下载按钮后按 Enter、空格，基线均误开预览且未下载；修复后分别下载一次且保留产物列表。已核对下载的文件名和内容，并测试了点击下载和键盘打开预览。
