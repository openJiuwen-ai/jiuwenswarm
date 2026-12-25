---
id: F_20261202_1605_ptc-mode-p0
title: PTC 模式 P0 与跨脚本状态、输出治理特性实施
type: F
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - agent_gateway/common
  - agent_gateway/message_handler
  - agent_gateway/channel_manager/web
  - packages/ptc-v8-native
  - jiuwenswarm/agents/harness/ptc
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/common/config_panel
files:
  - packages/ptc-v8-native/Cargo.toml
  - packages/ptc-v8-native/pyproject.toml
  - packages/ptc-v8-native/.gitignore
  - packages/ptc-v8-native/AGENTS.md
  - packages/ptc-v8-native/src/lib.rs
  - packages/ptc-v8-native/src/allocator.rs
  - packages/ptc-v8-native/src/bridge.rs
  - packages/ptc-v8-native/src/v8_engine.rs
  - packages/ptc-v8-native/src/session.rs
  - jiuwenswarm/agents/harness/ptc/__init__.py
  - jiuwenswarm/agents/harness/ptc/AGENTS.md
  - jiuwenswarm/agents/harness/ptc/config.py
  - jiuwenswarm/agents/harness/ptc/declarations.py
  - jiuwenswarm/agents/harness/ptc/prompts.py
  - jiuwenswarm/agents/harness/ptc/transformer.py
  - jiuwenswarm/agents/harness/ptc/bridge.py
  - jiuwenswarm/agents/harness/ptc/manager.py
  - jiuwenswarm/agents/harness/ptc/tools.py
  - jiuwenswarm/agents/harness/ptc/rail.py
  - jiuwenswarm/agents/harness/ptc/runtime/__init__.py
  - jiuwenswarm/agents/harness/ptc/runtime/base.py
  - jiuwenswarm/agents/harness/ptc/runtime/inprocess_v8_runtime.py
  - jiuwenswarm/agents/harness/ptc/store/__init__.py
  - jiuwenswarm/agents/harness/ptc/store/file_backend.py
  - jiuwenswarm/agents/harness/ptc/store/manager.py
  - jiuwenswarm/agents/harness/ptc/store/program_store.py
  - jiuwenswarm/agents/harness/ptc/store/records.py
  - jiuwenswarm/agents/harness/ptc/store/session_store.py
  - jiuwenswarm/agents/harness/common/session_ops_service.py
  - jiuwenswarm/agents/harness/common/prompt/priority_registry.py
  - jiuwenswarm/common/ptc_config.py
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
  - tests/unit_tests/agents/harness/ptc/test_ptc_config_and_gates.py
  - tests/unit_tests/agents/harness/ptc/test_ptc_rail_and_history.py
  - tests/unit_tests/agents/harness/ptc/test_ptc_runtime_v8.py
  - tests/unit_tests/agents/harness/ptc/test_ptc_store.py
  - tests/unit_tests/agents/harness/ptc/test_ptc_store_v8.py
  - tests/unit_tests/test_session_ops_fork.py
  - .agents/agent-docs/specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md
designs:
  - D-20261202-1105-ptc-mode
path_time: '16:05'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261202_1605_ptc-mode-p0.md 的原日期；固定
  Git 来源见 migration_revision / migration_blob。
path_topic: ptc-mode_ptc-mode-p0
path_date: '2026-12-02'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261202_1605_ptc-mode-p0.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 1558afc9e7484429c6e10c096aefd11a6c985ca3
  migration_sha256: 041cae0ead91b7c9e30c08614442b24209e3e86d2e89d54e98eaa89b4e5afbba
- migration_source: .agents/agent-docs/features/F_20261202_1605_ptc-mode-p0.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 1558afc9e7484429c6e10c096aefd11a6c985ca3
  migration_sha256: 041cae0ead91b7c9e30c08614442b24209e3e86d2e89d54e98eaa89b4e5afbba
migration_source: .agents/agent-docs/features/F_20261202_1605_ptc-mode-p0.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 1558afc9e7484429c6e10c096aefd11a6c985ca3
migration_sha256: 041cae0ead91b7c9e30c08614442b24209e3e86d2e89d54e98eaa89b4e5afbba
---

# PTC 模式 P0 实施（I-01～I-04）

## 范围与边界

本次实施严格限定于 `D-20261202-1105-ptc-mode` 的 **P0 范围（I-01～I-04）**：

