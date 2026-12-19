---
id: B_20261202_2305_desktop-export-zip-mime
title: Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致
type: B
author: CharlesWang2030
author_email: 93426525@qq.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/channels/web
  - jiuwenswarm/channels/desktop
  - jiuwenswarm/server/runtime/gateway_adapter
files:
  - jiuwenswarm/common/file_download_token.py
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/desktop/desktop_app.py
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/server/runtime/gateway_adapter/workspace_file_adapter.py
  - tests/unit_tests/channels/web/test_web_file_download.py
  - tests/unit_tests/test_desktop_blob_save.py
  - tests/unit_tests/test_desktop_electron_contract.py
designs: []
design_note: 传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。
---

# Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致

## 现象与影响

Windows 桌面端导出专家、专家团、技能包等 zip 资产时，弹出「文件保存失败，请重试」，本地没有生成文件。桌面日志给出明确原因：

```text
[desktop] failed to begin blob export: unsupported_blob_mime_type
```

导出包本身已生成，下载链接也正常返回，失败发生在桌面端建立分块保存事务之前。浏览器版走 `<a download>`，不经过该白名单，因此不受影响。该问题与导出资产类型、显示名无关，同一台机器上所有 zip 资产导出都会触发。

## 根因

1. 下载响应头由平台 MIME 表推导。`app_web.py` 的本地下载路径调用 `mimetypes.guess_type(file_name)` 取 `Content-Type`；Windows 上 Python 会读取注册表 `HKEY_CLASSES_ROOT\.zip\Content Type`。安装浏览器等软件后该值常被登记为 `application/x-zip-compressed`。
2. 前端 `saveBlobToDesktop` 把 `fetch` 得到的 `blob.type` 原样传给桌面保存接口。
3. 桌面端白名单只登记规范类型。`desktop_app.py` 的 `DATA_URL_EXPORT_SPECS` 与 Electron `main.cjs` 的 `BLOB_EXPORT_SPECS` 均只有 `application/zip`，`_resolve_blob_export` 查不到 `application/x-zip-compressed` 即抛 `unsupported_blob_mime_type`，`begin_blob_save` 返回失败，最终映射为 `assetTransfer.errors.saveFailed`。
4. 结果取决于宿主机注册表，同一份代码在注册表未改写的机器上正常，在浏览器安装过的 Windows 上必然失败。

## 修复决策

- 下载响应改用规范 MIME：在 `common/file_download_token.py` 新增 `guess_download_mime_type`，对 `.zip` 固定返回 `application/zip`，其余类型仍走 `mimetypes`；`build_file_download_info`、`build_verified_asset_download_info`、Web 本地下载与 AgentServer 分块下载统一切换到该函数，避免各处在平台表与规范值之间分叉。
- 桌面端接受存量别名：pywebview 与 Electron 的白名单同时补充 `application/x-zip-compressed`，映射到同一 `ZIP Archive` 规格。网关与桌面版本不一致、上游仍返回别名时也能保存。
- 不扩大单位表：仅固定当前导致故障的 `.zip`，其余扩展名维持既有行为，避免改变其他资产的响应头。

## 回归与验证

- 新增 Web 下载用例：把 `mimetypes.guess_type` 模拟为 `application/x-zip-compressed`，断言响应头仍为 `application/zip`；
- 新增桌面保存用例：`application/x-zip-compressed` 的 `.zip` blob 可完成 begin/append/finish 并落盘；
- Electron 契约用例校验两套 MIME 白名单一致；
- 本机 `HKEY_CLASSES_ROOT\.zip` 实测为 `application/x-zip-compressed`，修复前桌面日志对应失败，修复后响应头与保存流程恢复正常。

执行命令与结果：

```text
tests/unit_tests/channels/web/test_web_file_download.py
tests/unit_tests/test_desktop_blob_save.py
tests/unit_tests/test_desktop_electron_contract.py
tests/unit_tests/agentserver/test_verified_web_file_download.py
```

以上用例全部通过。

## 遗留与限制

- 仅固定 `.zip`；其他扩展名仍遵循平台 MIME 表，若后续出现同类白名单冲突，按同一入口补充规范映射；
- 桌面别名属于兼容兜底，规范值由服务端统一声明后，正常情况下不再依赖该分支。
