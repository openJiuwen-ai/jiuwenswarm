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
  - docs/en/E2A-protocol.md
  - docs/zh/E2A-protocol.md
  - jiuwenswarm/common/model_selection_store.py
  - jiuwenswarm/common/config_panel/model_resource_handlers.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/handlers/bootstrap.py
  - jiuwenswarm/server/agent_ws_server.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/server/runtime/session/session_info.py
  - tests/unit_tests/agentserver/test_session_create_runtime_boundary.py
  - tests/unit_tests/runtime/test_session_create_provisioner.py
  - tests/unit_tests/server/test_session_metadata.py
  - tests/unit_tests/test_model_resource_fixes.py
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

## releases/0.2.10 回合适配

[PR !11912](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/11912) 的创建入口仍位于
`agent_ws_server.py` 和 `handlers/bootstrap.py`，对应 develop 后来拆分的 worker 入口；
不需要在本分支新增 `execution_requests.py`。上述文件清单按回合分支修正。

显式传模式时要求单模型是请求校验规则，不是旧数据的全局不变式。
旧请求省略模式时切换模型组或清空稳定选择，仍保留已保存模式；不能据此清除 Auto。
回合测试在既有测试文件中覆盖这些兼容路径，模式切换成功用例通过真实 store 独立读盘验证。


本轮回合检视：模式持久化、双向切换、初始化合并、陈旧快照、非法输入、写盘失败及相邻选择迁移测试
共 19 passed（22.75s）。扩大到完整 metadata 测试和相邻选择用例时为 164 passed、15 failed；
失败均因本地 openjiuwen 0.1.21 缺少 TodoTool，发布分支要求 0.1.22。
两条创建入口测试也受同一依赖阻塞，不能将上述通过项解释为创建链路已在本地通过。
本轮仅修改测试、回合记录和本功能索引，生产代码未变。
