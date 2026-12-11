---
title: JiuwenMate F_11 历史设计输入
type: reference
author: yan_zj
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_11_group-public-records
---

# JiuwenMate F_11 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 群协作、历史检索与来源分享。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_11_group-public-records](../../../../implementation-records/F_20261017_jiuwenmate-group-collaboration_public-records.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

本项实施前，`group_chat_repository.py` 只有平台群与内部群身份映射，JM-08 保存每个 Agent 的 Request，执行驱动没有注入 `GroupChatPort`。本次增加共享归档和宿主端口，为 PA-07／PA-23 提供真实消息保存、权限过滤和当前群查询。

本项让同一群的多个 Bot 共享一份逻辑记录，保存人类与 Agent 消息、编辑和撤回事实，支持最近扫描与底层搜索。私聊对话和 Agent 私有窗口不进入公共记录。跨群目标解析和多群结果合并由 F_21 负责，复用本项数据与同一个端口，不新增搜索工具。

附件引用属于本项；完整文件投递、历史全量回拉和跨来源派生内容失效不包含在本次范围。创建 `attachments/` 不等于已经下载附件或已授予文件工具读取权限。2026-10-30 起，频道记录页同时读取钉钉群归档；钉钉来源明确标记为机器人已收到的部分记录。

## 4. 总体方案与设计取舍

### 4.1 方案概览


归档和 Request 受理使用不同数据库，图中的先后顺序不表示跨库事务。只有公共消息提交成功才唤醒执行；归档成功但派发失败时，重投按消息 ID 去重并继续受理。

### 4.2 关键决策


### 4.3 替代方案与排除理由

## 5. 详细设计

### 5.1 存储目录及身份

```text
<用户数据根目录>/jiuwenmate/
├── agents.sqlite3
├── group_messages/
│   ├── <group_id_1>/
│   │   ├── messages.sqlite3
│   │   └── attachments/
│   └── <group_id_2>/
│       ├── messages.sqlite3
│       └── attachments/
└── workspaces/<namespace_id>/<agent_id>/
```

根路径复用 `default_data_dir()`，默认位于所有者本地 `.jiuwenswarm/jiuwenmate/`，尊重已有数据根目录配置。群目录只使用 `GroupChatRepository` 生成、登记并核实的内部 ID；群改名不改目录。

`group_chats` 增加数据根目录内 `group_chat_id` 唯一约束以及群名信息。现有重复 ID 若跨 namespace 冲突，升级时明确报错，不让两个群共用目录，也不未经核对自动改已有 Session 引用。每个消息库的 `archive_info` 保存 schema 版本、namespace、内部群 ID 和平台群身份；打开时逐项匹配。不存在、损坏或归属错误的数据库不按空库返回，查询不会自动创建它。

### 5.2 数据模型与访问关系

实际表结构由归档及关系仓储的 schema 维护；以下说明其语义，不复制完整 DDL。

| 位置 / 数据 | 关键字段及约束 |
| --- | --- |
| `agents.sqlite3` / `group_chats` | namespace、内部群 ID、平台、平台群 ID、可核实群名；保留现有平台映射唯一性 |
| `agents.sqlite3` / `agent_group_access` | namespace、agent_id、group_id、app_id、`status(active/left/unknown)`、visible_from、verified_at、revision、source_ref；关系键为 namespace＋Agent＋群＋app。不冗余保存 joined_at／left_at，当前状态与可信时间、来源共同表达边界 |
| 每群库 / `archive_info` | 身份、schema 版本、内容修订号、已知采集缺口；最大 ingest_seq 从消息表求得，不宣称拥有平台全量历史 |
| 每群库 / `messages` | message_id、固定 ingest_seq、GroupMessage JSON、UTC 微秒接收时间、平台修订时间与 source_ref；namespace／群身份由 archive_info 统一约束 |
| 每群库 / 撤回依据 | message_id 与可信撤回事件身份；允许正文首次收到前先保存撤回标记，后续重投也不得恢复正文 |

`visible_from` 表示本次有效访问期的保守历史下界；有可信入群时间则使用它，只有首个有效入站事实时使用该事实时间并标明其不等于真实入群时间。不能因另一 Bot 保存了更早消息就自动把这些消息开放给后来入群的 Agent。再次入群建立新的有效期，不自动恢复先前访问范围。

