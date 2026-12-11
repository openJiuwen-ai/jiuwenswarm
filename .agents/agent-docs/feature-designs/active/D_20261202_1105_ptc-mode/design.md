---
id: D-20261202-1105-ptc-mode
title: JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版）
slug: ptc-mode
status: in-development
stage: active
author: yangzequ
reviewers:
- yangzequ
created: 2026-12-02
updated: 2026-12-02
approved-date: 2026-12-02
domain: harness
modules:
- agent-harness
- agent-server
- agent-runtime
- session-management
- observability
- web-ui
- ptc-runtime
- web-gateway
- gateway-messaging
- agent-core/events
tags:
- ptc
- programmatic-tool-calling
- in-process
- asyncio
- pyo3
- v8
- rusty-v8
- permissions
- mode-matrix
- observability
scope: JiuwenSwarm、AgentGateway 与 AgentCore 三仓的 PTC 会话模式（Work/Code × Normal/Plan）、主进程 asyncio 协程驱动的内嵌 Codex rusty_v8 执行引擎（PyO3 扩展 packages/ptc-v8-native）与预注册 Python
  异步 handler 回调机制、P0 full_access 硬门控与 P2 原地审批分阶段推进、前端聚合卡片、双通道历史隔离与 OTel 父子追踪
related:
- D-20261107-1635-trajectory-session-store-and-serving
- D-20261107-1635-trajectory-observability-web-ui
type: D
files: []
legacy_path: .agents/agent-docs/designs/active/D-20261202-1105-ptc-mode/design.md
legacy_module_refs:
- jiuwenswarm/agents/harness/ptc
- jiuwenswarm/agents/harness/common
- jiuwenswarm/server/runtime
- jiuwenswarm/server/runtime/agent_adapter
- jiuwenswarm/server/runtime/session
- jiuwenswarm/runtime
- jiuwenswarm/observability
- jiuwenswarm/channels/web/frontend
- packages/ptc-v8-native
- scripts
- agent-gateway/agent_gateway/common
- agent-gateway/agent_gateway/channel_manager/web
- agent-gateway/agent_gateway/message_handler
- agent-core/openjiuwen/core/events
module_note: 按文档描述的主要职责归类，原实现范围见 legacy_module_refs 和 files。
path_topic: ptc-mode
legacy_related:
- D-20261130-1644-ptc-mode
- SDD-0025
- SDD-0026
related_note: SDD-0025 和 SDD-0026 已通过迁移映射关联至归档设计。D-20261130-1644-ptc-mode 仅有原稿引用，仓内目标待核实。
author_email: yangzequ1@huawei.com
legacy_module_decisions:
  jiuwenswarm/runtime:
    disposition: mapped
    targets:
    - agent-runtime
    - session-management
    reason: 包公开导出与 service.py 明确 AgentRuntime 为生命周期所有者；按每份文档的执行、插件运行和会话事务范围关联已有 agent-runtime/session-management，不把整个 runtime 根目录视为单一全局别名。
  packages/ptc-v8-native:
    disposition: mapped
    targets:
    - ptc-runtime
    reason: 新增 ptc-runtime，父级 agent-harness，统一描述 PTC 执行模式、进程内 V8 引擎、工具调用桥接及对应会话配置；原生引擎暂不另设子模块，外仓协议后续单独确认。
  scripts:
    disposition: not-applicable
    targets: []
    reason: 测试、夹具、脚本、使用文档或部署配置属于辅助范围；按仓库既定边界保留代码域，不为这些物理目录新增业务模块。业务功能已明确时只在文档级关联。
  agent-gateway/agent_gateway/common:
    disposition: external
    targets: []
    external_repository: agent-gateway
    external_scope: agent_gateway/common 的模式与协议契约
    reason: 原文已明确 Gateway 外仓归属，邻仓没有提供 MODULES.yaml；只确认外仓业务引用，不编造外仓逻辑 ID、不登记成本仓实现。
  agent-core/openjiuwen/core/events:
    disposition: mapped
    targets:
    - agent-core/events
    reason: 源仓 Core 的 events 已确认登记；Swarm 保留对外部事件契约的消费关系。
    source_contracts:
      agent-core/events:
        definition_sha256: 5cbf68d91c3c2eaa87b2864a80cd787e8fca399f04555649e03ada10edac5e32
        prior_registry_sha256:
        - 552a708ff141ebb861100cb5d5ce28c64bf6bce8a8703fe787528b18be3a2bcb
        - 6ca26348031d4c2596ad1d9f6430e3da366fa33d4af5b64464bc190fe1613749
---

# JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版）

## 1. 设计定位与阅读说明

本文定义 JiuwenSwarm 引入 **PTC（Programmatic Tool Calling，程序化工具调用）** 会话执行模式的完整架构、主进程内嵌 `rusty_v8` 引擎与 Python `asyncio` 异步回调接口契约、数据结构、状态机、异常与并发语义、打包约束及验证通过条件，作为正式设计评审与后续跨仓研发落地的方案基线。

本文基于已归档的独立子进程版本（[[D-20261130-1644-ptc-mode-design|D-20261130-1644-ptc-mode]]，保持归档不动）复制演进而来，保留已锁定的模式矩阵、工具四分法暴露、11 个高频 `DIRECT` 工具签名、`run_code`/`wait_code` 契约、P0/P2 权限分阶段（方案 A）、双通道历史隔离与 OTel 追踪设计，**核心架构调整如下**：

- **由“独立 OS 子进程 + `stdin/stdout` NDJSON 跨进程协议”调整为“主进程内起 `asyncio` 协程执行 + 内嵌 Codex `rusty_v8` 执行引擎（PyO3 原生扩展 `packages/ptc-v8-native`）”**：
  - 消除跨进程子进程派生、管道 NDJSON 帧编解码、独立二进制定位自拉起及 Windows Job Object 孤儿回收复杂度；
  - 要求 JS 脚本在主进程协程驱动下执行到 `await tools.<name>(args)` 时，经进程内零 IPC 桥接**直接触发调用预先注册的 Python `async` handler 接口**，并在 Python 协程完成后精准 `resolve`/`reject` 对应的 V8 `Promise`；
  - 继续遵循 `PTCScriptRuntime` / `PTCExecutionSession` 深模块接缝，确保上层 `ScriptRunHandler`、`PTCSubCallBridge`、`PTCRail` 与前端/网关零感知演进，并保留在多租户强隔离诉求下切回顾档子进程模式的扩展能力。

管理字段（作者、状态、日期等）仅在上方 frontmatter 维护；本文属于开发前方案资产，不记录实际实施结果或验证证据，实施记录与偏差归档将在开发阶段由 `jw-dev` 沉淀至 `features/`。

建议按角色阅读：

- **总体与评审视角**：第 2、3、4、9 章（目标、边界、核心决策 D-01～D-06、主进程内嵌与归档子进程对比及风险权衡）。
- **主进程协程运行时、`rusty_v8` 内嵌扩展与预注册 Python 异步 Handler 视角**：第 5.1、5.2（重点 5.2.3 节）、5.3.1、5.3.2、5.6、5.7、5.8、5.9、5.11.4 节。
- **权限、P0 硬门控与 P2 原地审批通道视角**：第 4.2（D-04）、5.2、5.3.4、5.8、5.9、5.10 节与第 6.1 节。
- **AgentGateway 与模式路由视角**：第 4.2（D-02）、5.3.5、5.4、6.1、7 章。
- **前端展示、历史恢复与可观测性视角**：第 5.3.4、5.5、5.10、5.11.2、5.11.3 节。

---

## 2. 背景、目标与范围

### 2.1 背景与问题

在现有 `Single Agent`（Work / Code）会话模式下，模型执行多步文件扫描、跨文件筛选、循环批处理与聚合汇总任务时，每调用一次工具都必须完成一次完整的 LLM ReAct 往返，同时所有中间工具的原始大文本输出都会写入对话上下文。这带来三个直接痛点：

1. **高往返延迟与高成本**：一次 10–30 步的检索过滤任务触发 10–30 轮 LLM 推理，端到端耗时与 Token 消耗随步骤数线性放大。
2. **上下文窗口快速膨胀**：中间文件片段、grep 命中与列表结果在被模型筛选前已全部灌入历史消息，挤占有效上下文并提前触发压缩（compaction）。
3. **跨三仓现存技术断层（已核实源码事实与架构演进动因）**：
   - **跨语言 JS 执行与 Python 异步工具生态的直接桥接诉求**：此前归档版（`D-20261130-1644-ptc-mode`）采用独立 Rust `ptc-worker` 子进程 + `stdin/stdout` NDJSON 协议，虽然具备 OS 级崩溃隔离，但也引入了跨进程启动延迟、管道帧序列化/写锁、独立可执行文件寻址、Windows Job Object 防孤儿与双产物运维等工程复杂度；另一方面，Python 社区包装层 `mini-racer` 存在个人维护、V8/ICU Notice 合规缺失及异步回调不透明等问题。本版直接引入 **Codex CLI 生产验证的 `rusty_v8`（Cargo `v8` crate）** 并以 **PyO3 原生扩展（`packages/ptc-v8-native`）** 内嵌至 `agent_server` 主进程，由主进程 `asyncio` 协程直接驱动单次隔离的 `v8::Isolate` 执行线程，使 JS 执行到 `await tools.<name>(args)` 时通过进程内零 IPC 桥接直接触发**预先注册的 Python `async` handler 接口**，并叠加 `add_near_heap_limit_callback` + 受限 `ArrayBufferAllocator` + 单条结果体积上限三道主进程内存防线。
   - **审批中断机制不适配多步脚本**：AgentCore 当前 Web/桌面默认路径通过 `AbortError(cause=ToolInterruptException)` 终止整个 ReAct 轮次并在恢复时从头重放外层工具（`openjiuwen/core/single_agent/interrupt/handler.py:327-410`），且 JiuwenSwarm 的 `RootPermissionQueueRail._bind_wrapper_resume`（`jiuwenswarm/agents/harness/common/rails/permissions/root_permission_queue_rail.py:333-386`）仅硬编码允许 `ProgressiveToolRail`；对多步脚本重放会重复触发前 N-1 步非幂等副作用并清空当前脚本的 V8 内存状态。
   - **智能审批存在 `ops.tool.check` 盲区与降级旁路**：JiuwenSwarm 的 `AutoPermissionInterruptRail` 仅继承 `AgentRail`（非 `PermissionInterruptRail`），导致 AgentCore `ops.tool.check` 调用 `find_rails_by_type((PermissionInterruptRail,))` 为空并静默返回 `allow`（`openjiuwen/core/events/builtins/handler_ops/tool_ops.py:92-121`）；同时其降级人工分支直接调用 `base_rail._raise_interrupt`（`jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/runtime_bridge.py:247-260`），绕过了 AgentCore 已预留的原地挂起钩子 `ToolPermissionHost.request_permission_confirmation`。
   - **AgentGateway 模式矩阵与 E2A 枚举存在静默回退陷阱**：`agent_gateway/common/mode_matrix.py:399-405` 中 `elif environment == "code"` 会将 `ptc.code.*` 误推导为普通 `code`；`e2a.message.Mode.from_raw` 与 `ChannelMode` 缺少 `ptc` 成员时会静默回退为 `agent`。

### 2.2 目标与关键场景

引入与 `Single Agent`、`Team` 并列的 **PTC 会话执行模式**，使模型将多步工具编排编写为纯 JavaScript 异步脚本，在 `agent_server` 主进程中通过 `asyncio` 协程驱动内嵌的 **`rusty_v8` 隔离执行会话（`NativeV8Session`）** 执行；脚本执行到 `await tools.<name>(args)` 时直接触发预先注册的 Python 异步工具 handler，仅将增量或汇总结果回传模型。

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 在桌面端 / Web 端新建会话（Work 或 Code 工作模式，PTC 开关开启） | 仅可选择 `Single Agent` 或 `Team` | 模式选择器并列展示 `PTC`；创建后锁定会话模式，后端解析为 `ptc.work.normal` / `ptc.code.normal` 并复用对应底座工具集与目录根；P0 阶段非 `full_access` 权限档位由前后端硬门控提示并拦截 |
| PTC 开关关闭（`JIUWENSWARM_PTC_ENABLED=false`） | 不适用 | 前端隐藏 `PTC` 入口；后端拒绝任何 `ptc.*` 创建或发送并返回 `PTC_MODE_DISABLED`；历史 PTC 会话可正常只读浏览（含脚本卡片），发送框禁用提示不篡改原模式 |
| 模型提交短耗时多步脚本（`run_code` 在 `yield_time_ms` 内完成） | 需多轮 ReAct 往返并把中间原始输出灌入上下文 | 1 次 `run_code` 在主进程起 `asyncio` 协程并创建独占 `v8::Isolate`（亚毫秒级初始化、零子进程派生），`await tools.<name>(args)` 直接触发预注册 Python `async` handler 完成多步工具调用并返回汇总结果，跑完即销毁 Isolate；非 PTC 模式严格懒加载、零 V8 初始化 |
| 模型提交长耗时脚本或脚本内主动调用 `await yield_control()` | 无法在单次脚本执行中分段观察进度与提前叫停 | 触发交回时返回 `Running` + `run_id` + 增量输出，同时保持主进程内该 `Script Run` 的驱动协程、V8 Isolate 与挂起中的 `Promise` 原地存活；模型可继续 `wait_code(run_id)` 续等或 `wait_code(run_id, terminate=true)` 提前终止，前端聚合为同一张脚本卡片 |
| JS 脚本触发死循环、超 256 MB 堆上限或大 `ArrayBuffer` 分配 | 不适用（阻塞事件循环或拖垮进程） | V8 在无 GIL 专属线程中执行不阻塞主 `asyncio` 事件循环；超时/停止时主协程立即调用线程安全的 `v8::IsolateHandle::terminate_execution()` 毫秒级打断死循环；内存逼近上限时经 `add_near_heap_limit_callback` 授小额逃生缓冲并立即终止 Isolate 返回 `MemoryLimitError`，保护同进程其他会话存活 |
| P0 阶段权限边界（`full_access` 前提）与 P2 原地审批（默认权限 / 智能审批） | 标准 `ToolInterruptException` 会销毁外层栈并从头重放 | **P0**：后端在建会话与发消息两处校验 `full_access`，否则返回 `PTC_REQUIRES_FULL_ACCESS`，脚本内意外命中 `ASK` 直接 fail-closed 回传 `ToolCallError` 不重放。<br>**P2**：在主进程补齐 `PermissionFutureHolder`（`asyncio.Future`），并发子调用命中审批时经会话锁串行弹出带脚本/步骤来源标签的审批卡，V8 线程 0% CPU 挂起等待结果，审批等待暂停计时 |
| 用户在 PTC 会话中使用工具栏 Plan 开关或 `/plan` 指令（设计预留，开发暂挂） | 不支持 | 目标行为：切换为 `ptc.work.plan` / `ptc.code.plan`，复用同 profile 缓存实例不丢上下文，底座只读守卫自动拦截脚本内写操作，外层放行 `run_code`/`wait_code` 与 `enter_plan_mode`/`exit_plan_mode`；**当前开发暂时挂起、先不推进**（仅预留模式矩阵常量与接口接缝，前端暂不开放入口） |
| 页面刷新、会话冷恢复（`warmup_session_context`）与上下文压缩 | 不适用 | 外层 `run_code`/`wait_code` 作为标准 `chat.tool_call`/`chat.tool_result` 还原给 LLM；内层 `chat.ptc_activity` 仅用于前端卡片回放，绝不进入 LLM 上下文；P2 刷新期间可通过 `pending_interactions` 恢复活跃原地审批卡 |
| 在轨迹 UI（`.trace/sessions/`）排查 PTC 执行耗时 | 不适用 | 不改轨迹库表结构，在 `run_code` span 下呈现 `ptc.script_run`（含 V8 Isolate 初始化耗时、峰值堆内存与 OOM 标记）→ 各 Sub-call / `ptc.approval_wait` 父子 Span 树，跨 `wait_code` 以 Span Link 关联 |

### 2.3 本次范围与非目标

- **本次包含**：
  - 桌面端与 Web 端的 `Work` 与 `Code` 两种工作模式下的完整 PTC 会话支持（覆盖 Windows / macOS / Linux 三端，支持 OpenAI Chat Completions 与 Anthropic Messages 双协议）。
  - AgentGateway 与 E2A 协议层的三段式 `ptc.{work,code}.{normal,plan}` 模式矩阵、开关门控与防静默回退改造。
  - JiuwenSwarm 侧 `jiuwenswarm/agents/harness/ptc/` 独立一级包与 `packages/ptc-v8-native/` 进程内 Rust PyO3 扩展 crate：`PTCRail`、`PTCPromptSection`（调用策略、直调例外与延迟目录）、`run_code`（含高频 `DIRECT` 工具精简 TS 签名与原语契约，显式排除 Subagent 与多模态工具族）/`wait_code` 双工具、`PTCScriptRunManager` & `ScriptRunHandler`、`InProcessV8Runtime` & `InProcessV8Session`（主进程 `asyncio` 协程驱动 + 预注册 Python 异步 handler 回调调度 + 无 GIL 边界纪律）、`packages/ptc-v8-native`（基于 Codex `rusty_v8` / `v8` crate + PyO3 `abi3-py311`，内置 `FunctionTemplate` 回调、`Global<PromiseResolver>` 挂起表、`add_near_heap_limit_callback` 与受限 `ArrayBufferAllocator` 内存护栏及 `IsolateHandle::terminate_execution()` 即时取消）、`PTCSubCallBridge`、`PTCActivityTransformer`、`chat.ptc_activity` 双通道持久化、前端按 `run_id` 聚合卡片、OTel 父子追踪与三端预编译 `abi3-py311` wheel 随包分发适配。
  - **分阶段权限闭环（方案 A）**：P0 交付前后端 `PTC_REQUIRES_FULL_ACCESS` 硬门控与意外 `ASK` fail-closed 兜底并预留 `PermissionFutureHolder` 接缝；P2 在预留接缝处补齐 `PermissionFutureHolder`、`AutoPermissionInterruptRail` 改造及 AgentCore `ops.tool.check` 的 `execute_tool_check` 鸭子类型兼容，完整支持默认权限与智能审批。
  - `ptc.work.plan` / `ptc.code.plan` 与 `/plan` 联动：**维持当前完整设计并预留模式矩阵常量与接口接缝，开发实施暂时挂起、先不推进**（挂起期间前端 `supportsPlanMode('ptc')` 保持关闭，不向用户暴露未实现入口）。
- **本次不包含（明确 Non-Goals）**：
  - **脚本内调用 Subagent 与多模态工具族**：Subagent 委派工具族（`task_tool`、`subagent_*`、`spawn_sub_agent`、`session_new`）及多模态工具族（如 `visual_question_answering`、图像/音视频/截图类多模态工具）均显式排除在 JS 脚本 `tools.*`、`ALL_TOOLS` 与 TS 声明之外，仅保留在外层常规直调例外中；外层结果结构仅为未来多模态扩展保留预留位，本期不做细化与实现。
  - 集群模式（`Team`）成员内部启用 PTC（`PTC` 与 `Single Agent`、`Team` 并列互斥）。
  - 独立 OS 子进程执行模式（`ptc-worker` + NDJSON，已归档于 [[D-20261130-1644-ptc-mode-design]] 作为未来强隔离多租户部署经 `PTCScriptRuntime` 接缝可选扩展，不作为本版默认运行时）。
  - 跨 `Script Run` 的 `v8::Isolate` 复用池（本期严格按 `Script Run` 单次新建并销毁 `OwnedIsolate`，保证 JS 全局堆 100% 干净隔离）。
  - 跨 ReAct 轮次的后台挂机脚本（`Script Run` 仅在当前轮次有效，轮次结束自动终止并回收 Isolate 与线程）。
  - `jiuwenbox` 容器内托管 JS 引擎（`jiuwenbox` 仅支持 Linux，不覆盖桌面三端）。
  - TUI、IM 渠道、定时任务（`CRON_JOB_MODES`）及企业版多租户容器端侧交互改造（后端抽象避免写死，不纳入本期交付范围）。
  - 任何模型厂商私有原生 PTC API 绑定（如 Responses API 原生 code interpreter / Anthropic beta code_execution）。

### 2.4 术语与上下文

本设计严格遵循仓库根目录 `GLOSSARY.md` 的领域术语，并补充本版进程内执行引擎术语：

- **Session Mode（会话执行模式）**：会话顶层执行与编排范式，取值为 `Single Agent`、`Team` 或 `PTC`。
- **Work Mode（工作模式）**：会话任务领域画像（`Work` 或 `Code`），决定工作目录写入根与底座可用工具边界。
- **Script Run（脚本运行）**：模型通过外层 `run_code` 发起的单次 JavaScript 程序执行实例，从启动直至完成、失败、超时或取消，由全局唯一 `run_id` 标识。
- **Sub-call（子调用）**：运行中的 PTC 脚本内部通过 `await tools.<name>(args)` 触发的一次宿主工具调用，经进程内 `rusty_v8` 回调唤醒主进程 `asyncio` 事件循环，直接调用预注册的 Python 异步 handler 执行权限检查、必要原地审批与真实工具执行。
- **PTC V8 Native Engine（进程内 V8 原生执行引擎，`jiuwenswarm_ptc_v8`）**：位于 `packages/ptc-v8-native` 的 Rust PyO3 扩展模块，内嵌对齐 Codex CLI 的 `rusty_v8`（`v8` crate），仅在主进程首次 `run_code` 时懒加载初始化，按次提供隔离的 `NativeV8Session` 与单次独占 `v8::OwnedIsolate`。
- **Registered Python Async Handler（预注册 Python 异步工具处理器）**：脚本执行启动前由 Python 宿主在 `NativeV8Session` 上预先注册的异步可调用对象（`async def handler(...) -> Any`），在 PTC 完整链路中指向 `PTCSubCallBridge.invoke_tool`（也支持按工具名逐个注册独立异步 handler 供单测与扩展使用）。

---

## 3. 设计约束、假设与待决问题

### 已确认约束与依赖

1. **懒加载与非 PTC 零开销约束（Lazy Load & Zero-Touch on Non-PTC）**：
   - `jiuwenswarm_ptc_v8` 原生扩展在 `InProcessV8Runtime` 内部**严格懒导入**，进程级 `v8::V8::initialize_platform`（`Once`）仅在 PTC 会话**首次真正调用 `run_code`** 时触发一次。
   - 进程启动、使用 `Single Agent` / `Team` 模式、PTC 开关关闭、历史 PTC 会话只读回放乃至 PTC 会话尚未调用 `run_code` 时，**零导入扩展库、零 V8 平台初始化、零 V8 线程创建、零额外内存占用**，100% 不影响现有非 PTC 功能。
   - `pyproject.toml` 将 `jiuwenswarm-ptc-v8` 作为可选依赖/平台预编译 wheel，天然兼容 `harmony` 精简依赖组（缺失扩展时主进程正常启动，误触发 `run_code` 时返回明确环境不支持错误）。
2. **主进程协程零阻塞与 GIL 零死锁约束（Non-Blocking `asyncio` & GIL-Free V8）**：
   - 脚本由主进程 `asyncio` 协程（`InProcessV8Session`）统一驱动与管理生命周期，但每个 `NativeV8Session` 的 `v8::OwnedIsolate` 运行在单次独占的**轻量化 V8 原生线程**中（与该 `Script Run` 1:1 共生共灭）。
   - **GIL 铁律**：① V8 线程执行 JS 编译、求值、微任务推进以及阻塞等待 `mpsc::Receiver<HostCommand>` 期间**绝对不持有 Python GIL**；② `rusty_v8` 原生回调函数（`tool_invoke_callback` / `console_callback` / `yield_control_callback`）内部**严禁获取 GIL 或直接调用任何 Python 对象**，仅操作 Isolate slot 中的纯 Rust `BridgeState`；③ 仅在当前微任务批次退出 V8 栈后，由 V8 线程短暂 `Python::attach` 调用线程安全的 `loop.call_soon_threadsafe(...)` 将事件投递到主进程 `asyncio` 事件循环，随后立即释放 GIL；④ Python 侧回调 `deliver_tool_result()` 与 `terminate()` 仅执行纯内存无阻塞操作（`mpsc::Sender::send` / `IsolateHandle::terminate_execution()`），绝不反向等待 V8 线程持锁，彻底杜绝 GIL 死锁与事件循环卡顿。
3. **主进程内 V8 内存防线、协议与跨端打包约束**：
   - 必须覆盖 Python 3.11–3.14、Windows / macOS / Linux（x86_64 & arm64），以及 OpenAI Chat Completions 与 Anthropic Messages 双模型协议。
   - 针对主进程内嵌 V8 的 OOM 风险，必须同时落地**三重硬防线**：① `CreateParams::heap_limits(0, memory_limit_bytes)`（默认 `256 MB`）+ `add_near_heap_limit_callback`（触发时授 `16 MB` 逃生缓冲并立即 `isolate_handle.terminate_execution()`，阻止 V8 调用 `FatalProcessOutOfMemory` 杀掉主进程）；② 自定义 `BoundedArrayBufferAllocator` 将 `ArrayBuffer`/`TypedArray` 堆外分配纳入同一配额限制；③ 单条 Python handler 返回值送入 V8 前校验 `≤ 4 MB`（`max_tool_result_bytes`）。
   - `packages/ptc-v8-native` 使用 **PyO3 `abi3-py311` 稳定 ABI + `maturin`** 编译，每个 OS/架构仅需 1 份 wheel 即可跨 Python 3.11–3.14 通用；PyInstaller `scripts/jiuwenswarm.spec` 将原生扩展 `.pyd`/`.so` 纳入 `COLLECT` 并加入 `upx_exclude`；macOS Hardened Runtime 需在主 App `.entitlements` 声明 `com.apple.security.cs.allow-jit`（并评估 V8 `--jitless` 模式或经 `PTCScriptRuntime` 切换归档子进程作为收窄主 App 权限面的备选）。
4. **数据所有权分层约束**（源自仓库根 `AGENTS.md`）：
   - PTC 脚本大输出落盘文件属会话级用户业务数据，必须经 `get_agent_sessions_dir()` 派生于 `<root>/profile/agent/sessions/<session_id>/ptc_outputs/<run_id>.log`，禁止写入用户工作目录或系统临时根。
   - 观测轨迹复用 `<root>/.trace/sessions/` 既有 SQLite 表结构，不做 Schema 变更。
5. **权限与安全不降级约束**：
   - P0 期间强制校验 `full_access`（`jiuwenswarm/common/permission_mode.py`，`permissions.enabled == false`），非 `full_access` 严格拒绝（`PTC_REQUIRES_FULL_ACCESS`），意外命中 `ASK` 严格 fail-closed 绝不触发 `ToolInterruptException` 重放；P2 补齐 `PermissionFutureHolder` 后完整复用三档权限（默认 / 智能审批 / 完全访问）与 Plan 只读守卫。
6. **跨仓最小改动约束**：
   - P0 阶段 AgentCore **零代码改动**；P2 阶段 AgentCore 仅在 `openjiuwen/core/events/builtins/handler_ops/tool_ops.py` 的 `_ToolOps.check` 增加极轻量 `execute_tool_check` 鸭子类型发现兼容（无新增公开类）；AgentGateway 仅同步模式矩阵、枚举与防静默回退契约。

### 关键假设

1. **三重内存防线可拦截主进程内绝大部分 JS 内存失控场景**：
   - 假设通过 `heap_limits` + `add_near_heap_limit_callback`（`16 MB` 逃生缓冲 + `terminate_execution()`）+ `BoundedArrayBufferAllocator` + 单条返回 `4 MB` 上限，可平稳拦截常见 JS 无限扩容数组/大字符串拼接/大 `TypedArray` 分配并转换为 `MemoryLimitError`，不触发主进程级 `abort()`。
   - **核实方式**：P0 集成测试构造数组无限扩张、大字符串翻倍、`new Uint8Array(512 * 1024 * 1024)` 等 OOM 压测脚本，验证 `agent_server` 进程与并发会话 100% 存活且内存及时回落。
2. **PyO3 (`abi3-py311`) + `rusty_v8`（`v8 = "=152.2.0"`）在三端的预编译构建稳定性与开源合规准入**：
   - 假设在 Windows / macOS / Linux（x86_64 & arm64）上可通过 `maturin` + Deno 上游预编译 `librusty_v8` 静态库（配合内网缓存镜像）稳定构建 `abi3-py311` wheel，且 MIT / Apache-2.0（`v8` crate、`pyo3`）+ BSD-3-Clause（V8）协议清晰满足开源合规要求。
   - **核实方式**：CI 三端轮次构建并跑通 Python 3.11–3.14 兼容性与并发压力测试；若某平台预编译或主 App `allow-jit` 公证受阻，可沿 `PTCScriptRuntime` 接缝切换至 `PyO3 + rquickjs`（免 JIT）或归档的独立子进程 `SubprocessScriptRuntime`。
