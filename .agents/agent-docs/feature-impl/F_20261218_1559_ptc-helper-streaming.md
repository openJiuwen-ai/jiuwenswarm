---
id: F_20261218_1559_ptc-helper-streaming
title: PTC helpers 按完成顺序流式产出
type: F
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - jiuwenswarm/agents/harness/ptc
  - packages/ptc-v8-native
files:
  - packages/ptc-v8-native/src/v8_engine.rs
  - jiuwenswarm/agents/harness/ptc/prompts.py
  - jiuwenswarm/agents/harness/ptc/tools.py
  - tests/unit_tests/agents/harness/ptc/test_ptc_store_v8.py
  - tests/unit_tests/agents/harness/ptc/test_ptc_rail_and_history.py
  - .agents/agent-docs/specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md
designs:
  - D-20261217-1531-ptc-mode-design
path_time: '15:59'
path_time_note: 保留原稳定 ID 和原文件名的分钟精度。
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；固定 Git 原稿见 migration_revision / migration_blob。
path_topic: ptc-helper-streaming
path_date: '2026-12-18'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261218_1559_ptc-helper-streaming.md
  migration_revision: 334c7e38a8123a24ea4d74da7678aec4b58f1491
  migration_blob: d18477e3d16fb90952d21f6112d1ab05c9340ebd
  migration_sha256: c33e7808ce9eb5ed3a339ee41fbc5b4ad0ada5dc51023838973b2ed27b7236db
- migration_source: .agents/agent-docs/features/F_20261218_1559_ptc-helper-streaming.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: d18477e3d16fb90952d21f6112d1ab05c9340ebd
  migration_sha256: c33e7808ce9eb5ed3a339ee41fbc5b4ad0ada5dc51023838973b2ed27b7236db
migration_source: .agents/agent-docs/features/F_20261218_1559_ptc-helper-streaming.md
migration_revision: 19547a49f30c641c6a7b946b1df5d5bef4c59056
migration_blob: d18477e3d16fb90952d21f6112d1ab05c9340ebd
migration_sha256: c33e7808ce9eb5ed3a339ee41fbc5b4ad0ada5dc51023838973b2ed27b7236db
---

# PTC helpers 按完成顺序流式产出

## 关联依据

- 设计：`D-20261217-1531-ptc-mode-design`，同步更新仓外 PTC v2 设计和 `ptc-helpers` 优化方案。
- spec：`S_01_ptc-runtime-contract.md`。
- 日期：2026-12-18。
- 实际实施范围：新增冻结的 `helpers.mapConcurrentStream`，按任务完成顺序产出结构化结果；同步 V8 声明、双语 Prompt、`run_code` 描述、行为测试和当前 spec。现有 `mapConcurrent` 的等待全部任务和按输入索引汇总语义不变。

## 决策归属与关系

这是现有 PTC helper 契约的局部新增。历史 `F_20261202_1605_ptc-mode-p0.md` 保留原有实现事实，不回写本次开发结果。

## 上下文与跨边界影响

脚本在 V8 bootstrap 中取得冻结的 `helpers`。`mapConcurrentStream` 只调度脚本传入的函数，不直接调用宿主工具，也不改变发现、权限或预算语义。每个流式结果保留 `index`、`item` 和成功值或压缩后的错误；消费者通过 `for await` 接收完成顺序结果。

## 实际实现与开发决策

- 复用现有输入校验、并发上限和错误压缩规则。
- 新增 `mapConcurrentStream(items, fn, concurrency?)`，并发参数限制为 `1..8`，默认 `8`。
- 使用独立的活动 Promise 表维护任务。每个任务完成后立即 `yield`，不会等待所有任务结束。
- 失败项作为 `{ ok: false, index, item, error }` 产出，不终止其他任务。
- 提前结束消费后不再启动新任务，但不承诺取消已经发出的宿主工具调用。
- 不给 `mapConcurrent` 增加联合返回类型或隐藏模式参数，避免破坏既有调用契约。

