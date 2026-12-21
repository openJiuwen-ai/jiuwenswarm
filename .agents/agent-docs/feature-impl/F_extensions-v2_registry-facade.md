---
author_note: 原稿正文及署名信息完整保留；结构化作者待核实，不在迁移时推断。
designs: null
author: null
files: []
type: F
title: 扩展包管理门面与生命周期设计方案
design_note: 历史原稿无已登记本仓 D 声明，保留未知状态；正文方案依据保持。
legacy_id: F_03_registry-facade
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；无可靠创建日期时不使用修订或迁移日期。
path_topic: extensions-v2_registry-facade
path_date: null
modules: []
id: F_extensions-v2_registry-facade
migration_previous_sources:
- migration_source: jiuwenswarm/extensions_v2/docs/features/F_03_registry-facade.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: aa459b2c5d73a7fa7b0c808c5edf23305536587b
  migration_sha256: 526f6b91e40afd1800a2d564f041a245c2ae217f4e81104f2fb69db4cf623984
migration_source: jiuwenswarm/extensions_v2/docs/features/F_03_registry-facade.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: aa459b2c5d73a7fa7b0c808c5edf23305536587b
migration_sha256: 526f6b91e40afd1800a2d564f041a245c2ae217f4e81104f2fb69db4cf623984
---

# 扩展包管理门面与生命周期设计方案

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 | feature |
| 编号 / slug | `F_03 / registry-facade` |
| 关联计划 | EXTV2-03 包管理门面与生命周期 |
| 所属模块 | `jiuwenswarm/extensions_v2/management/registry.py`、`extensions_v2/config.py` |
| 设计依据 | [F_02 控制面复用](F_extensions-v2_control-plane.md)、agent-core [Registry](../../../../agent-core/openjiuwen/core/extension/registry.py) |
| 最近一次修订日期 | 2026-11-03 |
| 方案状态 | 已实现，单元验证通过 |

## 1. 问题与目标

agent-core `Registry` 只负责绑定 EventBus 并触发管理事件；宿主仍需要处理安装目录来自哪里、启动时安装哪些包、停机时按什么顺序释放、卸载一个未生效副本时如何收敛结果。本特性提供 `ExtensionManager` 作为 AgentServer 唯一使用的管理入口，把这些宿主关注点固定在门面内。

一句话概括：**门面把宿主配置与生命周期动作收敛为一组固定方法，包解析、加载、发布和错误分类全部委托给 agent-core。**

## 2. 范围

### 2.1 本次范围

- 绑定一个 `ExtensionEventBus`，并打开一次安装目录。
- 批量安装、启动激活、卸载、重载、查询和停机。
- 启动时按包选择最高版本，跳过已生效包。
- 卸载未生效但仍有副本的包。
- 停机时按依赖逆序撤销已发布 Handler，保留安装副本。
- 包卸载或停机后通知宿主清理界面实例。

### 2.2 非目标

- 不定义 manifest、版本、依赖或 Handler 级别规则。
- 不实现远程下载、签名校验或包市场。
- 不定义 WebUI 事件与渲染。
- 不提供跨进程 Registry。

## 3. 总体设计

### 3.1 组件关系

```mermaid
flowchart TB
    ASM["assembly.install_extensions"] --> MGR["ExtensionManager"]
    MGR --> REG["agent-core Registry"]
    REG --> BUS["ExtensionEventBus"]
    REG --> PM["PackageManager"]
    REG --> RT["Runtime"]
    MGR --> CFG["config.resolve_install_dir"]
    MGR --> RT
    RT --> CB["删除 store 前的宿主清理回调"]
    CB --> UI["WebUIRuntime.drop_package"]
```

`ExtensionManager` 只持有一个 `Registry` 实例，不缓存 manifest 或 Handler 声明。所有写操作串行进入 agent-core；宿主不另建包状态表。

### 3.2 安装目录

`resolve_install_dir` 取值顺序：

1. 配置键 `extensions.install_dir`；
2. 环境变量 `EXTENSION_INSTALL_DIR`；
3. 缺省值 `extension_pkgs`，相对路径落在 `~/.jiuwenswarm/` 下。

相对路径以用户工作区为基准，最终展开为绝对路径。

## 4. 门面接口

### 4.1 `ExtensionManager`

