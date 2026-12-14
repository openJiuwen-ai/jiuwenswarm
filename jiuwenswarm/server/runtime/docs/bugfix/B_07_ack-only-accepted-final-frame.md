# B_07 · ACK-only 派发收尾帧标注受理语义

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_07 / ack-only-accepted-final-frame |
| 修复日期 | 2026-12-14 |
| 关联缺陷 | BUG20261202429516（26.11.4 移动端/小程序，2026-12-02 现场） |
| 关联模块 | `agent_adapter/interface_deep.py` |
| 关联规约 | common [S_02 · N10](../../../../common/docs/specs/S_02_e2a-protocol.md) |
| 关联归档 | common [B_14](../../../../common/docs/bugfix/B_14_ack-only-accepted-frame-nonterminal.md)（映射层切片，含触发四要素与因果链） |

## 现象与根因

输入注入到持有输出租约的运行中会话（HITL 卡片作答、steer/follow_up 插话、goal
attach）时，注入请求自身拿不到交互流，走 ACK-only 收尾：`_yield_runtime_accepted`
先发 `runtime.accepted`，再以 `payload=None + is_complete=True` 结束流。
`payload=None` 在 E2A 映射层四条前置分支全不命中，落通用完成兜底 →
`e2a.complete(is_final=true)` → 消费侧映射 `chat.final` → 平台把 invocation
判成终态并清理帧队列。长流水线主段（分钟级）在此窗口内推送的 chat.file 被丢弃。
该收尾自 ACK-only 派发引入起一直走通用兜底；短平快场景谎报窗口仅数秒未暴露，
skill 加速多段流水线 + 流内产物推送把窗口拉长到分钟级后爆发。

## 修复与接口契约

`_yield_runtime_accepted` 收尾帧 payload 改为
`{"event_type": "chat.invocation_ack", "ack_only": true,
"accepted_request_id": <rid>}`，`is_complete=True` 不变——传输流仍以此帧结束，
只改语义声明：`ack_only` 标记让映射层（灰度开关
`JIUWENSWARM_ACK_TERMINAL_EVENT` 开启时）按 `e2a.chunk + is_final=false` 编码，
不再声明 invocation 终态。开关关闭时行为与修复前一致（灰度回退即语义回退）。

覆盖确认：`_yield_runtime_accepted` 全部 5 个调用点
（pending_goal_op 非流收尾 / attach_goal 未激活 / attach_goal 无流 /
inject 后 reattach 失败 / steal 路径无流）语义同为「输入已受理、输出租约不在本
请求」，单点修复无漏网；`code`/`flash` 子类无此路径。

facade `_normalize_nested_stream_chunk`（interface.py）对带 `event_type` 且
不含 `is_complete` 键的完成帧按既有规则转 `is_complete=False` 继续转发——
a2ui 抑制路径从「吞帧」变为「转发受理帧」，与修复意图一致；
`_is_terminal_stream_chunk`（gateway）对带 event_type 的帧不判哨兵，受理帧
正常发布。cron 收轮对新事件不命中任何分支，break 条件不变，行为不变。

## 排查与遗留

- **同族独立路径未修复**：子代理审批收尾（`runtime.accepted(resolved)` +
  `payload=None`，process_message_impl 分支）存在同形状谎报终态，触发面为
  subagent 权限卡作答 + 主段持租约。机制层修复已验证单点模式可行，紧随落地时
  复用同一 `ack_only` 标记与映射层分支即可，无需新机制。
- **HTTP unary 已排查无需修复**：非流路径租约被占时返回带事件类型的
  `runtime.accepted` 响应（非空完成帧），经 `encode_agent_response_for_wire`
  独立编码，不经过 chunk 通用兜底，无同构场景。
- **历史 None 完成帧不改动**：deepresearch 快路径收尾与重放轮收口的
  `payload=None + is_complete=True` 是真实完成，映射为终态正确。
- 下游登记（跨仓待办）：`chat.invocation_ack` 需登记 relay-claw
  `docs/architecture/relay-agent-implementation.md` 映射表与平台侧文档。
- 第 0/1 层触发源（平台超时定时器、同卡片二次作答幂等拒收）不在本修复范围，
  见 common B_14 遗留节。

## 回归证据

先红后绿（工作树，主仓 venv + redirect_editable shim）：

- 新增 `test_stream_hitl_resume_lease_occupied_emits_invocation_ack_only`
  （test_deepresearch_rewrite_fast_path_adapter.py）：租约被占 + reattach 失败
  → 帧序列恰为 `runtime.accepted` + `chat.invocation_ack`，灰度开启时逐帧归一化
  断言全程无 `is_final=true`；
- 既有 `test_stream_html_text_in_hitl_resume_goes_to_core_attach_and_send`
  （同路径，灰度关）不变通过；
- 中断族回归 269 通过（chat_interrupt×2 / steering×2 / deep_adapter_interrupt /
  interface_interrupts / steering_consumed_stream / subagent_approval_stream_resume /
  goal_runtime / deepresearch fast path 全文件），e2a 全目录 139 通过。
