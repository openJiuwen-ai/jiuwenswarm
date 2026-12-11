---
title: JiuwenMate F_21_02 历史设计输入
type: reference
author: LasVie
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_21_02_dingtalk-direct-message
---

# JiuwenMate F_21_02 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate IM 接入与候选结果投递。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_21_02_dingtalk-direct-message](../../../../implementation-records/F_20261025_jiuwenmate-im-ingress-delivery_dingtalk-messaging.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

> 2026-11-06 适用范围核对：初版范围表只描述私聊阶段；当前入站已有后续群聊分支。结合原 F 当前代码核对、F_27 后续修订及所属 D 阅读，不将早期“不包含群聊”当成当前全部能力。

## 2. 背景、目标与范围

### 2.1 背景与问题

已有钉钉渠道是普通模式：Stream 收消息后进入普通 Agent，单应用平铺配置，cron 依赖顶层 `last_*`。它不经过 JiuwenMate 的可信绑定、Request 幂等、调度器和投递账本。飞书已有 JM 入站与结果投递，本特性沿用同一分工，不为钉钉另建执行或恢复链路。

### 2.2 目标与关键场景


### 2.3 本次范围与非目标

- 本次包含：企业内部应用机器人的单聊和群聊文本入站与文本结果投递；群聊复用员工 `group_reply_mode`；`channels.dingtalk.apps[]` 多应用配置及兼容旧平铺配置；员工页面绑定、设置页逐应用管理；共用现有 IM manager 与投递账本。
- 本次不包含：附件入站、文件或媒体结果发送、用户授权 CLI、已读查询与撤回、第三方企业应用、多个普通应用及 cron 多机器人；持久 Inbox；Web 与 IM 统一并发；飞书运行路径的任何变化；配置聚合层。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
  S[钉钉 Stream 回调] -->|已绑定应用| G[DingTalkChannel 认领与标准化]
  S -->|未绑定应用| O[普通 Agent 路径]
  G -->|E2A jiuwenmate.dingtalk.inbound| A[AgentServer DingTalkInboundHandler]
  A -->|可信配置解析绑定| R[Session / Request 幂等受理]
  R --> M[共用 IM manager 与调度器]
  M --> P[PA 公共执行入口]
  P --> L[事件、最终输出与投递账本]
  L -->|channel=dingtalk, app_id| C[Gateway 按接收应用选择通道]
  C --> T{按会话类型发送}
  T -->|单聊| D[oToMessages/batchSend]
  T -->|群聊| G[groupMessages/send]
  D -->|结构化回执| L
  G -->|结构化回执| L
