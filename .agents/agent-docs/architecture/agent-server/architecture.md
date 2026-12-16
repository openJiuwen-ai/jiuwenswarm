---
title: AgentServer 架构与执行生命周期管理
id: agent-server-architecture
type: architecture
author: douran
author_email: douran1@huawei.com
created: 2026-12-16
updated: 2026-12-16
modules:
  - agent-server
  - agent-runtime
files:
  - jiuwenswarm/server/front/admission.py
  - jiuwenswarm/server/execution_state.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/runtime/session/execution_registry.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
---

# AgentServer 架构与执行生命周期管理

修改前先回答三个问题：这次事件证明了什么？谁有权改变哪条执行记录？同一会话还有其他工作时，最终对外显示什么？

本文约束 AgentServer 及其使用的公共 Runtime 路径。字段、枚举、兼容窗口与持久化强度以[会话执行状态契约](../../specs/jiuwenswarm/server/runtime/session/S_01_session-execution-state-contract.md)为准。其他宿主复用 Runtime 时不应被强制依赖 AgentServer 的存储和传输实现。

## 1. 模型和数据流

一个 Session 可以同时有多个 Request 和 Execution。Request 是一次交互，Execution 是可跟踪的执行。一个常驻团队 Execution 可以跨多个 Round。Stream 负责交付，Observer 可以反复接入。连接数、请求数和执行数没有一一对应关系。

~~~text
真实工作请求 → Front 准入及去重 → Worker 调度 → Runtime 协调执行
                  │                               │
                  │ accepted                Registry 提交执行迁移
                  └───────────┬───────────────────┘
                              ↓
            SessionExecutionStateStore（按会话串行提交）
                              ↓
                  已提交投影 + revision
                    ↙                 ↘
           快照查询与故障恢复        状态推送与回放
                    ↘                 ↙
                    Gateway 转发 → 渠道消费
~~~

图中箭头描述事实流。Front 可直接提交受理事实，恢复路径可对已确认失效的 owner 做对账。Runtime 经宿主提供的提交接口工作。消息交付、回放和查询都不能重新裁决执行结果。

## 2. 架构不变量

编号供代码检视和故障记录引用。每条规则都给出应当阻止的错误及验证依据。

| 编号 | 必须保持的行为 | 反例与判定依据 |
| --- | --- | --- |
| AS-01 | AgentServer 以 lifecycle 资源中的执行事实为唯一权威 | metadata、历史末条、进程内缓存可能滞后。重连查询与推送应来自同一投影 |
| AS-02 | 按会话聚合全部有效事实，分别计算忙碌与未完结 | A 成功时 B 仍排队，会话仍忙。仅剩等待输入时空闲且未完结 |
| AS-03 | 执行和传输独立收敛 | 短流返回、断连、收到 chat.final 均不足以证明执行结束。重连不重复执行 |
| AS-04 | 生产者仅改变自己负责的事实 | 受理、执行、故障对账各有归属。通用发送函数不得顺手切换状态 |
| AS-05 | 成功前确认可恢复结果，执行迁移先提交，再更新对应内存并发布 | 写入失败不得发成功。恢复提交失败不能留下仅内存为 running 的执行 |
| AS-06 | 分开表达控制请求受理和实际生效 | 取消超时仍跟踪原执行。不能依据 ACK 释放执行占用或强制 UI 空闲 |
| AS-07 | 常驻执行拥有轮次，观察者只负责交付 | 无 stream task 也可能正在准备。纯观察连接不阻塞删除，真实工作依然受保护 |
| AS-08 | 无关会话的空闲回收与当前执行退出解耦 | 慢回收不能拖住另一会话取消。后台任务须去重、可取消、可等待、有失败日志 |
| AS-09 | 版本按会话单调，终态不可改写，失效 owner 禁止回写 | 重复事实不抬高版本，旧 Worker 迟到回写被拒，旧帧不能覆盖新帧 |
| AS-10 | 无法确定执行生死时显式保留未知 | 对账未完成使用 recovery_pending。不能因连接断开宣布空闲或重新发起任务 |
| AS-11 | 版本化协议下 Gateway 转发，渠道消费已提交投影 | 不根据停止响应、队列清空或流结束合成权威状态。旧协议兼容范围见契约 |
| AS-12 | 新入口声明是否承载工作、受理去重键、执行归属、结束条件及恢复方式 | 纯订阅不得创建忙碌事实。新增工作入口要验证重复请求、异常退出及重连 |
| AS-14 | 执行者明确报告业务结果，交付层只负责传递 | 生成器正常返回、未抛异常、错误帧交付成功或 is_complete=true 都不能证明业务成功 |
| AS-15 | 分别判断轮次结束、资源清理和下一轮准入 | 上轮空闲时资源可能仍在释放。不能为清理延长上轮忙碌，也不能把新请求准入失败记为成功 |
| AS-16 | 取消必须沿执行链传播并跟踪到真实结果 | pending 后仍需保留 owner、诊断阻塞和处理超期。不得用等待超时替代实际退出 |

## 3. 责任边界与调用位置