3. **主流模型遵循“TS 声明提示词 + 纯 JS 代码”的假设**：
   - 假设接入的 OpenAI / Anthropic 系列模型在明确提示“仅编写纯 JavaScript，不写 TS 类型注解”下可稳定输出合法 JS。
   - **核实方式**：语法报错返回 V8 精确行号供模型自我修正；若实测误写率高，可在引擎求值前前置轻量类型擦除层，不改外层协议。

### 待决问题

- **OP-01（发版前验证项，不阻塞 P0 开发启动）**：桌面打包与发版团队需在 P1 联调初期完成三端（Win / macOS / Linux，x64 & arm64）`packages/ptc-v8-native` 的 `maturin` `abi3-py311` wheel 构建与 `librusty_v8` 预编译缓存镜像配置、PyInstaller `COLLECT` 扩展收集与 `upx_exclude`、Windows Defender 查杀、macOS 主 App `allow-jit` 签名公证（及 V8 `--jitless` 可行性摸底），以及 `rusty_v8` + `pyo3` + V8（BSD-3-Clause）SCA 开源合规冒烟验证（若主 App `allow-jit` 或强隔离要求受阻，沿同一 `PTCScriptRuntime` 接缝切换 `PyO3 + rquickjs` 或归档的 `SubprocessScriptRuntime`）。
- **OP-02（跨仓发版节奏，不阻塞开发）**：`openjiuwen-e2a` 新增 `Mode.PTC_*` 枚举的发版窗口若晚于 `agent-gateway` 联调，联调期由 `agent_gateway/common/protocol_compat.py` 临时兜底兼容解析，待 `openjiuwen-e2a` 发版后收敛移除兼容分支。

---

## 4. 总体方案与设计取舍

### 4.1 方案概览

PTC 模式作为与 `Single Agent`、`Team` 并列的会话执行模式，通过三段式 canonical mode（`ptc.{work,code}.{normal,plan}`）穿过前端与 AgentGateway 进入 AgentServer。AgentServer 不复制新的 Agent 适配器，而是为 `ptc` 分配独立缓存键（`ptc:work:<project_dir>`、`ptc:code:<project_dir>`），复用对应的 `JiuWenSwarmDeepAdapter` / `JiuwenSwarmCodeAdapter` 底座并叠加正交的 `PTCRail`。`PTCRail` 将常规业务工具收进脚本 `tools.*` 命名空间（同时排除强交互例外、Subagent 与多模态工具族），外层仅向模型暴露 `run_code`、`wait_code` 与直调例外工具：**系统提示词 `PTCPromptSection` 专注调用策略、直调例外与延迟目录，高频 `DIRECT` 工具的精简 TypeScript 签名与脚本原语契约直接内嵌于 `run_code.description`**，两者与运行时 `tools.*` 共享同一 `AbilityManager` 工具注册表真源。

当模型调用 `run_code` 时，`PTCScriptRunManager` 经单例 `InProcessV8Runtime`（首次调用懒加载 `jiuwenswarm_ptc_v8` 并一次性初始化 V8 Platform）创建单次独占的 `InProcessV8Session`。`InProcessV8Session` 在**主进程 `asyncio` 事件循环上启动脚本驱动协程**，向进程内 `NativeV8Session` **预先注册 Python 异步工具处理器（即 `PTCSubCallBridge.invoke_tool`）**、控制台回调与让出回调，并启动一个单次独占的轻量化 V8 原生线程（无 GIL）创建干净的 `v8::Isolate` 执行纯 JS 异步 IIFE。每当脚本执行到 `await tools.<name>(args)` 时，JS 同步进入 `rusty_v8` 注册的 Rust 原生回调，校验参数、生成 `call_id`、保存 `v8::Global<v8::PromiseResolver>`、立即返回待完成 `Promise`；当前微任务批次结束后，V8 线程通过 `loop.call_soon_threadsafe` 唤醒主进程 `asyncio` 事件循环，创建独立 `asyncio.Task` **直接 `await` 预注册的 Python 异步 handler**，受并发信号量（上限 8）与会话审批锁控制，复用 AgentCore `ExtensionEventBus`（`tool.call` → `AbilityManager` → 权限与 Plan Rails）执行真实工具；handler 完成后调用 `native_session.deliver_tool_result(call_id, ...)` 经进程内内存 `mpsc` 通道唤醒 V8 线程，取出对应 `PromiseResolver` 执行 `resolve`/`reject` 并调用 `perform_microtask_checkpoint()` 驱动脚本从原 `await` 无缝续跑。P0 阶段以 `full_access` 为前置前提并配硬门控；P2 阶段在主进程补齐 `PermissionFutureHolder`（`asyncio.Future`），命中人工审批时仅挂起对应 Python handler 协程、暂停脚本计时并登记 `pending_interactions`，V8 线程 0% CPU 等待 `HostCommand::ToolResult` 即可原地续跑。执行期间内层活动通过 `PTCActivityTransformer` 以 `chat.ptc_activity` 流式推给前端按 `run_id` 聚合展示并落盘，同时与进入 LLM 上下文的外层 `chat.tool_call`/`chat.tool_result` 彻底隔离；全链路同进程运行，直接继承 OTel Context 构成标准父子 Span 树。

```mermaid
flowchart TB
    subgraph Client["1. 前端交互层 (Web / 桌面端)"]
        direction LR
        ModePicker["主会话模式选择器 (Single Agent / Team / PTC)"]
        PtcCard["PTC 聚合脚本卡片 (按 run_id 合并)"]
        ApprovalUI["权限审批卡 (带脚本/步骤来源标签 · P2)"]
    end

    subgraph Gateway["2. 接入与路由层 (AgentGateway)"]
        ModeMatrix["mode_matrix & protocol_compat (ptc.{work,code}.{normal,plan})"]
        SwitchGate["PTC 开关与 P0 full_access 门控"]
    end

    subgraph Server["3. JiuwenSwarm AgentServer 主进程 (单一 OS 进程 · 零子进程派生)"]
        subgraph PyAsync["3A. Python asyncio 协程层"]
            AgentMgr["AgentManager (独立缓存 ptc:work / ptc:code)"]
            BaseAdapter["Work / Code 底座适配器 + 正交 PTCRail"]
            Surface["run_code (含 TS 签名) / wait_code + PTCPromptSection (策略与例外)"]
            RunMgr["PTCScriptRunManager (会话活跃表 <= 1)"]
            V8Runtime["InProcessV8Runtime (进程级单例工厂 · 懒加载 jiuwenswarm_ptc_v8)"]
            RunHandler["ScriptRunHandler (整段脚本 Script Run 业务状态机)"]
            V8Session["InProcessV8Session (主进程协程调度器 · 预注册异步 Handler + 线程回收)"]
            SubBridge["PTCSubCallBridge (预注册 Python 异步 Handler · 并发8 + 审批锁)"]
            InPlacePerm["PermissionFutureHolder (asyncio.Future + pending_interactions · P2)"]
            ProjObs["PTCActivityTransformer (chat.ptc_activity) & OTel Context"]
        end

        subgraph NativeExt["3B. 进程内嵌入引擎 (packages/ptc-v8-native · PyO3 + rusty_v8)"]
            PyO3Bridge["NativeV8Session (PyO3 边界 · mpsc 内存通道 · call_soon_threadsafe · IsolateHandle 取消)"]
            V8Thread["单次独占 V8 原生线程 (无 GIL · OwnedIsolate · FunctionTemplate · PromiseResolver 表 · near_heap_limit 护栏)"]
        end
    end

    subgraph Core["4. AgentCore 工具与权限底座"]
        EventBus["ExtensionEventBus (tool.call / tool.check)"]
        ToolPerm["AbilityManager + Permission/AutoPermission/Mode Rails"]
    end

    ModePicker -->|"三段 canonical mode"| ModeMatrix
    ModeMatrix --> SwitchGate
    SwitchGate -->|"校验通过"| AgentMgr
    AgentMgr --> BaseAdapter
    BaseAdapter --> Surface
    Surface -->|"run_code / wait_code"| RunMgr
    RunMgr -->|"按次请求创建会话"| V8Runtime
    V8Runtime -.->|"产出单次协程会话"| V8Session
    RunMgr -->|"创建/路由活跃运行"| RunHandler
    RunHandler -->|"启动协程/取消/回收"| V8Session
    RunHandler -->|"创建并预注册为异步 Handler"| SubBridge
    V8Session <-->|"进程内零 IPC: register_handler / call_soon_threadsafe / mpsc deliver_tool_result"| PyO3Bridge
    PyO3Bridge <-->|"进程内 mpsc + IsolateHandle"| V8Thread
    V8Session -->|"按 call_id 创建 asyncio.Task 调用预注册 Handler"| SubBridge
    SubBridge -->|"单工具 tool.call"| EventBus
    EventBus --> ToolPerm
    ToolPerm -->|"ASK -> request_permission_confirmation (P2)"| InPlacePerm
    InPlacePerm <-->|"审批事件 / 刷新恢复 / 回复唤醒 Future"| ApprovalUI
    RunHandler -.->|"脚本状态与增量输出"| ProjObs
    SubBridge -.->|"Sub-call 起止摘要"| ProjObs
    ProjObs -.->|"chat.ptc_activity (隔离 LLM)"| PtcCard
```

> 箭头与部署说明：实线表示同步/异步控制与数据主链路；虚线表示对象产出、UI 活动转换与可观测事件流。**全部模块均运行在同一个 `AgentServer` OS 进程内（零子进程派生、零 `stdin/stdout` 管道 IPC）**：`3A` 层全部运行在 Python `asyncio` 事件循环上，`3B` 层为懒加载的 Rust PyO3 原生扩展 `jiuwenswarm_ptc_v8`（内嵌对齐 Codex CLI 的 `rusty_v8`），每个活跃 `Script Run` 仅占用 1 个无 GIL 的独占 V8 线程与 1 个 `v8::OwnedIsolate`，执行完毕立即释放回收。

### 4.2 关键决策

#### D-01 主进程协程驱动 + 内嵌 Codex `rusty_v8` 执行引擎（PyO3 原生扩展）+ 预注册 Python 异步 Handler 回调机制

- **选择与依据**：引入对齐 OpenAI Codex CLI 的开源 **`rusty_v8`**（Cargo crate `v8 = "=152.2.0"`，Deno 官方维护、自带三端预编译静态库，MIT/Apache-2.0 协议），通过 **PyO3（`abi3-py311` 稳定 ABI）+ `maturin`** 编译为进程内原生 Python 扩展 `packages/ptc-v8-native`（模块名 `jiuwenswarm_ptc_v8`）。在 `agent_server` 主进程内由 `InProcessV8Runtime` 严格懒加载，每次 `run_code` 由 `InProcessV8Session` 在主进程 `asyncio` 事件循环上起协程执行：预先将 Python 异步 handler（单工具 `register_tool` 或统一分发器 `register_tool_dispatcher` 绑定 `PTCSubCallBridge.invoke_tool`）注册至 `NativeV8Session`，并启动单次独占的无 GIL V8 原生线程创建 `v8::OwnedIsolate`（设 `256 MB` 堆上限与 `MicrotasksPolicy::Explicit`）。脚本执行到 `await tools.<name>(args)` 时同步进入 `FunctionTemplate` Rust 回调，生成 `call_id`、保存 `v8::Global<v8::PromiseResolver>`、立即返回 `Promise`；微任务批次结束后通过 `loop.call_soon_threadsafe` 唤醒主 `asyncio` 事件循环异步调度预注册的 Python `async` handler；handler 完成后调用 `deliver_tool_result(call_id, ...)` 经内存 `mpsc` 通道唤醒 V8 线程执行 `resolve`/`reject` 并推进 `perform_microtask_checkpoint()`。取消/超时直接调用线程安全的 `v8::IsolateHandle::terminate_execution()` 毫秒级打断 V8，并叠加 `add_near_heap_limit_callback`（`16 MB` 逃生缓冲 + 立即终止）+ `BoundedArrayBufferAllocator` + 单条返回 `4 MB` 上限三道内存防线。
- **代价与成立条件**：接受主进程引入预编译 Rust PyO3 扩展 wheel（`abi3-py311`）、macOS 主 App 需签发 `allow-jit`（或评估 `--jitless`）以及极端不可拦截原生异常的极低残余主进程风险，换取：① **彻底消除独立子进程冷启动、跨进程管道序列化、二进制寻址自拉起与 Windows Job Object 孤儿回收复杂度**（Isolate 初始化 < 5 ms）；② **JS `await tools.<name>(args)` 原生直调预注册 Python 异步 handler，完美融入 `asyncio` 协程、ContextVar 与 OTel 生态**；③ **复用 Codex CLI 生产验证的 `rusty_v8` 回调、`PromiseResolver`、显式微任务与 `IsolateHandle` 即时打断能力**；④ **通过 `PTCScriptRuntime` / `PTCExecutionSession` 深模块接缝，与归档的独立子进程方案（`D-20261130-1644-ptc-mode`）保持架构可切换性**。
- **实现体现**：第 5.1 节不变量、第 5.2 节 `InProcessV8Runtime`/`InProcessV8Session`/`packages/ptc-v8-native` 及 5.2.3 节进程内异步回调链路、第 5.3.2 节原生桥接契约、第 5.11.4 节 `abi3-py311` 打包约束、第 8 章 `PTC-V-01`/`PTC-V-05`/`PTC-V-18`/`PTC-V-19`。
- **相关候选**：`R-01`（归档基线：独立 Rust `ptc-worker` 子进程 + `stdin/stdout` NDJSON）、`R-02`（Python `mini-racer` 进程内/子进程）、`R-07`（独立 Deno/Node 二进制子进程）、`R-08`（主进程内嵌 PyO3 + `rquickjs`）。
- **确认依据**：2026-12-02 基于 `D-20261130-1644-ptc-mode` 复制演进，按「主进程起协程执行 + 引入 Codex `rusty_v8` + `await tools.*` 触发预注册 Python 异步 handler」要求调整锁定。

#### D-02 三段式 Canonical Mode（含 `ptc.*.plan`）+ 复用底座适配器叠加正交 `PTCRail`

- **选择与依据**：沿用 `{role}.{environment}.{state}` 规范，定义 `ptc.work.normal`、`ptc.work.plan`、`ptc.code.normal`、`ptc.code.plan` 四态并纳入 `SINGLE_AGENT_CANONICAL_MODES` 与单 Agent 权限/轨迹体系；`resolve_new_canonical_mode` 映射为 `("ptc", "work")` / `("ptc", "work.plan")` / `("ptc", "code")` / `("ptc", "code.plan")`，由 `AgentManager.collapse_plan_sub_mode` 将 `*.plan` 折叠到同 profile 实例（缓存键 `ptc:work:<project_dir>`、`ptc:code:<project_dir>`）。底层复用 `JiuWenSwarmDeepAdapter` 与 `JiuwenSwarmCodeAdapter` 并叠加正交 `PTCRail`，100% 继承各自工具集、目录写入根、Skill/MCP、记忆与 Plan 只读守卫；沿用会话创建时锁定执行模式语义。
- **代价与成立条件**：需同步修改 `agent-gateway` 模式矩阵与 `e2a.Mode`（防静默回退）；`ptc.*.plan` 与 `/plan` 指令**维持完整设计并预留模式/接口实现，具体开发工作暂时挂起、先不推进**，待后续决定启动后再激活 `I-10`。
- **实现体现**：第 5.3.5 节、第 5.4 节、第 6.1 节、`PTC-V-02` / `PTC-V-14`。
- **相关候选**：`R-06`（另起炉灶新建 `PtcWorkAdapter` / `PtcCodeAdapter`）。
- **确认依据**：承接已确认基线决策票 #03。

#### D-03 外层双工具（`run_code` / `wait_code`）+ `yield_control()` + “TS 声明提示词 + 纯 JS” + 排除 Subagent 与多模态工具族

- **选择与依据**：外层仅暴露 `run_code`、`wait_code`、**用户交互与交付**（`ask_user`、`send_file_to_user`、所有 `ClientTool`，以及 P2 暂挂的 `enter_plan_mode`/`exit_plan_mode`）、**子代理与委派**（`task_tool`、`subagent_wait`、`subagent_spawn`、`subagent_send_input`、`subagent_list`、`subagent_close`、`subagent_resume`，及兼容遗留 `spawn_sub_agent`/`session_new`/`session_cancel`）以及**多模态工具族**（如 `visual_question_answering`、图像/音视频/截图类多模态工具），与 `run_code`/`wait_code` 平级保持对模型可见；其余常规工具全部收归脚本 `tools.*`。通过 `run_code(yield_time_ms)` + `await yield_control()` + `wait_code(run_id, terminate)` 解耦脚本总时长与模型观察节奏；**职责清晰二分**：系统提示词 `PTCPromptSection` 仅写调用策略、直调例外与延迟目录，**7 类共 11 个高频 `DIRECT` 工具（`bash`、`todo_write`、`fetch_webpage`、`read_file`、`write_file`、`edit_file`、`grep`、`glob`、`skill_tool`、`tool_search`、`tool_call`）的精简 TS 签名与脚本原语契约直接内嵌至 `run_code.description`**（首次 `before_model_call` 冻结吃满 KV Cache）；其余长尾工具经 `PromptAttachmentManager` 增量目录并在脚本内通过 `ALL_TOOLS` + `tools.tool_search` 发现后经 `tools.tool_call({ name, args })` 执行（亦兼容 `tools[name](args)`）；三处严格从同一个 `AbilityManager` 工具注册表快照生成，保证工具名 100% 一致；脚本仅运行纯 JS（零转译开销，100% 兼容 OpenAI / Anthropic 标准 Tool Calling）；多模态回传仅在外层返回结构保留扩展预留位，本期不细化。
- **代价与成立条件**：模型偶发写出 TS 类型注解时会报 JS 语法错误并需一轮自纠错；脚本内暂不能直接编排子代理委派或多模态工具（均由外层模型直调）。
- **实现体现**：第 5.3.1、5.3.3、5.11.1 节、`PTC-V-03` / `PTC-V-04` / `PTC-V-07` / `PTC-V-15`。
- **相关候选**：`R-04`（仅单工具 `run_code` 同步等到底）、`R-05`（运行时支持 TS 擦除/转译）。
- **确认依据**：承接已确认基线决策票 #04 与 2026-12-01 修订。

#### D-04 原地审批目标架构（主进程 `PermissionFutureHolder`）+ 分阶段落地（方案 A：P0 `full_access` 硬门控，P2 补齐）

- **选择与依据**：
  - **目标架构**：复用 AgentCore 已预留的 `ToolPermissionHost.request_permission_confirmation` 钩子，在主进程 Web/桌面侧实现 `PermissionFutureHolder`（`asyncio.Future` + `pending_interactions` 投影 + 回复唤醒路由）。在「主进程 `asyncio` 协程 + 无 GIL V8 专属线程」架构下，审批挂起依然与 V8 栈彻底解耦——审批期间仅主进程对应 Python handler 协程原地 `await future`，V8 线程不持 GIL 且 0% CPU 阻塞等待 `mpsc::Receiver<HostCommand>`，对应 JS `Promise` 保持 pending，无任何 V8 栈重入或 GIL 死锁风险。同步修补智能审批两处源码缺口：① AgentCore `_ToolOps.check` 增加 `execute_tool_check` 鸭子类型发现兼容；② `AutoPermissionInterruptRail` 补齐 `execute_tool_check` 并在降级人工分支接入 `request_permission_confirmation`。
  - **分阶段落地（方案 A，不改架构与接缝）**：为控制首期工程风险，**P0 启动开发时先将 `PermissionFutureHolder` 与 AgentCore `ops.tool.check` 改造留空延后至 P2**，以已开启【完全访问权限】（`full_access`，`permissions.enabled == false`）为前置前提推进核心闭环；P0 同步补齐双端硬门控（后端在 `session.create` 与 `chat.send` 均校验 `full_access`，不满足返回 `PTC_REQUIRES_FULL_ACCESS`；前端明确提示引导；脚本内若意外命中 `ASK` 直接 fail-closed 回传 `ToolCallError(APPROVAL_REQUIRED_UNSUPPORTED)`，绝不抛 `ToolInterruptException` 重放）。P2 在预留接缝处填空落地即解除 `full_access` 限制。
- **代价与成立条件**：P0 阶段仅限开启完全访问权限的用户试用 PTC；P2 完成后全权限档位（默认 / 智能审批 / 完全访问）无感开放；仍不支持 `agent_server` 进程重启后的跨进程冷恢复（重启时内存 Isolate 随之销毁，前端标中断绝不重跑）。
- **实现体现**：第 5.2、5.3.4、5.7、5.8、5.9、5.10 节、第 6.1 节（P0 I-02 与 P2 I-09）、`PTC-V-07` / `PTC-V-08` / `PTC-V-09` / `PTC-V-13`。
- **相关候选**：`R-03`（维持标准 `ToolInterruptException` 中断重放）。
- **确认依据**：承接已确认基线方案 A。

#### D-05 受控并发 + 审批串行重检 + 可暂停总超时与轮次结束清理

- **选择与依据**：单会话最多 1 个活跃 `Script Run`（即最多 1 个活跃 `v8::OwnedIsolate`）；脚本内允许 `Promise.all` 并发触发多条 `await tools.<name>(args)`，主进程 `asyncio` 侧并发派发给预注册 Python handler 并设并发信号量上限 `8`；P2 多个并发子调用同时命中审批时经会话级审批 `asyncio.Lock` 逐个弹出，每次审批后对排队中的后续子调用先重检权限策略（命中「本会话允许」直接放行不连弹）。单次拒绝仅通过 `deliver_tool_result(ok=false)` reject 对应 JS `Promise` 为 `ToolCallError(USER_REJECTED)`。服务端总执行上限默认 **10 分钟（600s）**，等待人工审批期间同时暂停 `yield_time_ms` 与总执行计时。超时、用户停止或当前 ReAct 轮次结束时，主协程调用 `NativeV8Session.terminate()`（`IsolateHandle::terminate_execution()` + `HostCommand::Cancel`）+ 级联取消所有在途 Python Sub-call Task 与 shell 子进程树 + 回收 V8 线程与 Isolate；已完成副作用不回滚。
- **代价与成立条件**：首期不支持跨轮次长驻后台脚本；非幂等操作中途失败需由模型或用户自行核查现场。
- **实现体现**：第 5.6、5.8、5.9 节、`PTC-V-06` / `PTC-V-08` / `PTC-V-10` / `PTC-V-11`。
- **相关候选**：无额外候选。
- **确认依据**：承接已确认基线决策票 #05。

#### D-06 双通道历史隔离（`chat.ptc_activity`）+ 前端按 `run_id` 聚合 + 零 Schema 改造 OTel 追踪

- **选择与依据**：外层 `run_code` / `wait_code` 走标准 `chat.tool_call` / `chat.tool_result` 写盘并进入 LLM 上下文，保证 `warmup_session_context` 冷恢复与 compaction 天然合法配对；内层子调用与阶段输出走独立事件 `chat.ptc_activity`（平行复用 `chat.subagent_activity` 机制），落盘 `history.jsonl` 供前端按 `run_id` 聚合渲染与刷新回放，同时列入 `query_messages.py._NON_MESSAGES` 并在 `warmup_session_context` 跳过，彻底隔离 LLM 上下文。单次返回模型合并输出预算默认 `24 KB`（超限留头尾摘要并落盘至会话 `ptc_outputs/<run_id>.log`），内层活动结果截断 `2000` 字符。OTel 沿用 `.trace/sessions/` 既有表结构，全链路同进程协程运行，直接继承 `ptc.script_run`（附 `ptc.v8_init_ms`、`ptc.v8_heap_peak_bytes`、`ptc.oom_terminated`）构造父子 Span 树，跨 `wait_code` 用 Span Link 关联。
- **代价与成立条件**：旧版本前端无法渲染 `chat.ptc_activity` 时仅看到外层工具卡，但不破坏对话流；需确保 `session_history.py` 放行空 content 的 `chat.ptc_activity`。
- **实现体现**：第 5.3.4、5.5、5.10、5.11.2、5.11.3 节、`PTC-V-12` / `PTC-V-16` / `PTC-V-17`。
- **相关候选**：无额外候选。
- **确认依据**：承接已确认基线决策票 #06。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| `R-01` / `D-01` 独立 Rust `ptc-worker` 子进程 + `stdin/stdout` NDJSON 协议（归档版本 [[D-20261130-1644-ptc-mode-design]]） | 提供 OS 级 OOM/崩溃物理隔离，macOS `allow-jit` 仅签发在子进程上 | 引入跨进程子进程冷启、管道 NDJSON 帧编解码与写锁、独立可执行文件寻址、Windows Job Object 防孤儿与双二进制运维复杂度；无法像主进程协程一样直接、低延迟触发预注册 Python 异步 handler | 当进入多租户强隔离共享服务端部署、或实测遇到无法被 `near_heap_limit` 拦截的 V8 原生崩溃、或 macOS 主 App 禁止 `allow-jit` 时，**直接复用归档设计与 `PTCScriptRuntime` 接缝平滑切换为 `SubprocessScriptRuntime`** |
| `R-02` / `D-01` Python `mini-racer`（进程内或子进程） | 纯 Python 依赖无需自建 PyO3/Rust 构建链 | 个人维护 ISC 包且 wheel 缺 V8/ICU Notice 存在 SCA 合规隐患；`wrap_py_function` 异步桥封装不透明、易泄漏 Python traceback 且难以精确控制 `near_heap_limit` 与 `ArrayBufferAllocator` | 不再考虑作为主路径 |
| `R-07` / `D-01` 随包分发独立 `Deno` / `Node.js` 二进制子进程 | 原生 TS 擦除、顶层 `await` 与 Deno 零权限沙箱 | 桌面安装包增重 60–110 MB 且引入整套通用 JS 运行时与额外进程管理成本；定制 `packages/ptc-v8-native` 仅暴露极简白名单全局对象，隔离边界更清晰且可控 | 仅当未来明确需要内置完整 TS 擦除与复杂运行时能力且包体预算放宽时再评估 |
| `R-08` / `D-01` 主进程内嵌 `PyO3 + rquickjs`（QuickJS） | 包体增量极小（2–5 MB），解释执行无需 JIT 权限（免 macOS `allow-jit`），内存上限直接抛 JS 异常 | QuickJS 在 ES 最新特性与大批量脚本执行性能上略逊于 V8；在已有 Codex CLI `rusty_v8` 生产验证与既有代码积累下优先采用 `rusty_v8` | 若 `OP-01` 中三端 `rusty_v8` 包体增量或 macOS 主 App `allow-jit` 公证受阻，**沿同一 `PTCScriptRuntime` 接缝优先切换至 `PyO3 + rquickjs`** |
| `R-03` / `D-04` 维持标准 `ToolInterruptException` 中断重放 | 不新增 Web/桌面原地审批通道，审批时中断整轮并从头重放外层脚本 | 多步脚本重放会重复执行前 N-1 步非幂等副作用、清零 V8 内存状态，且与 `wait_code` 续等及 `RootPermissionQueueRail` 硬编码白名单冲突 | 仅在无状态单步转发工具成立，PTC 多步脚本场景下永久排除 |
| `R-04` / `D-03` 仅暴露单工具 `run_code` 同步等到底 | 省去 `wait_code` 与 `yield_control()` | 长脚本期间模型无法观察阶段日志、无法中途早停或纠偏，且极易触发网关/前端单次工具调用超时 | 仅当业务场景完全不存在超过 30 秒的多步长脚本时 |
| `R-05` / `D-03` 允许模型提交 TypeScript 并运行时转译 | 降低模型写出 TS 语法的报错率 | 增加依赖、错误行号映射复杂度与初始化耗时；「TS 声明提示词 + 纯 JS」已足够稳定 | 实测主流模型在纯 JS 约束下仍高频误写 TS 语法导致明显失败率时，在引擎入口前置轻量类型擦除层 |
| `R-06` / `D-02` 新建独立 `PtcWorkAdapter` / `PtcCodeAdapter` | 与原有适配器完全物理隔离 | 复制两套工具装配、工作目录权限、记忆、Skill/MCP 与 Plan 守卫逻辑，造成长期双份维护与行为漂移 | 仅当 PTC 需要彻底脱离 `DeepAgent` 底座采用全新 AgentLoop 时 |

#### 附：执行引擎落地路线对照（主进程 `PyO3 + rusty_v8` 本期主推，归档子进程 `ptc-worker` 与 `PyO3 + rquickjs` 作为接缝备选）

