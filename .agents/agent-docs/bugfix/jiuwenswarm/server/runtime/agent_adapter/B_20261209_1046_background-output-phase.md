---
id: B_20261209_1046_background-output-phase
title: 后台结果实时回复被阶段过滤丢弃
type: B
author: dingchi
author_email: dingchi5@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/utils
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py
  - jiuwenswarm/server/utils/stream_utils.py
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
designs: []
design_note: 恢复工单 06 原有的 Web 输出协议，不新增设计。
---

# 后台结果实时回复被阶段过滤丢弃

## 现象与影响

原用户请求已结束，本地 Bash 成功退出，独立系统轮回复已落盘并交给 Web 网关，但当前页面不显示回复。刷新从历史恢复可见。基线 `027753e5b` 在 2026-12-09 的本机 WebSocket 会话出现此问题。

## 根因与修复

[S_06 空闲接流规约](../../../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_06_web-background-notification.md) 的独立接流绕过了普通流的阶段事件转换。系统轮直接给正文加新阶段 ID，而前端仍以原用户轮的阶段 ID 过滤输出。`chat.processing_status` 不更新输出阶段，不能替代 `chat.output_phase`。

两条流共用 SDK 阶段标记的转换。系统轮在实际有输出时先发阶段事件，再发同阶段正文；没有 SDK 标记时仍须明确宣布该轮的阶段。未产生输出的轮次不改变阶段。不绕过既有过滤，系统帧按轮次请求归属，避免迟到的阶段或终态接管新用户轮。

## 验证范围

- Windows、Python 3.11、本地 agent-core 候选 `7a60da16c`：后台结果、读端交接和三个会话输入模块共 160 项通过（pytest `asyncio_mode=auto`）。覆盖 SDK 阶段与无 SDK 标记的回退。
- Web 模拟 WebSocket 回归覆盖不刷新显示系统回复，以及晚到的系统阶段和收尾不接管新用户轮。`test:session-input` 候选 131 项通过、5 项失败；同环境基线 130 项通过、相同的 5 项失败。`test:cross-session-message` 4 项通过。
- 未执行真实桌面包或 HTTP/SSE 空闲单智能体端到端验证。
