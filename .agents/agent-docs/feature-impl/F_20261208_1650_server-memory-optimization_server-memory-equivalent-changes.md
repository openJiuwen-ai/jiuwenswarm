---
id: F_20261208_1650_server-memory-equivalent-changes
title: Server 首批等价内存优化
type: F
author: kdgmpw
modules:
  - jiuwenswarm/server
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/office
files:
  - jiuwenswarm/server/startup_switches.py
  - jiuwenswarm/server/runtime/session/git_diff_status.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/office/contract.py
  - tests/unit_tests/server/test_http_server.py
  - tests/unit_tests/server/test_turn_diff_history.py
  - tests/unit_tests/test_session_history_jsonl_read.py
designs: [D-20261208-1641-server-memory-optimization]
path_time: '16:50'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261208_1650_server-memory-equivalent-changes.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: server-memory-optimization_server-memory-equivalent-changes
path_date: '2026-12-08'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261208_1650_server-memory-equivalent-changes.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 5f5d5f8538ebbc4d560eb3317405224134d739da
  migration_sha256: 734f7b8eb56bd64eb3b4ef5199d004a05c2164d9979f58e80b37eaecaee2093b
- migration_source: .agents/agent-docs/features/F_20261208_1650_server-memory-equivalent-changes.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 5f5d5f8538ebbc4d560eb3317405224134d739da
  migration_sha256: 734f7b8eb56bd64eb3b4ef5199d004a05c2164d9979f58e80b37eaecaee2093b
migration_source: .agents/agent-docs/features/F_20261208_1650_server-memory-equivalent-changes.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 5f5d5f8538ebbc4d560eb3317405224134d739da
migration_sha256: 734f7b8eb56bd64eb3b4ef5199d004a05c2164d9979f58e80b37eaecaee2093b
---

# Server 首批等价内存优化

## 实施与决策

Front 优先用现有轻量配置读取 WebSocket 开关。文件显式关闭 WebSocket 时再次走完整校验，保留原有的配置异常时默认开启行为。环境变量优先级和 mTLS 启动分支沿用原逻辑。

Git diff 的会话团队成员发现逐行读取 JSONL。流式入口与列表入口共用文件格式分派，沿用原有文件优先级、旧 JSON 兼容及损坏行处理。JSONL 读取中断时，列表入口返回空列表，流式入口传播异常，由团队成员查询丢弃部分结果。成员顺序和去重规则保持不变。

控制查询不加载运行期依赖。会话列表经 `client_attachments.registry` 读取 `office.contract`，后者在导入时拉起 `openjiuwen.core.foundation.tool` 和 `mcp`；启动改用轻量配置后，Symphony 及这批模块不再提前加载，首个 `session.list` 会在控制线程导入它们。`office.contract` 的 `ToolCard`、`ToolExecution`、`ToolExposure` 改为类型检查导入，并在契约解析和工具卡构建处局部导入，解析结果与工具卡行为不变，控制查询恢复零运行期依赖导入。

## 设计偏差与后续

团队库判定依赖 Gateway 的有效配置读取。当前读取会经原生运行时数据库包初始化，局部绕过会跳过 Gateway 的 dotenv 加载和配置校验。本批保留现有团队库初始化，后续由相应依赖提供轻量的有效配置入口。总体设计仍为草案。

## 验证

- Windows 项目 .venv，Python 3.11，临时配置目录，Core 使用锁定提交 `786194219701c7947e82c0cd449bb9f20d690bd2`。定向执行 WebSocket 开关及环境变量优先级、diff 历史根目录、JSONL 读取与中途失败共 18 项用例，全部通过。
- 同一环境执行 `tests/unit_tests/agentserver/test_agentserver_regressions.py::test_native_front_control_queries_do_not_load_runtime_dependencies`：修复前 `session.list` 观测到 `mcp` 和 `openjiuwen.core.*` 导入并失败，修复后四项控制查询均无禁止模块导入并通过；同批 `tests/unit_tests/office/test_contract.py` 53 项、`tests/unit_tests/server/test_http_server.py` 57 项通过。
- 同一 Windows 个人版空载环境，使用 `OPENBLAS_NUM_THREADS=1`。相比 develop `5efae5f9f9` 的 153.2 MiB，候选 Front 工作集为 94.1 MiB。Worker 到达就绪，测试进程均已清理。企业共享库、模型调用和长时间负载未覆盖。
- 63 MiB 合成 JSONL 独立复测，成员及顺序与基线相同。Python 分配峰值由 66.54 MiB 降至 0.072 MiB。该实验衡量单次分配，服务并发下的工作集待测。

- [关联设计 D-20261208-1641-server-memory-optimization](../designs/proposals/D_20261208_1641_server-memory-optimization/design.md)
