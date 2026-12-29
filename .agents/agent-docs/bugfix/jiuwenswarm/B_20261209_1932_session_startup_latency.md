---
id: B_20261209_1932_session_startup_latency
title: Work、Code、Minimal 新会话首条消息的前处理耗时
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/server/supervisor
  - jiuwenswarm/server/worker
  - jiuwenswarm/agents/harness/code
  - jiuwenswarm/agents/harness/common
  - jiuwenswarm/agents/harness/minimal
  - jiuwenswarm/common
  - jiuwenswarm/enterprise/config
  - jiuwenswarm/extensions_v2/event_handlers
files:
  - jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
  - jiuwenswarm/server/agent_ws_server.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/common/model_selection_store.py
  - jiuwenswarm/agents/harness/common/session_ops_service.py
  - jiuwenswarm/server/runtime/agent_manager.py
  - jiuwenswarm/server/runtime/model_compiler_adapter.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/session/history_io.py
  - jiuwenswarm/server/runtime/session/history_events.py
  - jiuwenswarm/server/runtime/session/history_stream.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - jiuwenswarm/server/worker/runtime_backend.py
  - jiuwenswarm/server/worker/runtime_bootstrap.py
  - jiuwenswarm/enterprise/config/preferred_language.py
  - jiuwenswarm/common/team_memory_binding.py
  - jiuwenswarm/extensions_v2/event_handlers/session_history.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/runtime/session/session_history_ops.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py
  - jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py
  - jiuwenswarm/server/runtime/session/context_snapshot.py
  - jiuwenswarm/server/runtime/session/history_artifacts.py
  - jiuwenswarm/server/runtime/session/project_store.py
  - jiuwenswarm/agents/harness/code/rails/agent_md_prompt_rail.py
  - jiuwenswarm/agents/harness/code/prompt/code_prompt_builder.py
  - jiuwenswarm/agents/harness/code/spec.py
  - jiuwenswarm/agents/harness/common/prompt/prompt_builder.py
  - jiuwenswarm/agents/harness/common/memory/plugin.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/agents/harness/minimal/spec.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/background_logging.py
  - jiuwenswarm/common/utils.py
designs: []
design_note: 根据本地首条消息性能分析和用户明确的开发任务实施局部修复。
---

# Work、Code、Minimal 新会话首条消息的前处理耗时

## 现象与修复决策

热进程新建会话时，Code 在每次模型请求前枚举工作目录及两层祖先，并为每个文件做类型检查。现在先按候选名称过滤，再检查候选类型。大小写、目录优先顺序、同层文件优先级和外部文件变更的发现时机保持原有行为。

Code 根 adapter 预注册 provider，并预渲染默认 Code 的固定提示词字符串。会话仍生成自己的 Spec、绑定 Workspace、权限、模型和历史。构建 DesignRail 时使用已有 Spec 配置，并在功能开启后导入组件。

Work 直接构造实际使用的提示词分段，工具装配共用初始化配置。三种模式每次解析系统操作时使用一次最新 sandbox 配置，确保 endpoint 和 runtime 来自同一份快照。权限判断和 preflight 注销顺序保持原有行为。局部装配明细降为 DEBUG，继续使用 Worker 已有的日志队列与源头脱敏。

## 验证

基线为 upstream releases/0.2.10 的 `6887ba7c9`。Windows、Python 3.11.15、openjiuwen 0.1.22，直接调用 adapter，记录到本地 mock 收到模型请求的时间。每组排除一次预热，剩余 20 个独立的新会话。每组都收到 20 个模型请求和 final，基线与候选的首条 system 消息及工具 schema 一致。

| 模式 | 基线 p50 / p95（ms） | 候选 p50 / p95（ms） |
| --- | ---: | ---: |
| Work | 269.5 / 292.4 | 271.3 / 290.4 |
| Code | 346.3 / 567.9 | 253.1 / 324.3 |
| Minimal | 63.1 / 70.0 | 55.6 / 58.8 |

Code 在临时目录的项目指令 rail 中位数从 94.9 ms 降至 8.0 ms，收益与目录规模有关。Work 工具装配内对配置的两次额外读取已消除，本轮首条消息总体耗时未显示稳定改善。定向 pytest 共 29 项通过，覆盖项目指令查找、Code Spec 构建、Minimal 工具 schema 和权限拒绝，以及 sandbox provider 选择和单次配置读取。

