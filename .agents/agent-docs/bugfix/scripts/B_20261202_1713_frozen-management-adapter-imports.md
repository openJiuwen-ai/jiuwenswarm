---
id: B_20261202_1713_frozen-management-adapter-imports
title: 修复冻结包缺失按模块名加载的管理适配器
type: B
author: jackma547
modules:
  - scripts
  - jiuwenswarm/server/worker
files:
  - scripts/jiuwenswarm.spec
  - tests/unit_tests/scripts/test_frozen_management_adapters.py
designs: []
design_note: 打包配置遗漏动态导入模块的缺陷修复，沿用既有 hidden imports 契约，无独立设计文档。
---

# 修复冻结包缺失按模块名加载的管理适配器

## 现象与影响

在 UOS 20 arm64 冻结包中，AgentServer 日志反复出现 `ModuleNotFoundError: No module named 'jiuwenswarm.extensions_v2.webui.adapter'`，前端对应的管理请求返回 BAD_REQUEST。

所有平台的冻结包共用 `scripts/jiuwenswarm.spec`，macOS、Windows 冻结包按同一原因缺少相同模块；未在这两个平台实测。

## 根因

`jiuwenswarm/server/worker/management_adapters.py` 的 `_PROVIDERS` 注册表按模块名字符串登记适配器，`LazyAdapterRegistry.get()` 首次收到对应方法时才用 `import_module()` 加载。PyInstaller 的静态导入图看不到这类按名字的导入。登记的模块中，以下 4 个既不在 spec 的 hidden imports 中，也不在任何 `collect_submodules` 收集的包下：

| 模块 | 不带修复的冻结包（`0.2.9~beta5-5`） | 原因 |
|---|---|---|
| `jiuwenswarm.extensions_v2.webui.adapter` | 缺失 | 只有 `_PROVIDERS` 引用 |
| `jiuwenswarm.server.runtime.video_task.server_adapter` | 缺失 | 只有 `_PROVIDERS` 引用 |
| `jiuwenswarm.extensions_v2.management.adapter` | 存在 | 经 `extensions_v2/assembly.py` → `management/local_cli.py` 的函数内导入被带入 |
| `jiuwenswarm.server.jiuwenmate.web_adapter` | 存在 | `get()` 对 `jiuwenmate` 特判，返回执行宿主构造的实例；宿主在 `server/worker/execution_host.py` 的函数内导入该模块 |

`management.adapter` 只是被不相关的导入路径带入，该导入调整后会同样缺失。`jiuwenmate.web_adapter` 实际不经 `import_module()` 加载，列入是为了让“注册表中的模块都在 spec 中声明”这条规则可以统一检查。

## 修复

在 spec 的 `hiddenimports` 中显式声明这 4 个模块，不扩大其他包的收集范围。

同期发现的 `jiuwenswarm.gateway.channel_manager.web.speech_handlers` 缺失（Gateway 启动即退出）已由 develop 的 `5efae5f9f`（fix(packaging): 补齐语音和全双工冻结依赖）声明，本修复不重复列入。该提交未覆盖上述管理适配器，本修复仍然需要。

## 回归证据

- 新增 `tests/unit_tests/scripts/test_frozen_management_adapters.py`：适配器清单直接取自运行时 `_PROVIDERS.values()`，不依赖源码形态；spec 一侧只统计实际流入 `hiddenimports` 的值（沿其引用的变量回溯，含 `collect_submodules` 的包与喂给它的循环），`excludes` 等其他列表中的字符串不计入。对 develop（`5efae5f9f`）的 spec 运行时失败并列出上述 4 个模块，修复后通过。负例用例把 webui 适配器从 hidden imports 移入 `excludes`，测试必须报出该模块；另手工验证给 `_PROVIDERS` 主表加类型注解并删除 webui 声明时，测试同样报错。
- 用 PyInstaller 的 `CArchiveReader` 读取冻结后端内嵌的 PYZ：不带修复的 `0.2.9~beta5-5` 缺少 `webui.adapter` 与 `video_task.server_adapter`；包含本修复的 `0.2.9~beta5-6` 中 4 个模块均存在。
- `0.2.9~beta5-6` 在 `debian:buster` arm64 容器中按 Electron 顺序启动 AgentServer 与 Gateway，服务日志无 `ModuleNotFoundError` 或 `BAD_REQUEST`。该包同时含 `speech_handlers` 等其他 hidden imports，证明的是本修复后的整体可用性。
- 引用 `scripts/jiuwenswarm.spec` 的既有测试（10 个文件）与新测试共 119 项通过、2 项跳过。

## 防错模式

向 `_PROVIDERS` 新增按名字加载的适配器时，需同步 spec；上述测试会在遗漏时失败并给出模块名。
