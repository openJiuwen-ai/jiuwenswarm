---
id: B_20261209_1932_session_startup_latency
title: Work、Code、Minimal 新会话首条消息的前处理耗时
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/agents/harness/code
  - jiuwenswarm/agents/harness/common
  - jiuwenswarm/agents/harness/minimal
  - jiuwenswarm/common
files:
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