- **已实施**：
  - `I-01`（`agent-gateway` 仓 `feat/gateway-ptc-main-process`）：PTC Canonical Mode 矩阵（`ptc.work.normal` / `ptc.work.plan` / `ptc.code.normal` / `ptc.code.plan`）、短别名 `ptc` / `ptc.work` / `ptc.code`、`ensure_gateway_modes()` 兼容补丁、`CHAT_PTC_ACTIVITY` 事件常量、`UNKNOWN_PTC_MODE` 拒绝与 `agentos_compat` 识别。
  - `I-02`（`jiuwenswarm` 仓 `feat/swarm-ptc-main-process`）：PTC 配置模型与环境覆盖、P0 开关与 `full_access` 入口双闸门（`session_provisioner` + `request.py`）、`AgentManager` 独立 PTC 缓存键与 `code`/`work` 适配器分流、`config.get` 配置面板字段暴露。
  - `I-03`（`jiuwenswarm` 仓 `feat/swarm-ptc-main-process`）：`packages/ptc-v8-native` PyO3 + `rusty_v8`（`v8 = "=152.2.0"`）原生扩展，以及 `jiuwenswarm/agents/harness/ptc/` Python 运行时包装、四分法工具面、锁定 11 工具同源 TS 声明、Prompt Section（priority 74）、`PTCSubCallBridge`、`PTCScriptRunManager`、`RunCodeTool`/`WaitCodeTool`、`PTCRail`（priority 80）与 Deep/Code Adapter 条件挂载。
  - `I-04`（`jiuwenswarm` 仓 `feat/swarm-ptc-main-process`）：`chat.ptc_activity` 双通道历史落盘、刷新还原、LLM 冷恢复隔离、外层 >24 KB 落盘及 `interface_deep` 流式事件透传。
- **按约定未实施（留待后续阶段）**：
  - `agent-core` 仓零代码变更（`I-08` 属于 P2）。
  - P1：`I-05` 前端活动卡片与模式选择 UI、`I-06` OTel span、`I-07` CI 多平台预编译 wheel 与 PyInstaller 打包。
  - P2：`I-09` `PermissionFutureHolder` 实时审批续跑；`I-10` Plan 模式联动保持挂起。

当前有效契约同步沉淀于 `S_01_ptc-runtime-contract`（`.agents/agent-docs/specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md`）。

## 实施决策与设计偏差

1. **`BoundedArrayBufferAllocator` 与 `NearHeapLimitCallback` 协同防误杀**：
   - 在实测 `new Uint8Array(128 * 1024 * 1024)` 时，V8 152 在自定义 `ArrayBuffer::Allocator` 返回 `null` 后会触发最后一次 GC 并回调 `near_heap_limit_callback`。
   - 为避免将刻意拒绝的大 `ArrayBuffer` 分配误判为 JS 堆 OOM，在 `allocator.rs` 中增加了 `quota_rejected: Arc<AtomicBool>` 共享标志；`near_heap_limit_callback` 在检测到该标志时给予最多 2 次小幅 grace bump 而不终止 Isolate，使 JS 能收到可捕获的 `RangeError`；纯 JS 堆 OOM 或超过 2 次的恶意循环仍立即触发 `terminate_execution()` + `MemoryLimitError`，确保宿主进程安全。
2. **`prompts.py` 模板替换改用 `.replace(...)`**：
   - 提示词正文中包含原生 JS 示例代码花括号（如 `(async () => { <code> })()`），采用字面 `.replace("{ts_declarations}", ...)` 与 `.replace("{deferred_catalogue}", ...)` 避免 `str.format` 误解析。
3. **跨仓文件说明**：
   - `I-01` 的 7 个修改文件与 1 个新增单测文件位于 `agent-gateway` 独立仓库（分支 `feat/gateway-ptc-main-process`），不计入本仓 `files` 列表的本地路径校验：`agent_gateway/common/mode_matrix.py`、`agent_gateway/common/protocol_compat.py`、`agent_gateway/__init__.py`、`agent_gateway/message_handler/command_parser/slash_command.py`、`agent_gateway/message_handler/message_handler.py`、`agent_gateway/channel_manager/web/agentos_compat.py`、`agent_gateway/channel_manager/web/web_connect.py`、`tests/unit_tests/gateway/test_ptc_mode_matrix.py`。
4. **首轮 `jw-review` 复查修复**：
   - `PTCRail.init` / `uninit` 改用 `ability_manager.add_ability(card, tool)` 与 `remove_ability(name)`，对齐真实 `AbilityManager` 与 `Runner.resource_mgr` 绑定契约。
   - `RunCodeTool` / `WaitCodeTool` 开启 `accepts_tool_callback_context = True`，按调用透传 `session` / `_tool_callback_context` 与 `parent_tool_call_id`，消除共享 `DeepAgent` 实例的跨会话竞态；`_execute_host_tool` 按真实签名调用 `ability_mgr.execute(ctx, ToolCall(arguments=<json>), session=session)` 并解包 `(raw_result, ToolMessage)` 及 `[PERMISSION_DENIED]`。
   - `declarations.is_client_tool` 补齐 AgentCore 权威标记 `ToolCard(execution=ToolExecution.CLIENT)`；`v8_engine.rs` 补齐 `console.info`；`agent-gateway/web_connect.py` 将 `chat.ptc_activity` 纳入全量载荷透传白名单，避免 WebSocket 推送裁剪载荷。

