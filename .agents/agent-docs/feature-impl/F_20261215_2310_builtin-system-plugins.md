---
id: F_20261215_2310_builtin_system_plugins
title: 内置系统插件交付与普通插件开关迁移
type: F
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules: [extension-runtime, extension-webui, desktop]
files:
  - MANIFEST.in
  - docs/en/extension/BuiltInSystemPlugins.md
  - docs/zh/extension/内置系统插件.md
  - jiuwenswarm/app.py
  - jiuwenswarm/channels/desktop/desktop_app.py
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/gateway_entry.py
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.tsx
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/readInstalledExtensions.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/main.tsx
  - jiuwenswarm/channels/web/frontend/tests/webuiDevelopIntegration.test.mjs
  - jiuwenswarm/channels/web/webui_startup.py
  - jiuwenswarm/common/extension_config.py
  - jiuwenswarm/common/paths.py
  - jiuwenswarm/common/system_plugin_recovery.py
  - jiuwenswarm/common/worker_build_identity.py
  - jiuwenswarm/extensions_v2/builtin_packages.py
  - jiuwenswarm/extensions_v2/builtin_sources.py
  - jiuwenswarm/extensions_v2/docs/specs/S_01_extension-management-facade.md
  - jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md
  - jiuwenswarm/extensions_v2/installation.py
  - jiuwenswarm/extensions_v2/management/adapter.py
  - jiuwenswarm/extensions_v2/management/catalog.py
  - jiuwenswarm/extensions_v2/management/containers.py
  - jiuwenswarm/extensions_v2/management/registry.py
  - jiuwenswarm/extensions_v2/webui_loading.py
  - jiuwenswarm/resources/builtin_extension_pks/README.md
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/server/app_agentserver.py
  - jiuwenswarm/server/runtime/marketplace/extension_install_state.py
  - jiuwenswarm/start_services.py
  - pyproject.toml
  - scripts/build-harmony.sh
  - scripts/build_config.py
  - scripts/harmony_entry.py
  - scripts/jiuwenswarm.spec
  - scripts/jiuwenswarm_exe_entry.py
  - setup.py
  - tests/unit_tests/agentserver/permissions/test_auto_reviewer.py
  - tests/unit_tests/channels/web/test_web_static_cache_headers.py
  - tests/unit_tests/extensions_v2/management/test_builtin_packages.py
  - tests/unit_tests/extensions_v2/management/test_containers.py
  - tests/unit_tests/test_build_config.py
  - uv.lock
designs: []
design_note: 沿用现有系统插件管理协议，把文件准备和旧工作区迁移集中到应用启动流程。
path_time: '23:10'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261215_2310_builtin_system_plugins.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: builtin-system-plugins
path_date: '2026-12-15'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261215_2310_builtin_system_plugins.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 38f250c17665800e0183d90e3f6e554ce83bb666
  migration_sha256: 44a37082815d9d7830d88ad890400e68afac9d43d346850bb889258699e0dc16
migration_source: .agents/agent-docs/features/F_20261215_2310_builtin_system_plugins.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: 38f250c17665800e0183d90e3f6e554ce83bb666
migration_sha256: 44a37082815d9d7830d88ad890400e68afac9d43d346850bb889258699e0dc16
---

# 内置系统插件交付与普通插件开关迁移

应用需要随版本交付一批始终开启的系统插件，同时保留用户自己安装的插件和开关选择。**应用负责准备插件文件，三个服务各自加载所需的内容。** 用户在管理页和 `/extension query` 里只看到普通系统插件。

## 两类插件分别放在哪里

| 类型 | 插件从哪里来 | 完整重启后怎样处理 |
| --- | --- | --- |
| 内置系统插件 | 应用随版本交付，安装到数据目录下的 `builtin_extension_pkgs/` | 内容变化时更新，副本缺失时修复，清理已不再交付的副本。用户不能关闭或卸载。 |
| 普通系统插件 | 用户从管理页上传、用 `/extension install` 安装，或把解压后的文件放入 `extension_pkgs/<ID>/<版本>/` | 扫描已有文件，沿用用户选择的版本和开关。升级应用时保留普通插件的文件。 |

### 应用怎样追加或替换内置插件

1. **读取来源。** Swarm 自带插件放在 `jiuwenswarm/resources/builtin_extension_pks/`，支持带 `manifest.json` 的源码目录，也兼容 ZIP。`extensions.builtin_dir` 可配置额外目录，默认读取环境变量 `EXTENSION_BUILTIN_DIR`。额外目录只接收顶层 ZIP。
2. **先排除，再查重。** `extensions.builtin_exclude` 对应 `EXTENSION_BUILTIN_EXCLUDE`，按最外层 `package.id` 排除自带包，`*` 表示全部排除。组合包的成员随外层一起排除。
3. **检查剩余的包和成员。** 内置 ID 重复时，冲突的包都不加载。服务继续启动，页面显示无法关闭的提示。发布方修正后需要完整重启。新装普通插件占用内置 ID 时会提示改名。已装的普通副本仍然保留，只运行内置副本。

例如，自带插件的 ID 是 `login`。另一工程想提供自己的登录功能，可以排除自带的 `login`，再把同 ID 的 ZIP 放入额外目录。只追加 ZIP 就会产生重名冲突。

### 怎样判断内置插件是否需要更新

**即使版本号没变，交付内容变了也会更新。** 应用通过比较摘要判断内容是否变化。

