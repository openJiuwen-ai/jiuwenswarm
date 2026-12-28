---
id: S_01_ptc-runtime-contract
title: PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约
type: S
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - jiuwenswarm/agents/harness/ptc
  - packages/ptc-v8-native
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/agents/harness/ptc/__init__.py
  - jiuwenswarm/agents/harness/ptc/config.py
  - jiuwenswarm/agents/harness/ptc/declarations.py
  - jiuwenswarm/agents/harness/ptc/prompts.py
  - jiuwenswarm/agents/harness/ptc/transformer.py
  - jiuwenswarm/agents/harness/ptc/bridge.py
  - jiuwenswarm/agents/harness/ptc/manager.py
  - jiuwenswarm/agents/harness/ptc/tools.py
  - jiuwenswarm/agents/harness/ptc/rail.py
  - jiuwenswarm/agents/harness/ptc/runtime/base.py
  - jiuwenswarm/agents/harness/ptc/runtime/inprocess_v8_runtime.py
  - jiuwenswarm/common/ptc_native_manifest.py
  - jiuwenswarm/common/ptc_native.py
  - scripts/ptc_v8_release.py
  - packages/ptc-v8-native/src/lib.rs
  - packages/ptc-v8-native/src/v8_engine.rs
  - packages/ptc-v8-native/src/allocator.rs
  - packages/ptc-v8-native/src/bridge.rs
  - packages/ptc-v8-native/src/session.rs
  - jiuwenswarm/agents/harness/common/prompt/priority_registry.py
  - jiuwenswarm/runtime/request.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/runtime/agent_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/agent_adapters.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/runtime/session/query_messages.py
  - jiuwenswarm/server/wire_truncate.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
---

# PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约

最近一次修订：2026-12-15（对应设计 `D-20261202-1105-ptc-mode` P0 阶段实施及基准评测暴露的提示词/协议优化）。

## 1. 模式矩阵与入口闸门

- `agent-gateway` canonical mode 支持 4 项 PTC 组合：`ptc.work.normal`、`ptc.work.plan`、`ptc.code.normal`、`ptc.code.plan`；短别名 `ptc` / `ptc.work` 归一化到 `ptc.work.normal`，`ptc.code` 归一化到 `ptc.code.normal`。未在已知集合内的 `ptc.*` 输入在 Gateway 侧以 `UNKNOWN_PTC_MODE` 拒绝。
- P0 开关与权限闸门在 `jiuwenswarm/runtime/session_provisioner.py`（`create_session`）与 `jiuwenswarm/runtime/request.py`（`prepare_chat_turn`）双处强制执行，通过 `jiuwenswarm/agents/harness/ptc/config.py::validate_ptc_request_gate` 校验：
  - `ptc.enabled`（默认 `false`）关闭时拒绝并返回 `PTC_MODE_DISABLED`。
  - `ptc.require_full_access_in_p0`（默认 `true`）开启时，非 `full_access` 权限配置拒绝并返回 `PTC_REQUIRES_FULL_ACCESS`。
- 路由复用：`AgentManager` 保持 `ptc` 独立模式槽位，`sub_mode` 为 `code` / `code.plan` 时路由至 `JiuwenSwarmCodeAdapter`，其余路由至 `JiuWenSwarmDeepAdapter`；仅当 `mode == "ptc"` 时才向 Deep/Code adapter 挂载 `PTCRail`。非 PTC 会话零行为变更，且进程启动时不加载 `jiuwenswarm_ptc_v8` 原生扩展（严格惰性加载）。

## 2. 主进程内嵌 V8 运行时契约

- 原生扩展模块为 `jiuwenswarm_ptc_v8`（源码位于 `packages/ptc-v8-native/`，基于 PyO3 + `rusty_v8`）。进程内仅初始化一次 V8 Platform，每次脚本执行在独立专用线程内创建独立 `v8::Isolate` 与 `v8::Context`，执行结束后彻底销毁 Isolate，脚本间不共享用户局部状态。
- 所有 `v8::Isolate` 执行、微任务泵送和等待均通过 `py.allow_threads` 释放 Python GIL，禁止阻塞宿主 `asyncio` 事件循环；原生与 Python 通过 `asyncio.Loop.call_soon_threadsafe` 异步桥接 `tools.*` 子调用。
- 沙箱不注入 `require` / `import` / `process` / `fs` / `fetch` / `setTimeout` / `setInterval` / `WebAssembly` 等宿主 I/O 原语，仅暴露：
  - `tools.<name>(args)`：统一 `FunctionTemplate` 绑定，返回 JS `Promise`，底层通过 `Global<PromiseResolver>` 在宿主子调用完成后 resolve/reject；失败抛出带 `code` / `toolName` / `retryable` 属性的 `ToolCallError`。
  - `console.log` / `info` / `warn` / `error`：写入会话增量输出缓冲区。
  - `yield_control()`：主动让出检查点。
  - 冻结的 `helpers`：提供 `mapConcurrent`（上限 8、逐项容错）、`mapConcurrentStream`（上限 8、按完成顺序逐项产出）、`firstSuccess`、`parseResult`、`paginate`（最多 50 页）、`extractUrls` 与 `preview`；helpers 只提供纯机制，不吞掉错误，逐项失败通过 `failed`、流式失败项或聚合错误显式返回。
  - `helpers.mapConcurrent` 返回 `{ ok: [{ index, item, value }], failed: [{ index, item, error }] }`，保留成功项与原始输入的对应关系；`helpers.mapConcurrentStream` 返回异步可迭代对象，每次产出 `{ ok: true, index, item, value }` 或 `{ ok: false, index, item, error }`，产出顺序是任务完成顺序，不保证输入顺序；`helpers.firstSuccess` 返回 `{ ok: true, index, value }` 或 `{ ok: false, errors }`，候选失败不得依赖异常属性向外传递。