## 检视与复查

检视在候选 `187be0c15` 上确认，4 个绕过构造函数的 DesignRail 单测因缺少 `_code_spec_config_snapshot` 失败。修复后，快照属性不存在时回退到 `get_config()`，已绑定快照时使用快照。用项目 `.venv` 在隔离工作目录运行 `test_adapter_design_rail.py`，原 4 项和新增的 2 项快照反向配置用例全部通过。此轮复查只执行了该测试文件。

检视报告还记录了候选 `187be0c15` 的 `AgentRuntime` 对照，共 6 个场景通过，工具列表一致。热进程默认配置下，Work、Code 小目录、Minimal 的前处理 p50 分别减少约 5、8、3 ms。提示词缓存的渲染成本很小，Code 的主要收益随指令文件搜索的目录规模增长。

## 追加优化

YAML 缓存命中时，在构建独立返回树的同时解析环境变量，合并原来的两次遍历。原始配置读取继续返回独立副本。MCP 凭据占位符保持原文，调用方对 headers 或 env 的修改不会污染缓存。Code 在当轮装配复用一份配置，权限准入仍在原检查点独立读取。

Code 和 Minimal 复用静态工具与 rail 声明，Minimal 在根 adapter 注册 provider。会话仍创建自己的模型、工具实例、rails 和权限状态。指令扫描只为候选名称创建路径对象。日志仅在遇到可能的 JSON 时创建解码器，保留源头脱敏规则和现有异步写入路径。

沿用前述 adapter 到本地模型的口径，最终候选每模式 20 个热样本均收到模型请求和 final，首条 system 消息及工具 schema 与基线一致。

| 模式 | 基线 p50（ms） | 检视候选 p50（ms） | 最终候选 p50 / p95（ms） |
| --- | ---: | ---: | ---: |
| Work | 269.5 | 271.3 | 249.0 / 272.4 |
| Code | 346.3 | 253.1 | 220.0 / 289.4 |
| Minimal | 63.1 | 55.6 | 51.0 / 58.4 |

最终定向 pytest 结果为 176 项通过及 8 个子用例通过，覆盖配置缓存隔离与环境变量热更新、MCP 占位符、脱敏及后台日志、Code Spec 和 DesignRail、Minimal、Code 记忆及 AgentOS 配置分支。

最终候选通过 `AgentRuntime` 工具往返冒烟，每模式 3 个热会话均收到工具结果及 final。

## 首次上下文保存

以 `d4dcc05a5` 为基线续测。仅用于避开推测性历史读取的 hint 在首次快照发布前直接准备，减少一次生命周期锁与一次辅助文件的 fsync。快照正文仍先刷盘，经生命周期与历史边界校验后发布，再由原生 checkpoint 提交引用。短字符串按原编码输出为单个片段，快照少于或等于保留数量时省去排序和文件状态读取。Work 装配 CircuitBreakerRail 时复用装配配置，记忆插件负责的会话跳过外部记忆的配置读取。

Windows 本地 mock，Work 与 Code 前后各 40 个新会话。首条 system 消息和工具 schema 一致，所有会话收到最终回复。

| 模式 | 首条消息 p50（ms） | 首条消息 p95（ms） | 首次上下文保存 p50（ms） |
| --- | ---: | ---: | ---: |
| Work | 251.2 → 242.6 | 271.6 → 279.2 | 26.2 → 18.9 |
| Code | 220.4 → 216.7 | 296.0 → 299.3 | 25.6 → 18.4 |

Work 的 adapter 埋点覆盖范围内，配置读取从 10 次降到 8 次。定向 pytest 117 项通过，覆盖缺失 hint 时的快照读取、慢写入时并发追加与跨会话读取、快照轮转和原生 checkpoint。候选仍观察到 234–302 ms 的二代 GC，p95 未见改善。

## 预构建装配与模型路由配置复用

以 `5f756a452` 为基线。Work 根 adapter 在原有注册锁保护下预注册文档、归档和 diff 共七个共享工具，子会话直接使用既有卡片。工具缺失时按原注册规则补齐。Code 根 adapter 按配置预编译普通工具顺序和动态 rail 构建计划。缓存有界，以声明内容为键。自定义 Spec 或配置更新使用对应的声明，工具实例、rail 实例和权限状态仍按会话绑定。