| 方法 | 签名 | 行为 |
| --- | --- | --- |
| `init` | 签名见 [S_01](../../../jiuwenswarm/extensions_v2/docs/specs/S_01_extension-management-facade.md#52-初始化) | 注入宿主事件、Handler、store 和资源清理回调，随后 `open_install_dir`；重复调用直接返回 |
| `install` | `async install(paths: Sequence[Path]) -> list[ActivationReport]` | 委托 Core 登记报告、等待依赖、安装并清理自己的失败副本 |
| `load_installed` | `async load_installed() -> list[ActivationReport]` | 首次调用截取根目录快照并委托 Core 排序、按 domain 选择并安装；后续调用不重扫 |
| `uninstall` | `async uninstall(package_id) -> ActivationReport` | 活动包与未激活副本均委托 Core，成功后通知 |
| `reload` | `async reload(package_id) -> ActivationReport` | 从安装副本热切换，generation 递增 |
| `query` | `async query(package_id=None) -> QueryResult` | 触发 `package.query`，返回 agent-core 事实 |
| `active_packages` | `active_packages() -> tuple[ActivePackageRecord, ...]` | 供界面目录等只读消费者使用 |
| `set_inactive_callback` | `set_inactive_callback(callback)` | 包卸载或停机成功后的兼容通知，不承担必须成功的资源清理 |
| `shutdown` | `async shutdown()` | 逆依赖顺序 `Runtime.unpublish`，不删除副本，重置 Registry |

### 4.2 返回结构

门面直接返回 agent-core 的 `ActivationReport` 和 `QueryResult`，不维护同义类型：

| 类型 | 关键字段 |
| --- | --- |
| `ActivationReport` | `plan_id`、`package_id`、`operation`、`status`、`previous_generation`、`current_generation`、`error` |
| `QueryResult` | `active`、`installed`、`inflight`、`published` |
| `ActivePackageRecord` | `package_id`、`version`、`root`、`generation`、`requires_packages` |

## 5. 生命周期流程

### 5.1 初始化

1. `Registry.init` 绑定管理上下文，调用宿主 `host_event_types` 和 `host_handlers`。
2. `Registry.init` 内部触发一次 `ops.build`；门面与装配层都不得再次触发。
3. `await open_install_dir` 绑定根目录、必传报告路径、固定域和宿主版本，登记运行锁；不安装、不返回路径列表。
4. 任一步失败时，若 Registry 已绑定则解除上下文，重建空 Registry 并向上抛出。

### 5.2 启动激活

```mermaid
flowchart TD
    A["ExtensionManager 截取一次启动快照"] --> B["Core.load_installed(roots) 选版"]
    B --> C["稳定排序并记录安装计划"]
    C --> D["选择 agentserver 包"]
    D --> E["逐包等待依赖后激活"]
    E --> F["更新报告并返回结果"]
```

Core 返回非法声明和依赖拒绝的报告；独立包继续。启动后直接写入目录的新副本不进入当前进程的查询和管理范围，显式安装成功时才加入；报告与域规则见 [F_32](F_extensions-v2_domain-install-report.md)。

### 5.3 卸载

1. 活动包与未激活副本均调用 `Registry.uninstall`，由 Core 统一完成资源与文件清理。
2. AgentServer 装配将既有 `WebUIRuntime.drop_package` 作为 Core 资源清理回调，在删除 store 前执行。
3. Core 完整清理成功后，在门面操作锁外通知 inactive callback；失败保留 Core 清理记录以便重试。

门面不再自行删除未激活副本，避免绕过 Core 的 store 清理。

### 5.4 停机

按 `requires_packages` 计算依赖叶子，先撤销没有剩余依赖方的包，再逐层向上。先核对 Core 的公开卸载判断，再调用 `Runtime.unpublish`，不删除安装目录。失败时继续处理独立包，只通知撤销成功的包；仍有失败则保留门面并抛错，全部成功才解除上下文。补充方案见 [F_12](F_20261023_extensions-v2_management-shutdown.md)。

## 6. 并发与状态边界

- 管理并发由 Core 报告占用保护，等待不持门面锁；初始化、卸载、停机仍有本地锁。包退出通知在锁外；见 [F_11](F_20261023_extensions-v2_management-serialization.md)。
- `init` 幂等：同一门面重复调用不会重复注册事件或重复触发 `ops.build`。
- `shutdown` 后门面回到未初始化状态；再次使用必须重新 `init`。
- 生效包事实只来自 `Runtime`，门面不做缓存。

## 7. 错误语义

| 场景 | 结果 |
| --- | --- |
| 未初始化调用写方法 | `ExtensionFailure`，原因 `extension manager is not initialized` |
| 包不存在或未生效 | `ActivationReport(FAILED, EXTENSION_PACKAGE_NOT_INSTALLED)` |
| 被其他包依赖 | `ActivationReport(FAILED, EXTENSION_PACKAGE_IN_USE)` |
| 同版本副本已存在 | `ActivationReport(FAILED, EXTENSION_INSTALL_COPY_FAILED)` |
| 包内声明 core Handler | `ActivationReport(FAILED, EXTENSION_HANDLER_LEVEL_FORBIDDEN)` |

## 8. 验证

验证入口：`tests/unit_tests/extensions_v2/management/test_registry_facade.py`、`test_activation_publish.py`。

| 场景 | 结果 |
| --- | --- |
| 重复初始化只触发一次 `ops.build` | 通过 |
| 安装、查询、重载、卸载闭环 | 通过 |
| 启动只激活最高版本 | 通过 |
| 卸载未生效副本 | 通过 |
| 停机撤销 Handler 并保留安装副本 | 通过 |
| 卸载后触发 inactive callback | 通过 |
| 卸载被依赖包返回 `EXTENSION_PACKAGE_IN_USE` | 通过 |
| 重载失败保留旧生效实例 | 通过 |

## 9. 风险与遗留

- 门面依赖 agent-core 当前 `Registry.init` 自动触发 `ops.build` 的语义；对端若改为显式构建，门面需同步。
- Core 已为发布的 Handler 与 store 调用记录在途占用，忙时卸载返回 `EXTENSION_PACKAGE_BUSY`。
- `Runtime.unpublish` 不释放 `sys.modules`；重载依赖 agent-core 的模块命名隔离，宿主不额外清理。

### 9.1 store 宿主集成

2026-11-03：本仓只接入 Core 提供的 store 接口，不另定义持久化能力或复制 SDK 文件实现。
`resolve_store_dir()` 读取 `extensions.store_dir`（缺省 `extension/store`），相对路径锚定用户工作目录，跟随已有 `JIUWENSWARM_DATA_DIR` 约定；
AgentServer 将目录传给 `ExtensionManager(store_dir=...)`，由门面构造
`openjiuwen.core.extension.data.JsonStore` 并注入 Registry。
目录策略属于 Swarm，Core 不读取 Swarm 配置或约定具体应用路径。

资源回调复用既有视图清理方法，不修改 WebUI 的消息投递与错误语义。
停机先撤销 Handler，再以 shutdown 原因等待资源清理，成功后释放记录和上下文；安装副本与 store 均保留。
成功卸载才删除包数据，重载保留数据。Core 的 CRUD 与文件契约引用其 store 规约，不在本仓重复定义。

验证入口为 `tests/unit_tests/extensions_v2/test_store_persistence.py`、`test_config.py` 和
`management/test_management_shutdown.py`；方案见 [F_27 store 持久化](F_20261102_extensions-v2_store-persistence.md)。
2026-11-03：排除本地依赖、Token Weather 修复、额外 WebUI 清理行为及其测试后，
使用 rebase 后的本地 Core 执行 Extensions V2 全量回归，结果为 **734 passed、2 skipped**。
跳过 Windows 环境不支持的符号链接和命名管道用例；未启动真实模型或浏览器。

```powershell
.venv/Scripts/python.exe -m pytest -q -rs -o addopts= -o log_cli=false `
  --asyncio-mode=auto tests/unit_tests/extensions_v2
```

### 9.2 state 宿主集成

2026-11-04：按与 store 相同的宿主边界接入 Core `JsonState`。
`resolve_state_dir()` 读取 `extensions.state_dir`（缺省 `extension/state`）；AgentServer 传给
`ExtensionManager(state_dir=...)`，门面构造 `JsonState` 并经 `Registry.init(states=...)` 注入。
初始化失败与停机成功时调用 `unconfigure_state`，与 store 对称。
CRUD、CAS、会话作用域与卸载删除由 Core 维护；本仓只负责目录与装配。
