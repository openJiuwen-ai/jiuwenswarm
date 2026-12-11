---
title: JiuwenMate F_14 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_14_workspace-read
---

# JiuwenMate F_14 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 工作空间、资源与知识装配。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_14_workspace-read](../../../../implementation-records/F_20261015_jiuwenmate-workspace-and-knowledge_office-files.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

第 2～8 节保留最初的受控文件工具方案；第 11 节补充资源装配，第 12 节记录当前 Bash 扩展。文件工具的范围拒绝与条件写入仍有效，但不能约束新增的本地 Bash，不应将前文文件工具的隔离保证理解为所有工具的共同保证。

### 2.1 背景与问题

S1 私聊闭环要求同事能够读取用户提供的资料。此前 `spec_provider.HOST_OPEN_FEATURES` 只开放 `construction`，发布的 Spec 关闭 `enable_sys_operation`，执行端口不提供 `workspace_access`，同事没有任何文件工具。

core `9eb336b4` 已提供 PA-14：Spec 声明 `workspace_read` 且开启 `enable_sys_operation` 时，`PersistentWorkspaceReadRail` 只注册 `read_file` 与 `list_files` 两个工具。每次调用前，工具向宿主的 `workspace_access.resolve_read_scope(execution)` 取得读取范围，经 `validate_read_scope` 核对身份后，由 `resolve_read_path` 拒绝绝对路径、`..` 与越出范围的符号链接。宿主只需提供范围，不实现路径检查。

同一版本 core 也提供了 PA-16：Spec 声明 `workspace_write` 时，`PersistentWorkspaceWriteRail` 注册 `write_file` 与 `edit_file`。每次写入前，该 Rail 向宿主的 `workspace_write_access.resolve_write_scope(execution)` 取得写入范围，由 `resolve_write_path` 检查路径，并读取目标文件的内容摘要作为条件写入的前提；随后 PA-15 的 `PersistentToolIntentRail` 记账 `tool.intent` 并等待落盘，成功后才实际写入。文件在预检之后被改动时，写入返回 `version_conflict`。JiuwenSwarm 的 `HostCommitPort` 已在 `85b0e66d` 中验证：意图先落盘再产生副作用，落盘失败时副作用为零。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 用户在 Web 私聊中请同事查看资料 | 同事没有文件工具 | 同事用 `list_files`、`read_file` 读取自己办公目录中的文件 |
| 用户在 Web 私聊中请同事生成或修改文件 | 同事只能读取 | 同事用 `write_file`、`edit_file` 在自己办公目录中创建和修改文件；每次写入前记账 `tool.intent` |
| 两次写入针对同一文件，且文件在预检后被改动 | 不适用 | 后写入的一方得到 `version_conflict`，不覆盖他人的修改 |
| 访问其他 Session 的私有草稿 `sessions/<其他 session_id>/` | 不适用 | 读写都返回 `forbidden` |
| 模型请求办公目录之外的路径（`..`、绝对路径、指向外部的符号链接） | 不适用 | 工具返回 `forbidden`，回复中不含目录外内容与宿主路径 |
| 飞书群聊请求 | 原先文件工具均无工作空间范围 | `workspace_read` 可读当前 Session 草稿和 Agent 的共享工作空间（含 `output/`），其他 Session 草稿不可读；`workspace_write` 文件工具仍为 `forbidden` |
| 飞书私聊请求 | 原先仅读取已选知识副本 | 除保留当前发布版本的 `workspace_knowledge_read` 外，也按 `workspace_read` 读取 Agent 共享工作空间与当前 Session；其他 Session 草稿不可读，`workspace_write` 文件工具仍为 `forbidden` |
| 最终文件交付 | 文件可能留在某次执行的临时目录 | Agent 将最终文件复制或移动到工作空间 `output/`，再以 `output/<文件名>` 调用 `share_file`；宿主不自动移动文件 |
| 用户需要知道文件放在哪里 | 无入口 | 同事详情页“知识”分区显示办公目录的本机路径 |
| 删除同事 | 删除版本、Template 与窗口数据 | 同时删除其办公目录（含私有草稿） |

### 2.3 本次范围与非目标

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
sequenceDiagram
    participant Svc as PersistentAgentService
    participant Drv as ExecutionDriver
    participant Core as core 文件工具
    participant Port as HostWorkspaceAccess
    participant Commit as HostCommitPort
    Svc->>Svc: publish：建立办公目录；Spec 开启 workspace_read、workspace_write
    Drv->>Drv: 读写端口均为本同事的 HostWorkspaceAccess
    Drv->>Drv: build_invocation 核对端口归属
    Core->>Port: 读取前 resolve_read_scope / 写入前 resolve_write_scope
    Port-->>Core: 请求范围含对应能力时 allowed，否则 forbidden
    Core->>Core: 路径检查；写入时读取原文件摘要
    Core->>Commit: 写入前记账 tool.intent 并等待落盘
    Core->>Core: 条件写入；文件已被改动时返回 version_conflict