- 源码目录按文件相对路径和内容计算摘要。正式构建时可以提前算好，启动时从 `build-metadata.json` 读取。
- ZIP 按包内文件名、大小和 CRC 校验值计算摘要。

来源未变时，应用遍历一次已安装目录，检查文件路径、大小和修改时间，并拒绝链接。检查通过就直接复用，省去重新解压或复制的开销。

## 三个服务怎样共用一次安装

**安装只做一次。** 整套启动和分别启动都调用 `prepare_packages()`，差别在于谁先调用它。

| 启动方式 | 谁准备文件 |
| --- | --- |
| 整套启动 | 启动程序通过 `prepare_for_launch()` 先准备文件，再拉起各个服务。 |
| 分别启动 | 第一个拿到准备锁的进程负责安装。其余进程等它写完安装记录，随后读取同一份结果。 |

`app.py`、`desktop_app.py` 和 `harmony_entry.py` 用 `python -m agent_gateway.app_gateway` 启动 Gateway 时，由启动程序持有插件使用锁。Gateway 直接读取安装记录。只要还有进程持锁，重启单个服务就会复用现有文件。如果所有持锁进程都异常退出，仍在运行的 Gateway 无法阻止下一次启动更新插件。

**加载由各服务自己完成。** 例如，只依赖浏览器的登录插件可以先显示。需要 AgentServer 提供能力的 Gateway 插件则要等依赖就绪。

```text
prepare_packages() 返回本次安装记录
  ├─ Python Web   → app_web.py 调用 publish_webui_packages(data)，发布页面资源
  ├─ AgentServer  → 加载自己的插件，把运行结果写入报告
  └─ Gateway      → 加载自己的插件，遇到跨服务依赖时按报告等待对应版本就绪
```

单独运行 `jiuwenswarm-gateway` 时，Swarm 的启动入口先准备文件，再交给 Gateway。

## 旧工作区升级后怎样保留用户选择

普通插件首次安装或首次发现时默认开启。已有工作区升级时，应用保留用户之前的选择。用户关闭过的插件在升级后仍然关闭。

- 首次迁移时，后端插件优先读取旧清单中的开关，WebUI 插件优先读取旧安装记录中的开关。
- 将上次选中的版本和仍有效的待处理冲突合并到 `system_plugin_install_state.json`。写入并读回核对后，才清理旧的 `system_plugin_last_active.json` 和 `extension_install_report-conflicts.json`。
- 如果旧版的版本选择文件或冲突文件无法解析，保留该文件并记录警告。另一个文件仍可正常迁移。主安装记录损坏时停止迁移，防止覆盖用户设置。
- 迁移完成后，用户切换开关只更新安装记录，保留包内 `manifest.json`。`extension_install_report.yaml` 记录后端运行结果，`system_plugin_recovery.json` 保留恢复历史。
- 旧版若在关闭组合包时清空了所有成员的开关，迁移后整包保持关闭。用户主动开启整包时再恢复成员。能辨认出的单独关闭选择继续保留。
- 恢复插件开关时，跳过缺少 ID 或版本的安装记录。其他插件可以正常恢复，重启时再按磁盘上的插件重新整理安装记录。

## 验证范围

| 验证场景 | 已确认的结果 |
| --- | --- |
| 整套启动 | 在 Windows 上拦截三个启动入口创建子进程的调用，确认 Gateway 命令沿用 `python -m agent_gateway.app_gateway`。此时启动程序已持锁，Gateway 能从安装记录读取样例插件。 |
| 三个服务分别启动 | 三个进程同时准备时只执行一次安装。先启动 Python Web 就能下载登录脚本，Gateway 在 AgentServer 依赖就绪后加载成功。 |
| 升级和替换 | 同 ID、同版本的自带 ZIP 换成源码目录后，新脚本生效。再次启动复用文件，已关闭的普通插件仍关闭。 |
| 交付文件 | 在 Windows 上离线安装 wheel，核对桌面构建及鸿蒙资源收集结果。内置插件文件和摘要一致。 |
| 开发文件排除 | 用样例插件构建源码包和 wheel，确认保留浏览器脚本，排除 `.env.*` 和嵌套的开发目录。 |
| 审批请求格式 | 在 Core 的公共请求发送接口捕获实际请求体，验证 OAuth 和 API Key 两种认证方式都不会带入聊天接口专用的格式参数。 |

2026-12-15 至 16 日在 Windows 上完成以下验证。

- 前端构建成功，相关前端测试通过 775 项。Swarm 扩展、恢复、Web、构建和启动测试通过 2,316 项，跳过 1 项。
- 使用 `find_package_root()` 定位自带目录后，复跑插件管理、Web 资源、构建和启动测试，549 项通过。另用两个独立进程验证首次安装和重启，确认外部目录只读取 ZIP，重启时复用未变化的文件。
- 桌面和鸿蒙验证覆盖了资源收集，未制作或签名完整的 EXE、DMG 或 HAP 安装包。

配置示例见[随应用交付系统插件](../../../docs/zh/extension/内置系统插件.md)。详细规则见[包管理规约](../../../jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md)和[管理接口规约](../../../jiuwenswarm/extensions_v2/docs/specs/S_01_extension-management-facade.md)。

实现入口包括[安装与迁移](../../../jiuwenswarm/extensions_v2/installation.py)、[内置插件更新](../../../jiuwenswarm/extensions_v2/builtin_packages.py)和 [WebUI 资源发布](../../../jiuwenswarm/extensions_v2/webui_loading.py)。
