---
id: S_02_single-file-picker
title: 本地单文件选择规约
type: S
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules: [desktop, web-ui]
files:
  - jiuwenswarm/channels/desktop/desktop_app.py
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/electron/preload.cjs
  - jiuwenswarm/channels/web/frontend/src/features/workspace/projectDirectoryPicker.ts
  - jiuwenswarm/channels/web/frontend/src/types/electron.ts
  - jiuwenswarm/channels/web/frontend/src/vite-env.d.ts
---

# 本地单文件选择规约

`selectProjectFile` 只返回单个文件的路径和名称。桌面优先调用 `select_local_file_path(initialPath, title, extensions?)`，
浏览器向网关发送 `path.select_file`，对应字段为 `initial_path`、`title`、`extensions`。目录选择和附件上传使用独立接口。

## 起始路径与过滤

- 已存在的目录直接打开。文件路径使用所在目录。Electron 无过滤调用保留完整的 `defaultPath`，使原生对话框可预选该文件。
- `extensions` 为可选字符串数组。每项去除两侧空白、一个可选的前导点，再转为小写，按首次出现的顺序去重。
  规格化后每项需匹配 `^[a-z0-9][a-z0-9_+-]*$`。有任一非法项时整次请求失败，不打开对话框。
- 省略、`null`、空数组均使用平台默认方式。Windows 先显示 `*.exe`，可切换到全部文件，其他平台不按后缀筛选。
  三方 Agent 沿用双参数桌面调用和原有 Web 请求。单次过滤结果不能改变后续选择或附件黑名单。
- 有过滤时先确认桌面宿主提供 `supports_file_dialog_extensions` 且返回真。pywebview 不支持带 `+` 或 `-` 的原生模式。
  宿主无法提供过滤时返回 `unsupported`，不重试为全部文件。

## 结果

选择成功返回 `{ ok: true, path, name }`。取消返回 `cancelled`。指定过滤时按文件名最后一个点之后的后缀做大小写无关校验。
只有后缀名的隐藏文件（如 `.csv`）或不匹配的选项返回 `failed`。前端也复核旧网关返回的路径。
指定过滤时，pywebview 原生对话框运行出错也返回 `failed`。日志仅记录异常类型，避免泄露本地路径。

参见 [单文件选择修复记录](../../../../bugfix/jiuwenswarm/channels/desktop/B_20261231_1141_single-file-picker.md)。