## 验证证据

验证环境：Windows 11，Python 3.12.13（`D:\conda_envs\py312\python.exe` + `.venv\Lib\site-packages`），Rust `cargo build --release --offline` + 预编译 `rusty_v8` 152.2.0 静态库（`jiuwenswarm_ptc_v8.pyd`），2026-12-02。

1. **原生扩展编译（`packages/ptc-v8-native`）**：
   - 命令：`cargo build --manifest-path packages\ptc-v8-native\Cargo.toml --release --offline`
   - 结果：退出码 `0`（`Finished release profile [optimized] target(s) in 25.87s`），产出 `jiuwenswarm_ptc_v8.pyd`。
2. **JiuwenSwarm P0 单元测试（真 V8 原生扩展执行）**：
   - 命令：
     `D:\conda_envs\py312\python.exe -m pytest --noconftest -p pytest_asyncio.plugin -p no:cacheprovider -o addopts= -o asyncio_mode=auto -W default -v tests\unit_tests\agents\harness\ptc\test_ptc_config_and_gates.py tests\unit_tests\agents\harness\ptc\test_ptc_rail_and_history.py tests\unit_tests\agents\harness\ptc\test_ptc_runtime_v8.py`
   - 结果：**`16 passed in 19.25s`**（覆盖惰性加载、配置边界、P0 `full_access` 闸门、`AgentManager` 路由、`add_ability`/`remove_ability`、`AbilityManager.execute` 真实签名与跨会话隔离、`ToolCard(execution="client")`、`console.info`、`PTC-V-01/03/04/05/06/07/11/12/15/19`）。
3. **AgentGateway `I-01` 回归测试与边界守卫**：
   - 命令（`d:\orca\agent-gateway\feat-gateway-ptc-main-process`）：
     `D:\conda_envs\py312\python.exe -m pytest -p pytest_asyncio.plugin -p no:cacheprovider --noconftest -o addopts= -o asyncio_mode=auto -W default -v tests\unit_tests\gateway\test_ptc_mode_matrix.py tests\unit_tests\gateway\test_unknown_team_mode_rejection.py tests\unit_tests\gateway\test_minimal_mode.py`
   - 结果：**`71 passed in 9.60s`**（含 `web_connect._WEB_FULL_PAYLOAD_EVENT_TYPES` 透传验证）。
   - 反向依赖守卫：`D:\conda_envs\py312\python.exe scripts\check_no_jiuwenswarm_import.py` 仅命中既有基线 `workspace.py` 6 处，本次触及文件 0 新增命中。

## 2026-12-06 增量更新：P0 收口（PTC-V-10 / 专用 E2E）与 Web 前端 I-05

1. **`PTC-V-10` 取消链路接线与 Windows 孙进程树级联清理**：
   - 修复 `jiuwenswarm/agents/harness/ptc/manager.py` 的 `_cleanup_session_shell_processes` 导入路径，接入真实 `openjiuwen.core.sys_operation.shell_process_registry.kill_shell_processes_for_session_tree` 并补充 Windows 孙进程树预清理（`_kill_windows_descendants_for_session`）；新增零开销惰性函数 `cleanup_ptc_session_if_active`。
   - 修复 `PTCSubCallBridge.invoke_tool`（`bridge.py`）中因 `call_soon_threadsafe` 丢失 `ContextVar` 的问题，在每次子调用执行前显式绑定 `set_shell_session_id(session_id)` 并恢复。
   - 在 `jiuwenswarm/runtime/service.py::cancel_request` 与 `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py` per-session teardown 中接入 `cleanup_ptc_session_if_active(session_id, reason="user_stop")`。
   - 修复 `PTCRail.init(agent)` 未调用 `super().init(agent)` 导致真实 `AgentCallbackContext` 上缺失 `system_prompt_builder` 的缺陷。
2. **PTC 专用全链路 E2E 集成测试**：
   - 新增 `tests/integration/test_ptc_mode_e2e.py`，覆盖 `ptc.work.normal` 与 `ptc.code.normal` 下门控 → 真实 `AbilityManager` + `PTCRail` → `run_code` (`rusty_v8` 并发子调用) → `chat.ptc_activity` 事件流 → `history.jsonl` 持久化与 `_build_context_messages_from_history` 冷恢复隔离，以及 Gateway ↔ JiuwenSwarm 跨仓模式矩阵与缓存键隔离。