| 评估维度 | `主进程 PyO3 + rusty_v8`（本版落地 · 对齐 Codex CLI） | `独立子进程 Rust + rusty_v8`（归档基线 `D-20261130-1644`） | `Python + mini-racer`（已淘汰） | `主进程 PyO3 + rquickjs`（免 JIT 轻量备选） |
| --- | --- | --- | --- | --- |
| **维护背书 / 开源协议** | Deno 官方维护 `v8` crate + PyO3 + Codex CLI 生产验证；MIT / Apache-2.0（V8 BSD-3-Clause） | 同左 | 个人（Ben Creech）；ISC（缺 V8/ICU Notice） | 活跃社区维护；MIT |
| **JS ↔ Python 异步回调桥** | **进程内零 IPC**：`FunctionTemplate` + `Global<PromiseResolver>` + `call_soon_threadsafe` 直调预注册 Python `async` handler | 跨进程 `stdin/stdout` NDJSON RPC（`tool/invoke` / `tool/result`） | `wrap_py_function`（不透明，易泄漏 traceback） | `AsyncRuntime` + PyO3 异步桥 |
| **单次脚本启动延迟** | **极快（~1–5 ms，仅建 Isolate + Context）** | 较快（~20–80 ms，OS 派生子进程） | 进程内 ~5 ms / 子进程 ~80–400 ms | **极快（< 1 ms）** |
| **OOM 隔离与防护** | **`near_heap_limit` 逃生缓冲 + `terminate_execution()` + 受限 `ArrayBufferAllocator` + `4 MB` 返回上限**（残余极端原生崩溃风险见 9.1） | **OS 级进程硬隔离**（绝不崩主进程） | 进程内易触发 `FatalProcessOutOfMemory` 崩主进程 | QuickJS 内存上限直接抛 JS 异常（无 `abort()`） |
| **死循环打断** | **主协程直调 `v8::IsolateHandle::terminate_execution()`（毫秒级）** | `session/cancel` → `stdin` 线程调 `IsolateHandle` + OS 强杀 | V8 `TerminateExecution` | QuickJS 中断回调 |
| **进程/打包复杂度** | **极简**：`abi3-py311` 单 wheel 跨 Python 3.11–3.14，无子进程寻址与孤儿清理；macOS 主 App 需 `allow-jit` | 需分发独立可执行文件 + 寻址 + Win32 Job Object；macOS `allow-jit` 仅签子进程 | 含 DLL + `icudtl.dat`；需 `allow-jit` | **+2–5 MB / 无需 `allow-jit`** |
| **定位** | **本版正式落地实现** | 归档保留（强隔离备选，共享 `PTCScriptRuntime` 接缝） | 已淘汰 | **无 JIT / 轻量包体备选** |

---

## 5. 详细设计

### 5.1 模块责任与关键不变量

#### 模块职责划分

| 模块 | 归属仓库 | 核心职责 | 明确不承担的职责 |
| --- | --- | --- | --- |
| **模式矩阵与协议适配** | `agent-gateway` + `openjiuwen-e2a` + `jiuwenswarm/runtime` | 解析/归一化 `ptc.{work,code}.{normal,plan}`、防静默回退、PTC 开关与 P0 `full_access` 拒绝门控、轨迹与权限 profile 放行 | 不感知 V8 引擎、不管理脚本生命周期 |
| **PTC 会话装配与工具面** | `jiuwenswarm/server/runtime` + `jiuwenswarm/agents/harness/ptc` | 缓存隔离、叠加 `PTCRail`、裁剪外层工具面（含排除 Subagent 与多模态工具族）、生成 TS 声明、注册 `run_code`/`wait_code` | 不复制底座工具与目录权限实现 |
| **主进程协程 V8 运行时（Python 深模块）** | `jiuwenswarm/agents/harness/ptc/runtime/inprocess_v8_runtime.py` | 懒加载 `jiuwenswarm_ptc_v8` 扩展与 `init_v8_platform()`、创建单次 `InProcessV8Session`、向原生引擎预先注册 Python 异步 handler、在主 `asyncio` 事件循环上派发并发 `Task` 并回写 `deliver_tool_result`、管理取消与线程/引用回收 | 不直接执行业务逻辑、不处理权限策略、不持久化会话历史 |
| **进程内 `rusty_v8` 原生扩展（Rust + PyO3）** | `packages/ptc-v8-native`（PyO3 `abi3-py311` + `rusty_v8`） | 封装 V8 Platform 幂等初始化；按次在独占无 GIL V8 线程创建 `v8::OwnedIsolate`（带 `heap_limits`、`near_heap_limit` 逃生护栏、`BoundedArrayBufferAllocator`、`MicrotasksPolicy::Explicit`），经 `FunctionTemplate` 绑定 `tools.*` 与 `Global<PromiseResolver>` 挂起表，用 `call_soon_threadsafe` 唤醒主事件循环并经 `mpsc` 接收结果与 `IsolateHandle` 响应取消 | 不持有业务会话态、凭据或工具实现；V8 回调内严禁获取 GIL 或直接同步执行 Python 协程 |
| **子调用路由与权限审批（预注册 Python 异步 Handler）** | `jiuwenswarm/agents/harness/ptc` + `common/rails/permissions` + `agent-core` | 作为预注册异步 handler 承接 `await tools.<name>(args)`：并发信号量（上限 8）、拦截被排除工具族、P0 意外 `ASK` fail-closed 兜底、P2 会话审批串行锁重检与 `PermissionFutureHolder`（`asyncio.Future` + `pending_interactions`）、路由至 `ExtensionEventBus(tool.call)` | 不做前序已成功副作用的自动回滚 |
| **活动转换、前端卡片与恢复** | `jiuwenswarm/server/runtime/session` + `channels/web/frontend` | 转换/截断/落盘 `chat.ptc_activity`、与 LLM 历史隔离、按 `run_id` 聚合渲染卡片、P0 权限引导提示与 P2 审批来源标签 | 不修改外层 `chat.tool_call`/`chat.tool_result` 标准协议 |
| **可观测性** | `jiuwenswarm/observability` + `ptc` | 创建 `ptc.script_run` / `ptc.approval_wait` Span、记录 `v8_init_ms` / 堆峰值 / OOM 标记、同进程直接继承 OTel Context 关联 Sub-call、跨 `wait_code` 建 Span Link | 不修改 `.trace/sessions/` SQLite 表结构 |

#### 关键不变量

- **INV-01（V8 懒加载 & 非 PTC 零开销）**：`jiuwenswarm_ptc_v8` 仅在 PTC 会话**首次真正调用 `run_code`** 时懒导入并初始化 `v8::V8::initialize_platform`（`Once`）；进程启动、非 PTC 会话、PTC 开关关闭、历史只读回放乃至未调 `run_code` 时，零导入扩展、零 V8 线程创建、零额外内存占用，且 `harmony` 精简环境无扩展时可正常启动（关联 `PTC-V-01`）。
- **INV-02（单会话单活跃 Isolate & 按次建毁绝不复用）**：同一 `session_id` 在同一时刻最多存在 1 个活跃 `Script Run` 及 1 个活跃 `v8::OwnedIsolate`；终结路径必经 `finally` 调用 `close()` 确定性销毁 Isolate、回收 V8 线程并释放全部 `Py<PyAny>` 回调引用，绝不跨脚本共享 JS 全局状态（关联 `PTC-V-05`、`PTC-V-11`）。
- **INV-03（权限不降级 & P0 硬门控 / P2 原地审批零重放）**：P0 阶段非 `full_access` 必须拒绝并返回 `PTC_REQUIRES_FULL_ACCESS`，脚本内意外命中 `ASK` 必须 fail-closed 回传 `ToolCallError` 绝不触发 `ToolInterruptException` 重放；P2 阶段所有 Sub-call 完整复用三档权限与 Plan 只读守卫且通过主进程 `PermissionFutureHolder` 原地挂起（关联 `PTC-V-07`、`PTC-V-08`、`PTC-V-14`）。
- **INV-04（审批等待不消耗执行超时）**：当任一 Sub-call 处于 `WAITING_APPROVAL` 状态时（P2），所在 `Script Run` 的 `yield_time_ms` 倒计时与 10 分钟总执行倒计时必须暂停，审批全部解除后恢复（关联 `PTC-V-09`）。
- **INV-05（双通道上下文隔离）**：内层 `chat.ptc_activity` 绝不进入 LLM 消息序列、冷恢复与上下文压缩，外层 `run_code`/`wait_code` 保持标准 `chat.tool_call`/`chat.tool_result` 配对（关联 `PTC-V-12`、`PTC-V-16`）。
- **INV-06（主进程 `asyncio` 零阻塞、零 GIL 死锁与确定性资源回收）**：V8 执行与等待通道全程在无 GIL 独占线程运行，所有 Python 异步 handler 调度一律经 `loop.call_soon_threadsafe` 交由主 `asyncio` 事件循环执行；取消/超时/轮次结束时经 `IsolateHandle::terminate_execution()` 毫秒级打断 V8、取消全部在途 Python Sub-call Task 与 shell 子进程树，并确保 V8 线程与 `OwnedIsolate` 零泄漏（关联 `PTC-V-05`、`PTC-V-10`、`PTC-V-11`、`PTC-V-19`）。

### 5.2 关键类与函数设计

> 遵循深模块（Deep Module）设计原则：上层 `ScriptRunHandler` 与 `PTCScriptRunManager` 仍面向极简的 `PTCScriptRuntime` / `PTCExecutionSession` 接缝（`jiuwenswarm/agents/harness/ptc/runtime/base.py`），**上层代码零破坏性变更**；所有 `jiuwenswarm_ptc_v8` 懒加载、预注册 Python 异步 handler 包装、`loop.call_soon_threadsafe` 调度、GIL 释放边界、`near_heap_limit` 内存护栏与 V8 线程回收复杂性全部下沉至 `InProcessV8Runtime` / `InProcessV8Session` 与 `packages/ptc-v8-native` 内部。

#### 5.2.1 关键类定义与说明

| 类名 / 所属模块 | 变更类型与可见范围 | 职责与边界 | 继承 / 实现 / 组合关系 |
| --- | --- | --- | --- |
| `jiuwenswarm.agents.harness.ptc.rail.PTCRail` | 新增；内部 | 接管 PTC 会话的模型可见工具面（排除常规工具；保留强交互例外、Subagent 与多模态工具族），注入 `run_code`/`wait_code` 与 `PTCPromptSection`，在 `after_invoke` 时触发残留活跃脚本与 Isolate 清理 | 继承 `DeepAgentRail`；组合 `PTCScriptRunManager`、`PTCTypeDeclarationGenerator` |
| `jiuwenswarm.agents.harness.ptc.runtime.base.PTCScriptRuntime` | 沿用既有 Protocol；内部 | 进程级复用的引擎工厂接缝（`create_session`），屏蔽底层执行模式（进程内 `rusty_v8` / 归档子进程 `ptc-worker` / 备选 `rquickjs`）差异 | `typing.Protocol`；本版默认单例实现 `InProcessV8Runtime` |
| `jiuwenswarm.agents.harness.ptc.runtime.base.PTCExecutionSession` | 沿用既有 Protocol；内部 | 单次 `Script Run` 独占的隔离执行会话接缝（`start`、`terminate`、`close`、`metrics`） | `typing.Protocol`；本版默认实现 `InProcessV8Session` |
| `jiuwenswarm.agents.harness.ptc.runtime.inprocess_v8_runtime.InProcessV8Runtime` | 新增（本版主实现）；内部 | **进程级单例工厂**：首次 `create_session()` 时懒导入 `jiuwenswarm_ptc_v8` 并调用 `init_v8_platform()`；每次产出全新的 `InProcessV8Session` | 实现 `PTCScriptRuntime`；由 `PTCScriptRunManager` 持有单例 |
| `jiuwenswarm.agents.harness.ptc.runtime.inprocess_v8_runtime.InProcessV8Session` | 新增（本版主实现）；内部 | **主进程协程驱动深模块**：创建 `NativeV8Session`，预先注册异步 Python handler（将 `PTCSubCallBridge.invoke_tool`、`console_sink`、`yield_cb` 注册到原生桥接层），在当前 `asyncio` 事件循环起协程承接 `tool/invoke` 并发创建 `asyncio.Task`、校验 `4 MB` 返回上限并调用 `deliver_tool_result()`；终结/取消时调用 `native.terminate()`、取消在途任务并在 `finally` 回收 V8 线程与全部回调引用 | 实现 `PTCExecutionSession`；由单个 `ScriptRunHandler` 独占；内部组合 `NativeV8Session` 并回调 `PTCSubCallBridge` |
| `packages/ptc-v8-native`（Rust PyO3 crate：`lib.rs`、`session.rs`、`v8_engine.rs`、`bridge.rs`、`allocator.rs`） | 新增（本版原生扩展）；Python 扩展模块 `jiuwenswarm_ptc_v8` | 进程内编译为 `abi3-py311` 扩展（`.pyd`/`.so`）：暴露 `init_v8_platform()` 与 `NativeV8Session` `#[pyclass]`（支持 `register_tool` / `register_tool_dispatcher` / `register_console_handler` / `register_yield_handler` / `start` / `deliver_tool_result` / `terminate` / `close` / `metrics`）；在独占无 GIL V8 线程内运行 `v8::OwnedIsolate`（`256 MB` 堆限 + `near_heap_limit` 逃生护栏 + `BoundedArrayBufferAllocator` + `FunctionTemplate` 统一回调 + `Global<PromiseResolver>` 表 + `perform_microtask_checkpoint()`），以 `call_soon_threadsafe` 唤醒 Python 协程并以 `mpsc` 接收回包 | 全仓**唯一**链接 V8 的组件；直接运行于主进程内，通过 PyO3 稳定 ABI 对接 Python 3.11–3.14 |
| `jiuwenswarm.agents.harness.ptc.manager.PTCScriptRunManager` | 沿用；内部 | 进程级会话注册管理器：复用单例 `PTCScriptRuntime`（默认 `InProcessV8Runtime`），按 `session_id` 维护最多 1 个活跃 `ScriptRunHandler`，提供 `start_run`/`wait_run`/`cleanup_session` 入口 | 持有单例 `PTCScriptRuntime` 与 `dict[session_id, ScriptRunHandler]`；组合 `PTCActivityTransformer` |
| `jiuwenswarm.agents.harness.ptc.manager.ScriptRunHandler` | 沿用；内部 | 驱动单次 `Script Run` 的执行编排：创建并注入本次专属 `PTCSubCallBridge` 至 `PTCExecutionSession`，管理状态机、增量输出缓冲、可暂停超时器、`yield_control` 与级联终止清理 | 组合独占 `PTCExecutionSession` 与 `PTCSubCallBridge` |
| `jiuwenswarm.agents.harness.ptc.bridge.PTCSubCallBridge` | 沿用；内部 | 主进程侧子调用路由桥（作为预注册的 Python 异步 handler 被 `InProcessV8Session` 直接 `await` 调用）：实施并发信号量（上限 8）、拦截被排除工具族、P0 意外 `ASK` fail-closed 兜底 / P2 会话审批锁重检、经 `ExtensionEventBus` 派发 `tool.call`、映射 `ToolCallError`（预留未来多模态附件透传扩展位） | 被 `InProcessV8Session` 并发协程直接 `await`；P2 依赖 `PermissionFutureHolder` |
| `jiuwenswarm.agents.harness.common.rails.permissions.permission_future_holder.PermissionFutureHolder` | 新增（P0 预留接缝，P2 落地）；内部 | 为 Web/桌面通道提供主进程侧 `asyncio.Future` 原地审批寄存容器：挂起当前 Python handler 协程、向前端推送带 PTC 来源标签的审批事件、合并至 `pending_interactions` 并在收到用户回复时唤醒 `Future` | 由 `ToolPermissionHost.request_permission_confirmation` 调用；被 `AgentRuntime` / `interface_deep.py` 消费 |
| `jiuwenswarm.agents.harness.ptc.declarations.PTCTypeDeclarationGenerator` | 沿用；内部 | 将 `ToolCard` 的 JSON Schema 确定性转换为精简 TS 类型声明（`DIRECT` 工具静态块 + `ALL_TOOLS` 元数据数组，自动剔除直调例外、Subagent 与多模态工具族） | 无状态纯转换器 |
| `jiuwenswarm.agents.harness.ptc.transformer.PTCActivityTransformer` | 沿用；内部 | 格式化并写入 `chat.ptc_activity` 流式块与历史记录，执行 2000 字符结果截断与超限 `24 KB` 外层输出落盘 | 复用 `session.write_stream` 与 `get_agent_sessions_dir()` |
| `openjiuwen.core.events.builtins.handler_ops.tool_ops._ToolOps.check` | 修改（AgentCore · P2）；内部 | 查找支持 `execute_tool_check` 的已注册 Rail（先查 `PermissionInterruptRail`，再按鸭子类型 `callable(getattr(rail, "execute_tool_check", None))` 兜底发现） | 无新增公开类；自然兼容 `PermissionInterruptRail` 与 `AutoPermissionInterruptRail` |

```mermaid
classDiagram
    class DeepAgentRail
    class PTCRail {
        <<Host Python asyncio>>
        +priority: int = 80
        +before_model_call(ctx)
        +after_invoke(ctx)
    }
    class PTCScriptRunManager {
        <<Host Python asyncio>>
        -_runtime: PTCScriptRuntime
        -_active_handlers: dict~str, ScriptRunHandler~
        +start_run(session_id, code, description, yield_time_ms)
        +wait_run(session_id, run_id, yield_time_ms, terminate)
        +cleanup_session(session_id, reason)
    }
    class PTCScriptRuntime {
        <<interface>>
        +create_session(memory_limit_mb) PTCExecutionSession
    }
    class InProcessV8Runtime {
        <<Host Singleton Factory · Lazy V8>>
        -_native_mod: Any
        +create_session(memory_limit_mb) InProcessV8Session
    }
    class ScriptRunHandler {
        <<Host Script Run FSM>>
        +run_id: str
        +status: ScriptRunStatus
        +output_buffer: IncrementalOutputBuffer
        +timer: PausableDeadlineTimer
        -_session: PTCExecutionSession
        -_bridge: PTCSubCallBridge
        +run_until_yield(yield_time_ms)
        +terminate(reason)
    }
    class PTCExecutionSession {
        <<interface>>
        +start(request, bridge, console_sink, yield_cb)
        +terminate(reason, grace_ms)
        +close()
        +metrics() SessionMetrics
    }
    class InProcessV8Session {
        <<Host Python Coroutine Driver>>
        -_native: NativeV8Session
        -_in_flight_tasks: dict~str, Task~
        -_done_future: Future
        +start(request, bridge, console_sink, yield_cb)
        +terminate(reason, grace_ms)
        +close()
        +metrics() SessionMetrics
    }
    class PTCSubCallBridge {
        <<Registered Python Async Handler>>
        +max_concurrency: int = 8
        +invoke_tool(tool_name, args, call_id)
    }
    class PermissionFutureHolder {
        <<Host P2 Impl / P0 Seam>>
        +request_confirmation(req, ptc_meta)
        +resolve(session_id, request_id, payload)
        +pending_events(session_id)
        +cancel_session(session_id, reason)
    }
    class NativeV8Session {
        <<In-Process Rust PyO3 pyclass>>
        -_cmd_tx: Sender~HostCommand~
        -_isolate_handle: IsolateHandle
        -_worker_thread: JoinHandle
        +register_tool(name, async_handler)
        +register_tool_dispatcher(tool_names, async_dispatcher)
        +register_console_handler(cb)
        +register_yield_handler(cb)
        +start(loop, code, all_tools, on_done)
        +deliver_tool_result(call_id, ok, result_json, error)
        +terminate(reason)
        +close()
    }
    class RustyV8EngineLoop {
        <<In-Process V8 Thread · GIL-Free>>
        -_isolate: OwnedIsolate
        -_allocator: BoundedArrayBufferAllocator
        -_resolvers: HashMap~String, Global_PromiseResolver~
        +install_globals(tool_names, all_tools)
        +eval_async_iife(code)
        +dispatch_outgoing_to_loop(loop)
        +deliver_tool_result(call_id, ok, payload)
        +perform_microtask_checkpoint()
    }

    DeepAgentRail <|-- PTCRail
    PTCRail --> PTCScriptRunManager : delegates
    PTCScriptRunManager o-- PTCScriptRuntime : reuses singleton
    PTCScriptRuntime <|.. InProcessV8Runtime : lazy loads jiuwenswarm_ptc_v8
    InProcessV8Runtime ..> InProcessV8Session : creates per run
    PTCScriptRunManager o-- ScriptRunHandler : tracks active <= 1
    ScriptRunHandler *-- PTCExecutionSession : drives & closes
    ScriptRunHandler *-- PTCSubCallBridge : creates & injects
    PTCExecutionSession <|.. InProcessV8Session
    InProcessV8Session *-- NativeV8Session : owns & registers async handler
    NativeV8Session *-- RustyV8EngineLoop : spawns per-run GIL-free thread
    NativeV8Session ..> InProcessV8Session : call_soon_threadsafe(tool_invoke / console / yield / done)
    InProcessV8Session ..> PTCSubCallBridge : awaits registered async handler
    PTCSubCallBridge --> PermissionFutureHolder : awaits ASK (P2)
```

> 关系与线程边界说明：图中**所有组件均运行在同一个 `AgentServer` OS 进程内**。`InProcessV8Session` 运行在 Python `asyncio` 事件循环上，负责向 `NativeV8Session` 预先注册 Python 异步 handler 并以协程管理每次 `Script Run`；`RustyV8EngineLoop` 运行在单次独占的无 GIL 原生线程中，仅在微任务批次结束后通过 `loop.call_soon_threadsafe` 唤醒主事件循环，彻底规避 GIL 死锁与事件循环阻塞。

##### `PTCRail`

- **类定义**：`class PTCRail(DeepAgentRail)`，模块 `jiuwenswarm/agents/harness/ptc/rail.py`。
- **构造与生命周期**：在 `AgentManager` 构建 `ptc:work:*` 或 `ptc:code:*` 适配器实例时按需挂载；不加载 V8，仅持有 `PTCScriptRunManager` 引用与 profile 标识（`"work"` / `"code"`）。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async def before_model_call(self, ctx: AgentCallbackContext) -> None` | 每次模型调用前执行：过滤外层 `tools` 仅保留 `run_code`、`wait_code`、强交互直调例外、Subagent 与多模态工具族；首次调用冻结生成 `run_code.description`（脚本原语 + `DIRECT` TS 签名）与 `PTCPromptSection`（调用策略、直调例外与初始延迟目录），后续动态变更走 `PromptAttachmentManager` 增量附件 | `ctx` 含当前 `ability_manager`、系统提示词 builder 与 session 上下文 | 不加载 V8；若会话已切入 Plan 模式（P2），确保 `enter_plan_mode`/`exit_plan_mode` 在直调白名单中 |
| `async def after_invoke(self, ctx: AgentCallbackContext) -> None` | 当前 ReAct 轮次结束（含正常完成、异常、取消）时兜底清理残留活跃 `Script Run` 与 V8 Isolate | `ctx.session` 提供 `session_id` | 调用 `run_manager.cleanup_session(session_id, reason="turn_ended")`，保证 INV-02、INV-06 |

##### `InProcessV8Runtime` & `InProcessV8Session`

- **类定义**：`class InProcessV8Runtime` / `class InProcessV8Session`，模块 `jiuwenswarm/agents/harness/ptc/runtime/inprocess_v8_runtime.py`。
- **构造与生命周期**：`InProcessV8Runtime` 为进程级单例，首次 `create_session()` 时才懒导入 `jiuwenswarm_ptc_v8` 并执行 `init_v8_platform()`。每次 `run_code` 产出 1 个全新的 `InProcessV8Session`，由单个 `ScriptRunHandler` 独占，在主进程 `asyncio` 事件循环中以协程驱动脚本并在 `finally` 中调用 `close()` 释放 Isolate、回收 V8 线程并解绑所有 Python 回调引用。

| 关键方法签名（`InProcessV8Session`） | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async def start(self, request: ScriptExecutionRequest, bridge: PTCSubCallInvoker, *, console_sink: ConsoleSink \| None = None, yield_cb: YieldCallback \| None = None) -> ScriptExecutionOutcome` | 创建 `NativeV8Session`，预先注册 `request.tool_names` 对应的 Python 异步 handler（绑定至 `bridge.invoke_tool`）、`console_sink` 与 `yield_cb`；启动无 GIL V8 线程求值脚本并在当前 `asyncio` 事件循环 `await self._done_future` 直至脚本完成/失败/OOM/取消 | 返回 `ScriptExecutionOutcome`（含 `ok`、`return_value`、`error`、`oom_terminated`、`metrics`） | 收到 `tool/invoke` 事件时立即创建独立 `asyncio.Task` 并发执行预注册异步 handler 并回写 `deliver_tool_result`；终结时自动收尾在途任务 |
| `async def terminate(self, reason: str, grace_ms: int = 500) -> None` | 主动中止脚本：立即调用 `native.terminate(reason)`（触发 `IsolateHandle::terminate_execution()` + 发送 `HostCommand::Cancel`），并取消所有在途 `self._in_flight_tasks` | `grace_ms` 为等待 V8 线程退出 `join` 的宽限期 | 幂等：多次调用安全无副作用 |
| `async def close(self) -> None` | 在 `finally` 中调用：取消残余 `asyncio.Task`、在线程池非阻塞等待 `native.close()` 完成 V8 线程 `join` 与 `OwnedIsolate` 释放，并清空对 Python 回调的全部引用 | 无返回值 | 确保零 V8 线程泄漏、零 Isolate 内存泄漏与零 Python 回调循环引用 |

##### `PTCScriptRunManager` & `ScriptRunHandler`

- **类定义**：`class PTCScriptRunManager` / `class ScriptRunHandler`，模块 `jiuwenswarm/agents/harness/ptc/manager.py`。
- **构造与生命周期**：`PTCScriptRunManager` 为进程级单例，**持有 1 个复用的单例 `PTCScriptRuntime`（本版默认 `InProcessV8Runtime`）**，按 `session_id` 维护最多 1 个活跃 `ScriptRunHandler`。每次 `start_run` 创建一个 `ScriptRunHandler`，由其构造本次专属的 `PTCSubCallBridge` 并向 `InProcessV8Runtime` 申请 1 个全新的 `InProcessV8Session`，将 `bridge` 注入后在主进程起协程执行；终结时在 `finally` 中确定性关闭并回收 Isolate、清空在途 `subcall_tasks` 并从活跃表移除。

| 关键属性（`ScriptRunHandler`） | 类型与初始值 | 含义与约束 | 更新主体与时机 |
| --- | --- | --- | --- |
| `run_id` | `str`（`f"ptc_{uuid4().hex[:12]}"`） | 全局唯一脚本运行标识，贯穿 `wait_code`、`chat.ptc_activity` 与 OTel Span | 只读；创建时生成 |
| `status` | `ScriptRunStatus`（初始 `INITIALIZING`） | 当前脚本运行状态机取值 | 可变；由 `ScriptRunHandler` 在状态转换点更新 |
| `output_buffer` | `IncrementalOutputBuffer` | 顺序缓冲 `console.*` 控制台片段，维护 `read_cursor` 支持增量切分 | 可变；收到 `ConsoleOutput` 追加，`run_code`/`wait_code` 交回时推进游标 |
| `timer` | `PausableDeadlineTimer`（默认 `600.0` s） | 支持引用计数暂停（`pause()` / `resume()`）的总超时计时器 | 可变；进入/离开 `WAITING_APPROVAL` 时暂停/恢复 |
| `yield_event` | `asyncio.Event` | 收到 `YieldControl` 事件时置位，立刻唤醒等待中的 `run_code`/`wait_code` | 可变；由回调置位、交回消费后清除 |
| `_session` | `PTCExecutionSession`（`InProcessV8Session`） | 本次 `Script Run` 独占的进程内 V8 协程执行会话 | 只读引用；启动时由 `InProcessV8Runtime.create_session` 产出，终结时回收 |
| `_bridge` | `PTCSubCallBridge` | 本次 `Script Run` 专属的预注册 Python 异步工具路由桥 | 只读引用；随 `ScriptRunHandler` 建毁 |
| `parent_span_context` | `otel.Context` | `ptc.script_run` Span 上下文，供所有主进程 Sub-call 显式继承 | 只读；`start_run` 创建 Span 后写入 |

