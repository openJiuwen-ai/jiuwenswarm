---
id: F_20261213_1214_first-turn-read-dedup
title: 首轮会话读取、共享工具注册与项目记忆 Git 查询去重
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [jiuwenswarm/server/runtime/session, jiuwenswarm/agents/harness/common/rails/project_memory, jiuwenswarm/runtime, jiuwenswarm/server/runtime/agent_adapter]
files: [jiuwenswarm/server/runtime/session/lifecycle.py, jiuwenswarm/agents/harness/common/rails/project_memory/files.py, tests/unit_tests/server/test_runtime_owner_identity.py, tests/unit_tests/agentserver/rails/test_project_memory_rail.py, jiuwenswarm/runtime/session_provisioner.py, jiuwenswarm/server/runtime/session/session_metadata.py, jiuwenswarm/server/runtime/agent_adapter/interface_deep.py, tests/unit_tests/runtime/test_session_create_provisioner.py, tests/unit_tests/agentserver/test_eval_mode_assembly.py, tests/unit_tests/agentserver/test_deep_adapter_tool_ownership.py]
designs: []
design_note: 沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261213_1214_first-turn-read-dedup.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: afc646ffcaa856f27e339a1550a7321e39a18c39
  migration_sha256: 8161eb9d7c7b4d81c905e0185cb2944869106bd9a382c335d4899b38b04f0ea5
migration_source: .agents/agent-docs/features/F_20261213_1214_first-turn-read-dedup.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: c6856bca21a447d04a96586b419a9027953d92da
migration_sha256: 9e88a22c2c2ca4d4bb1091d225b06e9ec8087ef6c84de150c0275409d1320b12
---

# 首轮会话读取、共享工具注册与项目记忆 Git 查询去重

延续 [首轮性能优化](F_20261212_1411_first-turn-performance.md)，基线为 releases/0.2.10 的 80142eecbc。

## 实现与边界

- 三种模式的 claim_runtime 在同一会话资源锁内只读取一次会话状态，供生命周期检查、运行时归属检查和修订写入复用。保留项目校验、进程身份检查、原子替换和刷盘。锁外调用 guard 和 assert_runtime_owner 时仍各自读取最新状态。
- Code 项目记忆发现用一次 git rev-parse 查询工作树根和共享 Git 目录。输出行数有歧义时分开查询，兼容含换行的路径。没有增加跨会话缓存，也没有改变项目记忆的搜索范围。
- 保留模型前快照、历史记录、权限、MCP 协调和提示词可见的 Git 状态。跳过快照会削弱恢复能力，异步发布 Code 运行态可能改变首轮提示词，本次均未采用。

## 验证

Windows、项目 .venv、推荐关闭、本地流式模型桩。每组先预热两轮，所有计入的新会话均命中预热池。从 Worker 分派 session.create 到主对话 HTTP 发送入口计时，包含本机创建回执到立即发送 chat.send 的间隔，排除模型响应时间。

Code 评测关闭，改动前后各 12 个样本。项目记忆回调 P50 从 48.5 ms 降至 27.6 ms，全程 P50 从 334.1 ms 降至 324.7 ms。分批测量存在环境波动。

Work 和 Normal 开启评测，同进程交替执行原三次读取与新一次读取，每种各 8 个有效样本。全程 P50 分别为 Work 152.9 → 155.8 ms、Normal 56.7 → 56.6 ms。仅确认减少两次会话状态读取，未观察到稳定的端到端提速。

定向测试 7 项通过，覆盖状态读取次数、修订与代次保留、生命周期和存活归属拒绝、Git 查询合并、异常输出回退、查询失败和嵌套工作树。另用真实 Git 核对仓库根、子目录、带空格的临时仓库和非仓库。未验证其他操作系统、真实模型或多轮工具执行。

## 并发首轮补充

- 创建回执和同 token 重试从同一份元数据提取权限选择与装备。Work、Code 在会话锁内复用未跨等待点的角色读取结果，清理、绑定查询或成员专用读取之后仍重新读取。保留原有适配器生命周期和 MCP 协调。
- 评测时仍验证已保存的权限选择、检查已安装子实例的自动权限状态，省去仅用于协调权限重载的配置读取。Work 评测无智能权限生命周期时合并工具检查与系统操作注册，保留单槽互斥、过期实例修复和取消时的资源交接。
- 试验过在线程中执行元数据初始化。同项目仍需争用文件锁，16 并发分批测量未显示整体收益，已撤回该实验。未引入限流、变更预热容量或裁剪快照。
- 本轮定向验证 13 项通过，覆盖创建、重试、失败补偿、工具修复、取消和权限输入。使用本地模型桩、独立 view_id、评测开启，预热两次后每批同时发起 16 个独立会话。通过临时进程内插桩切换本轮变更的方法体，A 为上一轮去重逻辑，B 为本轮逻辑。按 ABBA 和 BAAB 两种顺序各测四批，每侧共 64 个样本。每批一个会话命中预热池。

下表时间为 Worker 开始分派创建请求到主模型 HTTP 发送的毫秒数。吞吐按客户端整批开始到全部会话结束计算，单位为会话/秒。

| 模式 | P50 A → B | P90 A → B | 吞吐 A → B |
|---|---:|---:|---:|
| Work | 3715 → 3705 | 4584 → 4710 | 3.20 → 3.12 |
| Code | 3646 → 3633 | 4354 → 4298 | 3.28 → 3.31 |
| Normal | 988 → 984 | 1366 → 1370 | 6.82 → 6.99 |

Work 未命中预热时的注册锁申请从四次降至三次，累计等待 P50 从 1067 ms 降至 996 ms。三个模式的首请求 P50 变化均不足 1%，未能证明整体稳定提速。Work 的 P90 上升且吞吐略降，需关注长尾。以上结果仅适用于单 Worker、本地模型桩和当前并发规模。