- 三层内存防御：
  1. `v8::HeapLimits`：`initial=0`（V8 默认初始堆），`max=256 MB`（可配范围 `64–1024 MB`），配置 `add_near_heap_limit_callback`（默认 `+16 MB` 缓冲，可配 `4–64 MB`，触发时立即 `IsolateHandle::terminate_execution()`），OOM 返回 `MemoryLimitError` 而非中止宿主进程。
  2. `BoundedArrayBufferAllocator`：所有 `ArrayBuffer` / `TypedArray` 外部内存累计上限默认与 Isolate 内存上限对齐（可独立配置 `max_array_buffer_bytes`）；超限拒绝时返回空指针并经 `quota_rejected` 协同标志由 V8 抛可捕获的 JS `RangeError`（重复恶意分配超阈值仍由软终止拦截）。
  3. 单次工具回传字节上限 `4 MB`（`max_single_result_bytes`），超限由 Python 侧直接拒绝为 `TOOL_RESULT_TOO_LARGE`，防止大对象撑爆 V8 堆。
- 死锁检测：当微任务队列已空且 `pending_resolvers` 为空，但顶层 Promise 仍处于 `Pending` 时，引擎主动以 `DeadlockError` 终止，防止脚本永久挂起。

### 2.1 Native 组件分发与就绪

- 支持 PTC 的通用主 WHL 内置 `resources/ptc-v8-manifest.json`（schema 1），固定副包版本、完整 Wheel 文件名、大小、SHA-256 和 HTTPS 下载地址。按执行解释器的 `sys_tags()` 优先级选取兼容的 `cp311-abi3` 制品；未内置清单的开发与既有冻结桌面构建沿用本地原生模块。
- 真实 Worker 启动在最小就绪后调度后台准备任务，PTC 会话创建及聊天回合在权限闸门通过后等待共享任务，`run_code` 管理器有独立的异步准备兜底。预热只在 PTC 配置允许时运行，不修改 PTC 开关和权限；宿主首次 `run_code` 才加载 V8。
- 缓存位于机器数据根 `cache/ptc-v8/`，优先复用版本/哈希隔离的已验收安装目录，再使用 `wheels/` 中匹配的离线制品，最后按内置清单下载。下载校验长度、SHA-256、Wheel 元数据，通过 uv 仅安装目标本地 Wheel；独立解释器确认导入及来源路径后原子提交就绪记录。进程内准备共享 Future，跨进程按缓存键持有文件锁；失败不提交 ready，后续请求可重试。
- 加载路径与当前制品清单绑定，拒绝已经从其他组件目录加载的同名模块。缓存版本和安装 generation 并存，用于 Worker 重启后的升级及回滚；普通服务启动不等待组件。不可恢复时 PTC 返回 `PTC_NATIVE_RUNTIME_UNAVAILABLE`，Web 和工具反馈双语。

## 3. 编排器、工具面与 Prompt 契约

