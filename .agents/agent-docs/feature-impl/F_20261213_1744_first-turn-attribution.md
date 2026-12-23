---
id: F_20261213_1744_first-turn-attribution
title: 首轮配置复用、无项目目录扫描和性能归因
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
designs: []
design_note: 按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。
modules: [jiuwenswarm/common, jiuwenswarm/agents/harness/common, jiuwenswarm/server/runtime, jiuwenswarm/server/worker, scripts, tests/unit_tests, docs/en, docs/zh]
files: [docs/en/Configuration.md, docs/zh/配置信息.md, jiuwenswarm/agents/harness/common/rails/response_prompt_rail.py, jiuwenswarm/agents/harness/common/recommendation/prompt_suggestion.py, jiuwenswarm/common/config.py, jiuwenswarm/common/llm_provider_compat_patch.py, jiuwenswarm/common/projectless_workspace.py, jiuwenswarm/server/runtime/a2ui/integration.py, jiuwenswarm/server/runtime/agent_adapter/interface.py, jiuwenswarm/server/runtime/agent_adapter/interface_code.py, jiuwenswarm/server/runtime/agent_adapter/interface_deep.py, jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py, jiuwenswarm/server/runtime/agent_manager.py, jiuwenswarm/server/runtime/agent_warm_pool.py, jiuwenswarm/server/runtime/session/attach_notifications.py, jiuwenswarm/server/runtime/session/lifecycle.py, jiuwenswarm/server/runtime/session/recovery_budget.py, jiuwenswarm/server/runtime/session/session_metadata.py, jiuwenswarm/server/runtime/session/session_token_usage.py, jiuwenswarm/server/worker/callback_registry.py, jiuwenswarm/server/worker/dispatcher.py, jiuwenswarm/server/worker/main.py, jiuwenswarm/server/worker/service.py, scripts/first_turn_profile.py, tests/unit_tests/a2ui/test_integration_bridge.py, tests/unit_tests/agentserver/test_eval_mode_assembly.py, tests/unit_tests/agentserver/test_projectless_agent_workspace.py, tests/unit_tests/agentserver/test_session_token_usage.py, tests/unit_tests/agentserver/test_stable_git_facts_cache.py, tests/unit_tests/agentserver/test_worker_callback_registry.py, tests/unit_tests/extensions_v2/test_session_attach.py, tests/unit_tests/test_first_turn_performance.py, tests/unit_tests/test_llm_provider_compat_patch.py]
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261213_1744_first-turn-attribution.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 9bed717e2bab4ff7447cfb8fca9a80bb7f7568f5
  migration_sha256: 155118674d080f32095b7049fb1ec36ab345bb2809cb508e8c3c26c6c1aee485
migration_source: .agents/agent-docs/features/F_20261213_1744_first-turn-attribution.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: 9bed717e2bab4ff7447cfb8fca9a80bb7f7568f5
migration_sha256: 155118674d080f32095b7049fb1ec36ab345bb2809cb508e8c3c26c6c1aee485
---

# 首轮配置复用、无项目目录扫描和性能归因

## 第一轮实现及边界

- 在会话适配器串行装配和流式请求每次推进期间复用已校验的 YAML，退出时撤销子任务继承的快照。路径、文件身份、时间戳、大小或引用的环境变量变化会触发重读。消费者各持私有副本，模型覆盖逐次应用。AgentOS 外部节点配置和动态凭据保留实时读取。沙箱仍在每次解析时检查配置，保持独立的会话操作实例。
- 权限重载时沿用个人版语言快照，企业请求仍由语言服务解析。Code 初始化复用项目记忆配置。评测关闭下一轮输入建议，常态保留同意状态检查。已显式跳过 A2UI 的请求省去开关读取，其余请求保留原提示词。
- 无项目工作区按文件身份缓存最多 8192 个已读的会话标记，每次仍检查文件状态，匹配时再次打开确认。保留持久化注册表优先、恢复、空位顺序和并发创建冲突重试。
- 隔离压测进程中导入 scripts.first_turn_profile.install，传入 mark 和返回请求、会话标识的 identity。用进程号和任务号关联排队及执行。探针覆盖线程池、Rail 初始化与注册、工具索引、系统操作、GC 和 HTTP 连接事件。依赖当前 Core 内部接口，升级后需重验，生产启动不加载。

