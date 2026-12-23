# F_11 默认会话的首轮准备

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-21 |
| 范围 | `server/pipeline.py`、`server/runtime/chat_startup.py`、`server/runtime/agent_adapter/`、`common/mcp_config.py`、`extensions/loader.py` |
| 验证 | `tests/unit_tests/agentserver/test_office_chat_startup.py` 与 Core 的 JSONL、ExternalMemoryRail 用例 |
| 关联 spec | [S_03 Runtime Agent 管理](../specs/S_03_runtime-agent-management.md) |

## 执行顺序

1. 开启 Flash 且使用模拟模型时，公共预热入口将默认 agent 模式切换为 Flash。即使用户模型配置尚未加载，预热也能使用模拟模型完成一次流式调用。内部预热会话跳过用户历史和会话元数据写入。用户存储挂载后，在默认租户 OfficeClaw 流式对话的请求前钩子期间，只读检查 JSONL 路径。扩展发现按真实目录去重。
   模拟预热只影响内部请求。OfficeClaw 前台请求仍按原有路由选择，普通对话不会因全局开关自动切换为 Flash。
2. 钩子返回后重新检查路由和存储配置。未传模式时只读核对租户会话记录，团队、控制和后台请求跳过提前建连和预读。此时重新解析 JSONL 根目录并检测 SQLite 来源。首次打开前出现的旧库按迁移策略处理。如果已有活跃实例后才出现旧库，迁移开启时拒绝复用，重启后走迁移流程。提前读取会话，正式恢复通过同一检查点的会话锁等待读取结果。计划暂停探测未发现暂停时，JSONL 临时会话只关闭流，恢复分支仍持久化。
3. 同期最多提前查询四个远程 MCP 的工具清单。会话准备和工具注册时再次检查是否有后加入的连接配置。跳过注册表接管的同名服务、office-claw 和本地进程。请求号、服务名和配置一致才复用。工具过滤、注册和连接检查仍走原路径。
   SSE 和 Streamable HTTP 的预取连接由当前请求持有。首次申请连接时，只有工具清单已被消费、连接仍然存活且连接参数指纹一致，才交给请求连接池。凭据变化或强制重连会新建连接。会话适配器返回终帧前清理未移交的连接，请求提前退出时由外层作用域兜底。
4. 新 Flash 会话绑定租户、权限、线程和工作区后，在构造 DeepAgent 前启动 OfficeAce 云记忆初始化及召回。Core 优先使用本次调用的召回。跨任务复用要求请求号、会话和原始查询唯一匹配，无法区分时独立召回。首次模型调用最多等待原有的 300 ms。调用结束或前置钩子失败、取消时释放关联并取消未完成的召回。

5. 仅在匹配当前请求和检查点的 Flash 会话中，新任务的待办代际标记先同步写入内存。
   临时会话的 JSONL 提交与请求级 MCP 注册重叠，调用会话前等待写入结束。
   确认提交成功后只关闭流。未能确认成功时保留原有的会话收尾与重试，旧版 Core 仍走原有路径。
   提前退出或取消时由请求作用域收尾。续跑判断、轻量开关及写入失败时的告警策略不变。

## 边界与观测

首次创建 Flash 会话且使用本次准备的 JSONL 实例时，在构造 DeepAgent 前并行探测暂停文件的元数据。
探测不读取内容，不决定是否恢复。实际处理时仍先检查会话状态，必要时在线程池中直接打开文件读取最新内容。
文件不存在按未暂停处理。挂载层不缓存元数据时，提前探测可能没有收益。

| TIMING-V2 事件 | 统计口径 |
|---|---|
| `jsonl_inspect_start` → `before_chat_done` → `jsonl_inspect_joined` | 只读校验与请求钩子重叠，后段包含重新判断路由、调度和剩余等待。joined 记录消费结果的时刻，不能据此计算后台校验的净耗时 |
| `jsonl_inspect_joined` → `jsonl_preload_scheduled` | 重核目录和租户配置，取得同一根目录的检查点。存在旧库时还包括迁移 |
| `jsonl_preload_scheduled` → `jsonl_preload_start` → `jsonl_preload_end` | 前段是任务调度，后段包含取得会话句柄及首次加载，复用时可能无需加载 |
| `jsonl_load_start` → `jsonl_worker_start` → `jsonl_paths_ready` | 前段含线程池调度，后段含路径校验和引擎构造 |
| `jsonl_paths_ready` → `jsonl_writer_lock_acquired` → `jsonl_active_scan_start` | 打开锁文件并取得写锁，根目录缺失时包含创建。随后清理遗留快照临时文件 |
| `jsonl_active_scan_start` → `jsonl_active_scan_end` | 扫描活动段，含必要的截断修复 |
| `jsonl_active_scan_end` → 可选 `jsonl_archive_scan_start` → `jsonl_worker_end` | 活动段收尾。触发归档回退时，最后一段含枚举、读取和恢复收尾 |
| `jsonl_worker_end` → `jsonl_replay_start` → `jsonl_replay_end` → `jsonl_load_end` | 等事件循环恢复执行、重放记录、按需轮转快照与处理待生效状态 |
| `mcp_connector_start` → `mcp_connector_end` | 单个连接器在注册时等待清单的时间。prefetched 为真时只包含消费预取的剩余等待，失败结合原有告警核对 |
| `jsonl_restore_start` → `jsonl_handle_ready` → `jsonl_restore_end` | 取句柄及实际等待，随后恢复状态和输入。按同一会话、同一次 pre_run 配对 |
| `prepare_hook_start/end` | 按 hook 区分计划暂停、中断续接、待办清理。正常返回时有 end，异常结合告警核对 |
| `plan_pause_probe_start/end` 与 `plan_pause_read_start/end` | 前者是后台元数据探测，后者是消费时的读取，含线程调度。两组不可相加 |
| `todo_commit_start/end` 与 `todo_join_start/end` | 前者含提交和收尾，后者是调用方实际等待，可能与 MCP 注册重叠。异常需结合告警核对 |

Core 早期事件可能尚无请求上下文，request_id 为 `-`。按同进程、session_id 和时间窗口关联调度点。
同会话并发且不能唯一配对时保留未归属，不能把后台完整加载耗时当作首 token 阻塞时间。

Flash 配置补全按分支复制，配置覆盖只复用当前请求独占的副本。配置重新加载时仍复制调用方传入的配置。

只读目录和 Core 参数校验在请求前钩子开始前提交给线程池。钩子通过后重新核对配置，无迁移时复用已校验的参数，首次取写锁时按需建目录。预读任务在同步路由前获得一次调度机会，Core 直接提交线程池。通用检查点创建沿用原有取消和重试顺序。
配套 Core 在同一会话的首次预读和恢复之间共享引擎初始化。旧版 Core 未提供预读和提前召回接口时，沿用首次执行时恢复会话、模型回调时召回的路径。本地工作区提示词文件并发读取，按既定顺序拼接。远端沙箱沿用串行读取。

实例配置只复用未展开的内置 YAML 模板，文件版本变化后重新解析。环境变量和请求覆盖值每次独立解析。Core 的默认词表预热完成后，创建上下文无需再排队等线程加载词表。每个计数器仍持有独立的计数缓存。

企业版、非默认租户、定时任务和审批续接跳过上述请求入口的预读。显式存储目录与租户目录不一致时走适配器常规初始化。
Core 的云记忆提供方也可在正式调用时按原始查询发起召回。其他提供方沿用模型回调内召回。
分析 TIMING-V2 时，记忆初始化和召回可以与会话恢复重叠。按同一请求的实际时间区间判断重叠，禁止把各并行分支的耗时直接相加。
