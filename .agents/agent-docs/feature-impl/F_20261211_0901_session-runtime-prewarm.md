---
id: F_20261211_0901_session-runtime-prewarm
title: Work、Code、Normal 新会话实例预热
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
designs: []
design_note: 依据用户确认的完整实例预热池方向实施。
modules: [jiuwenswarm/server/runtime, jiuwenswarm/server/worker, jiuwenswarm/runtime]
files: [jiuwenswarm/server/runtime/agent_warm_pool.py, jiuwenswarm/server/runtime/agent_manager.py, jiuwenswarm/server/runtime/agent_adapter/interface.py, jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py, jiuwenswarm/server/worker/capabilities.py, jiuwenswarm/runtime/session_provisioner.py]
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261211_0901_session-runtime-prewarm.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 5fb3d645141e09556657ed7457fdf3307f4472bd
  migration_sha256: f463efe406d5d417969d25c70625fe35d128b1e9cfa51c01dc0f8556c26d50df
migration_source: .agents/agent-docs/features/F_20261211_0901_session-runtime-prewarm.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 5fb3d645141e09556657ed7457fdf3307f4472bd
migration_sha256: f463efe406d5d417969d25c70625fe35d128b1e9cfa51c01dc0f8556c26d50df
---

# Work、Code、Normal 新会话实例预热

沿用 Worker 的会话预热池。启动时为常用组合构建独立会话运行时，成功领取后使用预分配的会话 ID 写入正式 metadata。每个槽只领取一次，后台在空闲时补充。

实施验收覆盖模式隔离、领取后实例复用、配置失效、正常冷路径及未领取槽的回收。首轮消息处理继续以实际输入为准。

## 实施取舍

个人版默认准备完整实例池，最多四个未领取实例。默认 Web Work、默认 Web Code、目录已知的 Normal 评测项目依次进入队列。Normal 默认使用 `default` 通道，可用 `JIUWENSWARM_NORMAL_PREWARM_CHANNEL` 指定实际通道。能力装配仍遵循评测配置。领取前核对默认模型、路由、通道和项目。已知项目的 Normal 复用预热时已绑定的工具、权限和系统操作。首轮才提供工作目录的 Normal 继续在有效目录确定后绑定。

沿用 `B_20261207_0902_swarm-request-latency` 中的预分配 ID、正式 metadata 交付、空闲补槽和临时目录回收。企业版继续使用已有共享资源预热策略。`JIUWENSWARM_AGENT_PREWARM=0` 可关闭预热。

## 验证

Windows 项目 `.venv` 定向运行预热池、会话创建和 Normal 首轮模型请求，67 项通过。真实 Front 启动独立 Worker，以隔离数据目录和本地 OpenAI 协议替身验证 `session.create` 到 `chat.send`。评测开关开启和关闭时，三个模式各一个样本均命中预热实例并进入模型 API。关闭预热的对照组均旁路并完成首轮模型调用。

| 模式 | 普通配置下 `session.create`（关闭 → 启用，ms） | 普通配置下 `chat.send` 至首个模型 HTTP 请求（关闭 → 启用，ms） |
| --- | ---: | ---: |
| Work | 19.6 → 13.3 | 1529.2 → 1123.6 |
| Code | 40.2 → 20.7 | 655.2 → 462.0 |
| Normal | 17.4 → 16.5 | 121.3 → 83.5 |

上述数据为每组单次冒烟样本。连续创建、并发突发、长尾延迟及额外内存尚待测量。

## Rail 预装配续修

在 Worker 填池阶段预先进行共享 Shell 能力探测。常规 Work 和 Code 预装默认记忆插件，并在可用时初始化其 Provider。已有明确目录的 Code 预热项目指令和项目记忆文件缓存，并提前启动已配置的 Code Graph。Normal 沿用完整实例预热，启动时注册自身工具和 Rail。

预热不写正式装配记录，不触发记忆召回、回写或会话提取。首轮按实际装备设置复用或替换插件，按当前项目目录和文件变更重新核验缓存。实际用户消息随后参与记忆检索、提示词和附件组装。Runtime Prompt 的时间及工作目录与跨会话消息队列沿用首轮读取。

25 项定向回归通过。记忆插件测试断言首轮沿用同一个绑定、启动不检索或写回、正式首轮仍能把召回内容送给模型。Code 指令测试在启动预读后重写文件，断言首轮使用最新版本。独立 Front / Worker 冒烟覆盖评测开关开启与关闭，三种模式均命中并调用本机模型替身。普通模式日志确认 Work 和 Code 的默认记忆插件在 `chat.send` 前已激活。普通配置两轮冒烟的首条模型请求分别为 Work 1059–1190 ms、Code 393–416 ms、Normal 88–94 ms。样本不足以确认整体延迟改善，Work 的输入相关记忆查询仍耗时约半秒。

## 检视修复

Normal 首轮复核沙箱端点和运行配置。发现变化后释放闲置实例并按当前配置重建。会话创建的幂等签名独立于当前预热资格，同一个 `create_token` 的原样重试沿用原会话 ID。Code 首轮重新读取项目指令正文，因此保留文件大小和修改时间的同步操作也能生效。

项目 `.venv` 的 4 项定向用例通过，覆盖 Normal 复用、沙箱启用后重建、预热资格变化后的幂等重试和首轮读取等长同时间戳的新指令。沙箱用例使用替身验证装配分支及首轮模型请求。

## 首轮 I/O 优化

Work 和 Code 的无项目目录分配一次解析任务根和注册表路径，并通过一次日期目录枚举识别占用的编号。分配仍检查会话标记，遇到并发占用时重新核对该编号。已有目录、旧版注册表迁移和会话创建日期继续沿用原有绑定规则。

三个模式的检查点共用一次线程调度，按原顺序推进历史游标和写入快照。模型调用前仍等待原生 Checkpointer 提交，保留恢复边界校验和原有快照清理顺序。诊断日志用 `history_snapshot_ms` 记录合并后的阶段。项目 `.venv` 中工作区、快照恢复与 Normal 首轮装配相关的 144 项用例通过。

Windows 上预置 160 个已分配目录后，两轮各 15 次的新目录分配中位数从 14.77–14.90 ms 降至 10.69–10.73 ms。开启评测开关，用干净的任务根目录、实际 Front / Worker 和本机模型替身对比优化前版本，每个版本、每种模式测 10 次。`chat.send` 到模型 HTTP 请求的中位数为 Work 176.7 → 177.0 ms、Code 192.4 → 191.6 ms、Normal 89.7 → 91.1 ms。这批样本的端到端收益不明确。优化前的第一个 Normal 样本未命中预热，其余样本均命中。
