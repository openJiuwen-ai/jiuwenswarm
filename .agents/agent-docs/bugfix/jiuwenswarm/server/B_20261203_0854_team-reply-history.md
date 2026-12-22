---
id: B_20261203_0854_team-reply-history
title: 修复集群模式历史恢复丢失轮内回复
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/runtime/agent_adapter/history_committer.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_projection.py
  - jiuwenswarm/server/runtime/session/session_history.py
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts
  - jiuwenswarm/channels/web/frontend/src/features/sessionInput.ts
  - jiuwenswarm/channels/web/frontend/src/features/teamLeaderMessages.ts
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts
  - jiuwenswarm/channels/web/frontend/src/types/message.ts
  - jiuwenswarm/channels/web/frontend/src/utils/wsEventDedup.ts
designs: []
design_note: 沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。
---

# 修复集群模式历史恢复丢失轮内回复

## 现象与根因

[Issue #7637](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7637) 的 0783 用例中，leader 的 Mermaid 回复先渲染成功，随后团队收尾时的 `history.get` 替换了时间线，回复和图表一起消失。

Team 同一轮内可以连续发起模型调用。上一段正文只有 `chat.delta` 时，现有写入链路会等待边界。后一段非空 `chat.final` 到来时会用完整终稿替换待写正文，缺少边界的前一段随之丢失。Web 历史首屏会替换消息列表，快照缺少实时回复时同样会让气泡消失。

## 修复决策

- 复用 `chat.llm_call_start` 关闭上一段仍待写的 leader 正文。前台和后台先写上一段回复，再写模型调用开始记录。团队轮次继续由 `chat.processing_status` 收尾。
- 实时分段身份通过现有协议字段传输，E2A 文本增量使用 `output_phase_id`，Web 的终稿和调用开始事件使用 `segment_id`。历史保留对应的 `team_output_segment_id`。Web 合并时保留尚未确认的实时段，历史到齐后每段只显示一次。
- 后台预取命中已显示的同 ID 回复时，沿用气泡的可见批次和渲染标识，并合并附件。附件先到时，同一请求里仍活跃的附件占位会在首个分段增量或终稿到达后取得正式分段标识。
- 首屏和分页合并时保留活跃分段的正文和流式状态，以及实际收到的终稿。分页批次只控制可见性，分段是否收尾以实际收到的边界或终稿为准。可排序的旧帧按 Worker 和序号去重。顺序不明的重放增量不拼进已显示正文，仍可用完整终稿补齐。
- 同一会话从单 Agent 切到集群时，先前的 SDK 输出相位会留在 Web 运行态。集群 leader 增量通过 `output_phase_id` 传输分段标识，因此只对集群模式下带该标识的 leader 帧跳过 SDK 相位比较，继续执行输出抑制和重放过滤。
- 修复复用已有游标快照。单纯推迟恢复只能缩小快照滞后的窗口，也无法补回未写入的正文。

## 验证范围

- 0.2.10 在 Windows 项目的 `.venv` 中执行定向服务端回归，覆盖 Team 事件经锁定版本 E2A 与 Gateway 序列化后的分段身份、两种前台流封装、后台写入、前后台交接和 NPC 路径。
- Web 定向测试覆盖 Socket 事件处理和历史恢复分页，断言 Mermaid 段保留、同一轮的两条回复具有独立标识、历史到齐后不会重复。
- 预取和附件回归在修复前均可复现。修复后，未发布页可以补齐同 ID 的正文而不会隐藏气泡，附件先于增量或终稿到达时都保留在同一条回复内。
- Web 回归覆盖了历史前缀后继续流出正文、首屏和分页恢复与实时流重叠、终稿补齐历史、迟到的重复帧和旧终稿不会回退正文。
- 在 0.2.10 的 `b38b2fe95c` 复现同一会话切换后首个集群 leader 增量被丢弃。修复后的 Web Socket 回归断言终稿前正文已分两次更新，带抑制标记的增量仍不可见。
- develop 核对移植差异。原集群用例 0783 仍需在对应部署环境回归。
