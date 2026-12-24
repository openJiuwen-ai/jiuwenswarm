---
id: B_20261224_1147_trajectory-archive-recycle
title: 会话轨迹库 schema 归档目录无删除路径导致磁盘只增不减
type: B
author: xuxiangdong1
author_email: xuxiangdong1@huawei.com
date: 2026-12-24
designs: []
design_note: 修复 observability schema 归档生命周期缺陷，无独立 D 文档。
modules:
  - jiuwenswarm/observability
files:
  - jiuwenswarm/observability/config.py
  - jiuwenswarm/observability/sink.py
  - jiuwenswarm/observability/session_delete.py
  - jiuwenswarm/observability/store.py
  - tests/unit_tests/observability/test_session_trajectory_routing.py
  - tests/unit_tests/observability/test_trajectory_session_delete.py
  - tests/unit_tests/observability/test_trace_store.py
---

# 会话轨迹库 schema 归档目录无删除路径导致磁盘只增不减

## 现象

开启 `trajectory_ui.enabled` 后，数据根下 `.trace/sessions/` 的占用随时间单调增长，且不随会话删除或保留期清理回收。其中一个只增不减的来源是 schema 归档目录：当轨迹库的 schema 版本与当前代码不一致时，`TrajectoryStore` 会把旧库备份到 `<库名>.schema-<版本>.<时间戳>.<uuid>.archive` 兄弟目录再重建，而这些目录自创建起没有任何删除路径。

举例：一个会话库经历过一次 schema 升级，升级时生成了归档目录；之后该会话被用户删除（或被保留期清理），数据库三件套（`.sqlite3`/`-wal`/`-shm`）被删掉，归档目录却永久留下。每个归档目录内是一份完整的旧库副本，长期运行的安装会持续积累。

## 根因

归档目录的创建与删除在代码里不对称，有三条删除路径都只认数据库三件套、不认归档：

1. **commit 删除路径**：`sink.py` 的 `commit_session_delete`（有后端时）与 `session_delete.py` 的 `_delete_session_database`（无后端时）都只对 `database_files()` 返回的三件套做 `unlink`，归档原样留下。
2. **保留期清扫路径**：`sink.py` 的 `sweep_stale_databases` 按 mtime 删过期库，同样只删三件套。更关键的是，清扫末尾对分片目录做 `rmdir()`（目录非空则跳过），归档目录是分片内的住户，它的存在让 `rmdir` 永远失败——原注释「其他会话仍共享此分片目录」在归档场景下是误判，真正的住户是归档。
3. **归档自身**：`store.py` 的 `_archive_incompatible_database` 只管创建；docstring 明确写着 "never automatically expired"（永不自动过期），是有意的设计而非遗漏——但该设计只声明了归档不单独过期，没有声明归档随会话数据库回收，结果归档成了游离于所有生命周期之外的数据。

附带缺陷（同文件顺带修复）：归档创建过程中若 `connection.backup()` 失败，异常直接向上传播，已建出的归档目录和其中半写的 `.sqlite3` 文件残留在原地。下次升级会再生成一个新 uuid 的归档目录，残留不会被任何路径清理。

## 修复决策

归档的内容是被替换前的会话数据，因此归档的生命周期应当跟随会话数据库本身，而不是独立存在。据此定四个改动点：

1. **删除跟随会话**：`config.py` 新增 `database_archives(database_path)`（glob `<库名>.schema-*.archive`），两条 commit 删除路径（`commit_session_delete`、`_delete_session_database`）在删完三件套后对归档目录做 `rmtree`。
2. **清扫跟随会话 + 孤儿回收**：清扫删除某个库时同时删它的归档；清扫末尾增加孤儿回收 pass——归档目录从文件名反解出所属库（`<库名>.schema-` 之前的部分），所属库已不存在（上次删除被中断，或本修复之前的旧删除留下的）且该会话没有活跃 writer、归档已超过一个清扫周期的宽限期，就回收归档并尝试 `rmdir` 分片。两条守卫的理由见检视闭环 CR-001。
3. **retention_days=0 语义不变**：零保留期经既有早退分支整体禁用清扫，归档同样不被清扫触碰；无后端的 commit 删除路径不受 retention 影响，仍然删除（与本修复之前删除三件套的行为一致）。
4. **失败不留残留**：`_archive_incompatible_database` 的备份失败路径在传播异常前 `rmtree` 半写的归档目录（先 `archive.close()` 再删，Windows 上打开中的文件无法删除）。原库文件在备份成功之前从不被删除，该保证不变。

