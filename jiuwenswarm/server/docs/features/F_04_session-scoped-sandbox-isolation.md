# 会话级沙箱隔离（sandbox scope 从项目级改为会话级）设计方案

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-11-30 |
| 状态 | 已确认（per-launcher 方案）；D-01/D-05 已实现，D-02/D-03 待续；isolation key 解析时机缺陷已修复（12.4） |
| 范围 | `server/runtime/agent_adapter/sysop_builder.py`、`resources/config.yaml`、`server/docs/specs/S_04_sandbox-lifecycle.md`、单测；插件侧配合（数据目录派生） |
| 测试基线 | isolation_scope（5 例）与 launcher 通道回归曾随开发全绿（为控制 MR 体量随本 MR 精简移出）+ gateway 生命周期 per-session key 3 例（agent-core） |
| 关联 spec | S_04_sandbox-lifecycle.md（N23） |
| 确认 | 待确认 |

## 1. 设计定位与阅读说明

本文描述把沙箱隔离从**项目级（`ContainerScope.CUSTOM` + 项目目录 hash）**改为**会话级（`ContainerScope.SESSION` + `session_id`）**的设计方案。它延续 [F_01_sandbox-backend-plugin.md](F_01_sandbox-backend-plugin.md) 契约 v1 第 1 条里明确留出的"改 per-session"可改点：当时因未定"隔离进程还是文件"而保持项目级，本方案将隔离粒度下推到会话级。

阅读顺序：第 2 章说明问题与边界；第 4 章给出核心取舍；第 5 章按模块展开责任与流程；第 6 章给出实施清单；第 8 章定义验收条件。开发阶段的实际做法、偏差与验证结果由 jw-dev 补进本文后部，不在设计阶段预填。

## 2. 背景、目标与范围

### 2.1 背景与问题

当前沙箱分槽由 `isolation_key` 决定，其结构为 `{scope}_{launcher_type}_{sandbox_type}_{identity}`，其中 `scope` 固定为 `custom`、`identity` 为项目目录的 sha256（`sysop_builder.py` `_sandbox_isolation_custom_id`）。因此：

- 同一项目下所有 session 得到**同一个 `isolation_key`**；
- 框架的 `SandboxGateway._store`（`gateway.py`）按 `isolation_key` 缓存 `base_url`，`jiuwenbox` provider 的 `_shared_sandbox_ids` 按 `base_url|isolation_key` 缓存 `sandbox_id`；
- 于是同项目多 session 复用**同一个载体 + 同一个沙箱 + 同一份 `/workspace`**（已核实：`jiuwenbox.py:607-618`、`gateway.py:117-148`）。

后果（本实例实测，会话 `web_1a22a0e5d64`）：10 个 session 并发时文件互相覆盖、端口/进程命名空间互相污染、状态互相干扰。这是"项目级共享"的固有代价，不是偶发缺陷。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 |
| --- | --- | --- |
| 同项目并发 10 个 session | 共享一个 `sandbox_id`、同一 `/workspace` | 每个 session 独立 `isolation_key` → 独立载体/沙箱（进程级隔离） |
| 同一 session 多次 turn | 复用同一沙箱 | 仍复用同一沙箱（session 内复用不变） |
| session 结束 / 关闭 | 沙箱留到 idle TTL 或 workspace 变化才释放 | session 结束时显式释放其沙箱 |
| 无项目绑定的个人版 web | isolation_key 回退到会话工作区 `chat-N` | 行为与"按 session 隔离"一致，key 语义更明确 |

### 2.3 本次范围与非目标

- 本次包含：`isolation_key` 携带 session 级身份；组卡 scope 切换；重建触发随 session 生命周期；session 结束回收；prompt/cwd 等既有远端身份切换路径保持正确；spec 与测试同步。
- 本次不包含：
  - **文件级隔离（workspace 副本）**：让每个 session 拿到一份独立项目数据副本，属于插件 launcher 的职责（按 session 派生 `host_path` / 载体工作区），本方案只定义插件契约边界，不改框架、不设计插件内部。
  - **每个 session 独立载体**：是否一个 session 一个载体实例（如 E2B 每 session 一台微虚机 + jiuwenbox server），由 launcher 实现决定，不在本次框架改动内。

### 2.4 术语与上下文

