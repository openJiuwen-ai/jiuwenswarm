---
id: B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed
title: 企业版 swarmflow 审批回复送达后 UI 无反馈：后台 run 事件帧在 gateway WebChannel 全断 request-target-gone（缺陷 A）+ swarmflow_reply 被 worker 分发层吞掉未达适配器（缺陷 B）
type: B
author: taoliankuan123
author_email: 467460833@qq.com
modules:
  - gateway/channel_manager/web
  - gateway/e2a
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - gateway/channel_manager/web/web_connect.py
  - gateway/channel_manager/web/outbound_resolution.py
  - gateway/e2a/wire_codec.py
  - gateway/southbound/orchestration/delegated/router.py
  - jiuwenswarm/server/worker/dispatcher.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
designs: []
design_note: 2026-12-21 tlk 实测两笔 swarmflow 会话取证（B_20261219_1800 修复上线后的验证轮）。租约/保活层已被证实修复生效，本单记录其下游暴露出的两个独立缺陷：缺陷 A/B 均已定案并修复（2026-12-21）：缺陷 A 落在 agent-gateway release 分支 `fix/web-outbound-session-fallback-release`（3a9eb70c0，请求级目标失效后回退会话桶，develop 与 release 该策略一致、非 cherry-pick 缺失而是设计适配缺失）；缺陷 B 根因为多租户 AgentManager 池 TTL/LRU 淘汰 dispose 了宿主等待中 run 的 Manager（回复到达秒级触发 cleanup 的实测实锤），落在 jiuwenswarm `fix/agentserver-run-keepalive-release`（e62143a573，run 存活期续约池槽位，与租约续期同构）。
---

# 企业版 swarmflow 审批回复送达后 UI 无反馈：事件帧全断 + 回复被分发层吞掉

## 现象与影响

B_20261219_1800 的修复（worker run keepalive + agentserver 注入 `GATEWAY_RUNTIME_MANAGER_URL`）在 tlk 上线后实测验证：**租约层已修好**——run 在审批挂起期存活 8~11 分钟、worker 每 20s touch 全部 ok、审批回复路由到正确 Pod、worker 接受 `ok=True`、run 复活推进。但用户视角仍是「过了五分钟回人工审批，还是不行」。取证定位到两个独立的下游缺陷：

- **缺陷 A（前端帧投递全断）**：后台 run 的所有事件帧（回复确认、run 进度、完成事件）在 gateway WebChannel 出站全部 `outcome=disconnected detail=request-target-gone`，浏览器收不到任何实时反馈。影响面是**整个 deferred 后台执行期**，不止审批后——run 从启动起帧就断。审批卡片可见是状态重渲染/历史回放，非实时帧（待验证）。
- **缺陷 B（回复被 worker 分发层吞掉）**：部分会话的审批回复进入 worker 后未到达 `interface_deep.handle_swarmflow_reply`，分发链全绿返回 `ok=True`，run 实际未复活——真卡死，非仅 UI 问题。

两缺陷互相独立、与租约层正交；日志签名自 2026-12-21 19:53 的旧会话（B_20261219_1800 形态 2 排查时段）即存在，**非本次修复引入**。

## 实测证据（2026-12-21 tlk，两笔会话完整时间线）

### 会话 1：web_1a298a56235（run 复活并正常收尾，仅 UI 无反馈）

| 时间 | 事件 | 证据 |
| --- | --- | --- |
| 20:48:30 | run 会话创建 | team.log workspace seeding |
| 20:49:17 | run 注册 | `[bg-ctl] register run_id=wf_6e137e0a7f5b active=1` |
| 20:53:26 | 审批节点弹窗 | `[wf] session '终审确认' CACHE_MISS (live run, history_len=0)` + `opening backend session (avatar (re)created)` |
| 20:57:31 | 审批回复（等待 ~4min） | gateway POST `10.244.102.191:8766/.../swarmflow-reply` → 200 OK（正确 Pod） |
| 20:57:31.295 | **回复到达适配器** | `[WF_DBG] chat.swarmflow_reply req ... correlation_id=人工确认:终审确认:0 answer_len=2` |
| 20:57:31.328 | **run 接受回复** | `[WF_DBG] chat.swarmflow_reply res ok=True error=None` |
| 20:57:34 | **run 复活推进** | `[wf] child phase declared: ▸ all-primitives-demo-archive, parent: 归档` |
| 20:57:34/40 | 收尾 dispose 噪音 | `runtime dispose failed ... [HISTORY_RESTORE_FAILED]` ×4（WARNING，见附加观察） |
| 20:57:40 | **run 正常结束** | `[bg-ctl] deregister run_id=wf_6e137e0a7f5b active=0` |
| 20:57:31 | 回复响应帧投递失败 | `[WebChannel] outbound target: outcome=disconnected detail=request-target-gone id=req_mxxa58hw_1322` |