### 契约变更说明

既有测试 `test_stale_sweep_keeps_schema_archives`（清扫保留归档）钉死了旧契约，本修复将其替换为新契约测试并在此说明论证：

- 归档是会话数据的备份副本，不是独立资产；保留它的唯一意义是会话库不可用时的恢复参照。会话库被删除（用户显式删除或超保留期）后，归档失去了参照对象，继续保留只是占用。
- 「归档不单独过期」仍然成立：归档不按自身的 mtime 或创建时间过期，只随所属会话库的删除而回收；`retention_days=0` 下归档与库一起永久保留。
- 存量归档中属于仍在保留期内会话的，行为不变（清扫不触碰其库与归档）；只有库已消失的孤儿归档被回收。

## 检视闭环

- CR-001（孤儿回收仅凭"库文件此刻不存在"判定孤儿，而 `TrajectoryStore.initialize()` 在 writer 线程的"归档写好 → unlink 旧库 → 重建库文件"窗口内恰好呈现这个形态；清扫在 router 线程并发运行，会删掉刚生成的迁移备份——本次 schema 升级唯一的旧数据副本；进程在该窗口崩溃则重启后的清扫同样删掉唯一残留）：采纳双守卫——sibling 属于活跃 writer（`live` 集合）即跳过（writer 注册与清扫同在 router 线程，完整覆盖并发窗口）；归档 mtime 宽限期取一个清扫周期（`_ORPHAN_ARCHIVE_GRACE_SECONDS = 3600s`），刚写好的归档留给下一次清扫再判定。
- CR-002（归档删除 `rmtree(..., ignore_errors=True)` 静默吞错，删除可能报成功而归档仍在盘上，且无日志可查）：采纳，`config.py` 新增 `remove_database_archives` 统一三条删除路径的归档移除——rmtree 失败记 warning 并把残留留给下一次清扫重试，不再静默；三条删除路径的失败语义一致。
- 表述收紧（AIReview 指出）："存量孤儿归档在下一次清扫回收"在 `retention_days=0` 下不成立（清扫整体禁用），适用范围一节同步修正。

## 验证

环境：Windows 11，仓库根目录，`uv run pytest`。

- 红绿双向：5 个新用例在未修改源码上运行全部红（残留断言失败，O6 红证抓到真实残留目录 `residual.sqlite3.schema-3.2026....archive`），修复后全绿；1 个守卫用例（保留期内会话的归档不被清扫触碰）基线即绿、修复后仍绿。
  - `test_stale_sweep_deletes_schema_archives_with_database`（替换旧契约测试：清扫删除库及其归档与空分片）
  - `test_stale_sweep_keeps_archives_of_retained_databases`（守卫：保留期内归档不被动）
  - `test_stale_sweep_recycles_orphan_schema_archives`（孤儿回收；检视闭环后补充：归档目录 mtime 需老化超过宽限期）
  - `test_commit_session_delete_removes_schema_archives`（有后端 commit 删归档）
  - `test_commit_without_backend_removes_schema_archives`（无后端 commit 删归档）
  - `test_failed_schema_archive_removes_residual_directory`（备份失败清残留）
- 回归：`uv run pytest tests/unit_tests/observability/` 全量 303 passed。
- 检视闭环后新增 3 用例（红绿双向）：`test_stale_sweep_spares_orphan_archives_of_live_writers`（基线红：重建窗口形态——库文件不在、归档超宽限期、writer 在册——孤儿 pass 误删迁移备份）、`test_stale_sweep_spares_fresh_orphan_archives`（基线红：刚写好的孤儿归档无宽限期即被回收）、`test_commit_session_delete_reports_archive_removal_failure`（基线红：rmtree 失败静默无日志）；修复后全绿，全目录回归 306 passed。
- 未完成项：无。

## 适用范围

影响所有开启轨迹数据面的安装；对 `retention_days=0` 与未开启安装无行为变化。schema 归档自本修复起随会话库回收：库被清扫删除时其归档随之回收；孤儿归档（库已消失、无活跃 writer）在归档年龄超过一个清扫周期后的下一次清扫（启动或周期触发，最长间隔 `_STALE_DATABASE_SWEEP_INTERVAL_SECONDS`）时回收，`retention_days=0` 下清扫整体禁用、孤儿归档同样保留。