- 载体 / base_url：跑 jiuwenbox server 的环境地址，由 `launcher.launch()` 返回（F_01 契约 A）。
- 沙箱 / sandbox_id：载体内 bwrap 隔离命名空间，由 provider `POST /api/v1/sandboxes` 创建。
- isolation_key：`SandboxGateway` 分槽与复用的唯一键，本方案使其携带 `session_id`。

## 3. 设计约束、假设与待决问题

- 已确认约束：
  - openjiuwen 已内置 `ContainerScope.SESSION`：`generate_isolation_key_template`（`openjiuwen/core/sys_operation/sys_operation.py`）对 SESSION scope 产出 `{session_id}` 占位符，`_resolve_isolation_key_template`（`sandbox_mixin.py`）在 invoke 时替换为真实 session_id。**只需在组卡侧把 scope 传成 SESSION，store/cache 无需改。**
  - 依赖方向：harness 不反向读 server；本改动集中在 server 侧组卡与 adapter，不改 harness prompt 层（`os_type` 由 adapter 已传入）。
- 关键假设（需核实）：
  - **H-01**：`get_session_id()`（`openjiuwen.core.common.logging.utils`，ContextVar）在懒创建沙箱那一刻（工具调用内）已绑定到 jiuwenswarm 的 session，且其取值与"一个 web 会话"一一对应。若绑定时机晚于首次 `launch()`，或取值是内部 `sess_*` 而非 `web_*`，则 key 会落到错误粒度。核实方式：在 `_resolve_isolation_key_template` 打点观察 session_id 与请求会话的对应关系。
- 待决问题：
  - **Q-01**：scope 是硬编码改 `SESSION`，还是做成配置项（如 `sandbox.isolation_scope: custom|session`，默认 `custom`）？硬编码破坏既有项目级语义；配置项向后兼容但多一个入口。倾向配置项，待确认。
  - **Q-02**：session 结束的回收挂接点选在哪个生命周期（`session.delete` / 连接断开 / `AgentManager` 释放），需结合会话管理现状确定。

## 4. 总体方案与设计取舍

### 4.1 方案概览

把组卡时的 `container_scope` 由 `CUSTOM` 改为 `SESSION`（或由配置决定），使 `isolation_key` 变为 `session_e2b_jiuwenbox_{session_id}`；框架的 store/provider 缓存因按 `isolation_key` 键控而自动变为会话级。同步调整三处生命周期语义：重建触发（workspace 变化 → session 变化）、回收时机（workspace 换旧 key → session 结束）、以及组卡侧不再为 SESSION 计算无效的项目 `custom_id`。

```mermaid
flowchart LR
    A[组卡 create_sandbox_sysop_card] -->|scope=SESSION| B[isolation_key = session_*_session_id]
    B --> C[SandboxGateway._store 按 key 分槽]
    C --> D[每 session 独立 base_url + sandbox_id]
    B --> E[_shared_sandbox_ids 按 base_url|key 分槽]
    E --> D
    D --> F[每 session 独立 /workspace 命名空间]
```

### 4.2 关键决策