新会话的模型组判定与首次模型目录查询复用同一份路由配置，免去额外的配置读取和整树复制。权限准入及实例装配继续在原检查点读取配置。定向 pytest 162 项通过，覆盖 Code Spec、Code rails、Work 工具注册及回退、模型选择、会话预热。

Windows 本地 mock 每组 40 个热会话，Work 和 Code 的首条 system 消息及工具 schema 前后一致，每个会话均走到 final。

`AgentRuntime` 工具往返冒烟覆盖 Work 和 Code，每个模式 3 个热会话均收到工具结果和 final。

| 模式 | 子 adapter 构建 p50（ms） | 首条消息 p50（ms） | 首条消息 p95（ms） |
| --- | ---: | ---: | ---: |
| Work | 97.9 → 89.3 | 242.6 → 220.5 | 279.2 → 240.0 |
| Code | 76.8 → 68.1 | 216.7 → 197.0 | 299.3 → 257.4 |

## Worker 链路复测

以 `c6598d586` 为基线。Work 根 adapter 预热中英固定提示词，提示词内容可复用，运行期的分段对象独立创建。默认 Code Spec 的 rail 与子代理装配复用已隔离的配置树，只复制各自覆盖的分支。自定义 Spec 继续使用原有隔离路径。

Work 在同一装配阶段复用 TTSE 和会话工具所需的 YAML 配置。Worker 将 Core 注册回调和 GLOBAL tag 两类明细定点降到 DEBUG，按记录来源和消息前缀匹配。权限审计、告警和源头脱敏沿用原流程。

真实 Windows Front 启动独立的常驻 Worker，通过 WebSocket 创建会话并发送消息，模型 API 指向本机 mock。每次冷启动使用独立数据目录，每侧 3 次。从启动 Front 到 WebSocket ACK 的中位数为 2.146 → 2.143 s，到首个会话创建成功的中位数为 11.660 → 11.377 s。样本量有限，冷启动结果仅供观察。定向测试通过 286 项。

热会话对照每侧每模式 40 个样本，以唯一消息标记关联首个模型请求，排除建议回复等后台模型请求。两侧 Work / Code / Minimal 的首个请求分别携带 19 / 19 / 3 个工具。

| 模式 | p50（ms） | p95（ms） | p99（ms） |
| --- | ---: | ---: | ---: |
| Work | 583.8 → 549.4 | 968.5 → 882.7 | 1121.7 → 1108.2 |
| Code | 650.0 → 619.4 | 674.6 → 639.3 | 697.6 → 1084.6 |
| Minimal | 189.8 → 176.2 | 200.9 → 186.3 | 204.3 → 192.6 |

40 个样本的最近秩 p99 等于最大值。候选的 Code 最大值升高，批次间延迟有波动。两类 Core 日志在基线合计输出 18,075 行，候选默认 INFO 口径下为 0 行。原始数据保存在本地 `tmp/perf_minimal/startup-worker/`。

## Code 首条消息分段优化

以 `e1fcae57d` 为基线。装备处理用一次新鲜的快照同时决定省略字段的默认插件和检查已卸载插件。托管插件解析契约时从同一份 manifest 取得版本。契约、版本、模型和现有绑定一致时，普通会话跳过重复装卸。专家、客户端应用、RSI 和有变更的插件仍走原装卸路径。

LOCAL sysop 跳过为计算 sandbox isolation key 而构造临时对象的步骤，实际注册、派生工具、引用计数及 sandbox 复用保持原行为。该轮性能测量使用目录候选名称缓存，最终实现见下文检视修正。

会话输入守卫安装、Code Graph 同步、Smart 权限校验前根据 SDK 状态去掉重复初始化，仍实际挂载并验证所需 rail。默认 Code 埋点显示，首请求前 SDK 初始化入口从 4 次降为 3 次，两侧完整初始化都只有 1 次，Core 执行轮次入口保留。

Windows adapter 到 mock 模型的对照，每格 24 个热进程新会话。每个会话均完成，首条 system 消息及工具 schema 一致。目录场景的差别是项目父目录是否额外包含 1800 个条目。

| 场景 | 首条模型请求 p50（ms） | 项目指令 rail p50（ms） | 装备处理 p50（ms） | sysop p50（ms） |
| --- | ---: | ---: | ---: | ---: |
| 普通目录 | 198.74 → 194.58 | 0.31 → 0.23 | 15.99 → 13.98 | 14.44 → 14.36 |
| 大父目录 | 198.81 → 198.15 | 1.86 → 0.25 | 15.81 → 14.68 | 14.53 → 14.54 |