| 关键方法签名（`PTCScriptRunManager`） | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async def start_run(self, session_id: str, *, code: str, description: str, yield_time_ms: int, parent_tool_call_id: str, ctx: PTCExecutionContext) -> PTCOuterResult` | `run_code` 工具入口：校验同会话无活跃脚本，创建 `ScriptRunHandler`（从单例 `InProcessV8Runtime` 获取新 `InProcessV8Session` 并预注册 `PTCSubCallBridge` 异步 handler）在主进程起协程运行并等待一个 `yield_time_ms` 时间片 | `yield_time_ms` 夹紧至 `[1000, 120000]`；返回 `PTCOuterResult`（含状态、增量输出与可选 `return` 值；预留未来多模态附件扩展位） | 同会话已有活跃脚本时拒绝并返回 `ACTIVE_RUN_EXISTS` 错误（不销毁现有脚本） |
| `async def wait_run(self, session_id: str, *, run_id: str, yield_time_ms: int, terminate: bool, parent_tool_call_id: str) -> PTCOuterResult` | `wait_code` 工具入口：按 `run_id` 续等增量输出，或当 `terminate=True` 时主动中止脚本并回收 Isolate | 校验 `run_id` 归属 `session_id`；返回最新增量输出与状态 | `run_id` 不存在或不属于当前会话返回 `RUN_NOT_FOUND`；`terminate=True` 触发 `IsolateHandle::terminate_execution()` 与资源回收 |
| `async def cleanup_session(self, session_id: str, *, reason: str) -> None` | 用户点停止、轮次结束或会话断开时强制中止活跃脚本并回收资源 | `reason` ∈ `{"user_stop", "turn_ended", "session_closed", "timeout"}` | 调用 `handler.terminate(reason)`：`IsolateHandle::terminate_execution()` → 取消所有在途 `subcall_tasks` → `kill_shell_processes_for_session_tree` → `permission_future_holder.cancel_session`（P2）→ `close()` 回收 V8 线程与 Isolate |

##### `PTCSubCallBridge`

- **类定义**：`class PTCSubCallBridge`，模块 `jiuwenswarm/agents/harness/ptc/bridge.py`。
- **构造与生命周期**：与单个 `ScriptRunHandler` 1:1 绑定，由 `InProcessV8Session` 预先注册为异步工具处理器；内部持有最大并发信号量（默认 `8`），并仅为未来多模态扩展保留结果结构预留位。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async def invoke_tool(self, tool_name: str, args: dict[str, Any] \| None, *, call_id: str = "") -> Any` | 由 `InProcessV8Session` 在收到 JS `await tools.<name>(args)` 回调后作为独立 `asyncio.Task` 直接 `await` 调用：校验工具名（拦截直调例外、Subagent 与多模态工具族）与参数、抢占并发信号量、绑定 `ptc.script_run` OTel Context、在 `ContextVar` 写入 PTC 归属上下文后触发单工具 `tool.call`、解包返回值 | 返回值：可 JSON 序列化的 dict/list 或 `str`（由 `InProcessV8Session` 校验 `≤ 4 MB` 后调用 `deliver_tool_result` 回填 V8 Promise） | 权限拒绝、P0 意外 `ASK` fail-closed、P2 审批拒绝、Plan 拦截、工具执行报错、取消均抛出 `PTCSubCallError` 并映射为结构化 `ToolCallError` reject 对应 JS Promise |

##### `PermissionFutureHolder`（P0 预留接缝，P2 落地）

- **类定义**：`class PermissionFutureHolder`，模块 `jiuwenswarm/agents/harness/common/rails/permissions/permission_future_holder.py`。
- **构造与生命周期**：进程级组件，挂载在 `AgentRuntime` / 权限宿主上下文中，按 `(session_id, request_id)` 索引挂起中的 `asyncio.Future` 与投影载荷。P0 阶段预留空接缝（遇 `ASK` 不挂起而直接 fail-closed）；P2 填空实现完整原地等待与唤醒。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async def request_confirmation(self, req: PermissionConfirmationRequest, *, session_id: str, ptc_meta: PTCPermissionMeta) -> PermissionConfirmResponse` | （P2）由 `ToolPermissionHost.request_permission_confirmation` 在检测到当前协程处于 PTC 原地审批 `ContextVar` 时调用：持有会话级审批锁（进入前由调用方重检策略），发射审批事件并登记 `pending_interactions`，`await asyncio.wait_for(future, timeout=approval_max_wait_s)` | 返回 `PermissionConfirmResponse(approved, auto_confirm, persist_allow, feedback)`；等待期间 V8 线程不持 GIL、0% CPU 保持对应 `Promise` 为 pending | 等待期间通知 `ScriptRunHandler.timer.pause()` 与 `ptc.approval_wait` Span；收到 `CancelledError` 或等待超 30 分钟兜底上限时清理登记并通知前端撤销审批卡 |
| `def resolve(self, session_id: str, request_id: str, answer_payload: dict[str, Any]) -> bool` | （P2）在 `AgentRuntime` / `Dispatcher` 收到前端审批回复时优先调用 | 命中挂起中的 `request_id` 返回 `True` 并 `future.set_result(...)`；未命中返回 `False` 交回原 `InteractiveInput` 路径 | 幂等：重复提交同一 `request_id` 返回 `False` 或忽略 |
| `def pending_events(self, session_id: str) -> list[dict[str, Any]]` | （P2）供 `interface_deep.py:pending_interactions` 与 `runtime/service.py:pending_interactions` 合并查询 | 返回当前会话所有未决原地审批的标准交互事件（含 PTC 来源标签 `metadata`） | 只读查询，无副作用 |

#### 5.2.2 关键函数定义与说明

| 函数 / 所属模块 | 完整签名与变更类型 | 职责与调用方 | 输入输出及行为约束 |
| --- | --- | --- | --- |
| `jiuwenswarm_ptc_v8.init_v8_platform` | `def init_v8_platform() -> None`（Rust PyO3 导出；新增） | `InProcessV8Runtime` 首次创建会话时懒调用 | 内部 `std::sync::Once` 幂等初始化 `v8::new_default_platform(0, false)` 与 `v8::V8::initialize()`；多线程并发调用安全 |
| `agent_gateway.common.mode_matrix.resolve_new_canonical_mode` | `def resolve_new_canonical_mode(mode_text: str) -> tuple[str, str \| None, str] \| None`（同步；修改） | `AgentGateway`、`jiuwenswarm/runtime/request.py`、`agent_manager.py` 解析三段 canonical mode | 显式优先处理 `role == "ptc"`：返回 `("ptc", "work", "ptc.work.normal")`、`("ptc", "work.plan", "ptc.work.plan")`、`("ptc", "code", "ptc.code.normal")`、`("ptc", "code.plan", "ptc.code.plan")`，避免落入 `elif environment == "code"` 陷阱 |
| `jiuwenswarm.server.runtime.agent_manager.collapse_plan_sub_mode` | `def collapse_plan_sub_mode(mode: str \| None, sub_mode: str \| None) -> str`（同步；修改） | `AgentManager._make_agent_cache_key` 计算实例缓存键 | 对 `mode == "ptc"`：`"work.plan" -> "work"`、`"code.plan" -> "code"`，使 `ptc.*.plan` 复用同 profile 实例且不丢上下文 |
| `jiuwenswarm.agents.harness.ptc.config.is_ptc_enabled` | `def is_ptc_enabled(config: Mapping[str, Any] \| None = None) -> bool`（同步；新增） | Gateway 开关门控、配置下发接口、`AgentManager` 入口校验 | 优先级：`JIUWENSWARM_PTC_ENABLED` 环境变量 > `config["ptc"]["enabled"]` > 默认值（联调期 `False`） |
| `jiuwenswarm.agents.harness.ptc.config.is_ptc_permission_satisfied` | `def is_ptc_permission_satisfied(config: Mapping[str, Any] \| None = None) -> bool`（同步；新增） | P0 阶段 `session.create` / `chat.send` 入口门控 | 复用 `jiuwenswarm/common/permission_mode.py` 判定：P0 阶段要求 `full_access`（`permissions.enabled is False`）；P2 落地 `PermissionFutureHolder` 后放行全权限档位 |

#### 5.2.3 主进程协程与 `rusty_v8` 进程内异步回调机制（核心设计）

本节定义 `agent_server` 主进程内部 **Python `asyncio` 协程层 ↔ `packages/ptc-v8-native`（PyO3 + `rusty_v8`）↔ JS V8 引擎** 的完整调用链路与线程/GIL 契约。该机制完整继承 Codex CLI 的 `rusty_v8` 原生回调与 `PromiseResolver` 挂起范式，并将原跨进程 `stdin/stdout` 管道替换为**进程内零 IPC 内存通道 + `loop.call_soon_threadsafe` 协程唤醒**，使 JS 执行到 `await tools.<name>(args)` 时能够无缝触发调用预先注册的 Python 异步 handler。

##### 1. 进程内协程调用时序（JS `await tools.*` → `rusty_v8` → Python 预注册异步 Handler）

```mermaid
sequenceDiagram
    autonumber
    box rgb(235,248,240) AgentServer 主进程 · Python asyncio 事件循环线程
        participant Session as "InProcessV8Session (主协程)"
        participant Handler as "预注册 Python Async Handler (PTCSubCallBridge)"
    end
    box rgb(238,244,255) AgentServer 主进程 · PyO3 + rusty_v8 原生扩展 (同进程无 IPC)
        participant Bridge as "NativeV8Session (PyO3 / mpsc)"
        participant V8Thread as "独占 V8 线程 (rusty_v8 · 无 GIL)"
        participant JS as "JS 脚本 (V8 Isolate)"
    end

    Session->>Bridge: 1. 预注册异步 Handler: register_tool_dispatcher(tool_names, async_handler)
    Session->>Bridge: 2. start(loop, code, all_tools, on_done)（立即返回，不阻塞事件循环）
    Bridge->>V8Thread: 3. 派生单次独占 V8 线程（全程释放 GIL）
    V8Thread->>JS: 4. 建 OwnedIsolate（256MB + near_heap_limit）& 安装冻结 tools.*，求值 async IIFE
    JS->>V8Thread: 5. 执行 await tools.<name>(args) -> 同步进入 tool_invoke_callback
    V8Thread->>V8Thread: 6. 校验/序列化实参，生成 call_id，保存 v8::Global<PromiseResolver>，压入 outgoing
    V8Thread-->>JS: 7. 立即返回 pending Promise（支持 Promise.all 一次压入多条 outgoing）
    V8Thread->>V8Thread: 8. 退出当前微任务批次，排空 outgoing
    V8Thread->>Session: 9. 短暂附着 GIL 调 loop.call_soon_threadsafe(on_tool_invoke, call_id, name, args_json) 后立即释放 GIL
    Note over V8Thread: 10. V8 线程阻塞在 mpsc::Receiver::recv()（无 GIL、0% CPU，不卡主事件循环）
    Session->>Handler: 11. asyncio.create_task() 并发 await 预注册 Python 异步 Handler
    Note over Handler: 12. 并发信号量(8) + OTel Context 继承 + 权限/P2 原地审批 + 执行真实 Python 工具
    Handler-->>Session: 13. 返回结果对象或抛出 PTCSubCallError
    Session->>Bridge: 14. 校验 <= 4MB，调 deliver_tool_result(call_id, ok, result_json / error)
    Bridge->>V8Thread: 15. 纯内存 mpsc::Sender::send(HostCommand::ToolResult)（非阻塞微秒级）
    V8Thread->>JS: 16. 按 call_id 取出 PromiseResolver，执行 resolve/reject 并 perform_microtask_checkpoint()
    JS->>JS: 17. 从原 await tools.<name>(args) 无缝恢复继续执行后续逻辑
    JS-->>V8Thread: 18. 顶层 Promise 进入 Fulfilled/Rejected，采集 v8_heap_peak_bytes
    V8Thread->>Session: 19. loop.call_soon_threadsafe(on_done, outcome)，drop(OwnedIsolate) 退出线程
```

##### 2. 预注册 Python 异步 Handler 接口契约（Python 使用视图）

`packages/ptc-v8-native` 同时支持**按工具名单独注册异步 handler**（便于底层单测与轻量脚本嵌入）以及**批量统一注册异步分发器**（JiuwenSwarm PTC 生产主路径，统一经 `PTCSubCallBridge.invoke_tool` 执行权限、并发控制、活动事件与 OTel 追踪）：

```python
# 1) 底层原生扩展 NativeV8Session 的 Python 异步接口视图（由 PyO3 导出）
from typing import Any, Awaitable, Callable, Sequence

SingleToolAsyncHandler = Callable[[dict[str, Any]], Awaitable[Any]]
UnifiedToolAsyncHandler = Callable[[str, dict[str, Any], str], Awaitable[Any]]

# 方式 A：按单个工具名预先注册独立 Python async handler（单测 / 轻量嵌入）
native = jiuwenswarm_ptc_v8.NativeV8Session(
    memory_limit_mb=256,
    oom_headroom_mb=16,
    max_array_buffer_bytes=256 * 1024 * 1024,
)
native.register_tool("read_file", async_read_file_handler)   # async def(args: dict) -> Any
native.register_tool("grep", async_grep_handler)             # async def(args: dict) -> Any

# 方式 B：批量注册工具名并绑定统一 Python async 分发器（JiuwenSwarm PTC 生产主路径）
native.register_tool_dispatcher(
    tool_names=request.tool_names,
    handler=self._on_tool_invoke_dispatch,  # 内部 create_task(self._invoke_and_deliver(...))
)
native.register_console_handler(self._on_console_output)
native.register_yield_handler(self._on_yield_control)