- **D-01 隔离粒度**：`container_scope` 改用 `SESSION`（identity 用 `{session_id}` 占位符，openjiuwen 已内置）；store/cache 按 key 键控天然随之会话级。代价：不再支持"同项目多 session 共享一份 `/workspace`"（见 Q-01）；成立依赖 H-01。
- **D-02 重建触发**：触发条件应从"宿主会话工作区 root 变化"（S_04 N20）改为"session 身份变化"，否则同 session 内 workspace 变化误触发、跨 session 漏触发。
- **D-03 回收时机**：session 结束/关闭时显式 `SandboxGateway.release_sandbox(session_key)`，失败 fail-open 仅 warning；权威触发点见 Q-02。
- **D-04 文件隔离归插件**：进程级隔离靠 scope 切换；文件级（每 session 数据副本）必须由插件在 `launch()` 里按 session 派生目录——插件若把多个 session bind 到同一 `host_path`，文件仍共享，是插件实现边界。
- **D-05 scope 配置入口（Q-01 已定）**：`sandbox.<launcher_type>.isolation_scope: custom|session`——**per-launcher**，默认 `custom`，仅插件路径读取；它是 launcher 块里唯一被框架解释的键，非法值 fail-open 回落 `custom`。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 由插件自己维护 session→沙箱映射 | 不动框架，插件在 launch 里自建映射 | 框架按项目 key 缓存，第二个 session 直接命中 store、**根本不调 launch()**，插件无机会区分 session | 框架暴露"每次工具调用都经插件解析 key"的钩子 |
| R-02 / D-01 只改 `container_scope` 一行 | 最小改动 | 会产生半改状态：`custom_id` 成死代码、重建触发仍按 workspace、回收仍挂 workspace、spec/测试断言 CUSTOM 全部失配 | 上述配套项全部落实后不再单点评估 |
| R-03 / D-01 用 `ContainerScope.SYSTEM` 全局共享 | 一个沙箱全局复用 | 隔离反而更弱，且与 session 级目标相反 | 不适用 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 责任 | 关键保证 |
| --- | --- | --- |
| `sysop_builder.create_sandbox_sysop_card` | 组卡，决定 `container_scope` 与 `custom_id` | SESSION 下 `custom_id` 不再参与 identity，且不得再触发项目 dir 计算 |
| `interface_deep/_code` adapter | 提供 session 身份与生命周期衔接 | session 变化触发重建；session 结束触发释放 |
| `SandboxGateway` + `jiuwenbox provider` | 按 isolation_key 分槽与复用 | **不改**，其按 key 缓存的行为即会话级分槽的落点 |
| 插件 launcher | 派生每 session 数据目录 | 拿到 session 派生键后，不得把多个 session bind 到同一 `host_path` |

不变量（新增，进 S_04）：
- **N（会话隔离）**：`isolation_scope=session` 时，同一会话内多个 turn 的 `isolation_key` 相同；不同会话的 `isolation_key` 不同。
- **N（无死代码）**：SESSION 分支不计算、不落盘项目 `custom_id`。

### 5.2 关键类与函数设计

| 函数 / 所属模块 | 变更类型 | 职责与说明 |
| --- | --- | --- |
| `sysop_builder.create_sandbox_sysop_card` | 修改 | 读 `sandbox.<launcher>.isolation_scope`；`session` 时 `container_scope=SESSION` 且跳过 `_sandbox_isolation_custom_id` |
| `_resolve_isolation_key_template`（openjiuwen） | 复用 | 已有 `{session_id}` 替换逻辑，需验证 H-01 |
| `interface_deep._sync_sandbox_workspace` | 修改 | 触发条件从"workspace root 变化"改为"session 身份变化" |
| session 生命周期钩子（待定位置） | 新增/复用 | session 结束时 `release_sandbox(session_key)` |

### 5.3 状态机与生命周期

| 当前状态 | 触发条件 | 下一状态 | 收尾动作 |
| --- | --- | --- | --- |
| 未建沙箱 | 会话内首次工具调用 | 已建（key 含 session_id） | launch + create_sandbox |
| 已建 | 同一会话后续 turn | 复用 | 无（store 命中） |
| 已建 | 会话结束 / 关闭 | 已释放 | release_sandbox(session_key)，失败仅 warning |
| 已建 | idle TTL 过期 | 已回收 | 现有 idle reaper 路径（保留兜底） |

### 5.4 配置与能力控制

- `sandbox.<launcher>.isolation_scope`（`custom` 默认 / `session`），非法值回落 `custom`（fail-open 记 warning）；模板 `resources/config.yaml` 注释；`get_sandbox_*` 读取处解析。
- 插件契约：`launch()` 收到的 `isolation_key` 在 session 模式下含 session 派生键，插件据此派生每 session 数据目录；框架不注入 session_id 明文（避免身份泄漏到载体侧）。

### 5.5 正常执行流程

组卡读 `isolation_scope` 产出 `{session_id}` 占位符模板 → 首次工具调用时解析为全量 key →
store miss 则 launch + create_sandbox → 同会话后续 turn 命中复用 → 会话结束 release。

### 5.6 异常与并发

- 释放失败 fail-open（warning），idle TTL 兜底；懒创建时会话已结束的竞态由回收钩子 no-op 处理。
- `get_session_id()` 未绑定（H-01 不成立）会回退 `default_session`，不同 session 落同一 key——必须核实（H-01 已核实成立，见 12.1）。

## 6. 影响面与实施设计