sysop 阶段未测到明确收益。定向验证 283 项通过，覆盖项目指令发现、托管插件复用、装备装卸、sysop 生命周期、输入守卫、会话预热及 Code Smart 权限。真实 Windows Front / Worker 冒烟中，每种模式预热后 4 个新会话均成功收到对应的模型请求并完成。原始数据保存在本地 `tmp/perf_minimal/followup-five/`。

## 最新提交检视修正

Windows 上外部快速重命名项目指令文件时，目录时间戳可能保持不变。每次查找重新枚举目录，仅对名称匹配的条目检查文件类型，使下一次查找能立即看到外部创建、重命名或删除。POSIX 项目锁每次重试只读取一次单调时钟，用同一剩余时间判断超时和计算休眠时长，继续通过 `OSError` 报告超时。

使用 Windows 项目 `.venv` 运行项目指令和项目存储两个测试文件，76 项通过。用可控时钟复现 POSIX 截止时间边界，确认休眠参数为正且最终抛出预期的超时 `OSError`。前述性能数据来自修正前的候选。

## 遗留

其他平台和真实模型网络链路尚待测量。长尾归因和 GC 优化留待后续。

## 首轮的请求配置读取

以 `28a7be9f11` 为基线。分别在 Team 记忆、Auto 权限工作区解析前判断模式是否支持该能力。构建用户输入时复用配置快照作为首选语言的 YAML 回退，企业语言查询仍优先使用当前请求的 memo。配置读取继续沿用原有 YAML 文件戳缓存和环境变量解析。

评测开关开启且模式为 Normal 时，输入构建直接沿用 Normal 已有的关闭记忆规则，使用已绑定的本轮语言。独立入口未绑定语言时仍走 YAML 回退，沙箱配置仍在装配阶段读取。评测与常态入口继续沿用会话恢复、持久化、压缩和工作区校验。该轮基线的预热候选集合不包含 Normal，因此当时没有调整预热抢占。

Windows 项目 `.venv` 使用 E2A、独立数据目录及本机模型替身，每侧 30 个热进程新会话，评测开启且会话预热关闭。无埋点批次从 `session.create` 到首个匹配的模型 HTTP 请求，p50 从 113.6 到 112.4 ms，最近秩 p95 从 134.4 到 122.7 ms。两侧各 31 次首请求均携带 `bash` 和 `read_file`，含各自的进程首样本。非交错批次的延迟差异包含机器波动。调用点埋点中，从提交消息到首个模型 HTTP 的配置读取每轮从 7 次降到 3 次，基线和候选分别观察 3 和 12 个热样本。候选实测保存在本地 `tmp/normal-vs-dsh/fix10/` 和 `tmp/normal-vs-dsh/fix10-calls/`。

45 项定向用例通过，覆盖评测裁剪、语言回退与请求作用域、Team 记忆归属、Normal 模型切换和模型 HTTP 上的工具与图片输入，以及 Auto 权限工作区准入。 Work 和 Code 在相同评测服务入口各完成两轮模型 HTTP 冒烟，样本仅用于确认链路。

## 首请求的元数据、历史与客户端初始化

- 模型选择读取对已验证的持久化选择做有界复用，用完整路径及文件设备、身份、大小与时间戳识别替换。返回调用方副本，模型路由仍逐轮校验。通用会话元数据入口复用本次读取的生命周期状态。
- Front 记录失败历史版本、路由和 IPC 发出耗时，Runtime 和 adapter 分别记录执行准入、历史写入及输入准备。热样本的失败历史版本读取、IPC 发出和带准入检查的用户历史写入 p50 分别为 0.29、0.28 和 9.95 ms。IPC 数值仅覆盖 Front 的发送调用。
- 空历史检查在同一会话锁下检查已接受记录和磁盘。仅有本轮的用户消息时可提前结束恢复检查。JSONL 的首行位置由现有扫描器给出，避免重复打开文件；多行、早期历史、已有检查点和扫描异常沿用恢复路径。
- Worker 提前导入 OpenAI SDK。个人版评测 Worker 可预建已配置的默认 OpenAI 共享客户端，沿用 Core 的连接缓存，预热期间不发送请求。分组路由、其他 Provider 和每请求客户端保留按需初始化。
- 评测态在构建转录记录前应用已有的三种过程事件过滤。模型调用、流式输出、用量处理和完成记录继续沿用既有路径。