```

实线表示调用方向。钉钉只新增入站适配、发送回执和配置管理；受理、调度、执行与账本复用飞书与 Web 已有组件。

### 4.2 关键决策

#### D-01 已绑定应用的入站全部由 JM 认领

- 选择与依据：`DingTalkHandler.process` 在下载、写配置和普通路由之前判断 `config.agent_id`，绑定应用的事件只交给 JM；拒绝、失败或不支持都不回落普通 Agent，避免同一消息两边执行。与飞书一致。
- 代价：附件在首版被静默丢弃，不新增提示（用户决定）；群聊文本进入 JM 路由。

#### D-02 默认应用承担没有应用身份的普通消息

- 选择与依据：cron、心跳等普通消息不带应用身份，只能发给默认应用。默认应用为唯一的普通应用；没有普通应用时，只保留此前已标记为默认的应用（例如普通应用转为 JM 后）。JM 应用不会按位置被自动提升为默认。默认应用使用旧路由键 `default`；其他应用以 client_id 为键。找不到默认应用时消息丢弃并记日志，不回退到任一实例。
- 代价：删除普通应用后，钉钉 cron 推送不再发出，直到重新配置普通应用。
- 实现体现：`_choose_default`、`DingTalkChannel.app_id`、ChannelManager 派发不对钉钉做 channel_id 回退。

#### D-03 路由冻结接收应用，投递按接收应用匹配


#### D-04 设置页逐应用管理，表单不提交绑定

- 选择与依据：设置页保存 `apps[]`；每项先按 client_id 合并到已保存的应用再推导和校验，所以未提交的字段（`enabled`、应用级 API 地址、白名单、绑定、robot_code）保持原值，空密钥表示不变，默认标志由服务端推导。保存与绑定都在配置写锁内以文件中的配置为基础完成合并与写回，再用结果重启通道，避免并发保存互相覆盖或用内存旧值覆盖普通渠道写入的 `last_*`。已绑定应用的 client_id 不可修改，更换应用须在员工页面重新绑定。新增应用（含更换 client_id 后的应用）必须明确提交白名单，省略即拒绝保存；白名单格式错误时设置页同时锁定 client_id，重新填写白名单后才可更换。首次保存把旧平铺凭据迁入 `apps[]`，只保留 `last_*`、API 地址等共享键。
- 代价：不再接受旧的平铺表单载荷。

#### D-05 投递结果保守分类，避免无界重试


#### D-06 企业内部应用的身份边界

- 选择与依据：只接受单聊或群聊文本，必须有 msgId、conversationId、senderStaffId；不回退加密 senderId。事件带 robotCode 时须与配置一致；`senderCorpId` 与 `chatbotCorpId` 都存在且不同则拒绝，因为另一企业的 staffId 在本机器人所属企业指向其他人。
- 白名单：空列表表示不限制，因此只有未设置或空值才按空列表处理。字符串、含非字符串项的列表等格式错误原样保留，应用不启动；明确提交的非法值被拒绝，其他编辑不触碰原值；设置页标出需修正，用户重新填写前不提交白名单，也不能更换 client_id。省略白名单只对已保存的应用表示“不变”，新增应用没有可保留的值，省略即拒绝，不按空列表放行。不把格式错误猜成某种取值。修订前的归一化曾把这类值变成空列表、放行所有员工（第 10 节）。

#### D-07 跨连接复用只在钉钉侧检查（临时；已由 2026-10-26 [F_02_02](../../../../implementation-records/F_20261026_jiuwenmate-employee-config-and-connections_channel-binding.md) D-09 替代）

> 当前规则：每个钉钉应用有专属的运行 Agent，飞书和钉钉入站都核对连接登记；下列临时检查已撤回。

- 选择与依据：钉钉绑定与入站拒绝已绑定飞书的 Agent，以及已服务过群、飞书或其他钉钉应用会话的 Agent。会话事实在 AgentServer，绑定接口先经内部方法 `jiuwenmate.dingtalk.binding_check` 询问，再读取并保存配置；AgentServer 无法回答时不保存。入站检查保留为最终防线。飞书路径不做对应检查，保持原行为。
- 代价：一个已服务钉钉的 Agent 被绑定到飞书后，钉钉入站被拒，但飞书照常运行，并能读到该 Agent 原有的钉钉输出文件；停止钉钉入站不能隔离已有文件。由配置聚合层的连接登记关闭，构成合入依赖（第 9 节）。

#### D-08 群聊沿用现有群会话与员工回复模式

- 选择与依据：群消息按钉钉平台会话 ID 解析为 JiuwenMate 群身份，归档后按员工 `group_reply_mode` 决定是否创建 Request。明确 @ 当前机器人时由绑定员工受理；未明确 @ 的消息若由平台投递，则自适应模式进入既有职责参与判断、被动模式只归档。钉钉 Stream 的群机器人回调只投递 @ 到当前机器人的消息，因此真实钉钉群里未 @ 的消息不会进入该判断；自适应设置不能绕过平台的投递限制。对机器人专属的群消息回调，若 `isInAtList` / `atUsers` 与机器人身份字段缺失或不一致，以该回调已由当前绑定机器人收到作为 @ 机器人的证据，`@全体` 仍不视作对机器人的明确 @。Session 使用群身份，结果路由仍冻结钉钉应用 ID 和原平台群 ID；确认发送的回复也写入群公开记录，崩溃恢复只补归档、不重发。
- 代价与边界：本次只接收文本；钉钉的 @ 交接、附件和文件发送仍不支持。钉钉没有可用的群成员读取接口时，以当前绑定应用收到的群事件作为机器人仍在群内的证据。
- 实现体现：`DingTalkInboundEvent` 保存规范化群聊与提及字段；`DingTalkInboundHandler` 复用群目录、公开归档、员工设置和执行调度；投递载荷通过 `is_direct_message` 区分私聊和群聊。

### 4.3 替代方案与排除理由

| 候选 | 差异 | 排除原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 绑定 JM 的机器人只服务 JM，普通 `send()` 一律拒绝 | 以禁用发送规避选错机器人 | 用户决定与飞书一致保留普通发送；问题根因是回退规则 | 无 |
| R-02 没有普通应用时把第一个应用当默认 | 保证 cron 总有出口 | 会把消息改由另一个机器人发出 | 无 |
| R-03 保留旧平铺表单，只编辑默认应用 | 前端不改 | 旧表单会误改或清空 JM 应用；用户决定逐应用管理 | 无 |
| R-04 在飞书入站和绑定接口中同时检查跨平台复用 | 双向即时拒绝 | 改变他人负责的飞书路径；连接登记可以统一实现 | 配置聚合层交付后由登记替代 |
| R-05 Token 或应用缺失一律 pending | 实现简单 | 现有账本每轮约 1 秒认领一次，会无界重试并反复请求 Token | 账本具备退避后可再评估 |
| R-06 受理落库后再 ACK、新增持久 Inbox | 缩小丢失窗口 | 用户决定保持飞书式快速 ACK；平台重推规则未核实 | 有平台证据且飞书同步评估时 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 责任 |
| --- | --- |
| `im_platforms/dingtalk/configuration.py` | 配置归一化、默认应用、启动设置、合并与落盘、飞书绑定占用判断；纯函数，不访问网络 |
| `dingtalk_connect.py` | JM 认领与标准化、白名单与 robotCode 校验、路由键、结构化发送与 Token 分类 |
| `server/jiuwenmate/dingtalk_inbound.py` | 可信绑定解析、企业与历史连接检查、Session/Request 受理与路由快照 |
| `im_platforms/dingtalk/lifecycle.py` | 钉钉通道集合的串行重启：取出并停止旧实例，再按最新配置注册新实例 |
| `channel_manager.py` | 按平台与接收应用选择投递通道；钉钉普通消息不回退到任一实例 |
| `app_web_handlers.py` | 钉钉绑定、查询、读写配置；落盘后重启钉钉通道 |
| `execution_repository.py`、`delivery_service.py` | 按运行时负责的渠道集合认领与恢复投递；钉钉历史连接查询 |

关键保证（验证见第 8 节）：I-1 已绑定应用的事件不进入普通 Agent；I-2 同一 msgId 只产生一个 Request、一次执行和一次发送；I-3 结果只经原接收应用发给受理时的员工；I-4 没有应用身份的消息只发给默认应用；I-5 换成另一机器人时 `last_*` 从文件中删除；I-6 unknown 不重发，投递失败不重跑 Agent。

### 5.2 关键函数

| 符号 | 说明 |
| --- | --- |
| `dingtalk_apps(raw) -> list[dict]` | 读 `apps[]` 或旧平铺单应用；文本字段转为字符串，`allow_from` 转为列表，未设置的 `enabled` 按凭据是否齐全推导；计算默认标志 |
| `dingtalk_channel_settings(raw, *, api_base, oapi_base) -> list[dict]` | 生成要启动的通道设置；跳过停用、凭据不全和重复 client_id 的应用，普通应用只启动第一个 |
| `merge_dingtalk_config(current, changes) -> dict` | 只接受 `apps[]`；按 client_id 保留未提交的密钥、绑定和 robot_code；拒绝重复 ID、空 ID 和第二个普通应用；默认应用换成另一 client_id 或不再存在时去掉 `last_*` |
| `update_dingtalk_section(build, *, validate=None) -> dict` | 在配置写锁内读取文件中的 `channels.dingtalk`，交给 `build` 生成编辑，合并、校验后整段写回并返回结果；删除合并后不再存在的键 |
| `DingTalkChannel.app_id` / `persistent_app_id` | 路由键（默认应用为 `default`）/ 冻结路由使用的 client_id |
| `DingTalkChannel.send_persistent_result(...)` | 只发文本；分类见 5.6 |
| `allow_from_valid(app) -> bool` | 白名单是否为字符串列表；为假时应用不启动、保存被拒 |
| `ExecutionRepository.has_sessions_outside_dingtalk_app(namespace_id, agent_id, app_id) -> bool` | 已撤回（F_02_02）：原用于判断 Agent 是否已有群会话、其他平台单聊或其他钉钉应用的单聊 |

### 5.3 接口

- `channel.dingtalk.bind_agent`：`client_id`、`client_secret`、`persistent_agent_id` 必填，`robot_code` 可选。同一员工换绑时替换其原应用；绑定普通应用即把它转为 JM。拒绝已绑定飞书的员工；保存前询问 AgentServer，员工已服务其他连接时返回 `BAD_REQUEST`，无法询问时返回 `SERVICE_UNAVAILABLE`，均不保存。落盘成功但通道重启失败时返回 `CHANNEL_APPLY_FAILED`。
- `channel.dingtalk.get_bindings`：返回有效绑定的员工 ID。
- `channel.dingtalk.get_conf` / `set_conf`：读写共享键与归一化的 `apps[]`；`set_conf` 不接受平铺载荷。
- `jiuwenmate.dingtalk.inbound`：Gateway 到 AgentServer 的内部 E2A 方法，不在 Web 适配器的公开方法中。原有的 `jiuwenmate.dingtalk.binding_check` 已由 F_02_02 的 `jiuwenmate.connection.attach` 替代。
- 投递推送携带 `channel` 和 `is_direct_message`；ACK 信封使用同一渠道。

### 5.4 配置与默认应用

```yaml
channels:
  dingtalk:
    api_base: ...            # 共享，可被应用覆盖
    last_sender_id: ...      # 仅默认应用的普通 cron 身份
    apps:
      - client_id: ordinary  # 普通应用，即默认应用
        client_secret: ...
      - client_id: colleague
        client_secret: ...
        persistent_agent_id: agent-a
        robot_code: ""       # 留空沿用 client_id