```

### 4.2 关键决策

#### D-01 授权依据为请求的访问快照与发布版本知识范围

- 选择与依据：Request 接受时冻结 `AccessSnapshot`。启动范围与来源范围都含 `workspace_read` 时，PA-14 读取工具可访问该 Agent 工作空间；core 仍排除其他 Session 的私有草稿，仅当前 `session_id` 对应目录和共享内容可读。Web 的既有读写授权不变。2026-10-21 起，Feishu 私聊与群聊均在两个 scope 中加入 `workspace_read`，不加入 `workspace_write`；私聊另保留既有 `workspace_knowledge_read`，发布版本仍固定其知识副本。文件工具授权不等于 Bash 沙箱，Bash 的边界仍是提示词约定。
- 实现体现：`HostWorkspaceAccess.resolve_read_scope`、`resolve_write_scope`、`resolve_feishu_access` 与 `ConfigSnapshot.knowledge_root`。

#### D-02 目录按命名空间与同事划分，路径检查交给 core

- 选择与依据：目录为 `<数据根>/workspaces/<namespace_id>/<agent_id>`，与数据库、Template、窗口数据分开。名称只允许字母、数字、`_`、`-`，避免由标识构成越界路径。宿主不重复实现路径检查，由 core 的 `resolve_read_path`、`resolve_write_path` 统一处理。
- 实现体现：`WorkspaceStore`。

#### D-03 端口由宿主构造并在调用前核对

- 选择与依据：Spec 声明 `workspace_read` 或 `workspace_write` 时，`build_invocation` 要求对应的 `ports.workspace_access` / `ports.workspace_write_access` 是本同事的 `HostWorkspaceAccess`，否则拒绝调用，避免以他人的范围或空端口执行。端口收到其他同事的 Execution 时抛出异常，core 按 `unknown` 拒绝。
- 实现体现：`spec_provider.build_invocation`、`ExecutionDriver`。

#### D-04 系统提示补充路径说明

- 选择与依据：core 的工具描述要求绝对路径，与路径检查相反，模型按描述调用会被拒绝。不修改 core 时，在发布的系统提示末尾追加 `WORKSPACE_PROMPT`，说明使用工作空间相对路径、修改前先读取、遇到版本冲突时重新读取。执行时再注入本次 `sessions/<session_id>/` 的用途；普通中间文件直接放该目录，Lark Slides 专用状态放其 `.lark-slides/`，最终文件复制或移动到共享 `output/`，再用 `output/<文件名>` 调用 `share_file`。不得将提示词或 Bash cwd 表述为强制隔离。
- 实现体现：`service.WORKSPACE_PROMPT`、`publish`。

#### D-05 Web 运行时启动时重新发布

- 选择与依据：旧版本 Spec 未开启文件能力。运行时首次启动前，`refresh_published` 重新发布没有未发布修改的同事；设置未变时 `publish` 沿用原版本，有未发布修改的同事保持原版本，避免把草稿发布出去。
- 实现体现：`PersistentAgentService.refresh_published`、`JiuwenMateWebAdapter._runtime`。

#### D-06 工作空间按 Agent 共享，Session 中间文件与最终文件分区

- 选择与依据：工作空间仍由 `namespace_id + agent_id` 唯一确定，多个飞书私聊 / 群聊共享同一根目录。执行入口在构建 Invocation 和解析 workspace scope 前创建 `sessions/<session_id>/`；非法 Session ID 或创建失败均失败关闭，禁止回退到 Agent 根目录。工作空间内用于授权的目录拒绝符号链接和 Windows reparse point，并在生成读写 scope 时再次验证当前 Session 路径仍位于 Agent 工作空间下，避免 `current_session_root` 特例越界。非 Lark Slides 中间文件直接放当前 Session 根目录；`.lark-slides/` 只用于 Lark Slides 专用计划、截图和恢复状态。Agent 的最终交付文件放共享 `output/`，跨 Session 可读。core 路径策略继续拒绝兄弟 Session 草稿。既有 Agent 根目录 `.lark-slides/` 等文件不自动移动或删除。
- 实现体现：`WorkspaceStore.ensure_session`、`WorkspaceStore.ensure`、`HostWorkspaceAccess._session_roots`、`ExecutionDriver`。

```text
workspaces/local/<agent_id>/
├── sessions/
│   └── <session_id>/
│       ├── <普通中间文件>
│       └── .lark-slides/       # 仅 Lark Slides 的计划、截图和恢复状态
└── output/                     # Agent 跨 Session 共享的最终文件
```

#### D-07 写入不经人工确认


### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 关键差异 | 拒绝原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 按渠道判断授权 | 不改访问快照 | 授权分散到端口内部，且与已冻结的请求事实不一致 | 无 |
| R-02 / D-06 只允许写入私有草稿区 | 共享文件只读 | 同事产出的文件无法在其他会话中继续使用；负责人选择整个目录可写 | 无 |
| R-03 / D-04 修改 core 的工具描述 | 描述与检查一致 | 本期不修改 agent-core | core 修正描述后删除提示中的路径说明 |
| R-04 / D-04 系统提示中写入草稿目录名称 | 模型可直接使用草稿区 | 系统提示由各 Session 共用，无法写入具体 `session_id`；改写请求文本会污染用户输入 | core 执行头带出 `session_id` 后 |
| R-05 / 范围 同时装配 Skill | 能力更完整 | Skill 机制会挂载代码与命令工具 | S2b |

## 5. 详细设计

### 5.1 模块责任

- `WorkspaceStore`：`path` 校验名称并返回目录；`ensure` 逐级检查并以私有权限建立 Agent 根目录与共享 `output/`，拒绝符号链接 / Windows reparse point 并核验规范路径；`ensure_session` 校验 `session_id` 后创建私有 Session 目录；`remove` 删除目录。
- `HostWorkspaceAccess`：持有一个同事的目录；`scope` 返回 `(namespace_id, agent_id)`；生成读写 scope 前经 `WorkspaceStore.validate_session_paths` 复核当前 Session 路径未重定向且仍在 Agent 工作空间下，再按 D-01、D-06 返回 `WorkspaceReadScope` / `WorkspaceWriteScope`，`source_ref` 为 `workspace://<namespace_id>/<agent_id>`。同一实例同时作为读取端口与写入端口；飞书的 `workspace_read` 仍由 core 文件工具检查文件路径，Feishu 不获 `workspace_write`。
- `PersistentAgentService`：`publish` 建立目录，Spec 写入 `enabled_features=["construction", "workspace_read", "workspace_write"]`、`enable_sys_operation=True`、`enable_read_image_multimodal=False` 与追加路径说明的系统提示；`refresh_published` 按 D-05 重新发布；`delete_colleague` 删除目录；视图带 `workspace_dir`。
- `ExecutionDriver`：每次执行先创建该 `ExecutionContext.session_id` 对应的目录，再构造本同事的 `HostWorkspaceAccess` 和 Invocation；Bash cwd 及路径提示绑定当前 Session，并为该 Invocation 提供共享 `output/` 路径。
- 前端：`toColleague` 解析 `workspace_dir`；同事详情页“知识”分区显示目录与说明。

