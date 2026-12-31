---
id: D-20261123-1247-jiuwenmate-welink-office
type: D
title: JiuwenMate WeLink 邮件、日历与会议
slug: jiuwenmate-welink-office
path_topic: jiuwenmate-welink-office
status: shipped
stage: archive
author: henry hu
reviewers: []
created: '2026-11-23'
updated: '2026-11-23'
archived-date: null
domain: messaging
modules:
- jiuwenmate
tags:
- welink
- office
scope: WeLink 本人邮件发送、日历查询与创建、视频会议创建的可信工具装配、身份与权限边界、持久化写回执和重试控制；不包含真实平台验收或未实现的读信、附件、修改删除能力。
plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261123-1247-jiuwenmate-welink-office
related:
- D-20261106-1713-jiuwenmate-colleague-configuration-and-connections
- D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery
- D-20261106-1713-jiuwenmate-employee-permissions-and-approvals
files:
- jiuwenswarm/server/jiuwenmate/welink_office_tool.py
- jiuwenswarm/server/jiuwenmate/welink_office_settings.py
- jiuwenswarm/server/jiuwenmate/welink_inbound.py
- jiuwenswarm/server/jiuwenmate/execution_driver.py
- jiuwenswarm/server/jiuwenmate/web_adapter.py
- jiuwenswarm/server/jiuwenmate/permission_runtime.py
lifecycle_history:
- date: '2026-11-23'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
source_path_date: null
source_path_date_note: 依据既有代码和实施资料补录，未发现这份设计的原始日期。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
source_plan: ../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261123-1247-jiuwenmate-welink-office
---

# JiuwenMate WeLink 邮件、日历与会议

## 1. 设计定位与阅读说明

本文将现有 WeLink 办公能力整理为一个有共同身份、工具和回执边界的设计。正文按当前代码描述可支持的范围及成立条件，不把本次补建设计当成历史开发前方案，也不倒推旧审批或平台验收。邮件、日历与视频会议共享装配和持久化机制，因此归入同一份 D，操作差异在 §5 分别说明。

本次用户确认的是补建 D、相关设计互链及计划主条目；本稿保持 proposals/draft。现有代码和测试断言属于设计输入，本次不执行办公操作或业务测试。尚无可直接归属本专题的 F，不新增 F，也不迁移其他历史 F 的归属。

<a id="archive-scope"></a>

现行生命周期说明：本 D 已依据用户本次确认，按 jiuwenswarm 本仓代码已实现范围归档为 archive/shipped。正文中保留的“本稿保持 proposals/draft”等表述是补建时的历史记录，当前管理状态以 frontmatter 和第 10 节归档记录为准。归档不代表真实平台或完整权限联调验收通过；§8 的验证场景及 §9 的已知限制继续保留，不新增 F，也不改变历史 F 归属。

## 2. 背景、目标与范围

### 2.1 背景与问题

现有连接身份 D 已说明账号、助手绑定和邮箱设置，IM D 已说明候选投递；两者不能完整解释办公工具何时出现、谁能操作本人邮箱、CLI 服务回执如何防止重复写入。尤其需要区分视频会议与日历邀请、服务接受与最终送达，以及同一请求范围的防重与全局恰好一次。

### 2.2 目标与关键场景

| 触发条件 | 当前代码行为与本文明确的目标边界 |
| --- | --- |
| 已绑定账号本人通过 WeLink 请求办公能力 | 按当前调用上下文注入 welink_office；其他发送者不能因群内可见员工就获得本人办公工具 |
| 查询日历或发送邮件、创建日程 | 使用已连接邮箱并做邮箱发现，参数不完整时由模型先询问，结构不合法由运行时拒绝 |
| 创建视频会议 | 使用 WeLink 账号及带时区时间，豁免邮箱连接；不能用日历事件替代视频会议 |
| 写调用超时、返回不明确或进程中断 | 保留 unknown，阻止适用范围内的重复写入；不把服务回执或历史工具列表当作最终平台事实 |

### 2.3 本次范围与非目标