# 在当前 asyncio 事件循环上非阻塞启动，并在主进程协程内 await 完成
loop = asyncio.get_running_loop()
done_future: asyncio.Future[NativeExecutionOutcome] = loop.create_future()
native.start(
    loop=loop,
    code=request.code,
    all_tools_json=json.dumps(request.all_tools, ensure_ascii=False),
    on_done=lambda outcome: _resolve_future_safely(done_future, outcome),
)
outcome = await done_future
```

> **设计要点**：Rust 侧不直接 `await` Python 协程对象（避免引入额外 Tokio-Python 双事件循环桥接复杂度与跨循环任务归属混乱），而是把事件回调投递到 Python 已运行的 `asyncio` 主事件循环中，由 `InProcessV8Session` 用标准 `asyncio.create_task(...)` 调度预注册的 Python `async def` handler。这带来三个直接收益：① 所有预注册 Python 异步 handler 天然运行在 `agent_server` 原生 `asyncio` 循环中，**100% 兼容 `ContextVar`、`otel.Context`、`asyncio.Lock`、`asyncio.Semaphore` 及现有 `ExtensionEventBus`**；② 单个 `NativeV8Session` 的取消可直接联动取消所有关联的 `asyncio.Task`；③ 零额外 Rust 异步运行时（无需引入 Tokio），大幅缩减扩展二进制体积与编译复杂度。

##### 3. `rusty_v8` 进程内关键实现机制

1. **懒初始化与独占 Isolate 创建**：
   - `init_v8_platform()` 通过 `std::sync::Once` 全局仅执行一次 `v8::new_default_platform(0, false).make_shared()` + `v8::V8::initialize_platform` + `v8::V8::initialize()`。
   - 每次 `NativeV8Session::start()` 派生 1 个命名轻量化 OS 线程（如 `ptc-v8-<run_id>`），在该线程栈上构造 `v8::CreateParams::default().heap_limits(0, memory_limit_bytes).array_buffer_allocator(bounded_allocator)` 创建全新 `v8::OwnedIsolate`，并设置 `isolate.set_microtasks_policy(v8::MicrotasksPolicy::Explicit)`。
   - 立即克隆线程安全的 `v8::IsolateHandle` 存入 `Arc<Mutex<SessionControl>>`，供 Python 主协程在任意时刻（超时、停止、轮次结束）毫秒级调用 `terminate_execution()`。
2. **主进程内三重内存防线（核心安全护栏）**：
   - **防线 1 — `add_near_heap_limit_callback` 软中止（防主进程 `abort()`）**：在 Isolate 创建后立即注册近堆上限回调。当堆使用触及 `memory_limit_bytes`（默认 `256 MB`）时：
     - 首次触发：将原子标志 `oom_terminated` 置为 `true`，立即调用 `isolate_handle.terminate_execution()`，并返回 `current_heap_limit + oom_headroom_bytes`（默认 `+16 MB` 逃生缓冲）让 V8 有足够空间安全展开执行栈并退出求值，而非触发 `V8::FatalProcessOutOfMemory` 杀死 `agent_server` 主进程；
     - 退出 V8 求值后，循环检测到 `oom_terminated == true`，向主协程上报结构化 `ScriptErrorInfo(name="MemoryLimitError", message="JavaScript heap exceeded 256MB limit")` 并立刻 `drop(isolate)` 归还全部内存。
   - **防线 2 — `BoundedArrayBufferAllocator`（防堆外绕过）**：实现自定义 `v8::ArrayBuffer::Allocator`，用 `AtomicUsize` 追踪当前 Isolate 的 `ArrayBuffer`/`TypedArray` 累计分配字节数，超过 `max_array_buffer_bytes`（默认 `256 MB`）时返回 `null` 使 JS 侧平稳抛出 `RangeError: Array buffer allocation failed`，防止脚本以 `new Uint8Array(1 << 30)` 绕过 JS 堆限。
   - **防线 3 — 单条返回值 `4 MB` 保护**：在 Python 侧 `InProcessV8Session` 调用 `deliver_tool_result` 前校验序列化后字节数 `≤ max_tool_result_bytes`（默认 `4 MB`）；超限不把大字符串灌入 V8，直接 `deliver_tool_result(call_id, ok=False, error=ToolCallError(TOOL_EXECUTION_ERROR, ...))`。
3. **统一 `FunctionTemplate` 绑定 `tools.*` 与原语（对齐 Codex CLI）**：
   - 复用 Codex CLI 绑定模式：使用统一回调函数 `tool_invoke_callback` + `v8::FunctionTemplate::builder(tool_invoke_callback).data(tool_index)` 为所有已注册工具名生成 JS 函数并挂到冻结全局对象 `tools` 上；同步注入只读 `ALL_TOOLS`、冻结 `console.{log,warn,error}`、`yield_control()` 与 `ToolCallError` 类。
   - 在 Isolate slot 中保存 `BridgeState`（`next_call_id`、`tool_names`、`outgoing: Vec<EngineEvent>`、`resolvers: HashMap<String, v8::Global<v8::PromiseResolver>>`、`tool_call_error_ctor`）。
   - 将脚本包裹为 `(async () => {\n<code>\n})()` 编译求值，保存顶层 `v8::Promise`。
4. **非阻塞回调与 GIL 零死锁纪律**：
   - JS 执行 `await tools.<name>(args)` 同步进入 `tool_invoke_callback`：**回调内绝不获取 GIL、绝不调用任何 Python API**，仅校验参数（缺省/`undefined` 归一为 `{}`；非普通对象/循环引用/`BigInt` 同步 `throw TypeError`）、创建 `v8::PromiseResolver` 存入 `BridgeState.resolvers`、将 `EngineEvent::ToolInvoke { call_id, tool_name, arguments_json }` 压入 `BridgeState.outgoing` 并立刻返回 `Promise`。
   - 当前微任务批次结束（`perform_microtask_checkpoint()` 返回）后，V8 线程批量取出 `BridgeState.outgoing`，通过 `Python::attach` 短暂获取 GIL，对每条事件调用 `loop.call_soon_threadsafe(callback, ...)` 投入主进程 `asyncio` 队列后**立即退出 `Python::attach` 作用域释放 GIL**。
   - 随后 V8 线程在**完全不持有 GIL** 的状态下阻塞等待 `rx.recv()`（`std::sync::mpsc::Receiver<HostCommand>`）。
   - Python 主协程侧 `deliver_tool_result(call_id, ok, result_json, error)` 与 `terminate(reason)` 均在释放 GIL（或无锁原子/channel 操作）下执行，不会与 V8 线程形成任何锁序环路。
5. **结果回填与微任务推进**：
   - V8 线程从 `rx.recv()` 收到 `HostCommand::ToolResult` 后，按 `call_id` 从 `BridgeState.resolvers` **取出并移除**对应 `Global<PromiseResolver>`：`ok=true` 时经 `v8::json::parse` 还原为独立 V8 值并 `resolve`（避免跨语言共享对象引用）；`ok=false` 时构造 `ToolCallError` 实例并 `reject`；随后执行 `tc.perform_microtask_checkpoint()` 推动脚本从原 `await` 无缝续跑。
   - 若收到重复或终态后的迟到 `call_id`，安全忽略不抛错。
6. **终结、死锁检测与确定性清理**：
   - 每次微任务推进后检查 `tc.has_terminated()` 与顶层 `PromiseState`：
     - `Fulfilled` / `Rejected`：采集 `isolate.get_heap_statistics().used_heap_size()` 峰值并投递 `on_done`；
     - `Pending` 且 `resolvers` 与 `outgoing` 均为空（悬空未决 Promise 死锁）：主动上报 `DeadlockError` 退出；
     - 退出循环前显式清空 `BridgeState` 中所有 `v8::Global` 句柄，离开作用域自动 `drop(OwnedIsolate)` 释放全部 V8 堆内存；
     - `NativeV8Session::close()` 释放所有 `Py<PyAny>`（`loop`、预注册回调句柄）并 `join` 回收 V8 线程，确保零内存与线程泄漏。

##### 4. 与归档基线（`D-20261130-1644-ptc-mode` 子进程版本）的架构演进对照

| 维度 | 归档基线（`D-20261130-1644-ptc-mode`） | 本版设计（`D-20261202-1105-ptc-mode`） |
| --- | --- | --- |
| **执行载体** | 独立 OS 子进程 `ptc-worker`（`packages/ptc-worker`） | `agent_server` 主进程内 `asyncio` 协程 + 懒加载 PyO3 扩展 `jiuwenswarm_ptc_v8`（`packages/ptc-v8-native`） |
| **工具回调机制** | 子进程 `stdout` 发 NDJSON `tool/invoke` → 主进程读管道派发 → `stdin` 回写 `tool/result` | 进程内零 IPC：V8 回调入队 `outgoing` → `loop.call_soon_threadsafe` 直接调度预注册 Python `async` handler → `mpsc` 内存通道回填 `PromiseResolver` |
| **单次脚本启动延迟** | ~20–80 ms（POSIX）/ ~40–150 ms（Windows） | **~1–5 ms**（仅创建单次 `v8::OwnedIsolate` + `Context`） |
| **并发与死循环打断** | 写 `session/cancel` 帧 → 子进程 `stdin` 线程调 `IsolateHandle` + `500 ms` 后 OS `killpg`/Job Object 强杀 | Python 协程直接调用 `v8::IsolateHandle::terminate_execution()`（毫秒级打断）+ 取消在途 `asyncio.Task` + `join` 回收线程 |
| **OOM 防护方式** | OS 进程硬隔离（子进程崩溃不波及主进程） | `heap_limits` + `add_near_heap_limit_callback`（`16 MB` 逃生缓冲 + 立即终止）+ `BoundedArrayBufferAllocator` + `4 MB` 单条返回上限（并保留接缝切回子进程） |
| **分发与打包** | 随 PyInstaller `COLLECT` 分发独立二进制 `ptc-worker(.exe)` + 运行期路径寻址 | 编译三端 `abi3-py311` wheel（单包跨 Python 3.11–3.14），PyInstaller 自动收集 `.pyd`/`.so`（无需子进程寻址与 Job Object） |
| **上层接缝影响** | `PTCScriptRuntime` = `SubprocessScriptRuntime` | `PTCScriptRuntime` = `InProcessV8Runtime`；`PTCRail` / `ScriptRunHandler` / `PTCSubCallBridge` / 前端 / 网关 **100% 兼容复用** |

---

### 5.3 接口定义与消息契约

#### 5.3.1 模型外层工具契约（`run_code` / `wait_code`）

两个外层工具均遵循标准 OpenAI Chat Completions 与 Anthropic Messages Function Tool Schema，不依赖任何厂商私有扩展字段。

| 工具名 | 参数 | 类型、必填与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- | --- |
| `run_code` | `code` | `string`，必填 | 非空纯 JavaScript 异步函数体；禁止 TypeScript 类型注解；最大字符数 `100_000` | 在主进程隔离的 V8 Isolate 中包裹为 `(async () => { <code> })()` 执行，支持顶层 `await` 与 `return` |
| `run_code` | `description` | `string`，必填 | 5–10 词简短意图描述，最大 120 字符 | 用于前端 PTC 卡片标题、审批来源标签与观测日志 |
| `run_code` | `yield_time_ms` | `integer`，可选，默认 `30000` | 夹紧区间 `[1000, 120000]`（单位 ms） | 本次同步等待时间片上限；脚本完成或主动 `yield_control()` 会提前返回；审批等待期间暂停计时 |
| `wait_code` | `run_id` | `string`，必填 | 当前会话内有效 `run_id` | 指定续等或终止的目标 `Script Run` |
| `wait_code` | `yield_time_ms` | `integer`，可选，默认 `30000` | 夹紧区间 `[1000, 120000]`（单位 ms） | 续等下一个时间片上限；`terminate=true` 时忽略 |
| `wait_code` | `terminate` | `boolean`，可选，默认 `false` | `true` 时立即强停 | 提前终止脚本并回收 V8 Isolate 与在途任务，返回终止前已累积的增量输出 |

**外层返回文本格式（目标草案）**：

```text
[PTC Status: Completed | run_id=ptc_9a1b2c3d4e5f | duration=1.42s | subcalls=6]
--- Console Output (delta) ---
<自上次交回以来的增量 console.log/warn/error 输出>
--- Return Value ---
<return 值的 JSON 序列化或字符串；无 return 时省略本节>
```

- 状态值枚举：`Completed`、`Running (call wait_code to continue or terminate)`、`Failed`、`Timed out`、`Cancelled`。
- 若单次返回文本总字节数超过输出预算（默认 `24 KB`，`24,576` 字节），保留前 `12 KB` + `\n... [truncated N bytes; full output saved to <path>] ...\n` + 后 `8 KB`，完整内容写入 `<root>/profile/agent/sessions/<session_id>/ptc_outputs/<run_id>.log`。
- **多模态扩展预留（本期不细化）**：多模态工具本期不纳入脚本 `tools.*`，仅在外层 `PTCOuterResult` 返回结构中预留可选多模态内容块扩展位，供后续专项迭代接入双协议适配器。

#### 5.3.2 进程内 Rust (`jiuwenswarm_ptc_v8`) ↔ Python 协程桥接契约（替代原跨进程 NDJSON 协议）

- **进程内零 IPC 传输约定**：不再经过 OS 管道与 NDJSON 帧编解码；V8 线程与 Python `asyncio` 事件循环在**同一进程内存空间**内通过两套单向原语交互：
  - **Rust → Python（事件投递）**：V8 线程在微任务批次结束后短暂附着 GIL，调用 `loop.call_soon_threadsafe(callback, ...)` 将 `EngineEvent` 投递至 Python 事件循环；
  - **Python → Rust（命令下发）**：Python 协程调用 `NativeV8Session.deliver_tool_result(...)` 或 `terminate(...)`，内部直接写入无阻塞 `std::sync::mpsc::Sender<HostCommand>`（取消时同步直调 `IsolateHandle::terminate_execution()`）。
- **单条结果体积保护上限**：Python 侧 `InProcessV8Session` 将预注册 handler 返回值序列化后送入 `deliver_tool_result` 前，强制校验其 UTF-8 字节数 `≤ 4 MB`（`4,194,304` 字节，可配置）；超限时直接回传 `ok=False` 的 `ToolCallError(code="TOOL_EXECUTION_ERROR", message="Tool result exceeds 4MB limit...")`，防止单条超大返回打爆 V8 堆。

| 方向 | 事件 / 方法 | 参数 / 载荷字段 | 语义与行为约束 |
| --- | --- | --- | --- |
| Python → Rust | `register_tool(name, async_handler)` | `name: str`, `async_handler: Callable[[dict], Awaitable[Any]]` | 在 `start()` 前按工具名预先注册单个 Python 异步 handler；与 `register_tool_dispatcher` 可择一或组合使用（单工具显式注册优先） |
| Python → Rust | `register_tool_dispatcher(tool_names, async_dispatcher)` | `tool_names: Sequence[str]`, `async_dispatcher: Callable[[str, dict, str], Awaitable[Any]]` | 批量声明本次脚本绑定的 `tools.*` 名称列表并绑定统一异步分发器（PTC 生产主路径即 `PTCSubCallBridge.invoke_tool`） |
| Python → Rust | `start(loop, code, all_tools_json, on_done)` | `loop: AbstractEventLoop`, `code: str`, `all_tools_json: str`, `on_done: Callable` | 派生单次独占无 GIL V8 线程创建 `OwnedIsolate`，安装全局对象并求值 `(async () => { <code> })()`；立即返回不阻塞事件循环 |
| Rust → Python | `EngineEvent::ToolInvoke`（经 `call_soon_threadsafe`） | `call_id: str`, `tool_name: str`, `arguments_json: str` | 脚本调用 `await tools.<name>(args)` 时触发；主事件循环立刻创建独立 `asyncio.Task` 执行预注册 Python 异步 handler，支持 `Promise.all` 多路并发 |
| Python → Rust | `deliver_tool_result(call_id, ok, result_json, error)` | `call_id: str`, `ok: bool`, `result_json?: str`, `error?: {code, message, toolName, retryable}` | 预注册 Python 异步 handler 完成/抛错（含 P2 审批通过/拒绝）后按 `call_id` 乱序回写；V8 线程取出 `PromiseResolver` 执行 `resolve`/`reject` 并 `perform_microtask_checkpoint()` |
| Rust → Python | `EngineEvent::ConsoleOutput`（经 `call_soon_threadsafe`） | `stream: "log" \| "warn" \| "error"`, `text: str` | 脚本调用 `console.log/warn/error` 时实时触发，写入 `IncrementalOutputBuffer` 并发射 `chat.ptc_activity(console_chunk)` |
| Rust → Python | `EngineEvent::YieldControl`（经 `call_soon_threadsafe`） | `seq: int` | 脚本调用 `await yield_control()` 时触发；立即唤醒等待中的 `run_code`/`wait_code` 交回增量输出，V8 线程与在途协程保持存活 |
| Python → Rust | `terminate(reason)` | `reason: str` | 线程安全即时取消：立即调用 `v8::IsolateHandle::terminate_execution()` 打断 V8（含死循环）并发送 `HostCommand::Cancel` 唤醒阻塞在 `rx.recv()` 的 V8 线程 |
| Rust → Python | `EngineEvent::SessionDone`（经 `call_soon_threadsafe`） | `ok: bool`, `return_value_json?: str`, `error?: {name, message, stack}`, `oom_terminated: bool`, `v8_init_ms: float`, `v8_heap_peak_bytes: int` | 脚本顶层 Promise 进入终态或被 OOM/取消打断后的终态回调；V8 线程随后释放 `OwnedIsolate` 并自然退出 |
| Python → Rust | `close()` | 无 | 等待 V8 线程 `join` 结束（最多 `cancel_grace_period_ms`），彻底释放 `Py<PyAny>` 回调句柄与内部控制块 |

#### 5.3.3 脚本内全局 API 与 `ToolCallError` 契约

脚本运行在主进程内干净的独占 V8 Isolate 中（无 Node/浏览器 `fs`、`fetch`、`process`、`require`、`setTimeout` 等宿主 I/O），仅注入以下全局符号：

| 全局符号 | 签名 / 结构 | 语义与行为约束 |
| --- | --- | --- |
| `tools` | `Record<string, (args?: Record<string, unknown>) => Promise<unknown>>` | 冻结命名空间，按已预注册的 `tool_names` 动态生成异步代理（含 `DIRECT` 与 `DEFERRED`，**不含外层直调例外、Subagent 与多模态工具族**）；键名为真实注册名（含特殊字符用 `tools["mcp__foo-bar"]` 访问） |
| `ALL_TOOLS` | `ReadonlyArray<{ name: string; category: string; description: string }>` | 只读工具目录元数据快照，反映当前会话实时可用工具（不含 Subagent 与多模态工具族，遵守 `S_01_tool-discovery-language` 版本与授权不变量） |
| `tools.tool_search` | 同源映射当前会话已注册的 `tool_search` `ToolCard`：<br>• 默认模式（`progressive_tool_optimize=false`）：`(args: { query: string; limit?: number }) => Promise<unknown>`<br>• 优化模式（`progressive_tool_optimize=true`）：`(args: { operation: "list" \| "get_schema"; category?: string; keyword?: string; tool?: string }) => Promise<unknown>` | 脚本内按需发现长尾工具并返回准确工具名与完整参数 Schema；具体签名由 `PTCTypeDeclarationGenerator` 与运行时 `AbilityManager` 同源生成，绝不手写漂移 |
| `tools.tool_call` | `(args: { name: string; args: Record<string, any> }) => Promise<unknown>` | 执行经 `tools.tool_search` 发现的长尾/延迟工具（无参工具传 `{}`）；与 `tools.<name>(args)` 共走 `PTCSubCallBridge`，严格拦截对 A 类外层工具（`run_code`、`wait_code`、`ask_user`、`send_file_to_user`、子代理与委派、多模态工具族）的越权调用（返回 `ToolCallError(TOOL_NOT_FOUND)`） |
| `console` | `{ log(...args), warn(...args), error(...args) }` | 序列化参数并触发 `ConsoleOutput` 事件，写入增量输出缓冲并异步发射 `chat.ptc_activity(console_chunk)` |
| `yield_control` | `() => Promise<void>` | 触发 `YieldControl` 事件，主动将当前已累积的增量输出与 `run_id` 交回给模型观察；当前 Isolate、V8 线程与进行中的并发子调用继续存活，不销毁 JS 执行状态 |
| `ToolCallError` | `class ToolCallError extends Error { readonly code: ToolCallErrorCode; readonly toolName: string; readonly retryable: boolean }` | 所有可恢复 Sub-call 失败（`deliver_tool_result` 中 `ok=false`）统一在 V8 侧还原为此错误子类并 reject 对应 Promise，脚本可 `try/catch` 精细分流 |

**`ToolCallErrorCode` 枚举**：`USER_REJECTED`（P2 用户拒绝单次审批）、`PERMISSION_DENIED`（策略/规则直接拒绝）、`APPROVAL_REQUIRED_UNSUPPORTED`（P0 阶段意外命中 `ASK` 的 fail-closed 兜底错误码）、`PLAN_MODE_BLOCKED`（P2 Plan 只读守卫拦截）、`TOOL_NOT_FOUND`（未注册、已被移除/失权或属被排除工具族）、`INVALID_ARGUMENTS`（参数非对象或校验失败）、`TOOL_EXECUTION_ERROR`（底层工具执行异常或返回超 `4 MB` 体积上限）、`TIMEOUT`（子调用或脚本超时）、`CANCELLED`（用户停止或脚本取消）。

#### 5.3.4 流式事件、审批扩展与门控错误码契约

**1. 新增事件 `chat.ptc_activity`（平行复用 `chat.subagent_activity` 管线）**：

| 字段 | 类型、必填与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- |
| `event_type` | `Literal["chat.ptc_activity"]`，必填 | 固定值 | 供 WebSocket 推送、`session_history.py` 落盘放行、`query_messages.py._NON_MESSAGES` 过滤 |
| `ptc_activity.run_id` | `string`，必填 | 同脚本全局唯一 | 前端按 `run_id` 将多次 `run_code`/`wait_code` 聚合为单张卡片 |
| `ptc_activity.parent_tool_call_id` | `string`，必填 | 对应外层 `run_code`/`wait_code` 的 `tool_call_id` | 用于锚定对话流中的卡片归属位置 |
| `ptc_activity.kind` | `"run_status" \| "subcall_start" \| "subcall_end" \| "console_chunk"`，必填 | 固定枚举 | 区分脚本状态切换、子调用起止与控制台增量块 |
| `ptc_activity.description` | `string`，可选 | `run_status` 时必填 | 卡片标题（取自 `run_code.description`） |
| `ptc_activity.status` | `string`，可选 | 见第 5.6 节状态机枚举 | `run_status` 或 `subcall_end` 时的最新状态 |
| `ptc_activity.sub_call_id` | `string`，可选 | `subcall_*` 必填，脚本内唯一（对应 `call_id`） | 配对同一次 Sub-call 的起止记录 |
| `ptc_activity.sub_call_index` | `integer`，可选 | 从 `1` 递增 | 展示“第 N 步”序号 |
| `ptc_activity.tool_name` | `string`，可选 | `subcall_*` 必填 | 被调用的子工具名 |
| `ptc_activity.arguments_summary` | `object \| string`，可选 | 单条 ≤ 2000 字符 | 脱敏/截断后的参数摘要 |
| `ptc_activity.result_summary` | `string`，可选 | 单条 ≤ 2000 字符（对齐 `SubagentToolActivityRail`） | 截断后的执行结果或错误摘要，防止 `history.jsonl` 膨胀 |
| `ptc_activity.duration_ms` | `integer`，可选 | `≥ 0` | 子调用或脚本累计执行耗时（不含审批等待时长或另附 `approval_wait_ms`） |
| `ptc_activity.chunk_text` | `string`，可选 | `console_chunk` 必填，单块 ≤ 2000 字符 | 控制台增量输出文本 |

**2. 权限审批事件 `metadata` 扩展字段（P2 复用现有权限审批卡）**：

当 Sub-call 在 P2 触发原地审批时，发出的交互审批载荷保持既有结构不变，仅在 `metadata` 中附加：

```json
{
  "ptc_context": {
    "run_id": "ptc_9a1b2c3d4e5f",
    "description": "扫描配置并汇总差异",
    "sub_call_id": "sub_003",
    "sub_call_index": 3,
    "tool_name": "bash",
    "in_place": true
  }
}
```

**3. 入口门控错误码**：

- `PTC_MODE_DISABLED`（HTTP `403` / WS `chat.error`）：PTC 开关关闭时，后端对任何 `ptc.*` 会话创建或消息发送返回此错误码，绝不静默降级为 `agent`。
- `PTC_REQUIRES_FULL_ACCESS`（HTTP `403` / WS `chat.error`，P0 阶段启用，P2 移除）：当前权限非 `full_access`（`permissions.enabled != false`）时，后端在 `session.create` 与 `chat.send` 拦截 `ptc.*` 请求并返回此错误码，绝不静默改写权限或降级模式。

#### 5.3.5 跨仓模式矩阵契约（AgentGateway + E2A + JiuwenSwarm）

| Canonical Mode | 合法别名 | `(manager_mode, sub_mode)` | `AgentManager` 缓存键 | 纳入集合 |
| --- | --- | --- | --- | --- |
| `ptc.work.normal` | `ptc`、`ptc.work` | `("ptc", "work")` | `ptc:work:<project_dir>` | `NEW_CANONICAL_MODES`、`SINGLE_AGENT_CANONICAL_MODES` |
| `ptc.work.plan` | — | `("ptc", "work.plan")` | `ptc:work:<project_dir>`（折叠） | 上述集合 + `PLAN_CANONICAL_MODES`（退出目标 `ptc.work.normal`） |
| `ptc.code.normal` | `ptc.code` | `("ptc", "code")` | `ptc:code:<project_dir>` | `NEW_CANONICAL_MODES`、`SINGLE_AGENT_CANONICAL_MODES`、`is_code_profile_mode` |
| `ptc.code.plan` | — | `("ptc", "code.plan")` | `ptc:code:<project_dir>`（折叠） | 上述集合 + `PLAN_CANONICAL_MODES`（退出目标 `ptc.code.normal`） |

- `WEB_COMPOSABLE_MODES` 与 `_WEB_MODE_TABLE` 新增 `("ptc", "work") -> ptc.work.normal`、`("ptc", "code") -> ptc.code.normal`。
- `ChannelMode`、`e2a.message.Mode`（及 `protocol_compat.py`）、`ModeSubcommand` 均同步增加上述 4 态；未知 `ptc.<invalid>` 对称拒绝，不静默回退 `agent`。
- `agentos_compat._mode()` 若需在旧协议保留 `"ptc"` 原样透传，需在 `SINGLE_AGENT_CANONICAL_MODES` 判断前优先透传 `"ptc"`。
- `CRON_JOB_MODES` 本期明确不纳入 `ptc.*`。

---

### 5.4 配置与能力控制

| 配置项 / 环境变量 | 类型与默认值 | 合法范围 | 优先级与生效时机 |
| --- | --- | --- | --- |
| `JIUWENSWARM_PTC_ENABLED` / `ptc.enabled` | `bool`，联调期默认 `false`（稳定后默认 `true`） | `true \| false` | 环境变量优先覆盖 `config.yaml`；通过既有配置查询接口下发 `ptc_enabled`（及 P0 阶段 `ptc_requires_full_access: true`）给前端 |
| `ptc.v8_hard_memory_limit_mb` | `int`，默认 `256` | `[64, 1024]` | 创建单次 `v8::OwnedIsolate` 的 JS 堆上限与 `BoundedArrayBufferAllocator` 配额上限 |
| `ptc.v8_oom_headroom_mb` | `int`，默认 `16` | `[4, 64]` | `add_near_heap_limit_callback` 触发时临时授予的安全逃生缓冲，确保 `terminate_execution()` 平稳退栈不触发主进程 `abort()` |
| `ptc.default_yield_time_ms` | `int`，默认 `30000` | `[1000, 120000]` | 外层工具未传 `yield_time_ms` 时的默认值 |
| `ptc.max_yield_time_ms` | `int`，默认 `120000` | `[5000, 300000]` | 夹紧模型传入的 `yield_time_ms` |
| `ptc.script_timeout_seconds` | `int`，默认 `600`（10 分钟） | `[30, 3600]` | 单次 `Script Run` 总执行上限（审批等待期间暂停计时） |
| `ptc.cancel_grace_period_ms` | `int`，默认 `500` | `[100, 5000]` | 调用 `IsolateHandle::terminate_execution()` 后等待 V8 线程退出 `join` 回收的宽限期 |
| `ptc.max_tool_result_bytes` | `int`，默认 `4194304`（4 MB） | `[262144, 16777216]` | 单条预注册 Python handler 返回值送入 V8 堆前的序列化体积上限，防止单次大结果撑爆 V8 堆 |
| `ptc.max_subcall_concurrency` | `int`，默认 `8` | `[1, 32]` | 单次 `Script Run` 内并发 Sub-call 信号量上限 |
| `ptc.approval_max_wait_seconds` | `int`，默认 `1800`（30 分钟，P2） | `[60, 7200]` | 原地审批单次等待最大存活兜底，防客户端失联泄漏 |
| `ptc.max_output_bytes` | `int`，默认 `24576`（24 KB） | `[4096, 131072]` | 单次返回给模型的合并输出预算，超限落盘 |

---

### 5.5 数据模型与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 会话模式元数据 | `mode`（三段 canonical）与 `work_mode`，按 `session_id` 隔离 | `<root>/profile/agent/sessions/<session_id>/metadata.json` 与 `<root>/profile/runtime_state/<session_id>.yaml` | 会话创建时锁定写入（Plan 开关仅更新 state 段）；关闭 PTC 开关时不篡改 |
| 活跃 `ScriptRunHandler` 与进程内 `NativeV8Session` | 当前运行态、增量缓冲、可暂停计时器、主进程驱动协程与单次独占无 GIL V8 线程/`OwnedIsolate`，按 `session_id` 隔离（≤1） | `AgentServer` 主进程内存（`PTCScriptRunManager` 持有单例 `InProcessV8Runtime` 与活跃 Handler） | `run_code` 创建；完成/失败/OOM/超时/取消/轮次结束在 `finally` 中 `terminate` + `close()` 释放 Isolate、回收线程并清空所有 Python 回调引用 |
| 挂起原地审批映射（P2） | `(session_id, request_id) -> (Future, event_payload)` | `AgentServer` 主进程内存（`PermissionFutureHolder`） | 命中 ASK 登记，用户回复/取消/超 30 分钟删除；通过 `pending_interactions` 投影供页面刷新读取 |
| 模型可见工具历史 | 外层 `run_code`/`wait_code` 的 `chat.tool_call` 与 `chat.tool_result` | `<root>/profile/agent/sessions/<session_id>/history.jsonl` | 走既有流式持久化与冷恢复管线，纳入 LLM 上下文与 compaction |
| 内层活动回放历史 | `chat.ptc_activity`（状态、Sub-call 摘要、控制台块） | `<root>/profile/agent/sessions/<session_id>/history.jsonl` | 随运行流式写入，供前端刷新回放；列入 `_NON_MESSAGES`，绝不进 LLM |
| 超限脚本完整输出 | 超过 `24 KB` 的完整输出文本 | `<root>/profile/agent/sessions/<session_id>/ptc_outputs/<run_id>.log` | 超限时由 `PTCActivityTransformer` 写入，随会话归档/删除一并清理 |
| 观测链路数据 | `ptc.script_run`（含 `v8_init_ms`、峰值堆内存与 OOM 标记）/ `ptc.approval_wait` / Sub-call Span 与 Span Link | `<root>/.trace/sessions/<session_hash>.db`（既有 SQLite） | 走既有 OTel Exporter 自动落盘，零 Schema 变更 |

---

### 5.6 状态机与生命周期

#### 5.6.1 `Script Run` 状态机

```mermaid
stateDiagram-v2
    [*] --> INITIALIZING : "run_code invoked"
    INITIALIZING --> RUNNING : "lazy init V8 -> register async handlers -> start coroutine & V8 thread"
    INITIALIZING --> FAILED : "native ext missing / syntax error"

    RUNNING --> WAITING_APPROVAL : "P2: sub-call hits ASK (pause timers, V8 thread waits mpsc)"
    WAITING_APPROVAL --> RUNNING : "all pending approvals resolved (resume timers)"
    WAITING_APPROVAL --> CANCELLED : "user stop / turn end / approval wait > 30m"

    RUNNING --> YIELDED : "yield_time_ms expired or YieldControl event"
    YIELDED --> RUNNING : "wait_code(run_id, terminate=false)"
    YIELDED --> COMPLETED : "SessionDone(ok=true) arrives while yielded"
    YIELDED --> FAILED : "SessionDone(ok=false) or near_heap_limit OOM while yielded"
    YIELDED --> TIMED_OUT : "10m total budget exhausted while yielded"
    YIELDED --> CANCELLED : "wait_code(terminate=true) / user stop / turn end"

    RUNNING --> COMPLETED : "SessionDone(ok=true)"
    RUNNING --> FAILED : "SessionDone(ok=false) / near_heap_limit OOM / DeadlockError"
    RUNNING --> TIMED_OUT : "10m total execution budget exhausted"
    RUNNING --> CANCELLED : "user stop / turn end"

    COMPLETED --> [*] : "finally: close() -> drop OwnedIsolate & join V8 thread"
    FAILED --> [*] : "finally: cancel subcall tasks, close() -> drop Isolate & join thread"
    TIMED_OUT --> [*] : "finally: IsolateHandle::terminate_execution() -> cancel tasks -> close()"
    CANCELLED --> [*] : "finally: IsolateHandle::terminate_execution() -> cancel tasks -> close()"
```

| 当前状态 | 输入 / 条件与转移主体 | 下一状态 | 写入 / 事件顺序 | 非法或重复操作 |
| --- | --- | --- | --- | --- |
| `INITIALIZING` | 单例 `InProcessV8Runtime` 懒加载扩展并创建 `InProcessV8Session`，预注册异步 handler 后启动协程与 V8 线程 | `RUNNING` | 记录 `ptc.v8_init_ms` → 发射 `ptc_activity(run_status=running)` | 同会话并发第二条 `run_code` 直接拒绝 `ACTIVE_RUN_EXISTS` |
| `RUNNING` | （P2）任一 Sub-call 触发主进程原地审批（`PermissionFutureHolder`） | `WAITING_APPROVAL` | `timer.pause()` → 开 `ptc.approval_wait` Span → 发审批事件 → 发 `ptc_activity(run_status=waiting_approval)`（V8 线程 0% CPU 等待 `HostCommand::ToolResult`） | 并发第二笔审批进入会话审批锁排队，保持 `WAITING_APPROVAL` |
| `WAITING_APPROVAL` | （P2）最后一个待审批项被批准或拒绝 | `RUNNING` | 关 `ptc.approval_wait` Span → `timer.resume()` → 发 `ptc_activity(run_status=running)` | 重复提交已处理的 `request_id` 幂等忽略 |
| `RUNNING` | `yield_time_ms` 到期或收到 `YieldControl` 事件 | `YIELDED` | 切片读取增量缓冲 → 返回 `Running` 给模型（主进程驱动协程、V8 线程与在途 Sub-call 协程继续运行） | 在 `WAITING_APPROVAL` 期间不因 `yield_time_ms` 到期切出 |
| `YIELDED` | 模型调 `wait_code(run_id, terminate=false)` | `RUNNING`（若尚未终结）或立即返回终态结果 | 若脚本在 `YIELDED` 间隙已完成/失败，直接返回终态与剩余增量输出并回收 Isolate 与 Handler | 非法/已清理 `run_id` 返回 `RUN_NOT_FOUND` |
| 任意非终态 | 10 分钟总执行预算耗尽 / 用户停止 / `terminate=true` / 轮次结束 | `TIMED_OUT` 或 `CANCELLED` | 调 `IsolateHandle::terminate_execution()` + 发 `HostCommand::Cancel` → 取消所有在途 `subcall_tasks` 与 shell 子进程树 → 撤销挂起审批（P2）→ `close()` 回收 V8 线程与 Isolate → 发终态 `ptc_activity` | 终态后重复取消幂等无操作 |

#### 5.6.2 `Sub-call` 状态机

`QUEUED`（主进程等待并发信号量）→ `CHECKING`（进入 `tool.call` 与权限/Plan Rail 评估）→ `WAITING_APPROVAL`（P2 命中 ASK 排队并挂起主进程 `Future`）→ `EXECUTING`（底层工具执行）→ 终态之一：`SUCCEEDED` | `REJECTED`（策略拒绝、P0 意外 `ASK` fail-closed 或 P2 用户拒绝）| `FAILED`（工具执行异常或超 `4 MB` 体积上限）| `ABORTED`（脚本取消/超时/OOM 级联中止）。

---

### 5.7 正常执行流程

#### 场景 A：短脚本一次返回 & 长脚本 `yield_control()` + `wait_code` 续等/早停

1. 模型在 `PTCRail` 裁剪后的工具面中调用 `run_code(code, description, yield_time_ms=30000)`。
2. `PTCScriptRunManager.start_run` 校验会话无活跃脚本，创建 `ScriptRunHandler`、`PTCSubCallBridge` 与 `ptc.script_run` OTel Span，向单例 `InProcessV8Runtime` 申请新 `InProcessV8Session`，预先将 `PTCSubCallBridge.invoke_tool` 注册为异步 handler，并在主进程 `asyncio` 事件循环启动驱动协程与单次独占无 GIL V8 线程。
3. **短脚本路径**：脚本内 `await tools.<name>(args)` 经 `rusty_v8` 回调唤醒主事件循环并发调用预注册 Python 异步 handler，结果经 `deliver_tool_result` 内存通道回填 `PromiseResolver` 续跑直至顶层 `Promise` 完成；`start_run` 立即唤醒，排空增量输出缓冲，在 `finally` 中调用 `close()` 释放 `OwnedIsolate`、回收 V8 线程并移除活跃 `ScriptRunHandler`，1 次返回 `Completed` 结果。
4. **长脚本 / 主动让出路径**：脚本执行完阶段任务后 `console.log(progress)`（触发 `ConsoleOutput`）并 `await yield_control()`（触发 `YieldControl`，或主进程 `yield_time_ms` 到期）；`start_run` 切出增量缓冲，返回 `Running (run_id=...)` 给模型，主进程内该脚本的驱动协程、V8 线程与并发 Sub-call Task 继续在后台推进。
5. 模型观察阶段输出后：
   - 需继续等待：调 `wait_code(run_id)`，新 Span 通过 Span Link 关联原 `ptc.script_run`，续等下一时间片或直至终结；
   - 已得答案或发现跑偏：调 `wait_code(run_id, terminate=true)`，主协程立刻调用 `IsolateHandle::terminate_execution()` 并取消在途任务、回收 Isolate 与线程，返回中止前增量输出。

#### 场景 B：进程内 `Promise.all` 并发调用预注册 Python 异步 Handler 与原地审批（P2）时序图

```mermaid
sequenceDiagram
    autonumber
    participant Model as "LLM"
    participant Host as "InProcessV8Session / PTCSubCallBridge (主进程 asyncio)"
    participant V8 as "NativeV8Session (进程内 rusty_v8 无 GIL 线程)"
    participant Core as "AgentCore (tool.call / Permission Rails)"
    participant Holder as "PermissionFutureHolder (P2)"
    participant UI as "Web / Desktop UI"

    Model->>Host: run_code(code, description)
    Host->>V8: 预注册异步 Handler & 启动单次 Isolate 线程
    Note over V8: Promise.all([tools.bash(A), tools.bash(B)]) 经 Rust 回调登记 PromiseResolver #1, #2
    V8->>Host: call_soon_threadsafe: ToolInvoke(call_id=1, bash A) & ToolInvoke(call_id=2, bash B)
    par "主进程 asyncio 并发 Task（受信号量 8 控制）"
        Host->>Core: await registered_handler(bash A) -> tool.call -> tool.check
        Core-->>Holder: ASK -> request_permission_confirmation(A)
    and
        Host->>Core: await registered_handler(bash B) -> tool.call -> tool.check
        Core-->>Holder: ASK -> request_permission_confirmation(B)
    end
    Note over Holder,Host: 会话级审批锁串行化 A、B；A 获锁并暂停脚本超时计时
    Holder->>UI: 推送审批卡 A (metadata.ptc_context) & 登记 pending_interactions
    Note over V8: V8 线程不持 GIL、0% CPU 阻塞等待 mpsc，PromiseResolver #1/#2 保持 pending
    UI-->>Holder: 用户点击「本会话允许」
    Holder-->>Core: PermissionConfirmResponse(approved=true, auto_confirm=true)
    Note over Holder,Core: 释放锁；B 获锁前重检策略，命中「本会话允许」直接放行，不弹第二张卡
    Core->>Host: 执行 bash A 与 bash B 返回结果
    Host-->>V8: deliver_tool_result(call_id=1, ok) & deliver_tool_result(call_id=2, ok)（内存 mpsc）
    Note over V8: 按 call_id 取出 resolver 执行 resolve 并 perform_microtask_checkpoint() 续跑
    V8-->>Host: call_soon_threadsafe: SessionDone(ok=true, return_value, peak_bytes)
    Host->>V8: finally: close() -> drop OwnedIsolate & join V8 线程
    Host-->>Model: Completed + 增量输出 + return
