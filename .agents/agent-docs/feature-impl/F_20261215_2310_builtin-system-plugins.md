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
- migration_source: .agents/agent-docs/features/F_20261215_2310_builtin_system_plugins.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 38f250c17665800e0183d90e3f6e554ce83bb666
  migration_sha256: 44a37082815d9d7830d88ad890400e68afac9d43d346850bb889258699e0dc16
migration_source: .agents/agent-docs/features/F_20261215_2310_builtin_system_plugins.md
migration_revision: 19547a49f30c641c6a7b946b1df5d5bef4c59056
migration_blob: 31b6618032c6c8b75d51cd6588a53d2656275ccb
migration_sha256: 577d0ccbc456e00af30d83cedd249883436e51275b317b7c755f14b036d2f58c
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

### WebUI 启动时怎样沿用 AgentServer 的选择

当上次选择的版本加载失败、另有已开启的备用版本时，仅凭当前活动副本无法还原用户选择。Python Web 通过 `PreparedPackages.selected()` 选取候选目录，将开关策略交给 Core 的 `PackageManager.read_manifest()`。正式启动先执行安装准备和迁移。只有未经过安装准备的直接管理器和旧版开场检查仍需读取旧记录中的 WebUI 开关。

正式发布和开场检查从同一类安装记录中获取受管副本，沿用 Core 的冲突检测模式生成启动计划。先剔除关闭副本会在没有历史选择时误选较低版本。开场检查保留受限的清单读取方式，显式校验开关类型，只检查声明、依赖和宿主版本。资源是否完整由发布器确定。内置插件仍按只读目录处理。

选版、开关和待提交记录共用本轮快照，避免在两个读取点之间发生切版时拼出空候选。发布器沿用现有发布锁和安装记录写事务。写入时核对 WebUI 副本、版本偏好和内置来源，发现变化则回滚发布指针，使用更新后的记录重新计算。空发布也执行核对。资源扫描期间不持有跨进程写锁。这一保护限于启动发布，不改变在线管理请求之间的并发规则。

复用安装记录时，安装准备标记的 `pending` 可能只是尚未完成首次校验，并不一定是在等依赖。启动发布按实际选中的目录记录清单读取、声明校验和开关异常，先处理这些失败，再保留仍需等待的版本。开场检查和正式发布用同一份按布尔值解释开关的副本，不提前删除异常版本；提交时仍核对原始快照，写回只涉及本次管理的 WebUI 普通副本，缺失或异常的 `enabled` 保持原状。

## 旧工作区升级后怎样保留用户选择

普通插件首次安装或首次发现时默认开启。已有工作区升级时，应用保留用户之前的选择。用户关闭过的插件在升级后仍然关闭。

- 首次迁移时，后端插件优先读取旧清单中的开关，WebUI 插件优先读取旧安装记录中的开关。
- 将上次选中的版本和仍有效的待处理冲突合并到 `system_plugin_install_state.json`。写入并读回核对后，才清理旧的 `system_plugin_last_active.json` 和 `extension_install_report-conflicts.json`。
- 如果旧版的版本选择文件或冲突文件无法解析，保留该文件并记录警告。另一个文件仍可正常迁移。主安装记录损坏时停止迁移，防止覆盖用户设置。
- 迁移完成后，用户切换开关只更新安装记录，保留包内 `manifest.json`。`extension_install_report.yaml` 记录后端运行结果，`system_plugin_recovery.json` 保留恢复历史。
- 旧版若在关闭组合包时清空了所有成员的开关，迁移后整包保持关闭。用户主动开启整包时再恢复成员。能辨认出的单独关闭选择继续保留。
- 恢复插件开关时，跳过缺少 ID 或版本的安装记录。其他插件可以正常恢复，重启时再按磁盘上的插件重新整理安装记录。

## 验证范围

### WebUI 启动筛选

在 macOS 上使用相同的已迁移安装记录分别验证 AgentServer 加载和 WebUI 发布。没有活动副本时，两者均重试上次选中且仍开启的 1.0。关闭 1.0 后，两者均未加载备用的 2.0。分别让两个版本声明开场动画，发布前的候选判断与发布后的索引一致。准备结束后才放入的副本直到下一轮安装准备才进入候选。