### 5.2 接口

`ColleagueView.workspace_dir`：办公目录的本机绝对路径，字符串。页面只显示该路径，不通过接口读取或上传文件。

## 6. 影响面与实施设计

| 实施项 | 文件 | 修改内容 | 验证产物 |
| --- | --- | --- | --- |
| I-01 | `ports/workspace_access.py` | `WorkspaceStore`、`HostWorkspaceAccess`、`WORKSPACE_READ`；写入部分新增 `WORKSPACE_WRITE`、`SESSIONS_DIR`、`resolve_write_scope` 与私有草稿根目录 | JM-14-V-01、V-02 |
| I-02 | `spec_provider.py` | 开放 `workspace_read`、`workspace_write`；`build_invocation` 核对两个端口 | JM-14-V-01、V-03 |
| I-03 | `service.py`、`models.py` | 发布、重新发布、删除与视图字段；写入部分更新能力列表与路径说明 | JM-14-V-01 |
| I-04 | `execution_driver.py`、`agent_manager.py` | 执行端口加入读取与写入范围 | JM-14-V-01 |
| I-05 | `web_adapter.py` | `WEB_ACCESS` 加入 `workspace_read`、`workspace_write`；运行时启动前重新发布 | JM-14-V-01 |
| I-06 | 前端 `types.ts`、`jiuwenmateApi.ts`、`pages/ColleagueProfilePage.tsx`、中英文文案 | 显示办公目录；写入部分更新说明文案 | — |
| I-07 | [`test_resource_scope.py`](../../../../../../tests/unit_tests/server/jiuwenmate/test_resource_scope.py)、[`test_web_real_core.py`](../../../../../../tests/integration_tests/jiuwenmate/test_web_real_core.py)、[`test_core_contract.py`](../../../../../../tests/unit_tests/server/jiuwenmate/test_core_contract.py)、前端 `tests/jiuwenmateApi.test.mjs`；既有测试替身补充 `workspaces` 与端口 | 单测、真实 core 集成测试与前端解析测试 | — |