```

---

### 5.8 异常、中断与重试处理

- **提交前失败（无副作用，不初始化 V8 / 不创建 Isolate）**：
  - PTC 开关关闭 → 返回 `PTC_MODE_DISABLED`；
  - P0 阶段非 `full_access` 权限档位 → 返回 `PTC_REQUIRES_FULL_ACCESS`；
  - 同会话已有活跃 `Script Run` 再调 `run_code` → 返回 `ACTIVE_RUN_EXISTS`（不打断原脚本）；
  - `wait_code` 传入未知/越权 `run_id` → 返回 `RUN_NOT_FOUND`；
  - 当前环境缺失 `jiuwenswarm_ptc_v8` 原生扩展（如 `harmony` 精简包）→ 返回明确 `PTC_NATIVE_RUNTIME_UNAVAILABLE` 环境不支持错误。
- **JS 语法/运行时错误与部分步骤失败（非幂等副作用不回滚）**：
  - JS 语法错误（如模型误写 TS 类型注解）或未捕获运行时异常 → V8 线程投递 `SessionDone(ok=false)` 后释放 Isolate 退出，主协程返回 `Failed` 与 V8 精确行号/错误信息供模型修正重试。
  - 某次 Sub-call 报错、P0 意外命中 `ASK`（`APPROVAL_REQUIRED_UNSUPPORTED`）、P2 用户拒绝审批（`USER_REJECTED`）或单条结果超 `4 MB` 体积上限 → 主协程调用 `deliver_tool_result(call_id, ok=False, error=...)`，V8 侧仅 reject 对应 JS `Promise` 为 `ToolCallError`；脚本可 `try/catch` 降级处理；未捕获则脚本自然终止返回 `Failed`。
  - **副作用声明**：此前已成功完成的写文件、执行命令等操作**不自动回滚**，前端卡片与外层结果均完整保留已完成步骤记录。
- **V8 内存超限（`near_heap_limit` 软中止）、`ArrayBuffer` 越界与悬空 Promise 死锁**：
  - **JS 堆逼近 `256 MB` 上限**：`add_near_heap_limit_callback` 立即置位 `oom_terminated = true`、调用 `isolate_handle.terminate_execution()` 并授 `+16 MB`（`ptc.v8_oom_headroom_mb`）逃生缓冲，避免触发 `V8::FatalProcessOutOfMemory` 杀掉主进程。V8 安全退栈后上报 `MemoryLimitError`，主协程将本次 `Script Run` 置为 `FAILED`，取消在途 `subcall_tasks` 与 shell 子进程树，保留此前已完成 Sub-call 记录，立刻 `drop(OwnedIsolate)` 释放内存；**`agent_server` 主进程与同进程其他在线会话 100% 存活**。
  - **堆外 `ArrayBuffer`/`TypedArray` 超限**：`BoundedArrayBufferAllocator` 返回 `null`，JS 抛出可捕获的 `RangeError`，不会绕过 JS 堆上限撑爆进程内存。
  - **悬空未决 Promise 死锁**：当顶层 Promise 仍为 `Pending` 且 `BridgeState.resolvers` 与 `outgoing` 均为空时，V8 线程主动上报 `DeadlockError` 退出，避免线程永久泄漏。
  - **极端不可拦截原生异常残余边界**：若极端单个同步分配瞬间越过逃生缓冲触发 V8 内部断言，存在主进程异常退出残余风险（详见第 9.1 节风险评估与经 `PTCScriptRuntime` 切回顾档子进程方案的应对路径）。
- **超时与用户取消**：
  - `yield_time_ms` 到期不是错误，仅返回 `Running` + 增量输出，主进程驱动协程与 V8 线程保持存活；
  - 10 分钟总执行预算到期（P2 已扣减审批等待时间）、用户点停止、`wait_code(terminate=true)` 或当前 ReAct 轮次结束：
    1. 主协程立即调用 `NativeV8Session.terminate(reason)`：Rust 侧直调线程安全的 **`v8::IsolateHandle::terminate_execution()`**（即使 JS 正陷入 `while(true){}` 死循环也能在毫秒级立即中断）并经 `mpsc` 发送 `HostCommand::Cancel` 唤醒阻塞等待中的 V8 线程；
    2. 并行级联取消主进程侧所有在途 `subcall_tasks`、撤销挂起审批（P2）并清理 `bash` 派生的 shell 子进程树（`kill_shell_processes_for_session_tree`）；
    3. 在 `finally` 中调用 `close()`（经 `asyncio.to_thread` 非阻塞等待最多 `500 ms` `join` V8 线程退出），确保 `OwnedIsolate` 与所有 `Py<PyAny>` 回调引用 100% 释放。
  - （P2）审批等待超过 30 分钟兜底上限：主动撤销挂起审批卡，按上述取消路径终止脚本并回收 Isolate。

---

### 5.9 并发与一致性

- **会话级脚本互斥**：`PTCScriptRunManager` 以 `session_id` 为隔离键，用每会话 `asyncio.Lock` 保护 `start_run` / `wait_run` / `cleanup_session` 状态转换，保证单会话活跃 `Script Run` 与活跃 `v8::OwnedIsolate` 严格 ≤ 1，且 `wait_code` 与 `cleanup_session` 竞态时不发生重复回收。
- **进程内 GIL 零死锁与跨线程并发一致性**：
  - V8 专属线程在执行 JS、运行 `perform_microtask_checkpoint()` 与等待 `rx.recv()` 时**完全释放 GIL**；仅在批量排空 `outgoing` 与上报 `SessionDone` 时短暂附着 GIL 调用线程安全的 `loop.call_soon_threadsafe(...)`。
  - Python 侧 `deliver_tool_result` 与 `terminate` 均为非阻塞内存操作，在 V8 终结后到达的迟到 `deliver_tool_result`（因取消竞态产生）被 `mpsc` / `resolvers` 安全忽略，绝不抛异常或导致悬垂指针。
  - 多个独立会话同时运行 PTC 脚本时，各自拥有完全独立的 `v8::OwnedIsolate`、独占 V8 线程与独立 `PTCSubCallBridge`，互不共享 V8 堆与 `resolvers`，且所有 V8 线程均不持 GIL，可真正利用多核并行执行 JS 计算而不阻塞 Python `asyncio` 主事件循环。
- **脚本内并发与审批重检**：
  - `PTCSubCallBridge` 维护 `asyncio.Semaphore(max_concurrency=8)` 限制主进程同时在途的 Sub-call 数量，避免 `Promise.all` 瞬间压垮 I/O 或文件句柄。
  - （P2）多个并发 Sub-call 同时命中 `ASK` 时，全部排队竞争**会话级审批 `asyncio.Lock`**。拿到锁后、弹出 UI 前必须先重检权限策略（支持「本会话允许」即时复用放行不连弹）。
- **计时器并发暂停引用计数**：使用 `pause_count: int` 管理 `PausableDeadlineTimer`：`0 -> 1` 冻结倒计时，`1 -> 0` 恢复。

---

### 5.10 持久化与恢复

1. **页面刷新 / WebSocket 断连重连（`agent_server` 未重启）**：
   - 前端重连后拉取历史事件流（含已落盘的 `chat.ptc_activity`）重建 PTC 卡片。
   - （P2）前端同时调用既有 `pending_interactions(session_id)` 接口，由 `interface_deep.py` / `runtime/service.py` 合并 `PermissionFutureHolder.pending_events(session_id)` 返回带 `metadata.ptc_context` 来源标签的审批卡；用户点击确认后命中 `PermissionFutureHolder.resolve` 唤醒主进程 `Future` 并经 `deliver_tool_result` 唤醒存活中的 V8 线程，脚本无缝续跑。
2. **`agent_server` 进程重启（内存态与 Isolate 均已销毁）**：
   - 主进程退出时内存中所有 `v8::OwnedIsolate`、V8 线程与挂起审批映射彻底清空；
   - 前端在 `historyRestore.ts` 加载历史 `chat.ptc_activity` 时，若发现某个 `run_id` 只有非终态记录且无活跃后台任务，自动将其渲染终态标为「已中断（服务重启）」，不再展示可点击的失效审批卡，也**绝不自动重跑脚本**。
3. **会话冷恢复（`warmup_session_context`）与上下文压缩（Compaction）**：
   - `chat.ptc_activity` 写入 `history.jsonl` 时在 `session_history.py` 放行空 `content` 壳检查（参照 `chat.subagent_activity` L505）；
   - 同时加入 `query_messages.py._NON_MESSAGES` 并在 `warmup_session_context` 过滤跳过；
   - 因此 LLM 历史中只存在合法成对的外层 `run_code`/`wait_code` 的 `chat.tool_call` 与 `chat.tool_result`，上下文压缩与跨重启对话零额外复杂度。

---

### 5.11 按需专项设计

#### 5.11.1 提示词、脚本原语、`run_code` 工具描述与工具分级暴露设计

本节基于三仓最新源码真源（AgentCore `openjiuwen/harness/deep_agent.py:235-271` `_DEFAULT_DIRECT_TOOL_NAMES`、JiuwenSwarm `priority_registry.py`、`code_prompt_builder.py`、`multimodal_config.py:14-24` `MULTIMODAL_TOOL_NAMES`、`tool_capabilities.py:89-97`、`tool_retrieval_toolkits.py:60-266` `_TOOL_CATEGORIES` 与 `tool_retrieval_prompt_rail.py`）细化 PTC 模式的全部提示词与工具暴露边界。

##### 1. 底座提示词协同与防冲突策略

- **Section 槽位与语言策略**：
  - `Work` 模式：在 `jiuwenswarm/agents/harness/common/prompt/priority_registry.py` 的 `SystemPromptPriority` 中新增固定槽位 **`PTC_PROGRAMMATIC_TOOLS = 74`**（紧邻 `TOOL_NAVIGATION = 72` 与 `PROGRESSIVE_TOOL_RULES = 75`），由 `PTCRail` 注入 `name="ptc_programmatic_tools"` 的 `PromptSection`；语言按 `_resolve_runtime_language()` 渲染 `cn` 或 `en`。
  - `Code` 模式：沿用 `code_prompt_builder.py` 全英文约束，以 priority `74`（位于 `SESSION_GUIDANCE = 55` 之后、`agent_md_prompt_rail = 90` 之前）注入英文 `PromptSection`。
- **消除与底座渐进式披露 Rail 的冲突**：
  - 非 PTC 模式下，`ProgressiveToolRail`（AgentCore）与 `ToolRetrievalPromptRail`（JiuwenSwarm）会注册外层 `tool_search`/`tool_call` 元工具并写入 `progressive_tool_rules` / `tool_retrieval` 提示词。
  - 在 PTC 模式下，`PTCRail` 在 `init()` / `before_model_call()` 中**接管工具披露面**：① 从 `system_prompt_builder` 移除冲突的 `progressive_tool_rules` 与 `tool_retrieval` 区块，统一由 `ptc_programmatic_tools` 承接；② 将 `tool_search` 与 `tool_call` 从顶层 `inputs.tools` 移出，收归到 `run_code` 的 `tools.tool_search` / `tools.tool_call` 命名空间中（避免模型绕过 `run_code` 在外层零散调用延迟工具）；③ 复用 `ToolRetrievalPromptRail` / `ProgressiveToolRail` 的**首轮目录冻结（首次 `before_model_call` 冻结静态前缀保 KV Cache）+ `PromptAttachmentManager` 增量漂移通知**（`ptc_deferred_tools` delta/snapshot attachment）感知会话中动态增删的 MCP / 插件工具。
  - 对于 `code_prompt_builder.py` 的 `USING_YOUR_TOOLS`（如专用文件工具优于 `bash`、统一 `todo_write` 规划规则），在 `ptc_programmatic_tools` 中明确声明：**这些工具使用偏好在脚本内 `tools.*` 中同样适用，只是调用载体改为 `run_code` 脚本**。

##### 2. 外层平级可见工具清单、高频 `DIRECT` 基线锁定（11 个工具）与工具四分法暴露矩阵

**（1）外层模型直调工具（与 `run_code`、`wait_code` 平级，保持对模型可见）**：

除 PTC 双入口（`run_code`、`wait_code`）、客户端工具（`ClientTool`）、P2 暂挂的 Plan 模式切换工具及多模态工具族外，以下两类核心工具在 PTC 模式下**显式保持在顶层 `inputs.tools` 对模型直调可见**（按当前会话 `AbilityManager` 实际已注册工具求交集暴露，且不进入脚本 `tools.*` / `ALL_TOOLS` / TS 声明）：

| 类别 | 保持外层平级可见的工具 | 数量 | 说明 |
| --- | --- | --- | --- |
| **用户交互与交付** | `ask_user`、`send_file_to_user` | 2 | 直接面向用户提问/确认或向用户端投递生成文件与报告，属于对话交互与交付边界，与 `run_code`/`wait_code` 平级直调（若某渠道未注册 `send_file_to_user` 则按交集自然省略） |
| **子代理与委派** | `task_tool`、`subagent_wait`、`subagent_spawn`、`subagent_send_input`、`subagent_list`、`subagent_close`、`subagent_resume` | 7 | 多代理委派与子会话控制工具族，维持外层模型直接编排（代码侧 `tool_capabilities.py` 中遗留或扩展的 `spawn_sub_agent`、`session_new`、`session_cancel` 如已注册亦按同口径归入 A 类外层） |

**（2）内嵌于 `run_code.description` 的高频 `DIRECT` 基线锁定（7 类共 11 个工具）**：

为避免 `run_code.description` 随底座与插件工具增长而膨胀，PTC 模式**将内嵌于 `run_code.description` 的高频 `DIRECT` 工具精确收敛为下表 7 类共 11 个工具**（`PTC_HIGH_FREQ_DIRECT_TOOLS`），运行期由 `PTCRail` 与当前会话 `AbilityManager` 实际已注册的 `ToolCard` 求交集后同源生成 TS 签名（未在当前会话注册的工具不生成签名，保证声明与运行时 100% 一致）：

| 类别 | 工具名 | 数量 | 实际代码真源（三仓最新同步） |
| --- | --- | --- | --- |
| **命令执行** | `bash` | 1 | `openjiuwen/harness/prompts/tools/bash.py`（`BashMetadataProvider`） |
| **待办管理** | `todo_write` | 1 | `openjiuwen/harness/prompts/tools/todo.py`（`TodoWriteMetadataProvider`） |
| **网页抓取** | `fetch_webpage` | 1 | `openjiuwen/harness/prompts/tools/web_tools.py`（`FetchWebpageMetadataProvider`） |
| **文件读写** | `read_file`、`write_file`、`edit_file` | 3 | `openjiuwen/harness/prompts/tools/filesystem.py`（`ReadFile`/`WriteFile`/`EditFileMetadataProvider`） |
| **文件搜索** | `grep`、`glob` | 2 | `openjiuwen/harness/prompts/tools/filesystem.py`（`Grep`/`GlobMetadataProvider`） |
| **技能** | `skill_tool` | 1 | `openjiuwen/harness/prompts/tools/skill_tool.py`（`SkillToolMetadataProvider`） |
| **工具发现与调用** | `tool_search`、`tool_call` | 2 | 默认 `progressive_tool_optimize=false`：`openjiuwen/harness/prompts/tools/{tool_search,tool_call}.py`；<br>优化 `progressive_tool_optimize=true`：`jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py` + `openjiuwen/harness/prompts/tools/tool_call.py` |

**（3）工具四分法暴露矩阵**：

基于上述外层直调清单、11 工具高频基线与运行时 `AbilityManager` 实时注册表，全部会话工具按以下四类精确分流：

| 分类 | 归属位置 | 精确判定规则（基于最新三仓真源） | 当前 Work / Code 实际工具示例 |
| --- | --- | --- | --- |
| **A. 外层模型直调工具** | 顶层 `inputs.tools`（与 `run_code`、`wait_code` 平级对模型可见；**不进入**脚本 `tools.*`、`ALL_TOOLS` 与 TS 声明，且严禁经 `tools.tool_call` 绕过调用） | ① PTC 双入口：`run_code`、`wait_code`；<br>② **用户交互与交付**：`ask_user`、`send_file_to_user`、所有 `ClientTool`（以及 P2 暂挂的 `enter_plan_mode`、`exit_plan_mode`、`switch_mode`）；<br>③ **子代理与委派**：`task_tool`、`subagent_wait`、`subagent_spawn`、`subagent_send_input`、`subagent_list`、`subagent_close`、`subagent_resume`（及兼容 `tool_capabilities.py:89-97` 中的 `spawn_sub_agent`、`session_new`、`session_cancel`）；<br>④ **多模态工具族**（`multimodal_config.py:14-24` `MULTIMODAL_TOOL_NAMES` ∪ `{"image_reading"}`）：`image_ocr`、`visual_question_answering`、`image_reading`、`audio_transcription`、`audio_question_answering`、`audio_metadata`、`video_understanding`、`generate_image`、`generate_visual`、`generate_video`、`check_video_status`。<br>*(注：若上述 A 类工具在底层某些配置下默认标为 `exposure=DEFERRED`，在 PTC 模式下由 `PTCRail` 确保其在顶层 `inputs.tools` 保持可见，避免因外层隐藏 `tool_call` 而不可达。)* | `run_code`, `wait_code`, `ask_user`, `send_file_to_user`, `task_tool`, `subagent_wait`, `subagent_spawn`, `subagent_send_input`, `subagent_list`, `subagent_close`, `subagent_resume`, `visual_question_answering`, `generate_image` 等 |
| **B. 脚本内完整暴露 TS 签名的高频 `DIRECT` 工具（锁定 11 个）** | **内嵌于 `run_code.description`**（渲染完整 `declare namespace tools` 精简 TS 签名，模型选中 `run_code` 时一并看到常用函数与参数），脚本内开箱即 `await tools.<name>(args)` | 取 **`PTC_HIGH_FREQ_DIRECT_TOOLS`（上述 7 类 11 个）与当前会话 `AbilityManager` 实际已注册工具的交集**。首次 `before_model_call` 从真实 `ToolCard.input_params` 确定性生成并冻结到 `run_code.description`，稳住 Tool Definitions 前缀 KV Cache（整段 11 工具 TS 签名约 650–800 tokens，体积严格受控）。 | `bash`, `todo_write`, `fetch_webpage`, `read_file`, `write_file`, `edit_file`, `grep`, `glob`, `skill_tool`, `tool_search`, `tool_call` |
| **C. 脚本内按需经 `ALL_TOOLS` + `tools.tool_search` 发现、经 `tools.tool_call` 执行的长尾工具** | 不平铺进 `run_code.description`；在 `PTCPromptSection` 末尾渲染精简分类目录摘要，并注入脚本全局 `ALL_TOOLS`；脚本内调用 `tools.tool_search` 查 schema 后经 `await tools.tool_call({ name, args })`（亦兼容 `await tools[name](args)`）在同一脚本内执行 | 取当前会话 `AbilityManager` 已注册的**全部非 A、非 B 类工具**——涵盖：① 底座原本 `ToolExposure.DEFERRED` 工具；② 底座标为 `DIRECT` 但不在 A 类外层与 11 个高频基线内的工具（如记忆、联网搜索、技能检索扩展等）；③ 会话运行期动态增删的 MCP Connector 与插件工具（通过 `PromptAttachmentManager` 增量 attachment 通知）。 | - 原非 11 高频工具：`memory_search`, `memory_get`, `write_memory`, `edit_memory`, `read_memory`, `ltm_search`, `ltm_search_summary`, `free_search`, `paid_search`, `skill_branch_explore`, `skill_index_build`<br>- 办公文档与压缩包：`read_pdf`, `read_docx`, `read_spreadsheet`, `read_pptx`, `inspect_archive`, `extract_archive`<br>- 代码智能与工作树：`lsp`, `enter_worktree`, `exit_worktree`, `coding_memory_read/write/edit`<br>- 目录与终端补充：`list_files`, `powershell`<br>- 调度与跨会话：`cron_*`, `heartbeat_*`, `session_list/read/send_message/...`, `get_current_goal`, `submit_goal_report`, `user_todos`<br>- 技能生态与外部代理：`search_skill`, `install_skill`, `uninstall_skill`, `*_skill_experiences`, `acp_chat`<br>- 全部动态 MCP Connector 工具（如 `mcp__*`） |
| **D. 仅外层屏蔽、收归脚本内的元工具** | 从顶层 `inputs.tools` 移出，收归到 B 类脚本命名空间 `tools.tool_search` / `tools.tool_call` | 防止模型绕过 `run_code` 在外层零散调用延迟工具；同时在脚本内完整保留成熟的 `tool_search` → `tool_call` 发现与授权执行链路。 | 顶层隐藏：`tool_search`, `tool_call`（均仅在 `run_code` 脚本内通过 `tools.*` 暴露） |

- **源码级关键衔接约束（针对 C 类中原本 `exposure=DIRECT` 的非 11 工具）**：
  - 经核对最新代码，`ToolRetrievalPromptRail._call_deferred_tool`（`tool_retrieval_prompt_rail.py:312-318`）与 `ProgressiveToolRail` 默认仅对 `card.exposure == ToolExposure.DEFERRED` 的工具建索引并放行 `tool_call`。
  - 因此在 PTC 专属适配器实例（`ptc:work:*` / `ptc:code:*`，与非 PTC 实例完全隔离）中，`PTCRail` 在冻结注册表快照前需将 **C 类中原本标为 `DIRECT` 的非 A/非 11 工具（如 `memory_*`、`free_search`、`paid_search`、`skill_branch_explore` 等）统一纳入 PTC 延迟工具池**（在 PTC 专属实例上将其 `exposure` 归一化为 `DEFERRED` 或由 `PTCSubCallBridge` 统一代理 C 类检索与执行），确保它们既能被 `ALL_TOOLS` / `tools.tool_search` 搜到，也能被 `tools.tool_call({ name, args })` 合法执行。
  - **防越权铁律**：`PTCSubCallBridge` 对 `tools.tool_call({ name, args })` 的目标 `name` 执行与 `tools.<name>` 完全相同的准入守卫——**凡属于 A 类外层工具（`run_code`、`wait_code`、`ask_user`、`send_file_to_user`、`ClientTool`、子代理与委派、多模态工具族）一律拒绝并返回 `ToolCallError(code="TOOL_NOT_FOUND")`**，且透传至主进程真实工具执行与权限检查（P0 `full_access` + 意外 `ASK` fail-closed；P2 原地审批）并按真实目标工具名记录 `chat.ptc_activity`。

##### 3. 脚本支持的完整原语清单（Primitives Reference）

进程内独占 V8 Isolate 仅开放标准 ECMAScript（ES2024+）纯语言内建对象与下表宿主原语，显式禁用所有 Node.js / 浏览器宿主 I/O：

| 类别 | 原语 / 全局符号 | 精确签名与行为语义 |
| --- | --- | --- |
| **高频工具直调** | `tools.<name>(args)` / `tools["<name>"](args)` | 异步调用当前会话已预注册的脚本内工具（11 个高频 `DIRECT` 工具开箱直调，亦兼容已注册 C 类工具），参数为普通 JS 对象（不可把对象参数二次 `JSON.stringify` 成字符串），返回 `Promise<any>`（结构化 dict/list 还原为 JS 对象/数组，文本返回 `string`）。支持 `Promise.all` / `Promise.allSettled` 并发（主进程并发信号量上限 `8`）。 |
| **目录快照** | `ALL_TOOLS` | 只读数组 `ReadonlyArray<{ name: string; category: string; description: string }>`，反映当前会话全部可在脚本内调用的工具（已剔除 A 类外层工具）。 |
| **按需发现** | `tools.tool_search(args)` | 与当前会话 `AbilityManager` 注册的 `tool_search` `ToolCard` 同源：`progressive_tool_optimize=false`（默认）为 `{ query, limit? }` BM25 检索并返回名称与完整 Schema；`progressive_tool_optimize=true` 为 `{ operation: "list" \| "get_schema", category?, keyword?, tool? }` 分类列举与精确取 Schema。 |
| **延迟工具调用** | `tools.tool_call(args)` | `Promise<any>`：`{ name: string, args: Record<string, any> }`，用 `tools.tool_search` 返回的准确工具名与符合 Schema 的参数（无参传 `{}`）在**同一脚本内**执行长尾/动态工具；严禁调用 A 类外层工具。 |
| **增量日志** | `console.log / warn / error(...args)` | 将参数格式化追加到增量输出缓冲（经 `ConsoleOutput` 事件流式推送前端与主进程），仅输出自上次交回以来的增量。 |
| **主动检查点** | `await yield_control()` | `Promise<void>`：主动触发 `YieldControl`，立即将当前已累积 `console.*` 增量输出与 `run_id` 交回给模型观察；主进程内该脚本的驱动协程、V8 Isolate 与在途并发任务继续存活，不销毁 JS 内存状态。 |
| **最终返回** | `return <value>` | 脚本作为异步 IIFE 函数体执行，支持顶层 `await` 与顶层 `return`；返回值经 JSON 序列化（字符串直接透传）作为外层 `--- Return Value ---` 区块返回模型。 |
| **结构化异常** | `ToolCallError` | `class ToolCallError extends Error { code: ToolCallErrorCode; toolName: string; retryable: boolean }`；所有可恢复 Sub-call 失败（如 `TOOL_NOT_FOUND`、`INVALID_ARGUMENTS`、`PERMISSION_DENIED`、`APPROVAL_REQUIRED_UNSUPPORTED`、`TOOL_EXECUTION_ERROR`）均 reject 此类，支持 `try/catch` 精准处理。 |
| **标准 JS 内建** | `JSON`, `Map`, `Set`, `RegExp`, `Promise`, `Array`, `Object`, `Math`, `Date`, `URL`, `Intl`, `TypedArray` | V8 原生 ES2024+ 标准语言库，用于本地数据清洗、排序、去重、正则提取与聚合计算。 |
| **明确禁止（不可用）** | `fs`, `path`, `child_process`, `fetch`, `http`, `process`, `Buffer`, `require`, `import`/`export`, `setTimeout`, `setInterval`, `window`, `document` | 纯 V8 Isolate 中不存在上述宿主全局对象；文件、终端与网络操作一律通过 `await tools.*(...)` 完成；禁止写 TypeScript 类型注解。 |

##### 4. 系统提示词（`PTCPromptSection`）标准模板草案（聚焦调用策略与直调例外）

> **职责边界**：系统提示词只写**何时用脚本、直调例外清单、脚本编写策略与延迟工具目录导航**；11 个高频 `DIRECT` 工具的精简 TypeScript 签名与脚本执行器原语契约统一放在下方 `run_code.description`，让模型选用 `run_code` 时一并看到脚本写法与常用函数签名。两处与运行时 `tools.*` 均从同一 `AbilityManager` 工具注册表快照生成，严格保证工具名一致。

- **英文模板（Code 模式与英文 Work 模式）**：

````markdown
# Programmatic Tool Calling (PTC)

This session runs in **PTC mode**. Instead of invoking individual tools one round at a time, batch multi-step exploration, filtering, loops, and aggregation into a single pure JavaScript script via `run_code`.

## 1. When to Use `run_code` vs Direct Tools
- **Use `run_code` for all `tools.*` capabilities**: Shell (`bash`), file I/O & search (`read_file`, `write_file`, `edit_file`, `grep`, `glob`), todo tracking (`todo_write`), webpage fetching (`fetch_webpage`), skills (`skill_tool`), tool discovery/execution (`tool_search`, `tool_call`), and all deferred capabilities (memory, web search, office docs, LSP, cron, MCP) live inside `run_code`'s `tools` namespace (see `run_code`'s tool description for the 11 high-frequency signatures and runtime primitives). Invoke them inside `run_code`, NOT as top-level calls.
- **Top-level direct exceptions**: Only `run_code`, `wait_code`, user interaction & delivery tools (`ask_user`, `send_file_to_user`, client tools), subagent delegation tools (`task_tool`, `subagent_spawn`, `subagent_wait`, `subagent_send_input`, `subagent_list`, `subagent_close`, `subagent_resume`), and multimodal tools (`visual_question_answering`, `image_ocr`, `generate_image`, audio/video tools) remain top-level. Call them directly outside `run_code` when needed.
- **Keep dedicated-tool preferences inside scripts**: Prefer `tools.read_file`, `tools.edit_file`, `tools.write_file`, `tools.glob`, and `tools.grep` over `tools.bash` whenever they fit.

## 2. Script Execution Strategy
- **Filter and aggregate inside JS**: Do NOT `console.log` raw full files or huge tool outputs. Extract only matched lines, counts, or structured summaries before printing or returning (outer return budget: 24 KB; single tool result cap: 4 MB — paginate large file reads).
- **Use `yield_control()` for long workflows**: After completing a major phase, `console.log` a concise checkpoint and call `await yield_control()`, then continue or abort early with `wait_code(run_id)`.
- **Discover and invoke deferred tools on demand**: For tools not listed in `run_code`'s high-frequency signatures, inspect `ALL_TOOLS` or call `await tools.tool_search(...)` to fetch exact names and schemas, then execute via `await tools.tool_call({ name, args })` in the **same script**. Never guess deferred tool names or schemas.
- **Dynamic tool updates**: Apply any "Deferred-tool directory update" attachment in order; removed tools cannot be called.

## 3. Deferred Script Tools Catalogue (Initial Snapshot)
- Use `tools.tool_search(...)` (signature in `run_code` description) to look up schemas for tools below, then execute with `tools.tool_call({ name, args })` in the same script.
<Frozen deferred catalogue snapshot rendered from the active discovery rail>
````

- **中文模板（中文 Work 模式）**：

````markdown
# 程序化工具调用（PTC）

当前会话运行在 **PTC 模式**。不要逐轮零散调用单个工具，而应通过 `run_code` 将多步检索、过滤、循环处理与汇总合并为一段本地执行的纯 JavaScript 脚本一次完成。

## 1. 何时使用 `run_code` 与直调例外
- **所有 `tools.*` 能力统一经 `run_code` 调用**：命令执行（`bash`）、文件读写与搜索（`read_file`、`write_file`、`edit_file`、`grep`、`glob`）、待办管理（`todo_write`）、网页抓取（`fetch_webpage`）、技能读取（`skill_tool`）、工具发现与调用（`tool_search`、`tool_call`）以及所有长尾能力（记忆、联网搜索、办公文档、LSP、定时任务、MCP 等）均位于 `run_code` 的 `tools` 命名空间内（11 个高频工具签名与脚本原语见 `run_code` 工具描述）——请在 `run_code` 脚本中调用，**不要**作为外层工具直接调用。
- **外层直调例外工具**：仅 `run_code`、`wait_code`、用户交互与交付工具（`ask_user`、`send_file_to_user`、客户端工具）、子代理与委派工具（`task_tool`、`subagent_wait`、`subagent_spawn`、`subagent_send_input`、`subagent_list`、`subagent_close`、`subagent_resume`）以及多模态工具族（`visual_question_answering`、`image_ocr`、`generate_image`、音视频工具）保留在外层与 `run_code`/`wait_code` 平级；需要时直接在 `run_code` 外部调用。
- **脚本内沿用专用工具优先原则**：凡有对应专用工具的场景，优先使用 `tools.read_file`、`tools.edit_file`、`tools.write_file`、`tools.glob`、`tools.grep`，而非 `tools.bash`。

## 2. 脚本执行策略
- **在 JS 内过滤与汇总**：切勿 `console.log` 整份大文件或冗长原始输出；请先在脚本中提取命中行、计数或结构化摘要再打印或返回（外层返回预算 `24 KB`；单条工具返回上限 `4 MB`，读取大文件请按行号/分页读取）。
- **长流程善用 `yield_control()`**：完成一个阶段后 `console.log` 简明进度并调用 `await yield_control()`，随后通过 `wait_code(run_id)` 续等或早停纠偏。
- **按需发现并调用长尾工具**：未列入 `run_code` 高频签名的延迟工具，先查 `ALL_TOOLS` 或调用 `await tools.tool_search(...)` 获取准确工具名与完整 Schema，并在**同一脚本内**通过 `await tools.tool_call({ name, args })` 执行；切勿猜测延迟工具名或参数。
- **动态工具状态优先级**：如收到「deferred 工具目录更新」附件，请按顺序应用最新目录；已移除的工具不可再调用。

## 3. 脚本延迟工具目录（初始快照）
- 使用 `tools.tool_search(...)`（具体签名见 `run_code` 描述）检索下方长尾工具的精确 Schema，随后在同一脚本内通过 `tools.tool_call({ name, args })` 执行。
<从当前生效的发现 Rail 冻结渲染的延迟工具初始目录>
````

##### 5. `run_code` 与 `wait_code` 完整工具描述内容（`ToolCard.description`，含 11 个高频 `DIRECT` 工具具体 TS 签名）

`run_code.description` 承载脚本执行器的完整接口说明（语法约束 + 运行时原语 + 首次 `before_model_call` 由 `PTCTypeDeclarationGenerator` 基于 `AbilityManager` 真实 `ToolCard.input_params` 冻结生成的 11 个高频 `DIRECT` 工具精简 TypeScript 签名）。以下为基于三仓最新实际代码核对后的完整落盘内容：

- **`run_code` 完整 ToolCard 描述（英文版 — 默认 `progressive_tool_optimize=false`）**：

````markdown
Execute a pure JavaScript (ES2024+) async function body `(async () => { <code> })()` inside an isolated V8 runtime to batch multi-step tool calls, filtering, loops, and aggregation locally.

Rules & Runtime Primitives:
- Pure JS ONLY: top-level `await` and `return` are supported. NEVER write TypeScript annotations (`: string`, `interface`, `as Type`), `import`/`export`, `require`, or Node/browser globals (`fs`, `fetch`, `process`, `Buffer`, `setTimeout`, `window`).
- `await tools.<name>(args)`: Invoke any high-frequency tool below (pass inline JS objects, never stringify object args). `Promise.all` / `Promise.allSettled` supported (concurrency cap: 8).
- `ALL_TOOLS`: Read-only `{ name, category, description }[]` snapshot of all callable script tools.
- Deferred tools: discover exact name & schema via `await tools.tool_search(...)`, then execute via `await tools.tool_call({ name, args })` in the same script.
- `console.log / warn / error(...)`: Emit incremental output returned on yield or completion.
- `await yield_control()`: Flush incremental output with `run_id` while keeping the script alive; continue or stop with `wait_code`.
- `ToolCallError`: Rejected on recoverable tool errors with `{ code, toolName, retryable, message }`.
- Waits up to `yield_time_ms` (default 30000, max 120000); returns `Running` + `run_id` if still running or yielded.

Available High-Frequency `tools.*` Signatures (TypeScript reference only — write pure JS!):
```ts
declare namespace tools {
  // --- Shell (1) ---
  /** Run a shell command in workspace (fresh shell per call). Prefer glob/grep/read_file/edit_file over bash. */
  bash(args: {
    command: string;
    timeout?: number; // seconds, default 300, max 3600
    description?: string;
    run_in_background?: boolean;
    workdir?: string;
    max_output_chars?: number; // default 20000, 0=unlimited
    shell_type?: "auto" | "cmd" | "powershell" | "bash" | "sh";
  }): Promise<any>;

