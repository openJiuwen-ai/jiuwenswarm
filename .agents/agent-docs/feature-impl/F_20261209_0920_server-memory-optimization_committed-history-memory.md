---
id: F_20261209_0920_committed-history-memory
title: 已提交会话历史的读取峰值优化
type: F
author: kdgmpw

modules: [jiuwenswarm/server/runtime/session]
files:
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/server/runtime/session/session_statistics.py
  - tests/unit_tests/extensions_v2/test_session_usage_ops.py
designs: [D-20261208-1641-server-memory-optimization]
path_time: 09:20
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261209_0920_committed-history-memory.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: server-memory-optimization_committed-history-memory
path_date: '2026-12-09'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261209_0920_committed-history-memory.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 8a83c2f9710c70ce4255163d53c9ea11c6170776
  migration_sha256: 3905a43e7cef886181e5ba4af966e900ec371eaea1a348b9425389f4bbba0610
- migration_source: .agents/agent-docs/features/F_20261209_0920_committed-history-memory.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 8a83c2f9710c70ce4255163d53c9ea11c6170776
  migration_sha256: 3905a43e7cef886181e5ba4af966e900ec371eaea1a348b9425389f4bbba0610
migration_source: .agents/agent-docs/features/F_20261209_0920_committed-history-memory.md
migration_revision: c00546704a147e0364155407a446d2f5a50cdf01
migration_blob: 8a83c2f9710c70ce4255163d53c9ea11c6170776
migration_sha256: 3905a43e7cef886181e5ba4af966e900ec371eaea1a348b9425389f4bbba0610
---

# 已提交会话历史的读取峰值优化

## 实施决策

严格快照沿用已入队写入的屏障、文件锁、路径检查和格式选择。JSONL 逐行解析，保持记录、顺序及失败语义。列表消费者仍取得完整快照，旧 JSON 仍按原格式读取。严格读取与首批团队成员查询使用不同的错误策略，损坏行在严格读取中继续导致调用失败。

快照以锁内上下文提供：校验只在迭代结束时完成，因此提前退出或只取前缀会直接失败，不把部分记录当作成功结果。该上下文全程持有进程级文件锁，锁不可重入，使用方不得在其中调用其他历史读写入口。`session.turns` 与用量读取共用一个校验和异常映射入口，逐行严格解析器与宽容读取器并存，两者错误策略不同。

`session.turns` 在同一快照内统计，保留输入过滤、请求 ID 优先、历史记录 ID 其次的去重规则。没有 ID 的旧用户行各计一次。尾部损坏时返回原有失败类型。用量选择及消息投影仍由原消费者处理。

## 验证

- 基线为 develop `604bc2f8d`。Windows 项目 .venv、锁定 Core 源码和隔离配置下，`test_session_usage_ops.py` 与 `test_session_history_messages.py` 使用 pytest 的 `--asyncio-mode=auto`，80 项通过；连同 `test_session_history_ops.py`、`test_beta3_extension_merge_compatibility.py`、`test_session_history_jsonl_read.py` 共 170 项通过。覆盖真实入队记录、旧 JSON、损坏尾行、路径与迭代阶段读取失败、提前退出未消费、锁释放、写入超时、取消、用量和结构化消息。首次显式运行省略异步模式时，40 项通过、11 项在异步 fixture 初始化失败，调整模式后通过。
- 对 62.94 MiB、8,000 行的合成文件复测，三种路径都得到 800 个用户轮次。Python 分配峰值从基线严格快照的 192.76 MiB 降到候选严格快照的 66.50 MiB，候选 `session.turns` 为 0.18 MiB。

## 遗留

- 上述为独立进程测量，不代表并发负载中的工作集。扫描与聚合全程持有进程级 `FILE_LOCK`，写入路径的尾延迟影响尚未测量。

- [关联设计 D-20261208-1641-server-memory-optimization](../designs/proposals/D_20261208_1641_server-memory-optimization/design.md)