## 第一轮实验及取舍

基线 ef1859904c 与用户测量的 161b8f6 文件树一致。单并发 Code 评测下，原匿名慢任务为 resolve_runtime_workspace_paths。当天约 1129 个无项目目录，逐个读标记约 64 ms。现场复测工作区解析中位数约 67 → 39 ms。按相同会话标识统计，到首模型到达为止的配置读取中位数约 19 → 6 次。旧探针存在空会话标识，不能直接和全窗口的 26 次比较。

单项 Rail 初始化中位数最高约 3.7 ms，工具索引约 0.6 ms。Core 每次初始化后发布工具供后续 Rail 使用，保留有序初始化。HTTP/1.1 本地桩上评测 Code 的 12 次发送复用同一客户端，仍有 12 次 TCP 连接事件。常态 Code 观察到 24 次发送和 13 次连接。保留 Core 连接池所有权。启动前一次性强制回收约 247 ms，后续仍有长尾，已撤回该实验。保留 GC 观测，不冻结对象、不改变回收阈值。

## 第一轮验证

本地 trial3.py、预热关、模型桩、隔离任务目录。每种模式单并发 10 个样本，并发 16 各一波。156 次均收到 PONG。表内为 chat 到模型桩首请求 p50，单位 ms。未做交叠基线，所以不能直接由用户原始数据推算端到端收益。小样本下仍有二代 GC 长尾。

| 状态 | 并发 | Normal | Code | Work |
|---|---|---:|---:|---:|
| 评测 | 1 | 82.4 | 313.0 | 212.6 |
| 评测 | 16 | 910.9 | 3238.3 | 2624.5 |
| 常态 | 1 | 87.4 | 621.9 | 507.5 |
| 常态 | 16 | 1091.9 | 6926.0 | 5708.6 |

定向 pytest 覆盖首轮性能、配置缓存、评测装配、无项目工作区、权限生命周期、工具所有权、输入建议、Worker 生命周期、工具语言及 Rail 热更新。321 项通过，test_tool_goals_follow_ui_and_work_progress_follows_runtime 中 Work 和 Code 的两项中文 call_goal 描述断言失败，原始 HEAD 同样复现，未改变模型提示语义。权限热更新的重复读配置断言已修复。独立进程验证探针重复安装、任务配对和参数不写入名称。


## 第二轮实现与决策更新

以下结论更新第一轮的快照生命周期、GC 阈值及连接复用决策。第一轮实测作为历史记录保留。

- P1-1、P2-2。语言预取、输入和流式生产者共享 TurnConfigSnapshot。每次推进时绑定，交还调用方前重置 ContextVar，在关闭流时撤销共享快照。保留文件、环境依赖及调用方隔离。适配器装配单独建立短作用域，已处于本轮时复用。沙箱端点和权限刷新仍走原有入口。
- P1-2、P1-3。沿用执行器归因和工作区缓冲。Web 普通文本输入和不带协议标记的输出跳过 A2UI 查找。评测单智能体文本请求设置跳过交互提示的标记，保留显式客户端事件。修正第一轮日志引用未定义 enabled 可能引发的提示段清理，常态 Web 开启时仍注入提示词。
- P2-1。Code 将 Git 和运行态文件准备与 Rail、工具更新并行，在生成提示词前和异常退出时等待写入结束。Work 已有独立运行态写入任务。投机预热并行准备项目指令和项目记忆，取消时等待已开始的线程工作收尾。Core 的 Rail.init、工具发布、回调注册仍保持优先级顺序，直接并行会破坏下游 Rail 依赖。
- P3-1。仅专用 Worker 在首次准入时对使用默认设置、开启自动回收的 CPython 3.11 至 3.13 调整二代阈值，从 10 增至 100。低代阈值、显式回收、其他解释器和手工设置不变。减少全堆扫描次数会推迟老年代循环引用的回收。没有强制启动回收或冻结对象，长跑内存峰值仍需持续观测。
- P3-2。OpenAI SDK 收到 [DONE] 后可以提前关闭流。仅在 Core 构建的 HTTPX 异步客户端上，对 HTTP/1.1 固定长度、允许复用的成功 Chat Completions SSE，在已收到全部字节时先消费消息结束边界再交付最后一块。非末块不等待后续响应，分块传输、HTTP/2、提前取消仍按原路径处理。Core 保留客户端缓存、超时和销毁职责。适配涉及私有客户端工厂，依赖升级时需重验。