  // --- Todo Tracking (1) ---
  /** Replace the full ordered milestone todo list (omit revision on first write; pass latest revision on updates). */
  todo_write(args: {
    revision?: string;
    todos: Array<{
      id: string;
      content: string;
      status: "pending" | "in_progress" | "completed" | "cancelled";
      description?: string;
      selected_model_id?: string;
    }>;
  }): Promise<any>;

  // --- Web Fetch (1) ---
  /** Fetch a known URL's HTTP status, title, and plain text content. */
  fetch_webpage(args: {
    url: string;
    max_chars?: number; // default 20000, 0=unlimited
    timeout_seconds?: number; // default 45
  }): Promise<any>;

  // --- File I/O (3) ---
  /** Read a file by absolute path (up to 2000 numbered lines by default; supports PDF pages & .ipynb). */
  read_file(args: {
    file_path: string;
    offset?: number; // lines to skip (0-based)
    limit?: number; // max lines to read
    pages?: string; // PDF page range, e.g. "1-5" (max 20)
    caption?: string; // skill figure alt text
  }): Promise<any>;

  /** Create or overwrite a complete file (read existing content first; use edit_file for targeted edits). */
  write_file(args: {
    file_path: string;
    content: string;
  }): Promise<any>;

  /** Exact string replacement in a file (read first; old_string must match once unless replace_all=true). */
  edit_file(args: {
    file_path: string;
    old_string: string;
    new_string: string;
    replace_all?: boolean; // default false
  }): Promise<any>;

  // --- File Search (2) ---
  /** Regex search over file contents (prefer over shell grep/rg). Quote hyphenated option keys in JS. */
  grep(args: {
    pattern: string;
    path?: string;
    glob?: string;
    type?: string; // e.g. "py", "ts" (requires rg)
    output_mode?: "content" | "files_with_matches" | "count"; // default "content"
    "-B"?: number;
    "-A"?: number;
    "-C"?: number;
    context?: number;
    "-n"?: boolean; // default true
    "-i"?: boolean;
    ignore_case?: boolean;
    head_limit?: number; // default 250, 0=unlimited
    offset?: number;
    multiline?: boolean;
  }): Promise<any>;

  /** Find paths matching a glob pattern (filename-sorted, default max 100 results). */
  glob(args: {
    pattern: string;
    path?: string;
  }): Promise<any>;

  // --- Skill (1) ---
  /** Read a skill's SKILL.md or another file relative to its directory. */
  skill_tool(args: {
    skill_name: string;
    relative_file_path?: string; // omit for SKILL.md
  }): Promise<any>;

  // --- Tool Discovery & Execution (2) ---
  /** BM25-search deferred tools by intent and capability; returns exact names and full schemas. */
  tool_search(args: {
    query: string;
    limit?: number; // default 5
  }): Promise<any>;

  /** Execute a deferred tool discovered via tool_search with its exact name and schema-compatible args. */
  tool_call(args: {
    name: string;
    args: Record<string, any>; // {} for no-argument tools
  }): Promise<any>;
}
```
````

- **`run_code` 完整 ToolCard 描述（中文版 — 默认 `progressive_tool_optimize=false`）**：

````markdown
在隔离的 V8 执行环境中执行纯 JavaScript（ES2024+）异步函数体 `(async () => { <code> })()`，将多步工具调用、过滤、循环与汇总在本地一次完成。

语法约束与运行时原语：
- 仅允许纯 JS：支持顶层 `await` 与 `return`。严禁 TypeScript 类型注解（`: string`、`interface`、`as Type`）、`import`/`export`、`require` 及 Node/浏览器全局对象（`fs`、`fetch`、`process`、`Buffer`、`setTimeout`、`window`）。
- `await tools.<name>(args)`：异步调用下方高频工具（直接传 JS 对象，勿把对象参数二次序列化为字符串）；支持 `Promise.all` / `Promise.allSettled` 并发（上限 8）。
- `ALL_TOOLS`：只读 `{ name, category, description }[]` 数组，列出全部可在脚本内调用的工具。
- 长尾/延迟工具：先经 `await tools.tool_search(...)` 获取准确名称与完整 Schema，再在同一脚本内经 `await tools.tool_call({ name, args })` 执行。
- `console.log / warn / error(...)`：输出增量日志，在交回或结束时返回。
- `await yield_control()`：主动交回增量输出与 `run_id` 并保持脚本存活，后续用 `wait_code` 续等或早停。
- `ToolCallError`：可恢复子调用失败时 reject，含 `{ code, toolName, retryable, message }`。
- 最多同步等待 `yield_time_ms`（默认 30000，上限 120000）；未完成或主动 yield 时返回 `Running` + `run_id`。

高频 `tools.*` 工具签名（TS 签名仅供参考——脚本务必写纯 JS！）：
```ts
declare namespace tools {
  // --- 命令执行 (1) ---
  /** 在工作区执行 Shell 命令（每次独立环境）。查找/读写文件优先使用 glob/grep/read_file/edit_file。 */
  bash(args: {
    command: string;
    timeout?: number; // 超时秒数，默认 300，上限 3600
    description?: string;
    run_in_background?: boolean;
    workdir?: string;
    max_output_chars?: number; // 输出字符上限，默认 20000，0=不限
    shell_type?: "auto" | "cmd" | "powershell" | "bash" | "sh";
  }): Promise<any>;

  // --- 待办管理 (1) ---
  /** 整表替换有序里程碑待办（首次省略 revision；更新必传最新 revision）。 */
  todo_write(args: {
    revision?: string;
    todos: Array<{
      id: string;
      content: string;
      status: "pending" | "in_progress" | "completed" | "cancelled";
      description?: string;
      selected_model_id?: string;
    }>;
  }): Promise<any>;

  // --- 网页抓取 (1) ---
  /** 抓取已知 URL 的状态码、标题与正文文本。 */
  fetch_webpage(args: {
    url: string;
    max_chars?: number; // 最大字符数，默认 20000，0=不截断
    timeout_seconds?: number; // 超时秒数，默认 45
  }): Promise<any>;

  // --- 文件读写 (3) ---
  /** 按绝对路径读取文件（文本默认最多返回 2000 行带行号；支持 PDF 页码与 .ipynb）。 */
  read_file(args: {
    file_path: string;
    offset?: number; // 跳过行数（从 0 起）
    limit?: number; // 读取行数
    pages?: string; // PDF 页码范围，如 "1-5"（最多 20 页）
    caption?: string; // 技能图片说明 alt 文本
  }): Promise<any>;

  /** 创建或完整覆盖文件（覆盖前必须先读取原文件；局部修改优先用 edit_file）。 */
  write_file(args: {
    file_path: string;
    content: string;
  }): Promise<any>;

  /** 精确替换文本（编辑前先读目标片段；默认 old_string 须唯一匹配，除非 replace_all=true）。 */
  edit_file(args: {
    file_path: string;
    old_string: string;
    new_string: string;
    replace_all?: boolean; // 默认 false
  }): Promise<any>;

  // --- 文件搜索 (2) ---
  /** 正则搜索文件内容（替代 Shell grep/rg）；带连字符选项键在 JS 对象中须加引号。 */
  grep(args: {
    pattern: string;
    path?: string;
    glob?: string;
    type?: string; // 文件类型如 "py"、"ts"（需 rg）
    output_mode?: "content" | "files_with_matches" | "count"; // 默认 "content"
    "-B"?: number;
    "-A"?: number;
    "-C"?: number;
    context?: number;
    "-n"?: boolean; // 默认 true
    "-i"?: boolean;
    ignore_case?: boolean;
    head_limit?: number; // 默认 250，0=不限
    offset?: number;
    multiline?: boolean;
  }): Promise<any>;

  /** 按 glob 模式查找路径（按文件名排序，默认最多返回 100 条）。 */
  glob(args: {
    pattern: string;
    path?: string;
  }): Promise<any>;

  // --- 技能 (1) ---
  /** 读取技能的 SKILL.md 或技能目录内的相对路径文件。 */
  skill_tool(args: {
    skill_name: string;
    relative_file_path?: string; // 省略则读主 SKILL.md
  }): Promise<any>;

  // --- 工具发现与调用 (2) ---
  /** 按用户意图和能力 BM25 搜索当前可用的延迟工具，返回准确名称与完整 Schema。 */
  tool_search(args: {
    query: string;
    limit?: number; // 默认 5
  }): Promise<any>;

  /** 用 tool_search 返回的准确名称与符合 Schema 的参数执行延迟工具。 */
  tool_call(args: {
    name: string;
    args: Record<string, any>; // 无参工具传 {}
  }): Promise<any>;
}
```
````

- **`tool_search` 双开关自动同源替换说明**：当配置开启 `progressive_tool_optimize=true`（挂载 `ToolRetrievalToolkit`）时，`PTCTypeDeclarationGenerator` 直接从该会话实时注册的 `tool_search` `ToolCard.input_params` 生成如下签名并替换上方 `tool_search` 声明，无需任何硬编码分支：

```ts
  /** List deferred tools under category/keyword or fetch full schema for one exact tool name. */
  tool_search(args: {
    operation: "list" | "get_schema";
    category?: string;
    keyword?: string;
    tool?: string;
  }): Promise<any>;
```

- **会话交集裁剪规则**：上述 11 个签名为满配视图；若某个 profile（如受限环境未启用 `fetch_webpage` 或未开启 `progressive_tool_enabled` 无 `tool_search`/`tool_call`）未在 `AbilityManager` 注册其中某项，`PTCTypeDeclarationGenerator` 自动省略对应声明，确保 `run_code.description` 绝不声明当前会话不存在的工具。
- **`run_code` 参数描述（EN / CN 对应）**：
  - `code`：`Pure JavaScript async function body (ES2024+, top-level await/return allowed, NO TypeScript annotations or import/require).` / `纯 JavaScript 异步函数体（支持顶层 await 与 return，禁止 TypeScript 类型注解与 import/require）。`
  - `description`：`Short 5–10 word summary of what this script does, shown in the UI card and logs.` / `5–10 词简短意图描述，用于前端卡片标题与日志展示。`
  - `yield_time_ms`：`Optional sync wait slice in ms (default 30000, clamped to 1000–120000).` / `可选单次同步等待时间片（毫秒，默认 30000，范围 1000–120000）。`
- **`wait_code` ToolCard 描述（英文 / 中文）**：
  - **EN**：`Wait for the next incremental output slice of a running PTC script identified by run_id, or terminate it early with terminate=true.`
  - **CN**：`按 run_id 续等运行中 PTC 脚本的下一段增量输出，或传 terminate=true 提前终止该脚本并回收 V8 资源。`
  - **参数描述**：
    - `run_id`：`The run_id returned by a previous Running run_code or wait_code call in this session.` / `当前会话前一次返回 Running 状态的 run_code 或 wait_code 给出的 run_id。`
    - `yield_time_ms`：`Optional wait slice in ms (default 30000, clamped to 1000–120000); ignored when terminate=true.` / `可选续等时间片（毫秒，默认 30000，范围 1000–120000）；terminate=true 时忽略。`
    - `terminate`：`Set true to stop the running script immediately and return output collected so far (default false).` / `设为 true 立即终止脚本并返回截至中止前的增量输出（默认 false）。`

##### 6. 同源生成一致性与 JSON Schema → 精简 TypeScript 声明规则（`PTCTypeDeclarationGenerator`）

- **单一注册表同源不变量**：`PTCRail` 在首次 `before_model_call` 时从 `AbilityManager` 采集同一份工具快照，统一派生三处输出——① `PTCPromptSection` 中的直调例外与 C 类延迟目录；② `run_code.description` 中 `PTC_HIGH_FREQ_DIRECT_TOOLS`（11 工具）∩ 已注册工具的精简 TS 签名；③ 预注册至 `NativeV8Session`（`tool_names` / `all_tools`）的实际绑定名称——严格确保 `run_code.description` 中声明的每个工具名与脚本运行期 `tools.*` 实际可调用键名 **100% 一致**。
- **JSON Schema → 浅层 TS 声明规则**：将 `ToolCard.input_params` 确定性映射为浅层 TS 声明：基础类型直映（`integer`/`number` → `number`）、`enum` 转为字面量联合、`array` 递归展开 1 层对象（如 `todo_write.todos`）、嵌套超 3 层或 `additionalProperties: true` 映射为 `Record<string, any>` / `unknown`、单工具 JSDoc 描述压缩至 1 行 ≤ 120 字符；关键默认值以简短尾注释保留（如 `// default 300, max 3600`）。
- **工具名与参数属性键的引号一致性映射**：
  - **工具名**：合法 JS 标识符（`/^[A-Za-z_$][A-Za-z0-9_$]*$/` 且非保留字）生成 `read_file(args: { ... }): Promise<any>;`；含 `-`/`.`/`/` 等非法标识符时生成字符串属性键 `["mcp__server__get-item"](args: { ... }): Promise<any>;`。
  - **参数属性键**：同样按合法 JS 标识符判定；如 `grep` 的 `"-B"`、`"-A"`、`"-C"`、`"-n"`、`"-i"` 均自动加双引号输出为 `"-B"?: number;`，防止模型写出 `{ -i: true }` 这类非法 JS 语法。

#### 5.11.2 前端聚合展示与交互细节

- **按 `run_id` 聚合**：同一 `run_id` 对应的 `run_code` 与后续 N 次 `wait_code` 在对话流中合并展示为**单张父子嵌套 PTC 卡片**，锚定在首次 `run_code` 消息位。
- **卡片结构**：头部（`description` + 状态徽章 + 累计执行耗时 + Sub-call 计数）+ 三块可折叠区（① JS 语法高亮脚本代码，默认折叠；② 实时流式 Sub-call 时间线，点击看截断参数与结果；③ 增量 `console.*` 与 `return` 输出及超限落盘路径提示）。
- **P0 `full_access` 引导与关闭态体验**：
  - `JIUWENSWARM_PTC_ENABLED=true` 且处于 P0 阶段时，模式选择器正常显示 `PTC`；若当前权限档位非 `full_access`（核对 `src/config/permissionProfiles.ts` 与 `InputArea.tsx`），选中 `PTC` 或发送前弹出明确提示引导用户手动切换至「完全访问权限」，绝不静默代改权限或降级模式；
  - 历史 PTC 会话无论开关状态或权限档位均可完整只读回放卡片。

#### 5.11.3 可观测性（OTel / `.trace/sessions/`）

- 零 `.trace/sessions/` SQLite Schema 改造，完全复用现有 `jiuwenswarm/observability/` 管线；因全链路运行在主进程 `asyncio` 协程内，天然共享 OTel Context。
- **Span 树结构**：
  - `tool.execute (run_code)`
    - `ptc.script_run`（属性：`ptc.run_id`、`ptc.work_mode`、`ptc.status`、`ptc.engine="rusty_v8_inprocess"`、`ptc.subcall_count`、`ptc.yield_count`、`ptc.duration_ms`、`ptc.v8_init_ms`、`ptc.approval_wait_ms`、`ptc.v8_heap_peak_bytes`、`ptc.oom_terminated`、`ptc.output_truncated`）
      - `ptc.subcall.<tool_name>`（显式继承 `ptc.script_run` OTel Context）
        - `tool.check` / 策略评估 Span
        - `ptc.approval_wait`（P2 仅触发人工审批时创建，独立计量人工等待耗时）
        - 底层真实工具执行 Span
  - 后续 `tool.execute (wait_code)` Span 通过 **OTel Span Link** 指向原 `ptc.script_run` Span Context。

#### 5.11.4 跨平台 PyO3 原生扩展构建、打包签名与开源合规

- **Rust PyO3 扩展 crate 与 `abi3-py311` 稳定 ABI 构建**：
  - 独立 Rust 扩展 crate 位于 `packages/ptc-v8-native/`（`crate-type = ["cdylib"]`），依赖锁定：
    - `rusty_v8 = { package = "v8", version = "=152.2.0" }`
    - `pyo3 = { version = "0.24", features = ["extension-module", "abi3-py311"] }`
    - `serde` / `serde_json`
  - 使用 **`maturin build --release --locked`** 在 Windows（x64）、macOS（arm64/x64）、Linux（x64/arm64）原生 runner 上预编译跨 Python 3.11–3.14 通用的 `cp311-abi3` wheel（每个平台仅产 1 份 wheel，配合 Deno `librusty_v8` 预编译静态库内网缓存镜像，避免全量源码编译 V8）。
  - 本地开发态通过 `maturin develop --release -m packages/ptc-v8-native/Cargo.toml` 直接安装至 `.venv`，无需维护外部二进制寻址路径。
- **`pyproject.toml`、`scripts/jiuwenswarm.spec` 与 `harmony` 兼容**：
  - `pyproject.toml` 将 `jiuwenswarm-ptc-v8` 声明为可选依赖（如 `[project.optional-dependencies]` 或默认开发/桌面组引入、但 `harmony` 精简组排除），且代码层在 `InProcessV8Runtime` 内严格懒加载；非 PTC 运行与 `harmony` 精简环境 100% 零感知。
  - PyInstaller `scripts/jiuwenswarm.spec` 直接自动收集 `jiuwenswarm_ptc_v8` 扩展模块（`.pyd`/`.so`）至 `COLLECT` 目录并将其加入 **`upx_exclude`**（防止 UPX 压缩破坏 V8 镜像段）；不再需要构建或寻址独立 `ptc-worker` EXE，也无需额外的 `icudtl.dat`。
  - **macOS Hardened Runtime**：因 V8 JIT 运行在 `agent_server` 主进程内，macOS 打包时需在主可执行文件 `.entitlements` 中声明 `<key>com.apple.security.cs.allow-jit</key><true/>`；若发版安全策略严格限制主 App 权限面，可在 P1 摸底 V8 `--jitless` 模式或沿 `PTCScriptRuntime` 接缝切换至归档的子进程版本（`D-20261130-1644-ptc-mode`）或 `PyO3 + rquickjs`。
- **开源合规跟踪**：`rusty_v8`（MIT / Apache-2.0，底层 V8 BSD-3-Clause）与 `pyo3`（MIT / Apache-2.0）均为清晰宽松的开源协议，发版前随包补齐对应 License/Notice 并完成 SCA 审核。

---

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

按依赖顺序分三仓与三个优先级组织实施：**P0 核心闭环（`full_access` 前提，无需前置改 AgentCore）**、**P1 体验观测与打包**、**P2 原地审批（解除 `full_access` 限制）与 Plan 联动**。

| 实施项 | 优先级 | 仓库与模块 / 文件路径 | 修改内容与责任 | 必要前置 / 关联验证 |
| --- | --- | --- | --- | --- |
| I-01 | P0 | `agent-gateway` + `openjiuwen-e2a`: `agent_gateway/common/mode_matrix.py`、`protocol_compat.py`、`message_handler/message_handler.py`、`command_parser/slash_command.py`、`channel_manager/web/trajectory_http.py`、`agentos_compat.py` | 新增 `ptc.{work,code}.{normal,plan}` 常量与别名；修复 `resolve_new_canonical_mode` 的 `code` 分支陷阱；纳入 `SINGLE_AGENT_CANONICAL_MODES` / `is_code_profile_mode` / `supports_single_agent_permission_profile` / `PLAN_CANONICAL_MODES`；扩展 `ChannelMode`、`ModeSubcommand` 与 `e2a.Mode`（及 `protocol_compat` 兼容兜底） | 无前置；关联 `PTC-V-02` |
| I-02 | P0 | `jiuwenswarm`: `jiuwenswarm/runtime/request.py`、`jiuwenswarm/server/runtime/agent_manager.py`、`jiuwenswarm/common/config.py`、`jiuwenswarm/common/permission_mode.py`（复用） | 新增 `ptc.*` 配置解析（含 `v8_oom_headroom_mb`、`max_tool_result_bytes`）、`is_ptc_enabled`（`JIUWENSWARM_PTC_ENABLED`）与 P0 `is_ptc_permission_satisfied`；开关关闭返回 `PTC_MODE_DISABLED`，P0 非 `full_access` 在 `session.create`/`chat.send` 均返回 `PTC_REQUIRES_FULL_ACCESS`；更新 `_resolve_request_owner_mode`、`_matches_single_agent_owner`、`collapse_plan_sub_mode`；配置下发接口暴露 `ptc_enabled` 与 `ptc_requires_full_access` | 依赖 I-01；关联 `PTC-V-01`、`PTC-V-02`、`PTC-V-07` |
| I-03 | P0 | `jiuwenswarm`: `packages/ptc-v8-native/`（新增 PyO3 + `rusty_v8` 扩展 crate：`pyproject.toml`、`Cargo.toml`、`Cargo.lock`、`src/{lib.rs,session.rs,v8_engine.rs,bridge.rs,allocator.rs}`）、`jiuwenswarm/agents/harness/ptc/`（`runtime/inprocess_v8_runtime.py`、`runtime/base.py`、`config.py`、`manager.py`、`bridge.py`、`declarations.py`、`prompts.py`、`tools.py`、`rail.py`、`transformer.py`）、`common/prompt/priority_registry.py` | 新增 `SystemPromptPriority.PTC_PROGRAMMATIC_TOOLS = 74`；实现 `packages/ptc-v8-native`（PyO3 `abi3-py311` + `rusty_v8 = "=152.2.0"`：`init_v8_platform()`、`NativeV8Session` 支持 `register_tool` / `register_tool_dispatcher` 预注册异步 Python handler、独占无 GIL V8 线程、`heap_limits` + `add_near_heap_limit_callback` 16 MB 逃生缓冲 + `BoundedArrayBufferAllocator`、`FunctionTemplate` 统一回调、`Global<PromiseResolver>` 表、`call_soon_threadsafe` 唤醒主事件循环、`mpsc` 回写 `deliver_tool_result` 与 `IsolateHandle::terminate_execution()` 即时取消）；实现 `InProcessV8Runtime`（懒加载）与 `InProcessV8Session`（主进程协程驱动、4 MB 返回上限校验、在途任务与线程回收），接入 `PTCScriptRunManager`；同步落地 `ScriptRunHandler`、`PTCSubCallBridge`、`PTCTypeDeclarationGenerator`（11 工具同源 TS 签名）、`PTCActivityTransformer` 与 `PTCRail` | 依赖 I-02；关联 `PTC-V-01`、`PTC-V-03`～`PTC-V-07`、`PTC-V-11`、`PTC-V-15`、`PTC-V-19` |
| I-04 | P0 | `jiuwenswarm`: `jiuwenswarm/server/runtime/session/session_history.py`、`query_messages.py`、`jiuwenswarm/server/wire_truncate.py`、`warmup_session_context` 路径 | 放行 `chat.ptc_activity` 落盘与推送；加入 `_NON_MESSAGES` 并在冷恢复跳过；实现超 `24 KB` 输出落盘至 `ptc_outputs/<run_id>.log` 与 2000 字符摘要截断 | 依赖 I-03；关联 `PTC-V-12`、`PTC-V-16` |
| I-05 | P1 | `jiuwenswarm`: `jiuwenswarm/channels/web/frontend/src/features/planMode/wireMode.ts`、`src/config/permissionProfiles.ts`、模式选择器、`webClient.ts`、`useWebSocket.ts`、`historyRestore.ts`、新增 `features/ptc/` 卡片组件 | 接入 `ptc` 模式选择（开关关闭隐藏、P0 非 `full_access` 明确引导提示、历史只读回放）；实现按 `run_id` 聚合的 PTC 卡片（代码/Sub-call 时间线/增量输出）、停止/服务重启终态展示 | 依赖 I-02、I-04；关联 `PTC-V-02`、`PTC-V-07`、`PTC-V-12`、`PTC-V-16` |
| I-06 | P1 | `jiuwenswarm`: `jiuwenswarm/agents/harness/ptc/` 与 `jiuwenswarm/observability/` 联动 | 接入 `ptc.script_run`（含 `ptc.engine="rusty_v8_inprocess"`、`ptc.v8_init_ms`、`ptc.v8_heap_peak_bytes`、`ptc.oom_terminated`）、`ptc.subcall.*`、`ptc.approval_wait` OTel Span 与 `wait_code` Span Link | 依赖 I-03；关联 `PTC-V-17` |
| I-07 | P1 | `jiuwenswarm`: `packages/ptc-v8-native/` CI 构建流水线、`pyproject.toml`（可选依赖）、`scripts/jiuwenswarm.spec`、macOS 主 App `.entitlements` | 配置 Win/macOS/Linux 三端 CI 使用 `maturin` 编译 `packages/ptc-v8-native` `cp311-abi3` wheel（配 `librusty_v8` 预编译缓存镜像）；在 `scripts/jiuwenswarm.spec` 收集 `.pyd`/`.so` 并加入 `upx_exclude`；配置 macOS 主 App `allow-jit`（并摸底 `--jitless`）；补齐 `v8` crate、`pyo3` 与 V8（BSD-3-Clause）License/Notice 合规检查 | 依赖 I-03；关联 `PTC-V-18` |
| I-08 | P2 | `agent-core`: `openjiuwen/core/events/builtins/handler_ops/tool_ops.py` | 扩展 `_ToolOps.check` 查找逻辑，在 `PermissionInterruptRail` 之外按 `callable(getattr(rail, "execute_tool_check", None))` 鸭子类型发现自定义包装权限 Rail（无新增公开类，修复 `AutoPermissionInterruptRail` 静默放行盲区） | 无前置（P2 启动）；关联 `PTC-V-08` |
| I-09 | P2 | `jiuwenswarm`: `jiuwenswarm/agents/harness/common/rails/permissions/permission_future_holder.py`（新增）、`interrupt/interrupt_helpers.py`、`permissions/auto_permission_rail.py`、`_auto_permission/runtime_bridge.py`、`interface_deep.py`、`jiuwenswarm/runtime/service.py`、前端审批来源标签 | 在 P0 预留接缝处填空落地 `PermissionFutureHolder`（主进程 `asyncio.Future` 原地挂起 + `pending_interactions` 合并 + 回复优先唤醒）；为 `AutoPermissionInterruptRail` 补齐 `execute_tool_check` 并在降级人工分支接入 `request_permission_confirmation`；移除 P0 `PTC_REQUIRES_FULL_ACCESS` 门控并开放三档权限 | 依赖 I-03、I-08；关联 `PTC-V-08`、`PTC-V-09`、`PTC-V-10`、`PTC-V-13` |
| I-10 | P2（暂挂） | `jiuwenswarm`: `WorkAgentModeRail` / `CodeAgentModeRail` 白名单、`PTCRail` Plan 直调例外与前端 `supportsPlanMode('ptc')` | **开发暂时挂起、先不推进**（维持设计与接口/模式常量预留；后续激活时在 `AgentModeRail` 放行外层 `run_code`/`wait_code`，保留 `enter_plan_mode`/`exit_plan_mode` 为直调例外，并开启前端 `supportsPlanMode('ptc')` 与 `/plan` 联动） | 依赖 I-03、I-05；关联 `PTC-V-14` |

### 6.2 文档同步