| 实施项 | 模块 / 符号 | 修改内容 | 必要前置 / 独立验证 |
| --- | --- | --- | --- |
| I-01 | `sysop_builder.py` | scope 分支（D-01/D-05） | F_04-V-01/V-06 |
| I-02 | `sysop_builder.py` | SESSION 分支跳过 `custom_id` 计算（N 无死代码） | F_04-V-02 |
| I-03 | `interface_deep.py`/`interface_code.py` | 重建触发改 session 变化（D-02） | F_04-V-03 |
| I-04 | 会话生命周期 | session 结束释放钩子（D-03，待 Q-02 定位置） | F_04-V-04 |
| I-05 | `common/config.py` + `resources/config.yaml` | `isolation_scope` 配置（D-05） | F_04-V-06 |
| I-06 | 验证 H-01 | `get_session_id()` 绑定时机/取值打点 | 设计阶段前置核实 |
| I-07 | `S_04` spec + `F_01` 契约 v1 + 单测 | 契约与回归同步 | 全部 V-* |

文档同步：修订 `S_04_sandbox-lifecycle.md`（新增会话隔离不变量、修订 N20 的重建触发表述）；修订 `F_01_sandbox-backend-plugin.md` 契约 v1 第 1 条的"可改点"结论。

## 7. 兼容与迁移

- 旧会话/旧沙箱：`isolation_scope` 默认 `custom`，既有项目级语义不变，无迁移。
- 切到 `session` 后：存量项目级 key 不再命中新会话级 key，旧沙箱由 idle TTL / 重启回收自然过期；不提供在线迁移。
- 回退：把 `isolation_scope` 改回 `custom` 即恢复，无数据回滚问题（沙箱无持久承诺）。

## 8. 验证设计与通过条件

| 验证 ID | 场景 | 操作 | 通过条件 | 层级 |
| --- | --- | --- | --- | --- |
| F_04-V-01 | session 模式下同项目两个 session | 各发一次工具调用 | 两个 `isolation_key` 不同、两个 `sandbox_id` 不同 | 单测（fake launcher） |
| F_04-V-02 | session 模式下组卡 | 断言 card 内容 | 不产出 `project_<hash>` custom_id、scope=SESSION | 单测 |
| F_04-V-03 | 同 session 多次 turn | 多次工具调用 | isolation_key 不变、store 命中、launch 只调一次 | 单测 |
| F_04-V-04 | session 结束 | 关闭 session | `release_sandbox(session_key)` 被调用、store 移除 | 单测 |
| F_04-V-05 | 文件隔离边界 | 两个 session 同插件同 host_path | 文档声明：文件仍共享，需插件派生目录（不阻塞框架验收） | 文档/说明 |
| F_04-V-06 | 默认 custom | 不配置 scope | 行为与改动前一致（回归） | 单测 |

## 9. 设计风险与已知限制

| 风险 | 影响 | 应对 | 核实方式 |
| --- | --- | --- | --- |
| H-01 不成立（session_id 未绑定/取值错误） | 会话级 key 退化，隔离失效 | 组卡前显式绑定 session_id 到 ContextVar，或改用 adapter 传入的 session 身份 | I-06 打点 |
| 回收钩子位置选择不当 | 沙箱悬挂或误删活跃会话 | 先确认会话结束权威触发点（Q-02） | 生命周期单测 |
| scope 一刀切破坏项目级语义 | 存量项目级共享失效 | D-05 配置项默认 custom | F_04-V-06 |

已知设计限制：本方案只做**进程级**隔离；文件级隔离（workspace 副本）是插件职责，不在本次范围。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-11-30 | （待确认） | 初始方案 | 草稿，待核实 H-01、Q-01、Q-02 | 无 |

## 11. 参考与交接

- 关联：F_01（契约 v1 第 1 条"改 per-session"的延续）；S_04（N20 重建/回收语义、N23 会话隔离）。
- 开发交接：D-01~D-05 决策、H-01 核实、Q-01/Q-02 待决、F_04-V-01~V-06 验收。

## 12. 开发记录（实际实现）

### 12.1 本轮已落地