关系更新来自已校验入群／退群事实、绑定变更与当前平台成员状态核对。仅有 `group_chats` 行、旧 Request 或旧 `AccessSnapshot` 不能建立有效授权。迟到的旧入站事件不得把已退群关系重新激活；缺少可比较修订依据时，先核实当前状态，状态为 unknown 时不读取。

多个 Agent 共用一个群消息库，读取按各自当前访问关系过滤。不同所有者进程或机器不因同名平台群而共享本地文件。

### 5.3 关键模块与接口


对端方法沿用现有公共签名：

```python
async def recent_messages(execution: ExecutionContext, cursor: str | None = None,
                          limit: int = 20) -> GroupMessagesResult: ...
async def search_messages(execution: ExecutionContext,
                          query: GroupMessageQuery) -> GroupMessageSearchResult: ...
```


### 5.4 入站、出站和提交顺序

1. JM-08 校验接收 app 绑定、事件身份和群来源，解析内部群 ID。
2. 建立或核实该 Agent 的当前访问关系，再以群消息 ID 幂等保存公共消息。首次提交分配固定递增 `ingest_seq`；平台时间 `received_at` 不作为扫描进度。
3. 提交后才执行自身回声过滤、Request 构造与 Scheduler 受理。各 Agent 的 Request 仍按原身份分别去重；公共归档不采用逐 Agent 去重键。
4. JM-09 保存可靠平台发送 ACK 后，以 ACK 的消息 ID 和真实发送内容归档；不能把模型候选或尚未确认发送的内容当作群消息。自身回声与 ACK 按同一消息 ID 汇合；两者字段冲突需核对，不静默覆盖。
5. 发送 ACK 已保存而归档失败时，仅重试归档；不重新发送消息或重跑任务。归档已提交但 Request 未受理时只补受理。若渠道不能保证失败重投，应记录采集缺口，不能承诺无损收集。

`queued_request` 是相对于当前 Agent 的派发状态，不能固定存为所有 Agent 共用的布尔值；返回时结合该 Agent 的 Request 状态计算。

实际接线：绑定 JiuwenMate 的渠道订阅撤回、Bot 入群／退群和群更新；AgentServer 经 Gateway 的 `jiuwenmate.group.inspect` / `jiuwenmate.group.response` 内部交接核实当前成员与消息状态，严格匹配 query_id、app_id、chat_id。消息正文不可核实时返回 unavailable，不回退旧正文。成员不明则整次拒绝。查询绑定当前配置，不将旧 app 授权沿用给新绑定。



换绑 Bot 时核对旧 app 当前配置，只退休已不再绑定当前 Agent 的关系（unknown，来源 `binding:`）；新的有效入站可重新开启这种绑定退休关系并重设下界，但不能恢复物理退群关系。多个仍配置的 active app 继续按歧义拒绝。补归档使用稳定键分页与到尾回绕，单个故障群的首批 100 条失败不能一直遮住后续健康群。

### 5.5 当前群扫描与底层查询

`recent_messages` 从执行的 Session 记录解析群并核对 Agent 归属，不接受模型参数指定其他群。无 cursor 时取本地最近 limit 条、按扫描顺序返回，供 PA-07 使用；有消息 ID cursor 时定位固定 `ingest_seq`，从其后正向读取。分页位置可使用宿主短 token，必须与消息 ID 游标区分并绑定当前 Agent／群；后续页同样重新鉴权。

首轮读取固定本地扫描上界。仅在范围确已扫描到时返回对应消息 ID 作为 `scanned_through`，不得直接给出尚未扫描的库尾位置。正文暂缺或撤回仍可推进可信扫描位置。游标不在授权区间、无法定位或有已知采集缺口时返回 incomplete 或抛出明确读取错误；不从头重读后声称增量完整。

消息 ID 游标用于 PA-23 触发补读：必须支持从早于当前 Session 游标的触发消息向后读。触发排除与合并由 PA-23 做，宿主不基于“已被其他 Agent 处理”删除公共记录。稳定入库序号不随编辑变化；读取正文始终采用最新可信状态。