- **spec**：实施完成后更新 `specs/S_01_ptc-runtime-contract.md`（同步进程内 `InProcessV8Runtime` / `NativeV8Session` 预注册 Python 异步 handler 契约、三重内存护栏、脚本 API、`chat.ptc_activity` 与原地审批契约），并核对更新 `S_20261027_tool-discovery-language.md`。
- **架构 / 模块约定**：维护 `jiuwenswarm/agents/harness/ptc/AGENTS.md` 与新增 `packages/ptc-v8-native/AGENTS.md`，记录「`jiuwenswarm_ptc_v8` 严格懒导入、V8 线程与原生回调严禁持有 GIL 或阻塞等待 Python 协程、必须通过 `loop.call_soon_threadsafe` 投递事件、`add_near_heap_limit_callback` 不可移除」等硬约定。
- **其他入口**：同步更新 AgentGateway `docs/{zh,en}/reference/{e2a-protocol,gateway-web-api}.md`、JiuwenSwarm 配置模板（`jiuwenswarm/resources/`）及中英文用户文档说明 `JIUWENSWARM_PTC_ENABLED`、P0 `full_access` 要求与 PTC 模式行为。

---

## 7. 兼容与迁移

- **影响对象**：
  - 既有 `Single Agent`（Work / Code）与 `Team` 会话与用户；
  - 历史产生的 PTC 会话（在关闭 `JIUWENSWARM_PTC_ENABLED` 开关或 P0 下切走 `full_access` 场景）；
  - 未同步升级的旧版本前端 / 旧版 `openjiuwen-e2a` 依赖；
  - `harmony` 精简依赖安装环境。
- **处理策略**：
  - **非 PTC 会话零影响**：依托 INV-01（`jiuwenswarm_ptc_v8` 严格懒导入、非 PTC 零 V8 初始化与零线程创建）与 `AgentManager` 独立缓存键，非 PTC 会话的导入链、提示词、工具面、内存占用与权限行为 100% 保持原样。
  - **PTC 开关关闭态与 P0 非 `full_access` 态**：已有 PTC 历史会话均保持完整只读回放（含历史卡片），绝不篡改 `metadata.json` 中的 `mode`；续发消息分别由后端严格拦截返回 `PTC_MODE_DISABLED` / `PTC_REQUIRES_FULL_ACCESS`。
  - **协议过渡兼容**：在 `openjiuwen-e2a` 正式发版前，由 `agent_gateway/common/protocol_compat.py` 兼容解析 `ptc.*` 防止 `Mode.from_raw` 静默回退；旧前端遇到未识别的 `chat.ptc_activity` 时按未知 UI 事件忽略，不影响外层 `chat.tool_call`/`chat.tool_result` 展示。
  - **`harmony` 精简环境**：不安装 `jiuwenswarm-ptc-v8` 扩展时主进程可正常启动并运行全部非 PTC 模式；若误启用 PTC 并触发 `run_code`，`InProcessV8Runtime` 懒加载失败后立即返回明确 `PTC_NATIVE_RUNTIME_UNAVAILABLE` 错误。
  - **与归档子进程版本的平滑切换**：因为 `ScriptRunHandler` 仅依赖 `PTCScriptRuntime` / `PTCExecutionSession` 接缝，若后续特定部署形态（如多租户强隔离容器或禁止主 App `allow-jit` 的环境）需要切回独立子进程模式，仅需注入归档方案的 `SubprocessScriptRuntime`，上层业务、前端与协议零改动。
- **回退边界**：
  - **关闭开关回退**：设置 `JIUWENSWARM_PTC_ENABLED=false` 即可秒级止血并停止任何新 PTC 执行与 V8 初始化，已有 PTC 历史数据无损只读保留；
  - **代码回退**：因 `.trace/sessions/` 未改表结构且外层对话沿用标准 `chat.tool_call`/`chat.tool_result`，代码回退无需数据库或历史文件反向迁移（历史 `chat.ptc_activity` 行将被旧版自动跳过）。

---

## 8. 验证设计与通过条件

### 8.1 验证设计与通过条件

本章仅定义预期验证场景、构造方法与通过条件；实际执行与结果证据将在开发阶段记录于对应 `features/` 文档。

| 验证 ID | 阶段 | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- | --- |
| PTC-V-01 | P0 | V8 懒加载 & 非 PTC 零初始化/零线程开销 | 启动 `AgentServer`，执行完整 `Single Agent`(Work/Code) 与 `Team` 对话、PTC 开关关闭检查、历史 PTC 会话只读加载，以及 PTC 会话中不调 `run_code` 的纯文本回复，再对比首次调用 `run_code` | 未调用 `run_code` 前 `sys.modules` 不含 `jiuwenswarm_ptc_v8`、未触发 `init_v8_platform()`、V8 线程计数为 `0`；首次 `run_code` 后按需初始化且无外部子进程派生 | 单元 / 集成测试（三端 Python 3.11–3.14） |
| PTC-V-02 | P0 | 三段模式矩阵、防静默回退与开关门控 | 测试 `ptc.{work,code}.{normal,plan}` 与别名解析、未知 `ptc.foo` 拒绝、开关关闭时 `session.create`/`chat.send` 拦截与 `AgentManager` 缓存键隔离 | `ptc.code.normal` 绝不误判为普通 `code`；`ChannelMode`/`Mode.from_raw` 无静默回退；开关关闭严格返回 `PTC_MODE_DISABLED`；缓存键精确为 `ptc:work:*` / `ptc:code:*` | 跨仓单测（AgentGateway + JiuwenSwarm） |
| PTC-V-03 | P0 | 主进程协程执行与 `await tools.*` 触发预注册 Python 异步 Handler | ① 原生层单测：在 `NativeV8Session` 预先注册 `async def` Python handler，执行含串行 `await tools.a()` → `await tools.b()` 的 JS 脚本；② 端到端 PTC(Work/Code，`full_access`) 模式下 1 次 `run_code` 内部循环调用 5 次读/搜索工具并 `return` 汇总 | 零子进程派生；JS 执行到 `await tools.<name>(args)` 时准确进入对应的预注册 Python `async` handler，结果回填后无缝续跑并返回 `Completed` + 汇总；脚本结束后 V8 线程与 Isolate 已回收；中间原始大文本未进入外层返回 | 单测 + 集成测试（真实 `jiuwenswarm_ptc_v8`） |
| PTC-V-04 | P0 | 长脚本 `yield_time_ms` 到期、主动 `yield_control()` 与 `wait_code` 续等/早停 | 运行包含 `console.log("p1"); await yield_control(); console.log("p2");` 及长耗时异步 handler 的脚本；分别测试 `wait_code` 续等至完成与 `wait_code(terminate=true)` 早停 | 每次交回仅返回自上次以来的增量输出（无重复、无丢失），`YIELDED` 期间主进程驱动协程与 Isolate 原地存活；`terminate=true` 立即通过 `IsolateHandle` 中止并回收线程与 Isolate | 集成测试（真实 `jiuwenswarm_ptc_v8`） |
| PTC-V-05 | P0 | 死循环 `IsolateHandle` 毫秒级打断、三重 OOM 内存防线保主进程存活与按次 Isolate 零污染 | ① 执行 `while(true){}` 触发超时，同时校验主 `asyncio` 事件循环并发心跳协程延迟 < 50 ms；② 分别执行 JS 数组无限扩张（触发 `256 MB` `near_heap_limit`）与 `new Uint8Array(512*1024*1024)`（触发 `BoundedArrayBufferAllocator`）；③ 连续 2 次 `run_code` 检查 `globalThis.__leak` 与活动线程数 | ① 死循环期间主事件循环完全不被阻塞，取消后 `IsolateHandle::terminate_execution()` 在 500 ms 内打断并返回 `Timed out` 且线程已 `join`；② 两种内存越界均平稳返回 `Failed`（`MemoryLimitError` / `RangeError`），**主进程与其他并发会话 100% 存活**且内存回落；③ 第 2 次运行 `globalThis.__leak === undefined` 且无线程泄漏 | 集成测试（真实 `jiuwenswarm_ptc_v8`） |
| PTC-V-06 | P0 | 单会话活跃脚本互斥与 `Promise.all` 受控并发 | ① 活跃 `Script Run` 存在时再调 `run_code`；② 脚本内 `Promise.all` 同时发起 16 个耗时 Python 异步 handler 调用（默认并发上限 8） | ① 第二条 `run_code` 返回 `ACTIVE_RUN_EXISTS` 且不影响原脚本；② 任意时刻主进程同时执行的 Sub-call 峰值严格 `≤ 8` | 单测 / 集成测试 |
| PTC-V-07 | P0 | P0 `full_access` 硬门控、意外 `ASK` fail-closed 与 Subagent / 多模态工具族排除 | ① 在 `default`/`automatic` 权限下请求 `session.create(ptc.*)` 与已有 PTC 会话中途切回 `default` 后 `chat.send`；② 注入规则令脚本内某 Sub-call 意外触发 `ASK`；③ 检查脚本内 `tools`、`ALL_TOOLS`、TS 声明及直接调用 `tools.task_tool` / 多模态工具 | ① 两处入口均返回 `PTC_REQUIRES_FULL_ACCESS`，不静默降级或改权限；② 意外 `ASK` 直接回传 `ToolCallError(code="APPROVAL_REQUIRED_UNSUPPORTED")`，**绝不抛 `ToolInterruptException`**；③ Subagent 与多模态工具族均未暴露在脚本面且直调被拒 `TOOL_NOT_FOUND` | 集成测试 + 前端单测 |
| PTC-V-08 | P2 | 智能审批盲区修复（鸭子类型）与默认/智能原地审批（批准与拒绝） | 开启默认权限与智能审批模式（`AutoPermissionInterruptRail`），脚本第 1 步写内存变量 `x=42` 并写文件，第 2 步触发人工审批（含 Reviewer 降级）；分别测试批准与拒绝 | `ops.tool.check` 按 `execute_tool_check` 鸭子类型正确发现 `AutoPermissionInterruptRail` 不再静默 `allow`；批准后 V8 从 `await` 续跑读到 `x === 42` 不重放第 1 步；拒绝仅 reject 第 2 步为 `ToolCallError(USER_REJECTED)`，第 1 步副作用保留不回滚 | 跨仓集成测试（AgentCore + JiuwenSwarm） |
| PTC-V-09 | P2 | 并发多笔审批串行重检 & 审批等待暂停计时 | 设置短 `yield_time_ms=2000`、`script_timeout_seconds=3`；脚本 `Promise.all` 发起 3 个命中 ASK 的子调用，等待 5 秒后对第 1 笔点「本会话允许」 | 仅弹出第 1 张审批卡；等待 5 秒期间不触发 `yield` 或 `Timed out`；批准「本会话允许」后其余 2 笔重检直接放行不弹窗，脚本正常完成 | 确定性集成测试（可控延时） |
| PTC-V-10 | P0 / P2 | 级联清理 shell 子进程树 &（P2）审批等待超 30 分钟兜底 | ① 脚本内调 `bash` 启动长耗时子进程后触发用户停止/总超时；②（P2）将 `approval_max_wait_seconds` 调小至 1s 模拟无人响应 | ① 停止/超时后 V8 线程已退出回收，且 `bash` 派生的 shell 子进程树（含孙进程）全部终止无孤儿进程；②（P2）到期自动撤销审批卡、释放 `Future` 并回收 Isolate | 集成测试（真实子进程） |
| PTC-V-11 | P0 | ReAct 轮次结束自动清理残留脚本与 Isolate | 脚本返回 `Running` 后，模拟模型不再调 `wait_code` 直接输出最终文本结束本轮 | `PTCRail.after_invoke` 自动终止活跃脚本、取消在途 Python Task 并回收 V8 线程与 Isolate，活跃表清空 | 集成测试 |
| PTC-V-12 | P0 / P1 | 双通道历史隔离、大输出落盘与冷恢复/压缩 | 执行含 10 次 Sub-call、总输出超 `24 KB` 的脚本后，执行 `read_session_messages_view`、`warmup_session_context` 与前端历史恢复 | `history.jsonl` 保留 `chat.ptc_activity`（单条结果 ≤ 2000 字符）供前端还原聚合卡片；`read_session_messages_view` 与 `warmup_session_context` 零 `chat.ptc_activity` 且外层 `tool_call`/`tool_result` 合法成对；完整输出落盘 `<root>/profile/agent/sessions/<sid>/ptc_outputs/<run_id>.log` | 集成测试 + 前端 Node 测试 |
| PTC-V-13 | P2 | 页面刷新恢复原地审批 & 服务重启失效态处理 | ① 原地审批挂起期间模拟页面刷新调用 `pending_interactions(session_id)` 并提交回复；② 挂起期间模拟服务重启后前端拉取历史 | ① 刷新后还原带 `metadata.ptc_context` 来源标签的审批卡，提交回复成功唤醒主进程 `Future` 并经 `deliver_tool_result` 驱动脚本续跑；② 服务重启后不再显示可点审批卡，卡片标「已中断（服务重启）」且不重跑 | 集成测试 + 前端测试 |
| PTC-V-14 | P2（暂挂） | Plan 模式与 `/plan` 联动（开发暂挂，后续激活后执行） | PTC 会话下切换工具栏 Plan 或输入 `/plan`，再在脚本内依次调用 `read_file` 与 `write_file`（业务路径） | 复用同 profile 实例对话历史不丢失；`read_file` 放行，`write_file` 被底座只读守卫拦截并 reject `ToolCallError(PLAN_MODE_BLOCKED)`；外层直调 `exit_plan_mode` 正常退出 | 集成测试 |
| PTC-V-15 | P0 | 提示词协同、`run_code.description` 11 工具 TS 签名、外层平级工具保持、四分法工具暴露、`tool_search`→`tool_call` 双开关同源与双协议兼容 | ① 验证 `PTCRail` 注入 `ptc_programmatic_tools`（priority 74，仅含策略/直调例外/延迟目录），外层 `inputs.tools` 保持 `run_code`/`wait_code`、用户交互与交付（`ask_user`/`send_file_to_user`）、子代理与委派（7 个）与多模态工具族平级可见，且无冲突外层 `tool_search`/`tool_call`；② 校验 `run_code.description` 严格限定 7 类 11 个高频 `DIRECT` 工具 ∩ 已注册工具，`grep` 连字符键带引号，与运行时 `tools.*` 同源 100% 一致；③ 在 `progressive_tool_optimize=false/true` 下验证 `ALL_TOOLS` + `tools.tool_search` → `tools.tool_call` 发现并执行 C 类工具且拒绝 A 类工具越权；④ 经 OpenAI / Anthropic 双协议验证 | 系统提示词与 `run_code.description` 职责清晰分离且首轮冻结稳定；外层平级工具完整可见；11 个高频工具签名与运行时 `tools.*` 100% 同源一致；两种开关下均可在单脚本内发现并执行 C 类工具且严防越权调用 A 类工具；双模型协议均合法一致 | 单测 / 集成测试 |
| PTC-V-16 | P1 | 前端按 `run_id` 聚合与停止 UI 反馈 | 回放同一 `run_id` 的 1 次 `run_code` + 2 次 `wait_code` + 多条 `chat.ptc_activity` 与中途停止事件 | 对话流仅渲染 1 张卡片，三段折叠区内容完整；停止后已完成 Sub-call 保留、进行中标「已中止」 | 前端单测（Node test runner） |
| PTC-V-17 | P1 | OTel 父子 Span 树与 `.trace` 零 Schema 改造 | 启用 `trajectory_ui.enabled` 执行含 `wait_code` 的 PTC 脚本，查询 `.trace/sessions/` SQLite | 存在 `run_code` → `ptc.script_run`（含 `ptc.engine`、`ptc.v8_init_ms`、`ptc.v8_heap_peak_bytes`、`ptc.oom_terminated`）→ `ptc.subcall.*`（P2 含 `ptc.approval_wait`）父子链路，`wait_code` 携带 Span Link，轨迹查询 HTTP 接口无 403 | 集成测试 |
| PTC-V-18 | P1 | 跨平台 `abi3-py311` wheel 构建、PyInstaller 打包与 `harmony` 精简包冒烟 | ① 在 Win / macOS / Linux 编译 `packages/ptc-v8-native` `cp311-abi3` wheel，跨 Python 3.11–3.14 安装并执行 PyInstaller `COLLECT` 打包冒烟；② 校验 macOS 主 App `allow-jit` 公证（及 `--jitless` 可行性）；③ 在未安装 `jiuwenswarm-ptc-v8` 的 `harmony` 环境启动并运行普通会话 | ① 三端均正常加载扩展并跑通短脚本、死循环打断与 OOM 软中止，无 UPX 崩溃或杀毒误报，记录 `ptc.v8_init_ms` 与包体增量；② macOS 公证通过；③ `harmony` 环境正常启动非 PTC 会话，误触 `run_code` 优雅返回 `PTC_NATIVE_RUNTIME_UNAVAILABLE` | 打包与环境冒烟验证 |
| PTC-V-19 | P0 | 进程内并发/乱序回包、多会话并发零 GIL 死锁、回程竞态与 `4 MB` 单条结果上限 | ① 单脚本内 `Promise.all` 并发调用 8 个预注册 Python 异步 handler 并故意乱序返回；② 4 个独立会话同时执行 CPU 密集 JS 计算 + 异步工具调用，同时主事件循环持续处理心跳请求；③ 模拟脚本取消瞬间迟到 `deliver_tool_result`；④ 模拟预注册 handler 返回 `6 MB` 文本 | ① 8 条乱序并发响应均经 `call_id` 精确匹配对应 `PromiseResolver`；② 4 路并发全流程无 GIL 死锁、无内存泄漏、主事件循环心跳无显著卡顿；③ 取消后迟到回包安全丢弃无崩溃；④ `6 MB` 返回触发单条上限保护，以 `ToolCallError(TOOL_EXECUTION_ERROR)` reject 而不灌入 V8 | 单测 / 压力测试（真实 `jiuwenswarm_ptc_v8`） |

---

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| **主进程内嵌 V8 的极端 OOM / 原生崩溃残余风险** | V8 与 `agent_server` 共处同一 OS 进程，若极端情况下触发无法被回调拦截的 `V8::FatalProcessOutOfMemory` 或原生层断言失败，可能导致进程退出并波及同进程其他在线会话 | ① 落地**三重内存硬防线**：`add_near_heap_limit_callback`（`16 MB` 逃生缓冲 + 立即 `terminate_execution()`）+ `BoundedArrayBufferAllocator` + 单条工具返回 `4 MB` 上限，拦截 99% 以上的 JS 内存超限；② 单会话活跃 Isolate 严格 ≤ 1 且终结即 `drop` 释放；③ **保留 `PTCScriptRuntime` 接缝与归档子进程方案（`D-20261130-1644-ptc-mode`）**：如未来多租户共享服务端需硬 OS 进程隔离，可零上层改动切回 `SubprocessScriptRuntime` | `PTC-V-05`、`PTC-V-19` + OTel `ptc.v8_heap_peak_bytes` / `ptc.oom_terminated` |
| **V8 原生线程与 Python GIL 死锁 / 事件循环卡顿风险** | 若 V8 回调内误获取 GIL 同步等待 Python 协程，或主协程在持锁状态同步 `join` 正等待 GIL 的 V8 线程，会造成进程级死锁或阻塞 `asyncio` 事件循环 | ① 制定硬性边界纪律：V8 回调与 JS 计算全程无 GIL，仅在微任务批次退出后短暂附着 GIL 调用线程安全的 `loop.call_soon_threadsafe`；② `deliver_tool_result` 与 `terminate` 全为非阻塞内存操作；③ `close()` 经 `asyncio.to_thread` 非阻塞等待线程退出并清空所有 `Py<PyAny>` 引用 | `PTC-V-05`、`PTC-V-19` 多会话并发与死循环压测 |
| **跨平台 PyO3 (`abi3-py311`) + `rusty_v8` CI 构建、包体增量与 macOS 主 App `allow-jit` 公证** | 引入 Rust PyO3 扩展需拉取 Deno 预编译 `librusty_v8` 静态库（包体约增加 15–35 MB）；Windows UPX/杀毒可能误伤 `.pyd`；macOS 主 App 需签 `allow-jit` | ① CI 使用 `abi3-py311` 单平台仅编 1 份 wheel 跨 Python 3.11–3.14，固化 `librusty_v8` 内网镜像与 `Cargo.lock`；② `upx_exclude` 排除 `jiuwenswarm_ptc_v8` 扩展；③ 若 macOS 主 App 严禁 `allow-jit` 或包体受阻，评估 V8 `--jitless` 或沿 `PTCScriptRuntime` 接缝切换 `PyO3 + rquickjs` / 归档子进程方案 | `PTC-V-18` + `OP-01` 发版与合规团队冒烟 |
| **模型误写 TS 注解或非标准全局 API** | 增加一轮模型自纠错重试耗时 | `run_code.description` 紧邻代码参数显式强调纯 JS 与允许的全局符号白名单，语法报错返回精确行号 | 真实模型 E2E 回归评测 |

### 9.2 已知设计限制

- **不支持脚本内调用 Subagent 与多模态工具族**：Subagent 委派工具族（`task_tool`、`subagent_*`、`spawn_sub_agent`、`session_new`）以及多模态工具族（如 `visual_question_answering`、图像/音视频/截图类多模态工具）本期均仅作为外层模型直调例外，不暴露给 JS 脚本；外层结果结构仅预留多模态扩展位，本期不细化实现。
- **PTC 下 Plan 模式与 `/plan` 指令开发暂挂**：`ptc.work.plan` / `ptc.code.plan` 与 `/plan` 联动维持当前设计方案并预留模式矩阵常量与接口接缝，具体开发（`I-10`）暂时挂起、先不推进，挂起期间前端不开放 PTC Plan 开关入口。
- **P0 阶段需开启完全访问权限（`full_access`）**：默认权限与智能审批原地挂起能力将在 P2 随 `PermissionFutureHolder` 落地一并开放。
- **不支持跨 ReAct 轮次的后台挂机脚本**：模型若在 `Running` 后不继续调用 `wait_code` 而直接回复用户，宿主在轮次结束时自动终止并回收 Isolate 与 V8 线程。
- **不支持跨服务重启恢复运行中的脚本**：内存中的 V8 堆与调用栈无法跨服务重启反序列化恢复，重启后前端标中断且绝不自动重跑。
- **不支持中途失败自动回滚副作用**：与 Codex CLI / Claude Code / DeepSeek Harness 一致，脚本报错、OOM、拒绝审批或取消前已成功的工具副作用保留不回滚。
- **不覆盖 Team 成员内嵌、TUI、IM、Cron 与 `jiuwenbox` 容器**：均属于显式 Non-Goals，由后续独立设计演进。

---

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-11-30 ～ 2026-12-01 | yangzequ（归档基线 [[D-20261130-1644-ptc-mode-design|D-20261130-1644-ptc-mode]]） | 确立 PTC 模式矩阵、独立一级包 `harness/ptc`、`PTCScriptRuntime`/`PTCExecutionSession` 深模块接缝、P0 `full_access` 硬门控与 P2 原地审批方案 A、Plan 暂挂、工具四分法与 11 个高频 `DIRECT` 工具签名、外层平级工具锁定、双通道历史隔离与 OTel 追踪，并形成独立 Rust `ptc-worker` 子进程版本归档 | 已归档保留 | 完整历史修订记录保留在归档文档 `D-20261130-1644-ptc-mode-design.md` 第 10 章 |
| 2026-12-02 | yangzequ | **复制新版本，将脚本执行引擎由“独立 Rust 子进程 + NDJSON”调整为“主进程起 `asyncio` 协程执行 + 内嵌 Codex `rusty_v8`（PyO3 原生扩展）+ `await tools.*` 直接触发预注册 Python 异步 Handler”** | 已批准并进入 P0 开发 | 保持 `D-20261130-1644-ptc-mode-design.md` 归档不动，在 Obsidian 新建本版文档调整核心执行层设计：① 保留 `PTCScriptRuntime`/`PTCExecutionSession` 深模块接缝，将默认运行时由 `SubprocessScriptRuntime`/`packages/ptc-worker` 调整为 `InProcessV8Runtime`/`InProcessV8Session` + `packages/ptc-v8-native`（PyO3 `abi3-py311` + `rusty_v8 = "=152.2.0"`）；② 明确主进程 `asyncio` 协程驱动 + 单次独占无 GIL V8 线程架构、`NativeV8Session` 预注册 Python 异步 handler 接口（`register_tool` / `register_tool_dispatcher`）、`loop.call_soon_threadsafe` 唤醒调度与 `mpsc` 内存通道回填 `PromiseResolver` 机制，彻底消除子进程冷启、NDJSON 管道编解码与 Job Object 复杂度；③ 补齐主进程内嵌 V8 的三重内存防线（`add_near_heap_limit_callback` `16 MB` 逃生缓冲 + `IsolateHandle::terminate_execution()` + `BoundedArrayBufferAllocator` + `4 MB` 单条结果上限）与 GIL 零死锁纪律；④ 同步调整 `INV-01`～`INV-06`、配置项、状态机、时序图、OTel 指标、`abi3-py311` 打包签名（`I-03`/`I-07`）、验证矩阵（`PTC-V-01`/`03`/`04`/`05`/`17`/`18`/`19`）与风险评估（归档子进程版移入 `R-01` 作为强隔离可切换备选）。2026-12-02 经 `yangzequ` 确认定稿并授权启动 P0（`I-01`～`I-04`）阶段开发，同步迁入仓库 `designs/active/` |

---

## 11. 参考与交接

- **关联设计、架构和 spec**：
  - **归档基线（独立子进程版本，保持冻结不动）**：[[D-20261130-1644-ptc-mode-design]]（`D:\wiki\jiuwenswarm\ptc-mode\D-20261130-1644-ptc-mode-design.md`）
  - Codex CLI `rusty_v8` 跨语言调用源码核对：[[Codex CLI Code Mode 的 JavaScript 与 Rust 跨语言调用]]（`D:\wiki\jiuwenswarm\ptc-mode\Codex CLI Code Mode 的 JavaScript 与 Rust 跨语言调用.md`）
  - 领域术语表：`GLOSSARY.md`
  - 渐进式工具发现规约：[S_20261027_tool-discovery-language.md](../../../specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md)
  - 轨迹观测关联设计：`SDD-0025`（[design.md](../../archive/D_20260915_trajectory-store-and-api/design.md)）、`SDD-0026`（[design.md](../../archive/D_20260915_trajectory-viewer/design.md)）
- **开发交接（评审批准后交给 `jw-dev`）**：
  - **已确认范围与实施分层**：
    - **P0（I-01～I-04 核心闭环，无需改 AgentCore）**：AgentGateway 模式矩阵 + JiuwenSwarm 开关与 `full_access` 硬门控（`PTC_REQUIRES_FULL_ACCESS`）+ `packages/ptc-v8-native` 进程内 Rust PyO3 扩展（`rusty_v8` + 预注册 Python 异步 handler + 三重内存防线）+ `harness/ptc` 主进程 `InProcessV8Runtime`/`InProcessV8Session`/`ScriptRunHandler`/`PTCSubCallBridge`（排除 Subagent 与多模态工具族、意外 `ASK` fail-closed、预留 `PermissionFutureHolder` 与多模态扩展接缝）+ 双通道历史隔离。
    - **P1（I-05～I-07 体验、观测与打包）**：前端聚合卡片与 P0 权限引导提示 + OTel 主进程 V8 指标（`v8_init_ms` / `v8_heap_peak_bytes` / `oom_terminated`）与 Span 树 + 三端 CI 编译 `cp311-abi3` wheel 并经 PyInstaller `COLLECT` 随包分发与 SCA 合规核查。
    - **P2（I-08～I-09 原地审批）**：AgentCore `ops.tool.check` `execute_tool_check` 鸭子类型兼容 + `PermissionFutureHolder` 原地审批落地（解除 `full_access` 限制）。
    - **P2 · 暂挂（I-10 Plan 与 `/plan` 联动）**：维持设计与接口/模式常量预留，开发暂时挂起、先不推进，待后续确认激活后再启动。
  - **核心不可破坏不变量**：INV-01（V8 懒加载 & 非 PTC 零开销）～ INV-06（主进程 `asyncio` 零阻塞、零 GIL 死锁与 Isolate/线程确定性回收）。
  - **待核实/协同事项**：`OP-01`（三端 `packages/ptc-v8-native` `maturin` `abi3-py311` wheel 构建与 `librusty_v8` 预编译缓存镜像、PyInstaller `COLLECT` 与 `upx_exclude`、macOS 主 App `allow-jit` 公证或 `--jitless` 评估与 `rusty_v8`+`pyo3` SCA 合规冒烟，受阻时沿 `PTCScriptRuntime` 接缝切换 `PyO3 + rquickjs` 或归档子进程版）、`OP-02`（`openjiuwen-e2a` 枚举发版节奏与 `protocol_compat` 临时兜底）。
  - **验收基线**：第 8 章 `PTC-V-01` ～ `PTC-V-19`（按 P0 / P1 / P2 分层验收）。
- **关联实施归档**：尚无。

实施记录 [F_20261202_1605_ptc-mode-p0](../../../features/F_20261202_1605_ptc-mode-p0.md)