### 会话 2：web_1a298ae46c6（回复被分发层吞掉，run 未复活）

| 时间 | 事件 | 证据 |
| --- | --- | --- |
| 20:58:41 | run 注册 | `[bg-ctl] register run_id=wf_2c9fa2d75b7c active=1` |
| 21:02~21:04 | 多 agent 推进（报告撰写员/详版线/精简线/报告验收） | team.log `[wf]` CACHE_MISS/avatar created 系列 |
| 21:04:15 | 审批节点弹窗 | `[wf] session '终审确认' CACHE_MISS (history_len=0)` + avatar created；21:04:30 team idle |
| 21:08:41.359 | 回复进入 worker（等待 ~4.5min） | `[Worker] request_received method=chat.swarmflow_reply dispatch_id=5c1c6940599e46d4a02b57496ede2ee9`（connection_id=136330904935760） |
| 21:08:41.360 | 运行时分发启动 | `[Worker] runtime_dispatch_started` |
| 21:08:42.009 | 650ms 后回 wire 帧 | `[Worker] wire_sent ... wire_id=77501658982447d5afdf36f04f5d50e1 requires_ack=True` |
| 21:08:42.011 | 分发层判定成功 | `[Supervisor] completed ok=True delivered_to_gateway=True code=None waiter_present=True` |
| — | **但从未到达适配器** | 全程无 `[WF_DBG] chat.swarmflow_reply req/res`；team.log 21:04:30 后**零活动** → run 未复活 |
| 21:09:15 | 第二笔回复（用户重试） | connection_id=136330903620688（**与第一笔不同的 WS 连接**），同样无 WF_DBG |
| 21:08~21:09 | keepalive 仍认为 run 活着 | worker 20s touch 持续 `outcome=ok`（stream task 未注销） |
| 21:08:42 | 响应帧投递失败 | `request-target-gone id=req_mxxajliv_1511` |

### 缺陷 A 的帧投递失败清单（同一时段全部事件帧）

- 20:48:29（`req_mxx9tk40_1221`，run **早期阶段**即断）、20:57:31、20:58:09（`req_mxxa61f5_1376`）、21:08:41、21:09:15——逐条 `request-target-gone`；
- 每条伴随 `parse_agent_server_wire_chunk [E2A][wire][in][deprecated_legacy_shape] chunk keys=['request_id','channel_id','payload','is_complete','metadata','sequence']`；
- **对照组**：同期的 `session.get_metadata` 请求响应正常（`[Front] response_sent ... delivered=True`），前端重连拉取快照/replay 正常（`replay_started frame_count=0`）；只有**事件帧**断。

## 缺陷 A：WebChannel 事件帧全断 request-target-gone

### 已确认事实

1. gateway 构建为 release/v0.1.0_enterprise `6710d4a02`（「回退 Agent ID 方案第二步（展示身份透传瘦身）」cherry-pick 链），该构建**无 deferred keepalive**（全包 grep 零命中），deferred 帧处理走 `hold_busy_session_affinity` 本地亲和钉（只管路由不管投递）；
2. 事件帧投递失败的粒度是 `level=request`——出站解析按 request_id 找目标连接，找不到即判 `request-target-gone`；
3. 失败贯穿 run 全生命周期（早期阶段、审批后、回复响应），且与 worker 的 touch/租约状态无关；
4. 同步/REST 路径（get_metadata、swarmflow_reply 的 HTTP 200）均正常，**只有异步事件帧断**。

### 假设与候选方向（均未验证）

- **假设 ①（wire 形态回归）**：`deprecated_legacy_shape` 警告表明 worker 发出的帧形态与 gateway 期望不一致，解析后可能丢失 session/request→连接的绑定信息，导致出站解析必然失败。与 release 分支的「展示身份透传瘦身」回退 cherry-pick（`6710d4a02`/`158d49029`）时间上吻合，需对照 develop 与 release 的 wire_codec/outbound_resolution 差异。
- **假设 ②（deferred 帧的 request-scoped 绑定）**：后台 run 的事件帧挂在原轮次的 request_id 上；轮次被 deferred 后原流已关闭，request-scoped 出站目标注定 gone。develop 侧 deferred 期帧如何改绑（session 级广播或重绑到活跃连接）需要对照——release 缺失该路径的可能性大。
- **待验证**：审批卡片对用户可见的确切来源（实时帧 vs 前端按会话状态重渲染/历史回放）——影响对影响面的判断。

## 缺陷 B：swarmflow_reply 被 worker 分发层吞掉

### 已确认事实

