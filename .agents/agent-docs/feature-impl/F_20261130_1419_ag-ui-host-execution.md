---
id: F_20261130_1419_ag-ui-host-execution
title: AG-UI 应用调用与客户端工具恢复
type: F
author: yukuanj
author_email: jiayukuan@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/agents/harness/common/rails
files:
  - jiuwenswarm/runtime/app_role.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/runtime/client_tools.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/request_completion.py
  - jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py
  - tests/unit_tests/runtime/test_client_execution.py
designs: []
design_note: 本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。
path_time: '14:19'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261130_1419_ag-ui-host-execution.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: ag-ui-host-execution
path_date: '2026-11-30'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261130_1419_ag-ui-host-execution.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: d11ba6502c4e67f16de5bd846220de52bc70c30b
  migration_sha256: ac8ccaeb8e23d4f551ab8a99a970016b483aa57038b304ad1f2f518725fb15e3
- migration_source: .agents/agent-docs/features/F_20261130_1419_ag-ui-host-execution.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: d11ba6502c4e67f16de5bd846220de52bc70c30b
  migration_sha256: ac8ccaeb8e23d4f551ab8a99a970016b483aa57038b304ad1f2f518725fb15e3
migration_source: .agents/agent-docs/features/F_20261130_1419_ag-ui-host-execution.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: d11ba6502c4e67f16de5bd846220de52bc70c30b
migration_sha256: ac8ccaeb8e23d4f551ab8a99a970016b483aa57038b304ad1f2f518725fb15e3
---

# AG-UI 应用调用与客户端工具恢复

应用通过 Gateway 的 `POST /api/ag-ui/run` 发起一轮调用。Gateway 负责浏览器接入、按调用身份和 `threadId` 关联会话，并将宿主事件转换为 SSE。JiuwenSwarm 负责模型执行、应用工具等待与恢复，以及可供 Gateway 判断本轮结果的执行状态。实现提交为 `323b3f2b0` 和 `e9c470e87`，初始 Gateway 依赖为 `8fc3c877469dcc46bfaa57579340b6bac5595449`。变基到 `b2e37c55e` 后采用上游的 `83485a77de610ef75b070f339902e3dc1a48a4fd`，该版本包含上述 AG-UI 提交，并提供定时任务保护所需的 `get_gateway_cron_dir`。[应用接入指南](../../../docs/zh/AG-UI.md)

## 实现与取舍

- **区分会话配置与单轮输入。** Gateway 创建 AG-UI 会话时只传入创建令牌，模型由宿主配置选择。宿主向模型提供固定的通用应用提示词。应用的 `state` 和 `context` 只供当前执行或恢复时使用，避免把可能已过期的应用状态带入后续对话。
- **限定角色指令的执行配置。** `role_instructions` 仅用于 `app_role`。默认配置收到非空值时拒绝创建，避免接受并持久化不参与模型输入的配置。
- **按批次恢复客户端工具。** 每轮重新声明应用工具，宿主保留后端工具并检查重名。模型发起应用工具调用后，宿主保存等待点并返回 `waiting_client_tools`。应用在同一会话用新的 `runId` 一次回传整批结果，以调用 ID 对齐。宿主可从持久化的等待点恢复，拒绝缺失、重复或未知的结果。应用工具仅对当前主 Agent 可见。
- **用显式终态结束一轮执行。** 宿主在检查点和历史写入得到确认后才报告成功，Gateway 据此区分 `completed`、`waiting_client_tools` 与失败。这样，应用收到工具调用后可以明确判断何时提交结果。
- **按目标取消并保留重试能力。** 宿主核对目标请求及执行标识，避免迟到的取消清除下一轮等待点。取消检查点提交失败时返回未确认，调用方可以重试。断连清理排除当前任务和已完成任务，仍有任务未退出时记录告警，保留原调用的取消语义。

## 验证范围

2026-11-30 在 `e9c470e87` 加本地工作区修改的候选上，六个相关测试文件合跑通过 299 项，另一次运行时回归使用两个 pytest worker，通过 348 项。两次运行的范围有重叠。

宿主用例覆盖工具等待点冷重开、整批恢复校验、迟到取消保护、取消提交失败后重试，以及从 SQLite 检查点独立检查单轮应用数据的持久化边界。这些结果覆盖本地宿主行为。真实浏览器经 Gateway 的 SSE 联调和完整 CI 结果仍待验证。[宿主执行测试](../../../tests/unit_tests/runtime/test_client_execution.py)

2026-12-04 以锁定的 Gateway `1055ba2991c6aa5be523735e6c5a6f2630456bc6` 和 agent-core `a3153f529f70af16ec3576f2a289a3845f28dce3` 源码运行定向回归。Gateway 的 80 项路由与协议用例通过。创建会话的 E2A 信封只含 `create_token`。按环境变量启动路由时，两个允许来源的预检均返回 204，未列入的来源在会话创建前收到 403。JiuwenSwarm 的客户端执行、会话创建和创建入口测试共 89 项通过。脚本模型收到通用提示词，存量会话中的角色指令未进入模型输入。真实浏览器与模型的端到端联调待验证。

同日收紧创建校验。默认执行配置收到非空 `role_instructions` 时，在领取会话前返回 `BAD_REQUEST`。使用 Gateway `1055ba2991c6aa5be523735e6c5a6f2630456bc6` 和 agent-core `a1d7a76b50db382188110d4f4482ce19783ec2bb` 验证 AgentServer 创建边界、客户端执行、会话创建和 app-role，共 96 项通过。