## 与设计的偏差

无。实现采用设计中确定的独立流式 helper，并补充了提前结束和宿主调用取消边界。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-18 / native Rust | Windows，Rust `1.100.1`，`v8=152.2.0` | `cargo test --manifest-path packages/ptc-v8-native/Cargo.toml` | 通过，2 passed | linker 输出既有 `LNK4098` warning，无失败 |
| 2026-12-18 / V8 流式行为 | Windows，临时 wheel 通过 `PYTHONPATH` 加载当前源码构建 | `uv run pytest tests/unit_tests/agents/harness/ptc/test_ptc_store_v8.py::test_frozen_helpers_map_concurrent_stream_yields_completion_order -q` | 测试主体通过，输出 `PASSED` | Windows connector 清理阶段未退出，手动停止进程；不影响已输出的测试结果 |
| 2026-12-18 / 既有 helper 回归 | 同上 | `uv run pytest tests/unit_tests/agents/harness/ptc/test_ptc_store_v8.py::test_frozen_helpers_cover_common_ptc_control_flow -q` | 测试主体通过，输出 `PASSED` | 同上 |
| 2026-12-18 / Prompt 契约 | Windows，PTC 测试开关开启 | `uv run pytest tests/unit_tests/agents/harness/ptc/test_ptc_rail_and_history.py::test_ptc_prompts_enforce_batching_concurrency_session_discovery_and_single_run -q` | 测试主体通过，输出 `PASSED` | 同上 |
| 2026-12-18 / 文档索引检查 | 当前 worktree | `python -B .agents/skills/jw-design/scripts/sync_documents.py --check` | 未通过 | 既有 `F_20261209_1122_mcp-api-v2.md` 的空 `designs` 列表缺少 `design_note`，与本次文件无关 |

### 可见行为、副作用与证据有效范围

真实 V8 垂直切片观察到结果顺序为失败项 `1`、成功项 `2`、成功项 `0`，证明结果按完成顺序产出，单项失败不终止流。测试通过临时构建的 native wheel 加载当前源码，未覆盖发布 wheel 或完整服务进程。

## 验证结论

- 已证明范围：native Rust 编译和既有 Rust 单测通过；真实 V8 流式 helper 行为通过；既有 helper 行为和双语 Prompt 契约通过。
- 未覆盖或未通过的承诺：未执行完整仓库测试、PTC benchmark、宿主工具取消验证和跨平台 wheel 验证；文档全仓检查受既有 feature 元数据问题阻断。
- 可支持的交付判断：本次代码范围满足流式 helper 的实现和定向行为验收，Windows connector 清理问题仍需单独处理。

## 覆盖与资料同步

已盘点 `v8_engine.rs` 的 bootstrap、PTC Prompt/工具描述、native V8 测试和当前 runtime spec。已同步仓库 spec，以及仓外 PTC v2 设计和优化方案的对应章节。未修改历史 feature 记录、AgentCore、Gateway 或前端。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 已发出的宿主工具调用没有通用取消承诺 | 当前工具 Promise 没有统一 AbortSignal 契约 | 提前跳出只停止后续调度；已启动调用仍可能完成 | 宿主工具提供统一取消协议后，再设计流式 helper 的取消选项并补回归 |
| Windows PTC 测试进程在通过后未正常退出 | 既有 connector 清理环境问题，本次未改变其生命周期 | 已读取并记录测试主体 `PASSED`，完整退出码证据缺失 | 单独定位 connector pool 清理，修复后重跑完整 PTC 定向套件 |
| 全仓文档检查已有元数据错误 | 与本次 feature 无关，按范围未修复 | 不影响本次 spec 正文，但全仓检查仍失败 | 修复 `F_20261209_1122_mcp-api-v2.md` 的 `design_note` 后重跑检查 |