兼容核对：既有表结构不变；旧版本 Spec 仍可执行（未声明文件能力时不要求端口），Web 运行时启动后按 D-05 重新发布；`ExecutionDriver` 构造参数不变；个人版方法与事件不变。

### 8.1 验证设计与通过条件

| 验证 ID | 场景 | 验证入口 | 预期结果 | 层级 |
| --- | --- | --- | --- | --- |
| JM-14-V-01（只读部分） | Web 请求读取本同事目录；越界与无授权请求被拒绝 | `test_resource_scope.py` | 相对路径解析到本同事目录；缺少任一范围时为 `forbidden`；`..`、绝对路径、Windows 盘符、外链符号链接为 `forbidden`；其他同事的 Execution 抛出异常；非法名称被拒绝；发布建立目录、删除移除目录；重新发布跳过有未发布修改的同事；缺少或错配端口时拒绝调用 | 单测（真实 SQLite、真实 core 路径检查） |
| JM-14-V-01（执行部分） | 真实 core 执行中调用 `read_file` | `test_web_real_core.py::test_a_colleague_reads_only_its_office_directory` | 读取目录内文件时回复含文件内容；请求 `../other/secret.md` 时回复不含他人文件内容与宿主路径 | 集成（真实 core `9eb336b4`，模型为替身） |
| JM-14-V-02（Session 隔离） | 本会话访问自己的草稿；访问 `sessions/` 与其他会话的草稿 | `test_resource_scope.py::test_a_session_reaches_its_own_drafts_only` 等 | 本会话子目录可读可写；`sessions/`、其他会话子目录及其文件读写均为 `forbidden`；非法 `session_id` 抛出异常 | 单测（真实 core 路径检查） |
| JM-14-V-04（Feishu 工作空间与产物布局，2026-10-21） | 飞书私聊 / 群聊授权、Session 初始化、共享最终文件读取与产物路径 | `test_feishu_group_production_wiring.py`、`test_resource_scope.py`、`test_session_scheduler.py`、`test_bash_runtime.py`、`test_output_files.py` | 两类 Feishu Request 的启动与来源 scope 都有 `workspace_read`、都没有 `workspace_write`；私聊保留 `workspace_knowledge_read`；`output/` 跨 Session 可读，兄弟 Session 草稿不可读且写入仍 forbidden；Session 目录在 Invocation 构建前存在；Session 授权路径拒绝 symlink / reparse point；Bash 默认 cwd 为当前 Session、相对 workdir 从该目录解析且输出路径指向共享 `output/`；当时 `share_file` 的交付副本策略见 JM-09 记录；该策略后由 F_09 2026-10-21 JM-09 跟进改为直接从 `output/` 解析与投递，不再复制到宿主 `outputs/` | 单测 / 真实 core 路径检查；不等同真实飞书文件投递验收 |
| JM-14-V-02（冲突识别） | 文件在预检后被改动 | agent-core PA-16 条件写入测试 | 返回 `version_conflict`，不覆盖 | 由 core 组件测试覆盖；宿主只提供本机条件写入文件系统 |
| JM-14-V-03 | 真实 core 执行中写入、修改、越界写入 | `test_web_real_core.py::test_a_colleague_writes_and_edits_shared_files_but_not_other_sessions_drafts` | `write_file` 创建、`edit_file` 修改共享文件，结果为“定稿”；写入其他会话草稿返回 `workspace path is not writable` 且文件不存在；SQLite 中按顺序记录 `write_file`、`edit_file` 两条 `tool.intent`，目标均为该文件；回复不含宿主路径 | 集成（真实 core `9eb336b4`、真实 `HostCommitPort` 与 SQLite，模型为替身） |
| JM-14-V-03（写前屏障） | 意图落盘成功与失败 | `test_web_real_core.py` 的 PA-15 两项用例（`85b0e66d`） | 意图先落盘再产生副作用；落盘失败时副作用为零 | 集成 |

JM-14-V-01 的 Skill / MCP / 插件部分不在本次范围；V-03 中“清理一个实例不卸载其他实例的工具”随 Skill 装配验证。

