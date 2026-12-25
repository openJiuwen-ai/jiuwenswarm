---
id: F_20261217_1148_project-session-index
title: 项目会话索引首次构建与查询回退
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [session-management, agent-server, web-ui]
files:
  - jiuwenswarm/server/runtime/gateway_adapter/session_adapter.py
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useSidebarMenu.tsx
  - jiuwenswarm/server/control/repositories/session_repository.py
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx
  - jiuwenswarm/server/front/router.py
  - jiuwenswarm/server/control/project_service.py
  - tests/unit_tests/server/test_project_sessions_stable_sort.py
  - jiuwenswarm/common/paths.py
  - jiuwenswarm/server/control/store/project_queries.py
  - jiuwenswarm/server/runtime/session/project_index.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/server/runtime/session/lifecycle.py
  - tests/unit_tests/server/test_project_index.py
designs: [D-20261217-1148-project-session-index]
path_time: '11:48'
path_time_note: 原稳定 ID 已声明分钟。
path_date_note: 保留最新 develop 原稿日期和分钟精度。
path_topic: project-session-index
path_date: '2026-12-17'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261217_1148_project-session-index.md
  migration_revision: c560431139f2b45edff6225410cdd8821db5a784
  migration_blob: 1998c736f4940b664bb8f0cd6968d89f937b3fc3
  migration_sha256: 3121cc307999d0f502d801c2caef843519560b0243fc32e57744606e311b8f0f
- migration_source: .agents/agent-docs/features/F_20261217_1148_project-session-index.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 1998c736f4940b664bb8f0cd6968d89f937b3fc3
  migration_sha256: 3121cc307999d0f502d801c2caef843519560b0243fc32e57744606e311b8f0f
migration_source: .agents/agent-docs/features/F_20261217_1148_project-session-index.md
migration_revision: 19547a49f30c641c6a7b946b1df5d5bef4c59056
migration_blob: 1998c736f4940b664bb8f0cd6968d89f937b3fc3
migration_sha256: 3121cc307999d0f502d801c2caef843519560b0243fc32e57744606e311b8f0f
---

# 项目会话索引首次构建与查询回退

[设计依据](../designs/active/D_20261217_1148_project-session-index/design.md)

## 使用和边界

Front 启动时自动后台校验索引，缺失时构建，已有索引复用未变化的条目。企业版逐个处理已有租户，新增租户首次查询时补建。项目列表、详情统计、会话分页、定时任务会话与置顶查询自动使用就绪索引。构建中或异常时走原扫描，旧数据无需迁移。

Front automatically validates or builds the index in the background at startup. Existing tenants are processed sequentially. New tenants start indexing on first query. Project statistics, pinned sessions, regular and scheduled session pages use the index when ready and fall back to scans otherwise. No configuration is required.

## 实施与验证

采用 32 个分片和一把按根目录隔离的发布锁。缓存按分片路径、摘要和文件属性区分。校验清单最后发布，部分更新会使旧摘要失效并触发回退，无须维护多套代次目录。每隔至少 10 秒由查询检查一个分片，低访问量下没有固定收敛时限。绕过写入钩子的修改可暂时影响统计。写入额外增加令牌落盘成本。

Windows 项目虚拟环境检视修订后运行 test_project_index.py、test_project_sessions_stable_sort.py、test_config_preparation_priority.py 及 test_session_metadata.py::TestSessionPinOptimization，共 37 项通过。取消开关前的本地测量采用 1000 条临时 Web 会话串行查询列表、置顶、20 条首屏分页，原扫描一轮 2697 ms，构建 1134 ms，索引三轮 30、24、23 ms，结果一致。未验证真实共享卷、多 Pod 和线上分位延迟。

## 单用户版复测

Windows 隔离实例使用 1000 条模拟会话，Vite 构建后用 Chrome 通过真实 WebSocket 连续创建四个项目。第四次创建的 project.get_sessions 从 7 次降为 1 次，四次弹窗关闭耗时分别为 105、95、104、106 ms。session.pin 置顶从原测 1026 ms 降至 27 ms，取消置顶也为 27 ms。重启后移走一个无元数据临时目录，下一次查询已清除对应条目，并保留仍在的旧会话。此前前端 workspace-store 的 31 项测试通过。

The sidebar loads newly expanded projects and retains explicit workspace refreshes. Pin ordering verifies indexed candidates against disk and falls back to scanning when needed. Missing temporary directories are pruned while existing legacy sessions stay available.


## 检视修订

单个 metadata.json 读取失败时保留与扫描相同的目录时间兜底，下次分片对账即使文件属性未变也重读。目录与元数据 ID 不同时，按目录定位源文件，仍返回原扫描的会话 ID。分页校验发现变化时，只刷新差异条目，数量不符时刷新该页候选。重新过滤和分页一次，仍冲突则回退扫描，保留可用索引。新增损坏文件、瞬时读取失败、ID 不一致及连续竞争回归测试。


## 置顶一致性与锁竞争复测

置顶重排回读已置顶和读取状态不确定的会话。索引和扫描两条路径遇到候选仍不可读时均在写入前终止，返回 PIN_METADATA_UNREADABLE 和双语提示键。清单锁忙时立即走扫描。相同根目录的并发展示请求共享进行中的快照，跟随请求最多等待 500 ms，置顶和分页重试独立取数。会话锁竞争时释放清单锁，分别等待 5 ms 和 10 ms 后重新尝试，仍冲突则扫描。

Windows 项目虚拟环境中使用 1000 条临时会话，8 线程同步请求项目列表，按轮次预先修改 0、5、50、100 条会话，分别运行 4、4、2、2 轮。中位耗时分别为 11.6、40.7、198.7、299.5 ms，96 次调用未回退。独立进程占用清单锁时约 0.37 ms 进入回退，含原扫描约 1092 ms。大量变更集中刷新和长时间跨进程持锁仍会增加延迟。前端工作区与语言资源测试分别通过 31 项和 8 项。

Pin ordering now checks uncertain candidates before writing. If a read still fails, the operation stops without changing the order. Concurrent display queries share an in-flight snapshot per root. A busy manifest lock triggers a scan immediately.

## 共享快照写后可见性

复现了查询发布期间置顶成功，后续查询复用旧空列表的问题。跟随请求现在先检查未消费令牌，再比较发布清单。令牌已被其他查询清除时，分片摘要的变化仍能识别过期快照。两种时序都在回归测试中验证。Worker 的公开入口原本已委托给控制层，旧的私有置顶方法也改为复用同一个处理器，三个入口均验证错误码和双语提示键。

Windows 临时目录 1000 条会话复测，8 路纯读中位数 11.7 ms，8 路查询和单次写入同步起跑 10 轮共 80 个查询，中位数 20.4 ms，未触发扫描。独立进程持锁时 0.37 ms 进入回退，含扫描约 961 ms。未验证多 Pod 文件可见性。
