---
id: B_20261210_1554_ag-ui-synthetic-final
title: AG-UI 客户端工具等待时的文本收尾冲突
type: B
author: yukuanj
author_email: jiayukuan@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_projection.py
  - tests/unit_tests/runtime/test_client_execution.py
designs: []
design_note: 局部修复，沿用宿主通过 execution.status 确认执行结果的契约。
---

# AG-UI 客户端工具等待时的文本收尾冲突

## 现象与根因

模型先流式输出文字，随后请求客户端工具并暂停。通用聊天流在工具边界清空当前文本段的缓存，合成的 `chat.final` 只包含当前段。此前已经发出的那句话仍保留在 Gateway 中，空收尾帧触发前缀校验，应用收到 `RUN_ERROR`。

## 修复

AG-UI 通过 `execution.status` 表达执行结果。深度适配器在 AG-UI 流中跳过合成的 `chat.final`，保留模型原生终帧。成功终态确认前，首次请求的投影层将尚未落盘的增量正文写入会话历史。客户端工具恢复入口已有对应的历史刷新步骤。

## 验证

在 `84b486274` 和本地修改上，使用脚本模型经宿主正常流式入口生成工具请求，再经实际 Gateway 事件映射器验证文本、工具 ID 和 `RUN_FINISHED`。回归同时核对工具结果恢复、原生终帧、工具前文字只落盘一次和仅增量正文的持久化。AgentServer 定向 70 项、Gateway AG-UI 定向 86 项通过。浏览器与真实模型联调尚未执行。

同步至 develop 基线 `91d135e0e` 后，在原有环境及通过独立目录加载该基线锁定的 agent-core `388467b6cfdb6e358ecae7240b78cb87220b58b2` 环境分别运行上述三份宿主测试文件，均为 70 项通过。