- `PTCRail`（priority `80`）在 `before_model_call` 中执行以下确定性变换：
  - 系统提示词段 `ptc_programmatic_tools` 优先级固定为 `74`（`SystemPromptPriority.PTC_PROGRAMMATIC_TOOLS`），显式移除冲突的 `progressive_tool_rules` 与 `tool_retrieval` 提示段。
  - 外层工具严格四分法：仅保留 `run_code`、`wait_code` 以及 A 类直调例外（`ask_user`、`send_file_to_user`、Subagent 工具组、多模态工具组），全部业务/发现工具对模型外层隐藏。
  - `run_code` 工具描述内联锁定 11 个高频 `DIRECT` 工具（`bash`、`todo_write`、`fetch_webpage`、`read_file`、`write_file`、`edit_file`、`grep`、`glob`、`skill_tool`、`tool_search`、`tool_call`）的实时 TypeScript 声明；含连字符字段（如 `grep` 的 `"-B"`、`"-i"`）必须带双引号；`tool_search` 签名以当前实际注册卡片为单一真源自动生成。
  - 原本标记为 `DIRECT` 但不在锁定 11 项内的非例外工具（C 类）在 PTC 实例上规范化为 `DEFERRED`，只能经由 `tools.tool_search` 发现与 `tools.tool_call` 调用；发现授权遵循底层 `ProgressiveToolRail` 的会话级持久化语义（同一会话首次发现后可在同脚本或后续脚本复用，无需每次重搜，目录更新/移除时重新校验）。
  - 系统提示段与 `run_code` 工具描述采用中英文双语同步约束：每轮仅发 1 次 `run_code`、独立多目标 I/O 使用 `Promise.all` 分批并发（上限 8）、粗粒度单脚本完成完整阶段、禁止在 JS 内 `console.log` 原始大包/整包 Schema、显式声明无 Node `import`/`fs` 沙箱边界及不盲扫无关根目录。
- `PTCScriptRunManager` 约束每会话单活跃脚本（冲突返回 `ACTIVE_RUN_EXISTS` 并提示单轮仅发 1 次 `run_code` / 合并为 `Promise.all` 或改调 `wait_code`），`wait_code` 查无运行返回 `RUN_NOT_FOUND`；使用 `PausableDeadlineTimer` 支持外部审批期间暂停/恢复计时，外层 `run_code`/`wait_code` 统一返回增量 `console` 输出。
- `PTCSubCallBridge` 限制单脚本最大并行子调用并发度为 `8`（`asyncio.Semaphore(8)`），且禁止 `tools.tool_call` 重入调用 `run_code` / `wait_code` / A 类直调例外。P0 阶段子调用触发 `ASK` / `ToolInterruptException` 时 fail-closed，返回 `APPROVAL_REQUIRED_UNSUPPORTED` 并保留 P2 `PermissionFutureHolder` 扩展点。桥接器对 MCP 工具只暴露业务结果：优先投影 `structuredContent`，否则从 `content` 文本块解码业务 JSON，并解开 AgentCore `ToolOutput.data` 与 MCP `result` 外包；`result`、`content`、`isError`、`_meta` 等传输字段不得泄漏给 PTC 脚本。非 MCP 工具保持原有业务字典形状。
- `PTCRail.after_invoke` 必须在会话轮次结束/取消时强制终止活跃脚本、销毁 Isolate 并通过 shell cleanup hook 回收关联资源。

- PTC 的 `tool_call` 对延迟目标须经过核心 `ToolCallTool`，由其校验当前会话的检索授权与 Schema 指纹，再经正常工具权限流程派发。`heartbeat_*` 与 `cron_*` 均遵循此规则。

## 4. 双通道历史与输出预算契约

- 内部事件统一通过 `chat.ptc_activity` 推送与落盘，`result_summary` 单条截断上限 `2000` 字符。
- 历史存储与隔离三点不变量：
  1. `jiuwenswarm/server/runtime/session/session_history.py::_has_persistable_assistant_payload` 允许携带 dict `ptc_activity` 的 `chat.ptc_activity` 落盘，拒绝空壳事件。
  2. `jiuwenswarm/server/wire_truncate.py::_HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES` 包含 `chat.ptc_activity`，保障前端刷新可还原活动轨迹。
  3. `jiuwenswarm/server/runtime/session/query_messages.py::_NON_MESSAGES` 包含 `chat.ptc_activity`，且 `jiuwenswarm/agents/harness/common/session_ops_service.py::_build_context_messages_from_history` 冷恢复不注入 `chat.ptc_activity`，保证子调用细节零污染主对话 LLM 上下文。
- 外层 `run_code` / `wait_code` 将 `store`/`load`、`return`、`console.*` 视为正交通道：大体积或跨脚本中间态只存储后续脚本会读取的数据，`return` 只返回紧凑结构化结论，`console.*` 只用于单行进度/短告警。模型可见 console 输出独立限制为默认 `3072` 字节；超过后先在 console 通道内截断并保留 `return`，若 console 与 return 经空白归一化或 JSON 规范化后等价则省略重复的 console 段。
- 外层总输出超过 `24 KB`（`24576` 字节）时自动落盘至 `<sessions_dir>/<session_id>/ptc_outputs/<run_id>.log`，外层结果仅返回头尾预览、落盘路径指引及防整文件原样回读提示（引导模型在脚本内只提取所需字段/命中行）。
