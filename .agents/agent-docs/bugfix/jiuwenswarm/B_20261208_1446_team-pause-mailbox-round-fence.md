---
id: B_20261208_1446_team-pause-mailbox-round-fence
title: 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内
type: B
author: zhanglongmin

designs: []
design_note: 无独立设计文档；依据运行日志时间线与代码逐跳核实定位。围栏机制来源于 B_20261121_1545_team-pause-teardown-admission-race（e4ce18dedd），本次不改变其防误杀语义，仅补全围栏快照对"回合世界"的采集口径。
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/agents/harness/team
files:
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - tests/unit_tests/runtime/test_runtime_service.py
  - tests/unit_tests/agentserver/test_team_manager_registry.py
---

# 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内

## 现象

两类场景里用户点击暂停/停止，后端拒绝执行、团队继续运行到自然结束：

1. **本地会话 `web_1a2504acdce_42e0f3151d00`**（2026-12-07，team.work.normal）：
   19:36:49 首条消息开轮，19:37:54 轮 idle 完成；19:39:38 第二条消息以
   follow-up 形式提交（`follow-up request submitted without waiter`，短流
   0.3 秒结束），经 mailbox 驱动新一轮长任务；20:00:21 用户点暂停，
   两跳（Runtime lifecycle + Adapter 兜底）均被回合围栏拒绝：
   `pause refused by round fence: active_request_id=req_mxd77577_228
   expected_request_ids=['req_mxd73j1t_172']`，返回
   `success=false, message="当前没有可暂停的团队任务"`；团队继续跑 12 分钟
   至 20:12:04 自然完成。
2. **长稳批次 20261206-22:39:16**（code_team `web_1a24bce9029`）：
   code_team 点停 41 次，其中 28 次被同一围栏拒绝（与用例侧统计
   「后端拒绝 28」精确对应），01:07 至 07:43 全部指向同一 active 轮
   `req_mxc2dtga_209`（该轮于 00:37:33 以同款 without-waiter follow-up
   提交，此后长跑 6.5 小时不释放）；work_team 34 次点停仅 2 次被拒。

**15 分钟边界**：本地复现会话 `web_1a2506d1b3d_fe9043236590` 中，距
follow-up 提交 10 分 24 秒时点暂停成功（围栏匹配）；失败会话为 20 分 43
秒。该边界即 `SessionExecutionRegistry.terminal_ttl = 900s`：已终结
execution 在 registry 内保留 15 分钟，期间仍出现在
`snapshot_session` 的 executions 里（`snapshots_for_session` 不排除
terminal），围栏采集（不过滤 terminal）因此"碰巧"覆盖 active 轮的
request_id。超过 TTL 后 execution 被逐出，围栏即失配——围栏的正确性此前
建立在内存管理参数的巧合上，并非设计。

## 根因

**一句话**：回合围栏的 expected 集合只采集暂停入口快照里活跃的 team 业务
execution 的 request_id，而 mailbox 驱动轮的驱动请求提交即终结（deferred
短流），其 id 只在 terminal_ttl 窗口内"侥幸"留在快照里——窗口外必然失配，
用户暂停被误拒。

两个生命周期归属被解耦：

- **execution 生命周期 = HTTP 流生命周期**：follow-up without waiter 的
  chat.send 发一个 `chat.processing_status_deferred` 占位帧即正常结束
  （`team_helpers.py` follow-up 分支显式 return），execution 状态
  SUCCEEDED；
- **round 生命周期 = 团队回合生命周期**：消息进 mailbox 后由 Runner pool
  的 leader 循环执行，`begin_round` 绑定该消息 id，不占用任何 coordinator
  execution，可长跑数十分钟。

围栏用"流世界"的快照 id 集合去匹配"回合世界"的登记 id，在
mailbox 轮形态下两个世界的 id 无交集（快照里是旧消息的长命 waiter 流，
active 轮是已终结短流的消息 id）。即便快照 execution 为空（含 TTL 逐出
后），按"空集也是围栏"语义同样拒绝——mailbox 轮在该机制下永远无法被
用户暂停。

