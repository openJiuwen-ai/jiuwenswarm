---
id: F_20261205_0004_session-model-mode
title: 会话 Auto/Manual 选模模式持久化
type: F
author: slichengsong
author_email: slicheng.song@huawei.com
designs: []
design_note: 依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。
modules:
  - jiuwenswarm/common
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/common/model_selection_store.py
  - jiuwenswarm/common/config_panel/model_resource_handlers.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/handlers/bootstrap.py
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/server/runtime/session/session_info.py
path_time: 00:04
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261205_0004_session-model-mode.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: session-model-mode
path_date: '2026-12-05'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261205_0004_session-model-mode.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 02f8807d43e2c716d77393e716bce396402a10b3
  migration_sha256: 9b2edc897b965bf134571e517d69365b9a41c8dde8dde62675aec80d23232ef3
- migration_source: .agents/agent-docs/features/F_20261205_0004_session-model-mode.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 02f8807d43e2c716d77393e716bce396402a10b3
  migration_sha256: 9b2edc897b965bf134571e517d69365b9a41c8dde8dde62675aec80d23232ef3
migration_source: .agents/agent-docs/features/F_20261205_0004_session-model-mode.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 02f8807d43e2c716d77393e716bce396402a10b3
migration_sha256: 9b2edc897b965bf134571e517d69365b9a41c8dde8dde62675aec80d23232ef3
---

# 会话 Auto/Manual 选模模式持久化

## 依据与范围

实现 [Issue #7816](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7816)，交付见
[PR !11810](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/11810)。
设计来源为个人 spec-home 仓的 `specs/2026-12-02/01-auto-model-routing.md` §5.1、§8.1；
当前协议维护在仓库 `docs/zh/E2A-protocol.md` 与对应英文文档的“会话选模模式”一节。

本仓只保存客户端策略和实际模型引用。随机选择、负载感知、本地缓存以及跨端恢复交互由客户端负责。

## 实际实现与决策

创建双入口将可选 `model_mode` 传入 Runtime；新会话通过 metadata 首次原子写入同时发布模式和模型。
显式提交 `auto|manual` 时必须同时提供 `type=model` 的稳定选择；校验在写入前完成。
`session.selection.set` 在同一原子更新中保存二者，并回显显式提交的模式。
会话详情直接读取 metadata，列表通过 `to_session_info` 投影有效模式；历史会话不补默认值。

模式与模型是不同归属的字段。普通聊天更新模型选择时，不能把 Auto 改成 Manual，也不能删除 Auto。
因此 `owns_model_mode` 独立于 `owns_selection`：只有显式拥有模式字段的部分写入才能更新模式，
陈旧整份快照和省略模式的旧请求均保留磁盘上的已提交值。
旧请求仍可选择模型组；“显式策略必须带具体模型”是新请求校验规则，不把它扩大为禁止旧客户端模型组写入。
若按模型类型清空模式，会破坏设计 §5.1 的旧请求保留模式约定。

Web/AG-UI 的 `create_token` 重试命中已有会话时按既有幂等语义返回，不执行模式切换；
客户端应使用 `session.selection.set` 更新模式和模型。
TUI 显式 `requested_session_id` 复用路径不早退，后置选择更新同时保存模式。
`mode_written_at_create` 仅避免新建时重复写入，不能跳过 TUI 复用时的更新。

初始化传入显式策略时，使用仅拥有模式和模型选择的 merge 字段：
文件不存在则发布完整 metadata；若另一写入方已先发布文件，则仅合并显式策略，保留现有标题、计数等字段。
省略策略的初始化沿用既有行为。省略模式的 handler 与 provisioner 调用保留原两参数形态，
兼容既有 provider 和测试替身。

## 验证与证据

首轮提交 `fc46e2a8e` 的 4 文件定向验证为 101 passed；首轮 CI 随后暴露 3 项
`test_model_resource_fixes.py` 失败，根因为省略模式时仍给两参数替身传入 `model_mode=None`。
本次用原测试在修复前重现同样 3 项失败；初始化并发发布回归也在修复前失败（仍读到旧模式）。

TUI 覆盖合并到已有串行化用例：先 manual 创建，再 auto 复用，独立读盘确认模式与模型都更新。
兼容模型组覆盖合并到已有保留模式用例；仅新增 1 条初始化已发布文件的行为测试。
2026-12-05 修复后，在 agentos 容器内以 Codex 用户、Python 3.11.6 运行：

```bash
PYTHONPATH=. .venv/bin/python -m pytest \
  tests/unit_tests/server/test_model_selection_store.py \
  tests/unit_tests/runtime/test_session_create_provisioner.py \
  tests/unit_tests/agentserver/test_session_create_runtime_boundary.py \
  tests/unit_tests/server/test_session_metadata_write_options.py \
  tests/unit_tests/test_model_resource_fixes.py \
  -q -o addopts= --asyncio-mode=auto -o log_cli=false --durations=5
```

结果 **170 passed in 66.70s**。包含首轮 CI 失败的原用例，未修改它们的替身或断言。
仅定向单元验证，不将其扩展为远端 CI 或真实跨端通过。

## 偏差与限制

未改变原设计的客户端选模职责及旧请求兼容规则。
未执行真实模型调用、MindAgent-Client 跨端联调、跨节点共享存储验证或全仓回归。
首轮 CI 失败不等同于本次修复已通过远端流水线；以 PR 最新检查状态为准。