## 第二轮验证

以 ef1859904c 导出的源码为基线，使用同一个 .venv 和本地模型桩，关闭预热，分别隔离各批次工作区。最后一组按基线、最终候选、基线顺序执行，每轮 156 次请求，三轮共 468 次均收到 PONG。下表为 chat 至首个模型请求抵达的 p50，单位 ms。每组单并发取 10 个样本，16 并发取一波。两轮基线之差除以较小值低于 5% 才报告候选相对基线均值的耗时变化，负数表示耗时下降。单波小样本结果不代表线上吞吐量。

| 状态 | 并发 | 模式 | 基线一 | 候选 | 基线二 | 耗时变化 |
|---|---:|---|---:|---:|---:|---:|
| 评测 | 1 | Normal | 74.7 | 78.2 | 74.8 | +4.6% |
| 评测 | 1 | Code | 319.2 | 300.6 | 322.6 | -6.3% |
| 评测 | 1 | Work | 229.1 | 208.3 | 243.2 | 基线波动 |
| 评测 | 16 | Normal | 1159.8 | 909.1 | 1149.1 | -21.3% |
| 评测 | 16 | Code | 3062.8 | 2896.5 | 3151.2 | -6.8% |
| 评测 | 16 | Work | 3412.7 | 3135.5 | 2999.0 | 基线波动 |
| 常态 | 1 | Normal | 88.9 | 89.9 | 90.8 | +0.1% |
| 常态 | 1 | Code | 602.3 | 618.6 | 651.0 | 基线波动 |
| 常态 | 1 | Work | 521.7 | 500.1 | 534.2 | -5.3% |
| 常态 | 16 | Normal | 1003.5 | 1007.7 | 1099.7 | 基线波动 |
| 常态 | 16 | Code | 7135.9 | 6597.6 | 7063.0 | -7.1% |
| 常态 | 16 | Work | 5238.8 | 5145.0 | 6146.4 | 基线波动 |

评测 Normal 单并发 p50 增加约 3.5 ms，p95 从两轮基线的 352.0 / 356.8 ms 降到 85.6 ms。常态 Work 单并发 p95 仍达 952.8 ms，高于两次基线的 867.3 / 911.8 ms。每组只有 10 个单并发样本，此处 p95 是最大值。GC 调整不能保证消除长尾。

独立 HTTP/1.1 固定长度 SSE 探针按 request_id 从 chat 到首次发送统计。评测 Code、Work 各 10 个正式样本均读取 5 次配置，常态 Code 为 8 次。评测两种模式各自 12 次发送各建 1 次 TCP 连接。常态 Code 的探针覆盖 24 次发送和 1 次建连，服务端记录同一端口 12 次流式与 12 次非流式，另有 10 次非流式走另一端口。此处不能推广为所有后台请求共用单一连接。三组短跑在 Worker 就绪后均未观测到二代 GC。

第一次附加端口复核的本地日志锁在 GC 回调内重入，导致 Worker 心跳超时，换用可重入锁后复核成功。探针改为暂存最近 128 条慢回收记录并在后续常规探针上报，保留原时间戳。没有后续事件时末尾记录可能不输出。独立进程在持有非重入锁时强制回收，确认后续执行器探针能上报。

第二轮 415 项定向测试通过，包含配置隔离、跨任务流关闭、两态装配、权限生命周期、Rail 热更新、工作区、SSE 帧边界、A2UI、Worker 和预热。测试退出时 Windows 对扩展安装报告锁文件给出临时目录清理占用告警。第一轮复现的两项既有工具提示语言失败不在本轮测试集内。


## 第三轮八项优化

本轮相对 amend 前的 702746ca32 验证，最终合并为同一个提交。第二轮测量继续保留。