3. **Web 前端 `I-05` 实现**：
   - 模式矩阵与入口：`src/types/index.ts`、`src/features/planMode/wireMode.ts`（`ptc` 跟随工作区 `work`/`code` 输出 `ptc.work.normal`/`ptc.code.normal`，`supportsPlanMode('ptc') === false`）、`src/stores/sessionStore.ts`、`src/hooks/useWebSocket.ts`、`src/config/chatConfig.tsx`、`src/features/webui/presentation/conversations.ts`。
   - 开关与 P0 `full_access` 引导：`App.tsx` → `ChatPanel/index.tsx` → `InputArea.tsx` 透传 `serverConfig.ptc_enabled` / `ptc_requires_full_access`；开关关闭隐藏入口且历史 PTC 会话保持只读提示；P0 非 `full_access` 展示语义化提示横幅并拦截发送（不静默改权限或降级模式）。
   - 按 `run_id` 聚合卡片与历史回放：新增 `src/features/ptc/{ptcState.ts,ptcStore.ts,PtcRunCard.tsx}`，接入 `webClient.ts`（`PAUSABLE_STREAM_EVENTS`）、`useWebSocket.ts`、`historyRestore.ts`（历史只读回放与服务重启未决态标 `interrupted`）、`ToolGroupDisplay.tsx`；同步补齐 `src/i18n/locales/{zh,en}.json`。
4. **增量验证证据（2026-12-06）**：
   - JiuwenSwarm PTC 全量单测 + 专用 E2E（含 `PTC-V-10` 真实父/孙进程树清理）：**`20 passed in 16.55s`**。
   - AgentGateway 回归 + 反向 import 守卫：**`71 passed in 3.24s`**，0 新增违规 import。
   - 前端单测：`npm run test:ptc-frontend`（**`3 passed`**，含 `wireMode` + `PTC-V-16` 聚合/停止/重启回放）、`npm run test:i18n-locales`（**`7 passed`**）、`npm run test:permission-profiles`（**`2 passed`**）；`esbuild` 打包校验全部 8 个改动入口文件 **0 errors**。

## 2026-12-15 特性增量：跨脚本状态、输出治理与 Web Research 基准闭环

本次增量承接 benchmark 暴露的“只存不取”、`console.log` 双写、批量脚本局部失败及抓取预算失控问题，统一限定在本仓 PTC Harness、`packages/ptc-v8-native` 与本地 benchmark runner，不修改 agent-core、agent-gateway 或前端 UI，也不处理 C1 外层 rail/history 延迟：

1. **跨脚本状态与消融开关**：增加 append-only session store、原生 V8 `store`/`load`、事务式单轮暂存、配额与损坏恢复；`JIUWENSWARM_PTC_STORE_ENABLED` 覆盖 `ptc.store_enabled`，并同步约束 prompt 暴露、运行时注入、Host storage 与 compaction 提醒。跨脚本存储只保留后续脚本会读取的中间态。
2. **输出通道与冻结 helpers**：`return` 只返回紧凑结构化结论，`console.*` 只报告短进度/告警，console 独立默认上限为 `3072` 字节；冻结纯 JS helpers 提供 `mapConcurrent`、`firstSuccess`、`parseResult`、`paginate`、`extractUrls` 与 `preview`。`mapConcurrent` 保留成功项索引/输入并显式归类失败，不把软错误字符串误当作成功数据。
3. **Web Research 基准约束**：本轮以本地 benchmark 实验验证抓取预算、软错误归类和 Gateway/DSH 环境边界；相关 benchmark 文件属于本地验证材料，不纳入本分支交付，文档仅保留约束与验证结论。

验证：新增软错误归类、prompt/helper/store 消融及 runner 预算参数测试；提交附带的开发记录包含 `cargo test`、PTC 定向测试与 runner selfcheck 结果。当前目标 worktree 的实际回归结果以本次交付中的测试命令输出为准；完整 T1–T5 实测仍未执行。

## 遗留与后续

- `I-06`（OTel 子调用 Span 与内存/耗时指标埋点）待 P1 实施。
- `I-07`（CI 多平台 maturin wheel 构建与 PyInstaller 打包集成）待 P1 实施。
- `I-08`（`agent-core` `ops.tool.check` 鸭子类型扩展）/ `I-09`（`PermissionFutureHolder` 实时审批续跑）待 P2 实施；`I-10`（Plan 模式联动）继续挂起。

- [关联设计 D-20261202-1105-ptc-mode](../designs/active/D_20261202_1105_ptc-mode/design.md)