扩展管理、Web 启动提示和资源服务的 526 项定向测试通过。补充验证覆盖了没有历史选择时高版本关闭、异常开关连续发布两次、依赖缺失和资源损坏。两个独立进程共用隔离安装目录，在选版后读取开关前、提交发布前分别插入切换至 2.0 和停用 1.0 的管理请求。四种时序均保留了管理请求成功后的索引和开关。实验控制了交错时机，不能推断生产环境的发生频率。

使用隔离安装目录、实际扩展宿主和 Chrome 测试页，对照修改前的 30 个场景，安装操作结果、运行版本和页面表现均未变化。损坏依赖的后端补测出现过中间写入顺序差异，另行复跑三次均得到基线顺序和相同的最终结果。未覆盖完整桌面应用和真实 WebSocket 推送。

启动发布保留被拒绝的异常开关原值。另行验证发现，后续在线导入其他包时，通用安装记录写入仍可能将该值转为开启。在线管理、重新迁移和依赖恢复不在本次调整范围内。缺少依赖时重启，WebUI 首次安装的恢复结果仍受启动顺序影响，待升级副本仍可能被禁用。

2026-12-21 在首个选版提交的隔离副本中补测失败写回和异常字段。新增 11 个用例，修复前 10 个失败、1 个通过。首轮修复发现禁用副本缺少 `active` 且发布清单为空时，管理查询仍按生效读取；修正后，含新增用例的扩展管理、启动提示和 Web 资源测试共 548 项通过，另有 25 个仓外对照场景通过。覆盖两种服务启动顺序、失败后查询、连续发布、保留待升级版本和不同域的记录隔离。验证未包含后续两阶段启动改动、桌面实机或完整产品联调。

独立检视又复现了安装准备后普通 WebUI 清单改用内置后端 ID 的情况：发布已排除原副本，查询却仍返回成功。改为按原安装目录登记失败，并补充 `reserved-id` 回归。最终新增 12 项用例，在修复前 11 项失败、1 项通过，修复后全部通过。含新增用例的定向测试共 549 项通过，另有 42 项仓外场景通过。独立会话复跑其中 17 项仓外场景和 `reserved-id`，确认原副本查询返回 `failed`、无生效版本，真正的内置 WebUI 插件仍能发布。

### WebUI 依赖恢复与管理查询（2026-12-21 续修）

针对上文记录的依赖恢复遗留，复用 AgentServer 在线安装已有的单包重试任务。原来安装准备把选中版本记为 `active=true、pending`，Python Web 缺少依赖时没有撤销这个临时标记，而 AgentServer 又跳过了已准备的 WebUI 包。结果是发布清单没有该插件，管理查询却同时报成功和待处理。现在首次校验仍由 Python Web 负责，依赖未满足时保留开关和 `pending`、清除活动标记。AgentServer 先启动时，原任务在首次校验结束前不发布，也不消耗依赖等待时间。重启保留旧版运行时等待依赖的新版本；后台恢复提交复用启动快照检查，避免覆盖新的停用选择或改写其他副本的异常开关。

管理查询按启动时的公共选版规则读取所选清单，避免上次选中的版本关闭后返回备用版本的依赖。列表和查询不再将尚未完成首次校验的记录视为已生效。未调整其他域的选版、通用 `get()` 的优先级或在线手动导入时的记录写入规则。

在 macOS、Python 3.11 和项目锁定的 Core、Gateway 上，先用 9 项回归复现等待时误报生效、查询错版和重启丢失待升级记录，再补测延迟启动、超时写回及发布期间停用。工作区运行 `tests/unit_tests/extensions_v2/management`、Web 开场提示、扩展资源和静态缓存四组 pytest 共 573 项通过。通知验证到 AgentServer 调用通知入口，未运行完整桌面或真实 WebSocket 联调。

### 内置插件交付与迁移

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