| 项目 | 实现与边界 |
|---|---|
| Git 查询 | 同目录的并发冷查询共用一个结果。不同目录先确认 Git 目录，只有同一工作树才共享稳定信息。并行读取用户名和候选引用，用一次过滤查询替代逐个执行分支探测。会话快照与 HEAD 校验保留，失败时清除在途任务。 |
| 无项目目录 | 只给服务端新生成且未被规范化或截断的 ID 一次性提示，最多保留 4096 条，5 分钟后失效。先查持久化注册表，首次分配使用按日期和目录身份校验的空位游标。竞争以 mkdir 结果为准，恢复、显式 ID 和没有提示的路径保留原标记扫描。 |
| 会话挂载 | 同视图重复事件提前返回。每个有效性检查在会话锁下复用生命周期版本和元数据，校验所属项目。仅首检构造上下文，扩展执行时及结束后重新检查删除、归档及团队状态。 |
| 用量 SQLite | 缺库直接返回空快照。表和索引已存在时跳过建表，去重成功才以 UPSERT 推进版本。同一事务创建分类和 token 列覆盖索引，旧库下次写入补齐。保留 WAL、DELETE 和缺失用量语义。实测无索引 GROUP BY 在 1 万行上更慢，最终保留两个按分类限定的聚合。 |
| 常态配置 | Worker 聊天准入与装配共享配置读，流式快照从准入结果初始化并单独关闭。Core 独立调度的响应 Rail 在本次模型调用内复用配置。文件状态和环境变化仍触发刷新。 |
| YAML | 优先使用 CSafeDumper，无 LibYAML 时回退 SafeDumper。先完成序列化再打开文件，保持 Unicode、字段顺序和安全类型限制。 |
| Rail 注册 | 外线程异步注册表操作在所有者循环下一次处理前共享一次线程安全唤醒，逐项保留上下文、异常、取消与回执。单个任务创建失败不影响其他调用。同步接口和框架逐个等待的 Rail 顺序不变。 |
| GC 长尾 | 专用 Worker 沿用第二轮阈值。分发任务清空且持续空闲 2 秒、没有排队请求并且二代计数达到 30 时主动回收。新任务和关闭会取消定时器，关闭自动 GC 或自定义阈值时跳过。已经开始的回收仍可能阻塞新到达的请求。 |

### 第三轮测试与实测

375 项定向测试通过。覆盖并发 Git 探测、序列化失败、目录分配与恢复、生命周期、用量兼容、跨线程上下文和取消、空闲回收、权限和热更新。此前工具语言测试的两项已知失败不在此测试集。

本机独立样本中，1100 个既有目录下的分配函数中位耗时从 34.849 ms 降到 0.625 ms，计时排除首次扫描。含 50 行 Git 状态的同一数据序列化中位耗时从 0.686 ms 降到 0.042 ms。常态单并发 profile 排除两次预跑后，首个模型发送前按请求 ID 统计，Code 10 次均读配置 2 次，Work 9 次读 2 次、1 次读 3 次。并发注册测试验证 8 个同时待处理的调用只唤醒一次。以上局部收益不能累加。

预热关，按基线、候选、基线顺序执行。三轮合计 468 个请求，均收到 PONG。单并发每轮每模式 10 个样本，16 并发每轮每模式 1 波。表中为 chat 至模型桩首次收到请求的 p50，单位 ms。基线差除以较小值达到 5% 时不计收益。耗时变化相对两轮基线均值，负数表示下降。对照后补强了注册任务创建失败处理、挂载复查及用量整数兼容，最终代码以定向测试复查。

| 状态 | 并发 | 模式 | 基线一 | 候选 | 基线二 | 耗时变化 |
|---|---:|---|---:|---:|---:|---:|
| 评测 | 1 | Normal | 79.2 | 79.7 | 78.9 | +0.8% |
| 评测 | 1 | Code | 298.8 | 256.0 | 305.0 | -15.2% |
| 评测 | 1 | Work | 209.4 | 201.6 | 207.8 | -3.4% |
| 评测 | 16 | Normal | 914.5 | 952.4 | 895.6 | +5.2% |
| 评测 | 16 | Code | 2764.0 | 2792.2 | 2858.1 | -0.7% |
| 评测 | 16 | Work | 3111.4 | 2845.7 | 3005.1 | -7.0% |
| 常态 | 1 | Normal | 91.3 | 92.3 | 92.1 | +0.7% |
| 常态 | 1 | Code | 634.0 | 563.6 | 626.6 | -10.6% |
| 常态 | 1 | Work | 517.9 | 489.2 | 495.2 | -3.4% |
| 常态 | 16 | Normal | 1048.9 | 982.7 | 984.4 | 基线波动 |
| 常态 | 16 | Code | 6499.9 | 6022.1 | 6350.1 | -6.3% |
| 常态 | 16 | Work | 4958.0 | 5061.9 | 5175.8 | -0.1% |