原始防误杀语义（B_20261121_1545：快照之后 admit 的轮不得被迟到的
pause 杀掉）本身正确且必须保留；缺口仅在"快照时刻已在跑的轮"的采集
口径。

## 修复

围栏采集时并入**快照时刻**的 active 轮 request_id（两读分离：t0 入口
采集、t1 判定处不动）：

1. `TeamManager.active_round_request_id(session_id)`（新增只读 accessor，
   读 `_active_rounds`）：供调用方在快照时刻读取当前轮归属。docstring
   明确约束：绝不可在围栏判定点读取，否则 `active ∈ {…, active}` 恒真、
   防御失效。
2. `AgentRuntime.cancel_request` 的团队 pause 分支：`pause_fence_ids`
   采集后并入 `get_team_manager(...).active_round_request_id(...)`
   （`get_team_manager` 为进程级单例，channel 参数忽略，与判定侧同一份
   `_active_rounds`）。Adapter 兜底腿经
   `TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM` 注入自动携带同一集合，无需改动。

语义核对：

- mailbox 轮长跑（本缺陷场景）：t0 并入该轮 id，t1 仍 active → 匹配 →
  暂停生效；
- 快照后新轮 admit（B 文档防御场景）：新轮 id 在 t0 之后才产生，不在
  集合 → t1 失配 → 拒绝，防御完整保留；
- 空快照且 t0 无 active 轮：集合为空 → t1 任何轮均视为快照后新轮 →
  拒绝，"空集也是围栏"语义保留；
- pause 传播窗口内用户发消息：入口 `wait_for_request_stop` 屏障挡住
  admit（B_20261121_1545 三件套之二），若经 mailbox 后台投递等旁路抢先
  admit，围栏层照拒（第三层兜底）。

`terminal_ttl=900` 保持不变：它是内存管理参数，修复后不再承担围栏
正确性。

## 验证

- `uv run pytest tests/unit_tests/runtime/test_runtime_service.py -k pause`：
  18 通过，含新增两用例——
  `test_team_pause_fence_pins_snapshot_round_without_execution`（快照仅含
  attach 订阅、无业务 execution 时，围栏含快照轮 id、lifecycle 单入口
  生效、无兜底转发）；
  `test_team_pause_fence_excludes_round_admitted_after_snapshot`（快照业务
  execution ∪ 快照轮 id 的并集语义、兜底注入集合一致、判定时轮已轮替则
  拒绝，防御回归）。
- `uv run pytest tests/unit_tests/agentserver/test_team_manager_registry.py
  -k "round or pause or active_round"`：18 通过，含新增
  `test_active_round_request_id_tracks_admitted_round`（admit 前后与
  release 后的取值契约）。
- `uv run pytest tests/unit_tests/agentserver/test_interface_interrupts.py`：
  22 通过（围栏拒绝后跳过 cancel_session_task、空围栏保持校验等既有
  契约无回归）。
- 端到端未执行：建议复跑本地复现路径（follow-up 提交后等超过 15 分钟
  再点暂停，验证 `runner_paused=True`；15 分钟内点暂停确认无回归）。

注：本机 Windows 无 SeCreateSymbolicLinkPrivilege 令牌时，`tests/`
收集期 import 触发 profile 布局迁移预检会中止整个测试进程
（`tests/conftest.py` 在 import 前预建数据根所致）。本次验证通过临时在
收集期置 `paths._partition_migration_done = True` 绕过并已还原；该环境
敏感问题独立于本缺陷，未在本次修复范围内处理。

## 遗留风险

- 修复后 pause 仍会被拒的合法场景：pause 传播窗口内新消息 admit 新轮
  （B_20261121_1545 既有权衡，用户再点一次即停新轮）。
- 长稳批次中与本次缺陷相邻的独立问题不在本修复范围：收尾链无上界
  （点停生效后 Runner 收尾最长约 5 分钟，期间停止屏障持有导致新消息
  60s 超时报 `Team is finishing a previous round`，issue #7195 族）与
  waiter 流悬挂（keepalive 6–9 小时、投递队列 64/64 重试 6,800 次）。