1. 分发链每一步都有成功日志：`front.router request_routed(target=execution)` → `supervisor request_sending/sent` → `dispatcher request_received + runtime_dispatch_started` → 650ms 后 `wire_sent` → `supervisor completed ok=True delivered_to_gateway=True code=None waiter_present=True`；
2. `waiter_present=True` 表明运行时知道有人工 waiter 在等；但 run 实际未复活（team.log 零活动），回复内容没有被消费；
3. 从未进入 `interface_deep.handle_swarmflow_reply`（该入口首行即打 `[WF_DBG] req`，对照组会话 1 均有）；
4. 两笔会话同 Pod 同 worker 实例（pid=14），行为不同——差异不在机器层。

### 假设与候选方向（均未验证）

- **方向 ①**：dispatcher→adapter 之间存在 `chat.swarmflow_reply` 的其他消费者/快路径（如按 waiter/session 状态直接短路返回 wire 帧），需读 `server/worker/dispatcher.py` 的方法路由分支；
- **方向 ②**：会话状态差异——会话 2 回复时 dispatch 快照显示 `is_processing=False`（会话 1 回复时的状态待比对），可能触发不同的 admission/路由路径；
- **方向 ③**：connection 绑定差异——会话 2 两笔回复来自两个不同 WS 连接，若 reply 的处理绑定了发起连接的会话视图，可能走了不同分支；
- **反向线索**：`[Supervisor] completed ... waiter_present=True` 中的 waiter_present 语义（是「存在人工 waiter」还是「回复已交给 waiter」）需对代码确认——若是后者则与 team.log 零活动矛盾，需要找真正的消费点。

## 附加观察：dispose 阶段 HISTORY_RESTORE_FAILED 噪音

会话 1 收尾阶段 4 次 `runtime dispose failed ... [HISTORY_RESTORE_FAILED] Context persistence preparation failed`（human-human-3 + sess-agent-0/1/2），均为 WARNING 且 run 越过它正常 deregister 收尾。与 2026-12-09 排查记录中「avatar 重建中途崩溃 HISTORY_RESTORE_FAILED 致 run 死」的严重形态不同，本处是 dispose 路径的上下文持久化准备失败被吞成警告。建议单独清理（要么修复 dispose 持久化准备，要么降级日志），不阻塞本单。

## 复现条件

1. 企业版 tlk（gateway `6710d4a02`，`GATEWAY_AGENT_CLIENT_MODE=runtime`，B_20261219_1800 修复已生效）；
2. web 发起含人工审批节点的 swarmflow；
3. 审批等待 ≥3min（实测 4~4.5min 即复现，不受租约修复影响）；
4. 审批人提交回复；
5. 判定口径：gateway 日志 grep `request-target-gone`（缺陷 A）；`agent_server.log` grep `WF_DBG.*swarmflow_reply` + `team.log` grep `[wf]`/`bg-ctl`（缺陷 B——run 是否复活以此为准，**与 UI 表现分开评估**）。

## 解决方案（2026-12-21 已实施）

- **缺陷 A（已修复，agent-gateway `fix/web-outbound-session-fallback-release` @ 3a9eb70c0）**：对照确认 develop 与 release 的丢弃策略一致（`5f34c9478` 显式策略，非 cherry-pick 缺失）；根因是「轮次生命周期=发起连接生命周期」假设被 deferred 后台轮次打破。修复为继承失败后绑定视为失效、落回会话桶（无订阅者维持 no-request-target 显式丢弃）；res/event 两处统一，请求级目标存活时仍优先直投（回归测试 test_web_outbound_request_fallback.py 5 例）。
- **缺陷 B（已修复，jiuwenswarm `fix/agentserver-run-keepalive-release` @ e62143a573）**：定案为多租户 AgentManager 池的滑动 TTL（600s）淘汰——后台 run 不经过 tenant_scope 不刷新 LRU，回复到达时缓存探测恰好命中过期槽（20:58:41 最后前台请求 + 600s = 21:08:41 实锤），淘汰回调 dispose 整个 Manager（session registry purged），回复落进新建空 Manager。修复为 run keepalive 扫描周期续约宿主 Manager 槽位（`touch_managers_hosting_team_runs`，与租约续期同构），run_keepalive 重构为双职责循环（manager touch 无需 endpoint 始终工作）。
- 验证环境注意：tlk 的 keepalive 修复已生效，复测时勿把「run 存活但 UI 死」误判为租约问题——以 `team.log [wf]` 行为准。

## 关联

- 前置修复：B_20261219_1800（租约/保活层，已上线并实测生效：tlk agentserver env 注入 + worker run keepalive，agent-runtime `fix/session-touch-agentserver-release` touch 放行）；
- 部署修复记录：memory `jiuwenswarm-tlk-keepalive-deploy-gap`（含 env 注入固化的仓库位置 agent-runtime `deploy/jiuwenswarm-ee/template_handler.sh`，commit `63c262bb`）；
- 既有相关观察：2026-12-09 tlk 排查（意图分类器误判 → resume 崩 HISTORY_RESTORE_FAILED）、2026-12-17 web 冻结排查。