评测 Normal 的 16 并发首轮慢 5.2%。专项复测 180 个请求均收到 PONG，16 并发每轮改用 3 波，基线一、候选、基线二为 997.5、1001.3、1139.3 ms。两次基线差超过 5%，无法确认稳定回退或提升。常态 Work 单并发 p95 为 924.5 ms，仍有长尾。没有以缩短持久化流程或跳过权限复查换取时延。

## 第四轮实现与限制

- Normal 旧样本中，工具构建本身中位数约 0.21 ms，前置系统操作解析约 9.31 ms。三种模式在 Core 的系统操作模块内复用内置本地和沙箱文件、命令及代码方法的描述与参数结构。两个缓存各限 128 项，以未绑定函数为键，参数结构按次深复制。工具卡、绑定方法、工作目录和沙箱配置仍归各会话。此兼容处理依赖 Core 的模块引用及忽略 self 的参数提取规则，升级时需复核。
- 隔离诊断脚本拆分系统操作查询、创建和注册，补充 Code 权限采集、规格快照，以及 Work 注册锁等待与持有、Rail、子智能体、浏览器与 MCP 环境同步耗时。父段包含子段，不能直接累加。
- Work 没有已连接或连接中的 MCP 时省去凭据目录创建检查。旧对照三组尖峰在同一 Worker 的第 34 或 35 个请求出现，尚不能确定由 GC 触发。专用 Worker 在原有调优阈值下，二代计数达到 90 时将空闲等待从 2 秒缩至 10 ms，保留新任务取消、队列及关闭检查。已开始的回收可能延迟后续请求。
- 按用户要求本轮不执行测试或性能复测。前述历史数据不覆盖本轮变更，Code 间隙的实际构成和 Work 尾延迟改善幅度未验证。

### 第四轮外部复测与剩余归因

独立复测（trial3 计时加 profile 探针，同机本地桩，评测/常态各一轮 26+64 会话）确认第三轮各项：Code/Work 配置读取降至每轮 2/3 次，Work 最大执行器任务 38→23 ms（max 131→45），Work loop_lag 合计 16→3 ms，Normal 工具构建段 11.2→8.2 ms（sysop 反射缓存生效）。评测态三模式 c16 较上一候选再降 3.3%–5.3%，全部会话收到 final。第四轮触达面的定向回归 118 项通过；2 个 MOA adx 挂载断言失败在基线 ef1859904c 同样复现，为 Windows 路径映射既存问题，与本轮无关。

剩余项归因（Worker 侧探针修复后测得）：

- Code spec 前间隙约 12 ms 的构成：`ResourceMgr._register_sys_operation_tools` own 9.3 ms（Core 逐工具注册，反射已缓存后剩余）加约 3 ms 未标记装配段；`SysOperationSpec.resolve` 与构造均已在 1 ms 内。属 Core 注册职责，swarm 侧缓存已到边界，进一步压缩需 Core 为内置系统操作工具卡提供构建缓存。
- Work 常态单并发呈双峰：约六成会话命中投机预热（52–74 ms 到模型），其余 461–581 ms，其中 registry:held 83–102 ms（现场装配 sdk_initialize 等）加 registry:wait 18 ms（与投机预热争锁）加 create 尾段约 60 ms。改善需预热竞争策略的设计决策，不是无风险的局部代码修复。
- `_load_instance_config` 每会话一次约 15 ms 为快照 deepcopy 的设计成本（消费者各持私有副本契约）；改 copy-on-write 属设计变更，本轮不做。
- `httpx_send` 约 8 ms 中的 TCP 建连是本地 HTTP/1.0 桩的测量伪影：探针显示评测 12 次发送 12 次建连（桩逐请求关闭），而常态真实路径 24 次发送 1 次建连，连接复用已生效，生产不需要修复。
- Worker 侧探针注入脚手架的仓库根路径少算一级导致 Worker 未被插桩，已修正并复测；该脚手架不入库。