包含 mail.send、calendar.list、calendar.create、meeting.create，以及动态工具装配、调用时身份复核、固定参数映射、持久化回执和停止重试语义。不包含读信、邮件附件、日程/会议修改删除，也不新增 OAuth、逐操作专用审批或办公回执自动对账服务。Agent Mail 与 Lark CLI 保留各自设计；真实凭据、租户权限和平台送达仍须单独验证。

## 3. 设计约束、假设与待决问题

- 模块使用本仓 [MODULES.yaml](../../../architecture/MODULES.yaml) 已登记的 jiuwenmate，职责参考[概览](../../../architecture/jiuwenmate/overview.md)及[架构](../../../architecture/jiuwenmate/architecture.md)，不新增模块或架构导航。
- 账号、助手和邮箱设置的权威边界引用[员工配置发布与连接身份 §5.6](../D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md#welink-binding-and-office-settings)；IM 候选投递引用[IM 接入 D §5.6](../D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md#welink-ingress-and-delivery)。办公写回执不能复用 IM 的 delivered 状态或历史对账结论。
- 通用审批由[员工权限模式与工具审批](../D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md)维护。工具指引中的明确意图要求不等于已有专用强制确认协议。
- 当前实际调用使用 reader_credential_dir 中的 WeLink CLI 身份。账号归一化、凭据有效性与真实租户行为不能仅由本地设置 connected 或替身测试证明。
- 待验证：真实邮件投递、日历邀请、会议号/加入链接、CLI 版本及租户权限；完整模型到工具及通用审批的联调。未取得这些证据，不写平台验收完成。

## 4. 总体方案与设计取舍

### 4.1 方案概览

ExecutionDriver 在构建调用上下文后，按可信请求来源选择并注入办公 provider；工具内部复核设置与绑定，转换固定 CLI 参数，通过 OfficeRuntime 保存写回执并调用 CLI。

```mermaid
flowchart LR
    A[ExecutionDriver 与可信请求] --> B[按本人绑定注入 provider]
    B --> C[welink_office 工具]
    C --> D[设置与当前绑定复核]
    D --> E[参数校验及回执查询]
    E --> F[写调用先落 unknown 占位]
    F --> G[WeLink CLI]
    G --> H[持久化 submitted 或 unknown]
    E --> I[日历查询返回 ok 或 failed]
```

箭头表示调用或状态提交；日历查询不写 office_operations 回执，精确的分支及顺序见 §5.6。

### 4.2 关键决策

1. **单工具聚合四类操作**：保持统一身份和回执机制，使用 operation 与字段白名单区分能力；代价是工具级权限与查询/写入的细粒度区别必须解释清楚。
2. **可信调用装配**：工具实例只从宿主上下文取得 runtime 和 request_id，不允许模型选择执行账号；临时工具列表参与调用指纹。
3. **结果不明优先阻断**：写前持久化 unknown，避免超时或恢复时盲目重发。代价是写前崩溃也可能留下未实际发送的 unknown，当前不能自动解锁。
4. **会议独立于邮箱连接**：meeting.create 使用账号和当前绑定，不要求邮箱发现；日历事件邀请仍属于 calendar.create，不能替代会议。

上述取舍整理自现有实现，不声称追认历史决策会议。本文未另行评估替代实现；本次也不设计 Bash 回退、跨平台工具替代或新审批机制。

## 5. 详细设计

### 5.1 模块责任与关键不变量

- [welink_office_tool.py](../../../../../jiuwenswarm/server/jiuwenmate/welink_office_tool.py) 负责 provider、WelinkOfficeTool、ConfiguredOfficeRuntime、OfficeRuntime、operation_args 及调用指引；均为复用现有实现，无业务代码变更。
- [execution_driver.py](../../../../../jiuwenswarm/server/jiuwenmate/execution_driver.py) 在 build_invocation 后调用 prepare_welink_office_invocation；[permission_runtime.py](../../../../../jiuwenswarm/server/jiuwenmate/permission_runtime.py) 继续装配员工通用权限 Rail。
- [welink_office_settings.py](../../../../../jiuwenswarm/server/jiuwenmate/welink_office_settings.py) 保存邮箱设置并进行连接预检，[welink_inbound.py](../../../../../jiuwenswarm/server/jiuwenmate/welink_inbound.py) 提供有效绑定查询，[web_adapter.py](../../../../../jiuwenswarm/server/jiuwenmate/web_adapter.py) 提供设置 RPC；本 D 引用其已有边界，不复制第二套连接状态权威。
- 工具只执行支持的四种操作；请求 ID 来自宿主。设置、平台副作用、回执 SQLite 与 IM 投递账本之间没有全局事务。

### 5.2 可信装配与权限

prepare_welink_office_invocation 仅在 execution.namespace_id=local、route_snapshot.channel=welink、按 execution.agent_id 查到有效绑定，且 request_input.source.sender_id 与 binding.account 经 casefold 后相等时注入。它不以群成员身份、被 @ 或正文声明代替账号本人核对。

注入把 (ConfiguredOfficeRuntime, execution.request_id) 写入 context.extras，追加 BuiltinToolSpec(type=jiuwenmate.welink_office)，并更新调用的 config_fingerprint；已有同 provider 声明时拒绝重复。build_tool 拒绝额外 params 或缺少可信 extras 的构建，WelinkOfficeTool 为当前调用创建，parallel_safe=False，不把同一状态实例作为多请求共享对象。

ConfiguredOfficeRuntime 每次调用先读邮箱设置；除 meeting.create 外，非 connected 返回 WELINK_OFFICE_NOT_CONNECTED 和 stop_retrying。随后重新查询绑定，账号 casefold 或 reader_credential_dir 与注入时不一致、或绑定消失时，返回 WELINK_BINDING_CHANGED 和 stop_retrying。该比较不等于每次重新验证 CLI 登录态，也不提供覆盖检查到发送之间的原子撤权保证。

“仅在用户明确要求时写入”“缺信息先询问”“unknown 后不改参数/Bash 重试”由工具描述与系统指引表达；员工发布权限快照及 Smart Approval 独立生效。provider 没有逐操作的人类确认字段，不能把通用 Rail 存在写成每次发送邮件/建会均已强制人工确认。Core 工具意图记账也不是平台回执或人工批准。

### 5.3 操作参数与外部契约

模型入口为 welink_office(operation, payload)，禁止额外顶层字段；operation_args 再按操作白名单拒绝未知 payload 字段。文本不能为空、不得超过 16000 字符、含 NUL 或以命令选项起始；邮箱数组要求 1～100 个有效地址。参数直接组成 CLI 参数列表，不接受任意命令或 shell 字段。

| 操作 | 参数及时间语义 | 邮箱连接与副作用 |
| --- | --- | --- |
| mail.send | to、subject、body；可选 cc，纯文本邮件 | 要求 connected，并在未命中写回执时做 mail autodiscover |
| calendar.list | start/end 为 YYYY-MM-DD，end 严格晚于 start 且不包含该日 | 要求 connected 和邮箱发现；只读查询不保存写回执 |
| calendar.create | subject、带时区且 end>start 的 start/end；可选 location、attendee | 要求 connected 和邮箱发现；省略 attendee 为个人日程，提供非空列表会发送邀请 |
| meeting.create | subject、带时区且 end>start 的 start/end、1～100 个 WeLink 账号 meeting_user_list；账号校验后去重，时间转换为毫秒时间戳 | 豁免邮箱连接及邮箱发现，仍要求当前有效绑定；使用空邮箱作为回执身份的一部分 |

视频会议参会人不能使用邮箱或猜测账号；日历 attendee 使用邮箱，不能混用。仅可向用户展示平台实际返回的会议号或加入链接，meetingId 只是主键，不能自行包装成会议号。现有“被 @ 账号邮箱”指引消费入站已解析的 personMail，缺少时先询问，不从姓名或工号猜测。

### 5.4 数据模型与事实归属

| 记录 | 权威位置与隔离 | 边界 |
| --- | --- | --- |
| 邮箱连接设置 | manager.db_path 中的 welink_office_settings，按 binding.agent_id 保存 account/email/enabled | connected 是本地设置事实，绑定和断开规则见连接身份 D；不是当前凭据或真实平台权限证明 |
| 写回执 | 当前 reader_credential_dir/office_operations.sqlite3，office_operations(key PRIMARY KEY, result TEXT) | 由 OfficeRuntime 创建并更新，使用上下文管理关闭连接；当前无自动对账、过期清理或 unknown 人工解锁接口 |
| 停止重试锁存 | 当前 WelinkOfficeTool.stopped | 仅该工具实例有效；不能代替 SQLite 的跨实例防重 |

prefix 为 hash([account,email,request_id]) 加分隔符，key 再拼接 hash([operation,payload])；payload 序列化按对象键排序，不对邮箱拼写、数组顺序、等价时区表达或操作含义进行语义归一化。request_id 由宿主提供，不是模型生成的幂等键。

回执表没有独立的 agent_id/namespace 列，隔离依赖实际目录及上述身份。会议 email 为空，因此同一请求中的会议与邮箱写操作也可能处于不同 prefix。新请求、账号/邮箱变化、目录变化不在原范围防重保证内；不宣称全局去重。

### 5.5 回执状态与含义

| 状态 | 产生条件 | 消费边界 |
| --- | --- | --- |
| submitted | 写调用进程成功、业务结果可接受，且有 success=True、非空 ItemId 或 code/resultCode 明确为 0 的证据 | 仅服务接受，不证明收件人收到、邀请接受或成功入会 |
| unknown + stop_retrying | 写前占位；写调用超时、异常、JSON/业务结果不明确、输出超过限制等 | 不自动重发，须外部核实；可能尚未发送，也可能已经产生副作用 |
| ok | calendar.list 返回可接受的业务结果 | 查询结果，不是写操作回执 |
| failed | 参数、绑定、连接、邮箱发现或查询失败等 | 按 §5.8 区分是否 stop_retrying，不一概允许或禁止重试 |

CLI stdout 超过 64000 字符或 JSON 无法解析时不将退出码当作成功。cli_result_accepted 还拒绝 success=False、error 或非零 code/resultCode；进程退出 0 自身不够证明写入已接受。

### 5.6 正常顺序与并发

1. ConfiguredOfficeRuntime 完成设置及当前绑定检查，构建使用当前 CLI、读取目录和邮箱的 OfficeRuntime。
2. operation_args 验证并转换参数；写调用先查询精确 key，命中则直接返回已有回执，不再做本次邮箱发现或发送。
3. 未命中时，非会议操作先做邮箱发现；失败返回 WELINK_MAIL_DISCOVERY_FAILED、stop_retrying，不建立新的写占位。
4. 写调用开启 BEGIN IMMEDIATE，在同 prefix 内检查已有 unknown。发现则拒绝新的写入；否则 INSERT OR IGNORE 落下 unknown 并提交。竞态中同 key 已插入时复用已存结果。
5. 事务外执行 CLI，timeout=60 秒；分类结果，写调用更新同 key 回执，再返回工具调用者。查询不执行占位和回执更新。

parallel_safe=False 是工具调度约束，SQLite 事务覆盖占位竞争，不覆盖平台发送。CLI 调用不与回执更新原子提交。精确 key 的历史成功回放优先于同 prefix unknown 扫描，因此不能把“存在 unknown”泛化为禁止读取所有已存成功结果。

### 5.7 中断、恢复与重试边界

- 同 key 写调用跨 OfficeRuntime 实例复用已存结果。同 prefix 的其他写参数在存在 unknown 时也被阻断；此前已 submitted 时，更改参数可能产生新写调用，不能称为每个请求只能写一次。
- 写前占位后、实际调用前崩溃会留下 unknown；外部已成功但回执更新前崩溃同样如此。恢复不自动判断是哪种窗口，当前没有类似 IM reconcile 的历史核对或清除 unknown 服务。
- 工具收到 stop_retrying 后锁存该结果，后续调用（包括查询）直接返回锁存值。工具层普通异常也保守返回 unknown、stop_retrying；该返回不保证已写入持久化表。
- ValueError 返回 INVALID_ARGUMENT，通常可以修正后再调用；邮箱发现、未连接或绑定变化带 stop_retrying。calendar.list 的 CLI 执行失败返回 WELINK_CALENDAR_QUERY_FAILED，不自行附加 stop_retrying。
- 停止等待或取消异步调用不构成 CLI/平台副作用撤销保证；工作通过 asyncio.to_thread 执行，不据前台结束推断邮件或会议创建未发生。当前不提供自动撤销或跨新请求的防重承诺。

## 6. 影响面与实施设计

### 6.1 现有实现单元

身份装配、固定操作参数、写回执和工具锁存均已有对应代码；本次只补建设计及导航，不调整业务机制。现有测试入口为 [test_welink_office_tool.py](../../../../../tests/unit_tests/server/jiuwenmate/test_welink_office_tool.py)、[test_welink_office_settings.py](../../../../../tests/unit_tests/server/jiuwenmate/test_welink_office_settings.py)及 [test_welink_multi_inbound.py](../../../../../tests/unit_tests/server/jiuwenmate/test_welink_multi_inbound.py)。读取现有断言不等于本次已运行或真实平台通过。

### 6.2 文档与计划交接

本 D 与连接身份、IM 投递、员工权限 D 互链，各自保留独立职责；原 F 全部保持原归属。现有 [JiuwenMate P 主条目](../../../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md)统一维护后续进度，不复用 JM-24/JM-25 的 Lark 或 Agent Mail 历史条目来声称本专题已验收。不新增 P/F，不扩展现有 S 或架构正文。

## 7. 兼容与迁移

仅新增文档与计划入口，不移动既有 D/F，不分配旧 JM 编号，不改变账号、数据库或 CLI 配置。沿用现有绑定和办公设置兼容，原历史正文、稳定 ID、作者、日期和验证记录不改。新设计没有旧路径，不虚构迁移别名；既有迁移映射继续原样验证。关闭邮箱连接不等于解除 IM 绑定或关闭会议能力；该兼容边界以连接身份 D 为准。

## 8. 验证设计与通过条件

下列为需要核实的场景和预期，不登记实际通过结果。组件场景可使用临时数据库、CLI 替身及受控顺序；真实平台场景需要获准的账号、租户权限和可检查的接收端。

| 场景 | 操作与观察 | 预期 / 当前待验证边界 |
| --- | --- | --- |
| 本人身份与工具装配 | 对比本人/其他发送者、不同 namespace/路由；观察 Spec、extras、指纹和 CLI 调用次数 | 只有满足注入条件的上下文得到工具，模型不能覆盖 request_id |
| 连接、撤权与会议例外 | 断开邮箱、切换绑定账号或目录，再分别调用邮件、日历、会议 | 邮件/日历受 connected 控制；会议豁免邮箱但不豁免绑定；真实登录态另查 |
| 参数与时间 | 非法字段/邮箱、时区缺失、结束时间、会议账号与邮箱混用 | 非法参数不派发 CLI；有效会议参数转换为毫秒，日历 end 为排他日期 |
| 成功重放 | 相同身份和 key 新建运行实例，观察 SQLite 与 CLI 计数 | 返回已存结果，不重复平台调用；submitted 不冒充最终送达 |
| 超时与恢复 | 写调用注入超时、在占位后及回执更新前中断；重建实例并更换参数 | 同 key 回放 unknown，同 prefix 新写阻断；不虚称能自动核定平台事实 |
| 并发占位 | 两个实例用同步屏障控制同 key 或同 prefix 首次写入顺序，观察事务提交和 CLI 次数 | 在同一数据库与适用 prefix 范围竞争占位，平台调用不与 SQLite 全局原子 |
| 查询与工具锁存 | 分别注入参数错误、发现失败、查询失败及 stop_retrying | 区分 INVALID_ARGUMENT、查询失败可再次调用及工具实例锁存；不混同持久化回执 |
| 真实平台与权限联调 | 用明确用户请求和可核对接收端执行邮件、日历邀请、视频会议，观察审批链及平台返回 | 核实实际租户权限、送达、邀请及会议号/链接；当前无本次验收证据，保持待验证 |

已有单测覆盖参数、本人注入、回执跨实例复用、超时防重、改参数不能绕过 unknown、会议例外等断言；并发、取消、真实权限 Rail 和平台联合场景仍需按实际版本验证，不能从替身覆盖推断已通过。本次只运行文档关联、引用及索引检查。

## 9. 设计风险与已知限制

- 明确意图的提示约束不能代替专用操作授权协议；通用权限模式实际如何裁决需按发布快照和运行配置核对。
- 回执是服务调用证据，不是最终送达证明；平台可能已生效但本地仍为 unknown，也可能尚未发送就被占位阻断。
- 原始参数摘要、账号/邮箱和目录决定防重范围；跨请求或身份变化不具备全局防重，会议与邮箱不能混作同一回执范围。
- unknown 当前无自动核对、解锁及清理接口，不设计绕过锁存的补发路径；真实结果只能先在外部平台核实。
- 本稿说明现行实现和可验证边界，不承诺已完成真实凭据、邮件/日历/会议或完整审批链验收。

## 10. 按日期记录的评审与设计修订

2026-11-23：依据本会话用户对补建设计、相关 D 互链及既有 P 主条目的明确授权创建本文。此记录确认文档整理范围，不等于正文已完成设计评审、业务交付或真实平台验收；reviewers 保持为空，不填 approved-date 或验收日期，生命周期保持 draft/proposals。未追溯补造原开发时间、作者或历史 F。

### 2026-11-23 按本仓已实现范围归档

依据本会话用户对正文范围及归档方案的明确确认，将本 D 从 proposals/draft 调整为 archive/shipped。四类办公操作、可信身份装配、连接与绑定复核、固定参数映射、持久化写回执及停止重试均已有本仓代码与实际执行入口；本次沿用“按代码已实现范围认定交付”的管理口径，不追认历史审批或平台验收。

归档只覆盖本文现行 scope：unknown 自动核对/解锁、跨请求全局去重和逐操作专用审批未实现，继续作为明确范围外限制保留。现有 15 个办公相关测试用例仅作为断言输入，本次未重跑业务测试；并发、崩溃与取消窗口、完整权限 Rail 及真实邮件送达、日历邀请、会议号/加入链接仍按 §8–9 待验证，不能据 shipped 推断通过。

稳定 ID、slug、path_topic、原始时间、作者、原文、旧章节锚点和既有关联保留。archived-date 记录本次资产归档管理日期，不是开发完成或验收日期；不补 approved-date、评审人或验收日期，不新增 F/P，不调整历史 F 归属。旧阶段入口通过迁移映射导航至本页，相关 D 和既有 P 主条目同步引用。

## 11. 参考与交接

- 直接设计协作：连接身份 D 维护绑定和邮箱设置，IM D 维护候选及平台投递，权限 D 维护通用审批；稳定 ID 见 frontmatter，正文入口见 §3。
- 其他体系边界：[Agent Mail D](../D_20261106_1713_jiuwenmate-agent-mail/design.md)与 [Lark 个人资料 D](../D_20261106_1713_jiuwenmate-lark-personal-data/design.md)仅供比较身份与运行时边界，不继承其实现归属。
- 关联实施归档：尚无可直接归属本 D 的现有 F。IM、分享或连接历史记录不作为本专题的直接实施；不新增 F，不恢复跨仓 F/D 关联。
- 开发交接：本次在设计整理和文档验证处停止。若后续改变目标、权限或 unknown 恢复机制，先确认设计；实际执行和验证继续由 jw-dev 在获准范围维护，不在本文预填结果。


## 补整理时的来源核对

下列原入口涉及后续类型或配套专题，当前保留原定位及边界，交付后补可用链接。

- `../../../development-plans/P_20261029_jiuwenmate.md#plan-D-20261123-1247-jiuwenmate-welink-office`
