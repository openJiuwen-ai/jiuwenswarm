---
id: B_20261228_1130_trajectory-usage-cache-bounds
title: 轨迹读取器 usage 缓存与锁随会话数无界增长导致内存线性泄漏
type: B
author: xuxiangdong1
author_email: xuxiangdong1@huawei.com
date: 2026-12-28
designs: []
design_note: 局部资源治理修复，无独立 D 文档；驱逐语义与锁分片取舍记录在修复决策节。
modules:
  - jiuwenswarm/observability
files:
  - jiuwenswarm/observability/store.py
  - tests/unit_tests/observability/test_trajectory_session_usage.py
---

# 轨迹读取器 usage 缓存与锁随会话数无界增长导致内存线性泄漏

## 现象与影响

`AsyncTrajectoryReader`（jiuwenswarm/observability/store.py）在 Worker 进程内
由 `TrajectoryHost` 长命持有（server/trajectory/host.py `reader_for` 缓存单
reader，仅 database_path 变化才重建）。其两个实例级字典随被查询过的会话数
无界增长、无任何驱逐：

- `_usage_locks: dict[str, asyncio.Lock]`——每次 `get_session_request_usage`
  对新会话 `setdefault` 一把锁，永不移除；
- `_usage_cache: dict[str, dict]`——每次查询写入该会话全量 usage facts
  （trace 粒度 dict），会话库被 retention/sweep 或会话删除后条目仍残留。

前端对每个打开过的会话轮询 `trajectory.usage.get`，长期运行的 Worker 随
查询过的会话数线性缓增内存（条目体积 = 会话全部 usage facts），只增不减。

## 根因

同类的 `_kvc_flags` 缓存有上限治理（`_KVC_FLAG_CACHE_LIMIT`，超限清空），
usage 的缓存与锁漏掉了同款治理；且 usage 条目远大于 kvc 布尔标记，不能照
搬"超限即清空"（上限边缘会抖动：清空后所有活跃会话的下次轮询都退化为
watermark=0 全量重建）。

## 修复决策

1. **`_usage_cache` 改 LRU（`collections.OrderedDict`），上限
   `_USAGE_CACHE_LIMIT = 128`**：命中时 `move_to_end`，写入时先 `pop` 再
   赋值（等效重插尾部），超限从最旧端 `popitem(last=False)` 驱逐。驱逐语义
   恒安全——被驱逐会话下次查询 cache miss，从 watermark=0 全量重建，结果
   与重建前一致；LRU 而非清空，避免上限边缘的全部缓存反复失效。
2. **`_usage_locks` 改固定分片锁（`tuple` × `_USAGE_LOCK_SHARDS = 16`）**，
   取锁 `hash(session_id) % 16`。锁条目**不可驱逐**：若两并发轮询同会话
   失去互斥，各自读到同一缓存快照后写回，落败方覆盖胜方的增量、且
   watermark 已推进，被丢 trace 永远不会被增量扫描追回——这是正确性问题
   而非性能问题。分片方案使锁数量恒定、零驱逐、零驱逐竞态；同会话恒落同
   桶保持互斥，不同会话偶发同桶只是无害的性能串行。
3. 上限取值：128 条缓存覆盖前端同时打开会话数的常见量级；锁 16 分片在
   轮询负载下的串行化代价可忽略（查询为轻量 SQLite 读）。

## 测试与验证

tests/unit_tests/observability/test_trajectory_session_usage.py：

1. `test_session_usage_reader_caches_are_bounded`：129 个会话逐个查询 →
   cache 稳定在上限 128、锁恒 16；基线（upstream/develop 25424987fa）两
   断言红（130/130）→ 修复绿；
2. `test_session_usage_cache_evicts_oldest_and_rebuilds`：LIMIT=2 下查
   a/b/c → 最旧 a 被驱逐；重查 a 从零重建且 usage 正确、缓存变 {c, a}；
   基线红（无驱逐）→ 修复绿；
3. `test_session_usage_reader_locks_are_sharded_and_stable`：分片池固定且
   16 把锁互不相同（防"全局单锁复制"退化）；由原
   `test_session_usage_reader_locks_are_session_isolated` 改写——原断言
   per-session 锁对象隔离在分片设计下不再成立（分片语义：同会话恒同锁、
   不同会话不保证异锁），原测试的防退化意图（防所有会话共用一把锁）由
   `set` 断言承接；基线红 → 修复绿；
4. `test_session_usage_concurrent_polls_stay_correct`：同会话两并发轮询
   结果一致且 facts 完整（分片互斥守卫）；基线绿（per-session 锁本就互斥）
   → 修复绿。

同文件既有用例 `test_session_usage_partitions_subjects_and_uses_physical_identity`
不涉缓存治理，修复前后均绿。observability 目录回归另行执行，结果见 PR 描述。