底层关键词按 Python Unicode `casefold` 后做字面子串比较，不能把 `%`、`_` 当通配符；时间统一 UTC，起止端点均包含，发送者精确匹配。搜索的授权目标、分页和完整性规则见 F_21。

### 5.6 附件与生命周期

实际下载的附件存放在本群 `attachments/`，使用宿主生成的文件名，保留平台来源与校验信息；不按用户文件名拼任意路径。下载能力未接通时只保留带来源的引用并准确标记可读状态，不伪造本地文件。

撤回或附件权限失效后，后续查询不返回可用正文／文件入口；对已下载副本进行撤销访问和清理，物理删除重试不影响先拒绝读取。该规则不承诺擦除此前已经进入模型窗口的内容。

Agent 普通文件读取不能直接访问群消息库、访问关系或附件根目录。文件是否可公开投递由文件／结果链另行判断，不能以群记录可检索代替附件下载或发送授权。

## 6. 影响面与实施设计

| 顺序 | 文件 / 接入点 | 修改与独立验证产物 |
| --- | --- | --- |
| I-01 | `group_chat_repository.py`、`conversation_archive.py` | 创建访问关系与每群数据库、归属校验、消息去重和撤回；使用临时所有者数据根目录验证 |
| I-02 | `conversation_search.py`、`conversation_resources.py` | 当前群扫描、底层搜索与附件引用；验证缺口、游标、重复和状态 |
| I-03 | `feishu_group_fanout.py`、Gateway Feishu 标准化与内部 E2A | 归档前置、当前成员事实、编辑／撤回事件、群名更新；保持个人版入口分界 |
| I-04 | `delivery_service.py` | 确认消息归档及失败后只补归档，不重发 |
| I-05 | `ports/group_chat.py`、`agent_manager.py`、`execution_driver.py`、`spec_provider.py` | 注入并核对宿主端口归属；群执行接通 PA-07／PA-23；F_21 未就绪时搜索明确不可用，不静默缩小查询范围 |
| I-06 | `tests/unit_tests/server/jiuwenmate/`、Gateway 及跨仓集成测试 | 建立下节测试入口，记录本地与真机证据 |

定稿宿主契约已同步 [S_01](../../../../specs/S_20261030_jiuwenmate-group-public-records.md)，未改写整体架构；core 公共协议引用对端 S_09。开发计划是状态和验收 ID 的唯一台账。

## 7. 兼容与迁移

仅创建新版目录与数据表，不读取或迁移旧版群归档；不改变个人版、集群模式或既有 Agent 办公目录。现有 `group_chats` 只说明身份，不因升级自动变成有效访问关系。首次建立空消息库不得宣称已采集平台历史。

多库没有原子总提交，重启后以每群已提交消息为事实，按稳定平台消息 ID 补保存／受理。去掉 namespace 路径层后仍核对每个库的 namespace 和全局群 ID 唯一性。关闭本能力保留归档，不自动删数据。

### 8.1 验证设计

沿用开发计划验收 ID，不另立整项验收标准：

| ID | 技术准备、操作及预期 | 层级 |
| --- | --- | --- |
| JM-11-V-01 | 两个 Agent / Bot 并发收到同群消息，重投及重启后仍只有一个群库、一条消息，各 Agent 的 Request 各自幂等；归档后派发失败能只补派发 | 真实临时 SQLite＋Scheduler；飞书样本与真机分开 |
| JM-11-V-02 | 当前群近期读取及 M120 触发、M180 旧游标的补读；覆盖未知游标、分页、不可用正文、queued 标记；结果给出准确来源与扫描进度 | 真实宿主＋PA-23；PA-07 的独立近期判断回归 |
| JM-11-V-03 | 撤回先于原消息、迟到重投、退群／解绑、权限未知、损坏／缺失数据库、路径越界、跨 namespace ID 冲突及附件不可用；均不能读出无权内容或误报为空 | SQLite 与故障／成员端口替身，另做飞书验证 |

实际入口：`test_group_chat_port.py`、`test_feishu_group_production_wiring.py`、Gateway `test_persistent_group_fanout.py`、`test_commit_port.py` 及 `tests/integration_tests/jiuwenmate/test_group_records_real_core.py`。最后一项使用真实 core、真实 SQLite 与宿主端口，但模型为替身，不等于真实飞书验证。