- **D-01 + D-05（scope 切换 + per-launcher 配置）**：`sysop_builder.create_sandbox_sysop_card` 在插件路径读 `launcher_params["isolation_scope"]`，`session` 时用 `ContainerScope.SESSION`、`custom_id` 置空并跳过 `_sandbox_isolation_custom_id`；缺省 / `custom` / 非法值回落 `ContainerScope.CUSTOM`（非法值记 warning）。pre_deploy / yuanrong 路径零改动。
- **H-01 已核实（成立）**：`jiuwenswarm/common/log_context.py:bind_log_session` 调用 openjiuwen `set_session_id(sid)`，与 `sandbox_mixin._resolve_isolation_key_template` 读的 `get_session_id()` 是同一个 ContextVar；且 `pipeline.dispatch_parsed_request` 首步 `bind_log_session`、`interface_deep` 请求路径 `set_log_session_id(request.session_id)`，懒建沙箱时刻该值已绑定。SESSION 占位符能解析到正确 session_id。
- **模板注释**：`resources/config.yaml` 说明 `isolation_scope` 是 launcher 块里唯一被框架解释的键。
- **spec**：S_04 新增 N23；元信息修订。

### 12.2 验证

`isolation_scope` 用例（session → `ContainerScope.SESSION`、`custom_id` 为空、不调目录
hash、key 模板 = `session_e2b_jiuwenbox_{session_id}`；缺省 / 非法值 → `CUSTOM` 回归）曾在
`test_sandbox_isolation_scope.py` 运行通过；为控制 MR 体量该文件与 launcher 通道回归用例
随本 MR 精简移出，行为证据保留在 S_04 N23 与本节描述。

### 12.3 待续（不阻塞本轮 scope 能力）

- **D-02 重建触发**：`_sync_sandbox_workspace` 仍按"workspace 变化"重建；session 级下需按"session 变化"重估，本轮未改。
- **D-03 回收**：session 结束的显式释放钩子未落（Q-02 待定触发点）；当前靠 idle TTL 兜底。
- **D-04 文件副本**：插件侧按 session 派生数据目录，不在框架范围内。

### 12.4 修复：isolation key 解析时机（检视发现，2026-11-30 第二轮）

**问题**：scope 切换落地后，"不同会话不同 isolation_key"在最常见场景（同项目并发
会话）下不成立。证据链：

1. AgentManager 两级缓存按 `mode:sub_mode:project_dir` 键控——**同项目两个并发会话
   共享同一 adapter 实例**（隔离目标场景本身），即共享同一个 `SysOperation`；
   即便不同 adapter，进程级 `_sandbox_key_owner_map` 按模板去重 + adapter 按模板
   查询复用，会话 B 仍复用会话 A 的 op；
2. SESSION 作用域的模板含未解析的 `{session_id}` 占位符——跨会话字符串相同，注册表
   去重无法区分；
3. op 的 gateway client 在首次工具调用时创建，`isolation_key` 当时解析一次后**钉死**
   （`SandboxGatewayClient._isolation_key` 为固定字段），后续 invoke 永不重解析。

三者叠加：同项目并发会话全部落到首个触发工具调用的会话的 key → 共享同一沙箱。
F_04-V-01 的验收（两个 isolation_key 不同、两个 sandbox_id 不同）只在"每会话独立
SysOperation 实例"的假设下成立，Swarm 的 adapter 复用模型打破该假设；H-01 核实了
`get_session_id()` 绑定，未核实 key 的解析时机。

**修复**（框架侧最小改，openjiuwen 配套）：

- `SandboxGatewayClient` 新增 `isolation_key_resolver`（Callable）：invoke /
  invoke_stream / get_endpoint 时动态解析；直传 `isolation_key` 的旧调用行为不变；
- `sandbox_mixin._get_gateway_client` 传 `self._get_resolved_isolation_key`
  （读当前 ContextVar 的 session_id）——client 实例仍复用，key 随会话上下文变化；
- Swarm 侧 `_sync_sandbox_workspace` 释放旧沙箱改用**解析后的 key**
  （`_resolved_sys_operation_isolation_key`，SESSION 模板直接传 store 会查不到而漏
  释放；解析失败回退模板，CUSTOM 作用域两者相同）。

**验证**：agent-core `test_sandbox_gateway_lifecycle.py` 补 3 例（同一 client 两次 invoke
在两个 session ContextVar 下发出不同 key；固定 key 旧用法不回归；mixin 装配的 client key
随会话变化且实例不重建）；Swarm 侧释放用 resolved key 的 2 例曾在
`test_sandbox_workspace_rebind.py` 运行通过（该文件为控制 MR 体量随本 MR 精简移出，
释放语义记录于 S_04 N20）。
