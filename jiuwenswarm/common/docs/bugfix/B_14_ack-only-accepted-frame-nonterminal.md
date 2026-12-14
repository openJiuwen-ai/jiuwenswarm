# ACK-only 受理帧经通用完成兜底声明成 invocation 终态——长流水线主段产物被终态清理丢弃

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-14 |
| 严重程度 | 高（任务状态错报 + 产物丢失；触发条件为四要素叠加，低频但后果不可逆） |
| 范围 | jiuwenswarm/common/e2a/gateway_normalize.py、tests/unit_tests/e2a/test_gateway_normalize.py |
| 测试基线 | 新增 4 例全绿；agentserver 中断族 + e2a 全目录回归 408 通过（先红后绿） |
| 关联 spec | S_02_e2a-protocol.md（N10、gateway_normalize 契约行、修改检查单） |
| 问题单 | BUG20261202429516（26.11.4 移动端/小程序，2026-12-02 现场） |
| 关联归档 | server/runtime/docs/bugfix/B_07_ack-only-accepted-final-frame.md（adapter 侧切片） |

## 现象

小程序/APP 创建 PPT，前端横幅显示「任务执行完成（耗时 4m58s / 已调用 107 个工具）」，
任务明细仍在执行；PPT 文件未送达用户（09:52 用户追问后助手补发才收到）。

触发四要素（同时凑齐才复现）：

1. skill 加速多段长流水线（主段 >4min，pptx-craft-turbo 入库后成为常态）；
2. 流内 HITL 卡片（ask_user 暂停/续跑）;
3. 卡片被答后仍收到第二次回答（平台超时兜底补发）；
4. 产物在主段流内以 chat.file 推送（落在被清队列之后的时间窗内）。

## 根因

`_yield_runtime_accepted`（server/runtime/agent_adapter/interface_deep.py）在 ACK-only
派发（输入已受理、输出租约被另一条流占用）时以 `payload=None + is_complete=True`
收尾。该帧进入 `e2a_response_from_agent_chunk` 后 `pl == {}`，四条前置分支全不命中，
落通用完成兜底 → `e2a.complete(is_final=true)` → 消费侧映射 `chat.final` →
云平台误判 invocation 终态 → task_end → persistAndCleanup 清帧队列 → 主段流内
迟到的 chat.file 因「Frame request_id not in queues」被丢弃。

机制层根因（本修复对象）：**ACK-only 派发的收尾帧走通用完成兜底，把「已受理」
声明成「已完成」**。两个反事实确立其为根因而非触发源：

- 幂等修到完美，被拒的回答仍是一条要关闭的请求——关闭信号还是同一句，照样提前关单；
- 完全没有重复回答，用户在主任务运行期间正常插话（合法操作）走同一
  send_input + 抢话筒失败 + ACK-only 路径，同样触发。

## 决策

映射层新增 ACK-only 分派分支（N10 第二个非终态特判，与 HITL 暂停分支同构）：

- 识别条件：`chunk.is_complete and payload.ack_only is True`；
- 输出：`e2a.chunk` + `is_final=False` + `in_progress`，body 携带
  `delta_kind=custom` / `event_type=chat.invocation_ack` / `ack_only` /
  `accepted_request_id`；
- 灰度开关 `JIUWENSWARM_ACK_TERMINAL_EVENT`（env，"1" 开）：默认关走通用完成
  兜底（历史行为），灰度 → 全量 → 观察期后删除旧兜底路径。

版本偏斜安全：新 adapter + 旧端安全（非终态收尾 = paused 同构，旧端已处理半年）；
旧 adapter + 新端行为不变，无两端同时上线耦合。

## 拒绝的方案

| 备选 | 否决原因 |
|---|---|
| 复用 `chat.invocation_paused` | 语义错误（paused=等待用户输入），前端渲染等待卡 + 可能误触 resume handoff 判定 |
| 静默结束流（不发收尾帧） | 上游簿记悬挂；「已受理」信息彻底丢失；各层对无帧结束的容忍度未证实 |
| 保留 e2a.complete 加 payload 标记 | 平台不看 payload 照样关单，等于没修；且要动 e2a.complete 消费语义，动静更大 |

## 验证

先红后绿（本仓工作树，主仓 venv + redirect_editable shim）：

- 红：`test_ack_only_chunk_is_nonterminal_when_flag_on` 修复前
  `e2a.complete is_final=True`（事故说谎路径复现）；
- 绿（4 例新增）：灰度开 ack_only → 非终态 + body 字段正确；灰度关 → 旧兜底
  is_final=True（回退语义）；普通完成（灰度开）→ is_final=True 不回归；
  paused 分支（灰度开）→ 不回归；
- 回归：tests/unit_tests/e2a/ 全目录 139 通过；agentserver 中断族
  （chat_interrupt / steering / deep_adapter_interrupt / interface_interrupts /
  steering_consumed_stream / subagent_approval_stream_resume / goal_runtime /
  deepresearch fast path）269 通过。

## 已知遗留

1. 触发层：平台 HITL 超时定时器未随卡片消费取消（未验证，提云侧查）；
2. 同族独立路径：`interface_deep.py` 子代理审批收尾（`runtime.accepted(resolved)`
   + `payload=None`）存在同形状谎报，本修复未覆盖，见 runtime B_07 遗留节；
3. HTTP unary 路径已排查：租约被占时返回带事件类型的受理响应（非空完成帧），
   经 `encode_agent_response_for_wire` 独立编码，不经过本兜底，无同构场景；
4. 下游登记：`chat.invocation_ack` 需登记 relay-claw
   `docs/architecture/relay-agent-implementation.md` 映射表与平台侧文档；
5. 整类兜底（派生终态 + 迟到帧补偿）归云侧独立排期。