| 边界 | 应在这里解决的问题 | 禁止越界的做法 |
| --- | --- | --- |
| Front 准入与路由 | 区分工作和观察请求，按请求去重，处理未接管的受理 | 把所有连接都计为工作 |
| Worker 与交付层 | 调度、历史写入确认、交付已提交版本、回放 | 用 handler 返回值直接覆盖会话忙闲 |
| AgentRuntime / Coordinator | 控制操作、选择合法执行、协调轮次和生命周期操作 | 将裸 handle 的 RUNNING 等同于对外会话忙碌 |
| ExecutionRegistry / 宿主提交接口 | 检查迁移前置状态，提交成功才改变对应 handle | 在调用方直接赋值绕过提交 |
| Team Manager / Helper | 报告真实业务轮次开始和收敛，区分生产者与观察者 | 在 attach、通用 deliver 或断开回调中结束他人的轮次 |
| Adapter / SDK | 驱动实际任务，管理自身资源和退出 | 将清理完成当成整个 Session 成功 |
| StateStore / 恢复路径 | 原子记录、聚合、owner 校验、故障对账 | 允许旧 owner 修正已提交终态 |

## 4. 关键时序与决策依据

### 单 Agent

受理后由实际执行接管。成功路径先确认可恢复回答写入，再提交成功并发布聚合结果。另一执行仍忙时保留忙碌。暂停成功且执行仍保留时，通过暂停分支提交等待输入。取消等待超时返回停止中，保留跟踪直到真实退出。空闲 Adapter 的回收由父 Adapter 管理，关闭时等待回收任务退出。

### Team

常驻流保持连接时，轮次仍可结束。真正的收敛分支将拥有轮次的执行提交为 waiting_for_input。下一轮开始时只恢复当前代、非观察者的常驻执行。Follow-up 请求完成交付后，常驻执行可以继续运行。

曾有做法在 attach 时检查 stream task 是否存在，再调用 `report_round_state(running=False)`。准备窗口也可能没有 task，观察者由此会提前结束真实工作。即使增加 `!is_round_active && !has_inflight_request`，瞬时检查也不能授予观察者轮次所有权。若纯观察者妨碍删除，应修正内部运行检查，保留对真实团队工作的检查。

### 删除、归档与恢复

生命周期操作先检查本地执行及团队实际工作，按各自规则处理心跳和仍在准备的请求。对外投影空闲不等于所有资源均可销毁。Worker 失联时先确认 owner 是否失效，再对其遗留执行提交中断并拒绝迟到回写。回放窗口失效时按契约重建历史，不能重发业务请求。

### 长稳暴露的执行边界（AS-14、AS-15、AS-16）

2026-12-16 的 0.2.11 长稳（`bc90af48e1`）中，四次等待团队清理超时后，同一请求先交付错误再记录 succeeded。另有单 Agent 在首次返回取消待定后超过 11 分钟才提交终态。两类现象都要求按执行归属追踪结果，单看页面提示无法定位提交责任。

执行者负责区分可恢复的局部错误和阻止本次工作完成的失败。Team 在新请求进入时检查资源能否安全复用、等待或重建。Runtime 在取消待定期间保留跟踪并记录停止进度。具体约束与待验证场景见会话执行状态契约第 10 节，以上记录不代表修复已经完成。

## 5. 变更检视与回归

- [ ] 标出涉及的 AS 编号、真实生产者、执行标识与 owner。谁受理、谁接管、谁收敛？
- [ ] 追踪正常和失败路径，检查提交前后内存、持久化记录、快照和状态帧是否一致。
- [ ] 覆盖并发执行、准备中接入观察者、纯观察者删除、长流续轮、暂停及取消超时。
- [ ] 检查断连、重连、重复帧、Worker 重启、旧 owner 回写和资源清理。按改动范围选用例并记录未验证项。
- [ ] 若必须改变不变量，先记录旧规则、替代理由、影响的消费者、兼容与回归方案，确认后同步架构和契约。保留历史编号及替代关系。

- [ ] 对比终止性失败与局部错误恢复后的执行结果，确认错误交付和正常流结束不会覆盖失败。
- [ ] 覆盖上轮已空闲但清理未完成时的下一轮准入，以及取消超时后退出、自然完成、旧 owner 迟到回写。

## 6. 决策来源与验证边界

- [原始设计](../../designs/active/D_20261207_1057_session-execution-state-boundaries/design.md)和[实施记录](../../features/F_20261207_1601_session_state_demolition.md)记录 [#12412](https://gitcode.com/openJiuwen/jiuwenswarm/pull/12412) 的权威迁移与恢复决策。
- [团队观察者故障记录](https://gitcode.com/douran/jiuwenswarm/blob/9ec7d71042d1d04c6340710a405e26fa632efb49/.agents/agent-docs/bugfix/jiuwenswarm/server/runtime/session/B_20261215_1039_team-observer-round-state.md)关联 [#8455](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8455) 和 [#8462](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8462)。[开发分支修复](https://gitcode.com/openJiuwen/jiuwenswarm/pull/12556)包含取消等待与空闲回收调整。
- Gateway 的跨仓实现、四会话长稳和 SQLite 连接池容量需要独立验证。状态回归用例通过不能证明这些问题全部消失。