```

旧平铺配置读取时视为单个默认应用；第一次通过设置页或绑定接口保存时迁入 `apps[]`。

### 5.5 身份、会话与路由

| 对象 | 取值 |
| --- | --- |
| namespace | `local` |
| Session | `ConversationRef.im_direct("dingtalk", json([client_id, conversationId]))` |
| Request `source_ref` | `dingtalk:message:` + `json([client_id, msgId])` |
| 发起人 | `dingtalk:<client_id>:<staffId>`，策略修订 `jm21-dingtalk-direct-v1`，权限与飞书单聊一致 |
| 路由快照 | `channel=dingtalk`、`app_id=client_id`、`target_id=staffId`、`source_message_id=msgId` |

### 5.6 投递结果分类


`delivered` 表示平台接受发送，不表示已读；本地投递键不是平台幂等参数。等待提示与结果使用同一接收应用匹配；核心只为群消息做参与判断，单聊在首版不产生等待提示。

### 5.7 并发与一致性

- Stream 快速 ACK 后到受理落库前崩溃会丢失消息；不承诺恰好一次。
- 配置写入在进程与文件双重锁内完成“读文件—合并—校验—写回”，再重启通道；绑定检查等异步步骤都在读取配置之前完成。普通渠道写 `last_*` 的既有路径不变，其写入不会被设置保存覆盖。
- 通道重启串行执行：后到的重启等待前一次完成；每次先取出并停止当时注册的实例，停止完成后才读取最新配置并注册。停止旧实例不再按 channel_id 注销，因为那会同时移除等待期间注册的新实例。
- Web 与 IM 两个调度器的并发计数仍各自独立。

## 6. 影响面与实施设计

### 6.1 修改点

| 范围 | 文件 |
| --- | --- |
| 钉钉通道与配置 | `im_platforms/dingtalk/configuration.py`、`im_platforms/dingtalk/lifecycle.py`（新增）、`dingtalk_connect.py` |
| Gateway 共享接线 | `app_gateway.py` 钉钉启停（`_stop_channel` 增加不注销选项，其他渠道行为不变）、`channel_manager.py` 投递匹配与派发回退、`message_handler.py` 钉钉 E2A 与 ACK 渠道 |
| 配置接口 | `app_web_handlers.py` 钉钉绑定、查询与读写 |
| AgentServer / JM | `agent_ws_server.py` 钉钉入站与 IM 运行时启动条件、`dingtalk_inbound.py`（新增）、`execution_models.py` 路由渠道、`execution_repository.py` 与 `delivery_service.py` 渠道集合、`feishu_group_fanout.py` 中共用运行时的投递渠道与钉钉处理器接入、`web_adapter.py` 平台显示 |
| 前端 | 设置页钉钉逐应用管理（类型、校验、表单项、适配器、`DingtalkChannelForm.tsx`、弹窗、控制器、列表）、员工页面平台绑定、中英文文案 |
| 测试 | `tests/unit/channel/test_dingtalk_persistent.py`、`tests/unit_tests/server/jiuwenmate/test_dingtalk_production_wiring.py`（新增）；同步既有测试中的钉钉载荷与 IM 恢复渠道 |

共享文件需相关负责人审阅：投递账本与接线（JM-09）、IM 运行时与调度（JM-07）、Gateway 与配置接口文件的检视人。飞书侧：本 PR 只在 `feishu_group_fanout.py` 的运行时构造中加入投递渠道集合与钉钉处理器，不改变飞书入站、绑定与配置接口。

### 6.2 文档同步

契约同步 S_03；开发计划仅保留 JM-21 设计索引。

## 7. 兼容与迁移

- 未绑定的钉钉应用继续普通入口，文件处理与 cron 读取不变；cron 只发给默认应用。
- 旧平铺配置可读取；第一次保存迁入 `apps[]`。不迁移业务数据，未新增数据库表。
- 设置页不再提交平铺载荷；旧的“删除渠道清空全部应用”改为逐应用删除。
- 回滚风险：已保存 `dingtalk` 路由的 Request 无法被不认识该渠道的旧版本解析，恢复扫描会失败。发布前须声明不可回滚，或先让旧版本容忍未知渠道。

