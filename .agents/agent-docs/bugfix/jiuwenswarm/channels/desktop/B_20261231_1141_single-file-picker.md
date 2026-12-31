---
id: B_20261231_1141_single-file-picker
title: 修复单文件选择误开父目录并支持按后缀过滤
type: B
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules: [desktop, web-ui]
files:
  - jiuwenswarm/channels/desktop/desktop_app.py
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/electron/preload.cjs
  - jiuwenswarm/channels/web/frontend/src/features/workspace/projectDirectoryPicker.ts
  - tests/unit_tests/test_desktop_local_file_picker.py
  - tests/electron/file_transfer.test.cjs
  - jiuwenswarm/channels/web/frontend/tests/projectFilePicker.test.mjs
designs: []
design_note: 问题单 8759 修复现有单文件选择接口，未单独立项设计。
---

# 修复单文件选择误开父目录并支持按后缀过滤

## 现象与根因

[问题单 #8759](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8759) 中，传入已有目录 `D:\data` 却打开了盘符根目录。
pywebview 根据路径最后一段是否为空判断文件和目录，普通目录也有名称，因此误取了上级目录。
Windows 的单文件对话框还固定以可执行文件为首选，无法按表格后缀打开。

## 修复边界

按文件系统中的实际类型选择起始目录。后缀只应用于当前请求，旧桌面宿主不能处理新参数时明确返回不支持。
三方 Agent 继续使用原来的选择、检测和保存流程。附件选择另有黑名单和文件内容读取逻辑，不能用来替代此接口。
具体规则见[本地单文件选择规约](../../../../specs/jiuwenswarm/channels/desktop/S_02_single-file-picker.md)。

## 回归证据

以 `27f4756dbb` 为基线，在 Windows 上检查本次修改。使用真实目录和文件，模拟系统对话框的输入输出。

- 桌面选择及 Electron 契约测试 71 项通过。覆盖目录、文件、无效路径、取消、错误后缀和连续两次使用不同过滤条件。
- Electron 文件传输与前端单文件选择测试 13 项通过，三方 Agent 设置与 REA 选择回归 51 项通过。
- 隔离执行三方 Agent 原回调，确认桌面与 Web 取消选择不修改路径，重选同一路径会重新检测，编辑取消和仅修改草稿的行为保留。
- 用管道连接前端与包含 #8759 修复的 Gateway 单文件处理器，模拟原生对话框。表格过滤、随后不带筛选条件选择 `.cmd`、错误后缀和取消均符合预期。

在 `2ff4efaa76` 基线上补充原生对话框异常、桥接方法参数和项目目录回归后，145 项自动化测试全部通过。
其中两项沿用窗口关闭设置的测试，核对 pywebview 向 JavaScript 暴露绑定方法时的参数约定。
在前端目录运行 `npm run test:project-file-picker` 可单独验证文件选择。`npm run test:project-directories` 也包含这组用例。
本次保留 Swarm 基线固定的 Gateway 版本。该版本仍会打开上级目录并忽略筛选条件，浏览器端要在升级 Gateway 后才能使用完整功能。

未启动完整应用，也未在各平台操作真实系统对话框。更换宿主或网关版本后应复验原生过滤及旧调用。
额外执行桌面拖拽测试有 13 项通过、1 项失败。将同一基线的前端原始文件独立导出后，仍能复现
`desktopFileDrop.test.mjs` 的技能上传重复拖拽断言失败。该用例没有经过单文件选择入口。