每批 Windows 本地 E2A 测试含 30 个热进程新会话，另外记录一个进程首样本。对比 amend 前的第一轮优化，关闭诊断日志时，创建到首个模型 HTTP 的 p50 / p95 从 112.4 / 122.7 ms 降至 106.8 / 117.0 ms。进程首样本从 822.5 降至 761.8 ms，本次每侧只有一个冷样本。31 个候选样本均在模型替身收到首请求，工具均为 `bash`、`read_file`。批次未交错，冷样本只供观察。结果保存在本地 `tmp/normal-vs-dsh/fix10-final/`。

75 项定向用例通过，覆盖模型选择替换及副本隔离、会话元数据跨进程、空历史与待落盘记录、评测历史过滤、Worker 装配、共享模型客户端缓存和 Normal 模型切换及图片输入。 Work 和 Code 各通过一轮服务端模型 HTTP 冒烟。

## 平台历史追加的写入回执

平台 `session.append` 经过原有事件策略和生命周期预检后进入同一 FIFO 写队列，由 writer 返回本条提交结果。请求异步等回执，提交期间仍可接收后续记录。阻塞注入覆盖了追加中的有序入队、取消等待、重复提交与失败回滚。消息计数、标题和人类用户消息的回推路由合并为一次元数据更新。跨会话消息及子代理记录继续保留原回推路由。

检查点提交仍在原位置等待。短历史的首尾锚点复用同一段读取，保持原有哈希格式，新旧快照均沿用相同的恢复校验。

Windows 项目 `.venv` 共通过 156 项定向测试。对照本轮变更前的 `7b8b3e9be5`，每批 30 个热进程 Normal 评测新会话，创建到首个本地模型 HTTP 请求 p50 / p95 从 106.8 / 117.0 ms 降至 100.1 / 109.2 ms。两批未交错，差异包含机器波动。双方进程首样本为 761.8 和 791.0 ms，单个样本仅供观察。原始结果保存在本地 `tmp/normal-vs-dsh/fix10-history/`。

## 评测 Normal 的模型调用前路径

评测 Normal 的流式 Rail 跳过模型前和工具轮次间的显式上下文检查点。整轮完成及原生中断仍走保存流程，压缩和流式事件继续执行。中途强杀 Worker 可能丢失当前模型窗口。常态继续按原有时点保存。[Normal 运行契约](../../../../jiuwenswarm/agents/harness/minimal/docs/specs/S_01_minimal-mode.md)

无工作区覆盖和交互回答的评测 Normal 流式消息可在历史提交期间准备输入。历史保存或策略拒绝优先反馈，模型调用仍等本条历史回执。无 MCP 能力的 Normal 适配器跳过 MCP 参数求值；评测日志保留请求标识，跳过正文预览。配额关闭时通用历史入口省去空转的配额线程派发，开启时沿用原门禁。

Windows 项目 `.venv`、本机模型替身，使用分离工作区中的 `baeb836086`，按基线、候选、候选、基线顺序跑四批。评测开启、预热关闭，每批 1 次进程首样本和 12 个热进程新会话。每侧 24 个热样本，从 `session.create` 到首个匹配模型 HTTP 的 p50 / p95 为 120.5 / 146.3 → 103.6 / 115.6 ms。提交首条消息后的 p50 为 109.8 → 92.9 ms。

候选开启现有预热池另测 9 轮，7 轮命中，命中样本的创建到模型 HTTP p50 / p95 为 78.8 / 87.5 ms。候选独立进程通过既有 `AgentRuntime.prepare_session_create`、`commit_session_provision` 和 `stream` 调用，同口径 30 个热样本为 85.6 / 104.0 ms。该组的初始化和会话回执路径与 E2A 不同，差值不能单独归因于 IPC。原始数据在本地 `tmp/normal-vs-dsh/ab-before*/`、`ab-after*/` 和 `fix10-direct/`。

46 项定向用例通过，覆盖评测与常态模型步检查点、输入并行与拒绝优先级、原生工具和图片请求、切换模型及平台历史提交。没有对运行中强杀后的恢复做专项实测。
