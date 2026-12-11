---
title: JiuwenMate F_21 历史设计输入
type: reference
author: yan_zj
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_21_cross-group-search
---

# JiuwenMate F_21 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 群协作、历史检索与来源分享。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_21_cross-group-search](../../../../implementation-records/F_20261017_jiuwenmate-group-collaboration_cross-group-search.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

目标是让用户在 Web／飞书私聊或群 A 中，向同一个 Agent 查询它获授权群 B 的历史。PA-23 已提供 `search_group_messages`，可信主体固定为当前 Execution 的 Agent；JiuwenSwarm 负责当前授权范围与实际数据查询。

计划原先“GroupChatPort 不能跨群、对端契约待设计”的前提已由本地 PA-23 更新。本方案消费新契约，不重新实现模型工具、参与判断或窗口补读。JM-11 提供每群归档和底层搜索，JM-21 负责目标解析、跨库合并与搜索开放。

本次只设计和实现跨群搜索，不处理其他 IM 平台扩展。也不开放其他 Session 的私有窗口、私聊历史、跨 Agent 查询、向量语义搜索或命中邻居读取工具；JM-21 的其他平台子范围仍按开发计划单独跟踪，不能因跨群搜索完成就标记 JM-21 整项完成。

## 3. 设计约束、假设与待决问题

- 目录和访问表只引用 F_11，不另定义一套布局或权限表；每个群位于 `group_messages/<group_id>/`，无 namespace 目录层。
- 授权主体由可信 `execution.namespace_id` 和 `execution.agent_id` 决定，不从模型接收 Agent、Session、所有者或授权列表。当前提问者是否为目标群成员不参与搜索授权。
- 每次调用（包括分页）核对当前 Agent—app 绑定、Bot 当前群成员状态和可见历史下界；旧游标、旧 Request 或配置快照不能充当授权。
- `group_details` 当前群名存储及更新入口已存在。实现通过 `active_accesses` 枚举候选关系，逐一实时核验 Bot 成员状态后才读取当前名称、解析目标或打开归档；本地替身验证不等于真实飞书核验。
- 用户通常以群聊名称指定目标，因此群名到群 ID 的解析是跨群搜索主路径。复用 JM-11 `group_details(namespace_id, group_chat_id, name)` 当前群名数据，不另建映射表；只在当前已核验授权的群集合内解析，不能查询全局名称目录后再过滤。
- 群名使用当前已保存名称精确匹配，不做模糊搜索或历史别名匹配；若授权范围内重名，返回仅含授权群稳定 ID 的消歧提示；无匹配或名称不在授权范围时返回通用不可用，不透露其他群是否存在。
- 数据源为所有者本地已保存群记录，当前授权不代表已保存完整平台历史。

## 4. 总体方案与设计取舍

### 4.1 查询流程

```mermaid
flowchart TD
    TOOL[PA-23 search_group_messages] --> PORT[HostGroupChatPort.search_messages]
    PORT --> AUTH[核实当前 Agent 的授权群]
    AUTH --> TARGET[精确解析群 ID / 群名]
    TARGET --> READ[只打开授权群的独立消息库]
    READ --> MERGE[稳定排序合并与分页]
    MERGE --> RECHECK[复核授权与内容修订]
    RECHECK --> RESULT[带群来源的结果与完整性]
```

图中各群库分别读取，不承诺跨库、授权表与远端平台具有同一个原子快照；以最后一次授权核验和内容修订检查作为本次返回依据，变化时拒绝旧页或返回不完整。

### 4.2 关键决策

- **D-01 复用一个工具和端口。** PA-23 处理模型参数与结果展示，宿主实现 `GroupChatPort.search_messages`；不另加 `cross_group_search` 工具。
- **D-02 先确认目标，再读库。** 未指定群时搜索该 Agent 全部当前授权群；过滤只能缩小范围，不能扫描整个目录后再过滤结果。
- **D-03 各群独立保存，程序合并有限结果。** 接受多库查询代价；首期不复制正文到中央搜索库、不先建设向量索引。
- **D-04 新读取重新授权，旧上下文不自动擦除。** 撤权后拒绝后续搜索；已经进入模型窗口的工具消息按既有窗口规则保留，失效传播不在本项承诺内。

真实候选中，沿用“当前 Session 群”作为搜索默认范围会违背 PA-23，已排除；全目录扫描后过滤可能先读取无权群，已排除。物理集中消息库的方案已由用户选择的每群目录布局替代。

## 5. 详细设计

### 5.1 参数与目标解析

复用 core 公共导出的 `GroupMessageQuery`、`GroupMessageSearchHit`、`GroupMessageSearchResult`。至少提供单个 `query`、`keywords`、时间或发送者之一；`keywords` 最多 16 项，与 `query` 一起按 OR 合并，重复消息只返回一次。limit 默认 50、最大 500；群 ID／群名各最多 128 项。模型不提供 namespace 或 Agent 身份。

群聊名称是面向用户的目标输入，群 ID 是内部归档定位键。解析顺序固定如下：

1. 从可信 Execution 取得 namespace 与 Agent，枚举该 Agent 的 active 群访问关系，并实时核验唯一 app 对应的 Bot 当前仍在群内；状态未知、重复 active app 或核验异常安全失败。未通过核验的群不得进入名称解析或归档读取。
2. 只对通过核验的授权群 ID 调用 `GroupChatRepository.known_name_of(namespace_id, group_id)` 取得显式保存的当前名称，形成本次查询作用域内的名称→ID 对应。名称事实复用 `group_details`；JM-11 的飞书群事件和成员核验流程负责刷新名称。名称缺失时只能用 ID 定位，不能伪造名称匹配；搜索命中展示名称缺失时沿用底层契约以稳定 group_id 作为来源标签。
3. 用户提供群名时按当前名称精确匹配，不做模糊匹配、历史别名匹配或全局目录搜索。唯一匹配解析为对应 group_id 后，才打开该群归档；无匹配或名称不在授权范围时整次返回通用 unavailable，不透露其他群是否存在。
4. 若多个已授权群使用相同名称，返回仅包含这些已授权群稳定 ID 的消歧提示，不读取其中任意群，也不泄露授权范围外的同名群。用户可改用稳定 ID 或更具体的名称条件重试。

无群过滤时使用整个已核验授权集合；同一字段内多个值取并集，同时提供 ID 与名称时取两个过滤集合的交集。任何指定目标不能安全解析或无权时整次返回通用 unavailable，不悄悄丢掉该目标后假装搜索完整。


### 5.2 跨群检索与分页


时间端点、字面匹配等底层规则由 F_11 唯一维护。没有时间条件时查询所有实际保留且处于可见范围内的历史，不默认限制为最近若干天。

分页不能把所有群状态直接塞进 core 的 cursor 字段。实现使用不可预测的 URL-safe 随机 token，状态存 `agents.sqlite3` 的 `group_search_cursors`：绑定 namespace、Agent、规范化查询摘要、目标群、各群固定扫描上界、内容／授权修订、最后排序键与过期时间。数据库只保存 token 的 SHA-256 摘要，不存原 token、正文或文件路径；有效期为 15 分钟，签发时清理已过期行。token 不作为权限证明。

后续页必须提供相同查询条件，重新核实全部目标当前授权，并按保存上界和全局最后排序键查询。查询摘要排除 cursor 且规范化 ID／名称集合。新增消息在新查询出现，不混入旧分页；授权关系修订、来源绑定、可见下界、已存群名或正文修订变化使旧页失效。无效、跨 Agent 或跨 namespace 的游标不透露原查询内容。游标可重复使用以重读同一页，但每次仍鉴权及复核正文修订，不缓存旧正文结果。


### 5.3 来源、错误与附件

每条命中包含内部 group_id、当前群名、稳定 message_ref 与 GroupMessage；引用由宿主从可信群和消息身份生成，不使用物理文件路径。群名尚未核实时以稳定群 ID 展示，不制造可按名称精确定位的假群名。群名解析只在已核验授权集合中完成；搜索结果中的群名不能反向扩大后续查询的授权范围。

返回值携带本次 InvocationRef，按 core 契约区分完整、未完成、不可用和失败。原因是对模型安全的说明，不包含 SQL、文件路径、凭据或无权群存在性。正文撤回／不可用保持 text 为空，附件引用只返回当前可授权内容。全文展示截断由 PA-23 负责，宿主不把省略正文伪装成原文完整内容。

### 5.4 接入与能力开放

`HostGroupChatPort` 实现和当前群读取沿用 JM-11；本项扩展其 PA-23 搜索实现。`ExecutionDriver` 在群存储存在时为 `direct_message` 与 `group_message` Persistent Execution 注入带 `ConversationSearch` 和 cursor repository 的群端口；只对 `group_message` 继续预检 `current_trigger`。scheduled execution 不注入群搜索端口；Web／飞书私聊可以搜索 Agent 授权群，但不因此要求 Session 属于群。当前本地 PA-23 以端口是否注入注册工具，不增加 `enabled_features` 新字段；个人版及集群模式装配不变。

## 6. 影响面与实施设计

| 顺序 | 修改点 | 责任与可独立验证产物 |
| --- | --- | --- |
| I-01 | `group_chat_repository.py`、F_11 每群归档与访问关系 | 枚举当前 Agent 关系，核验成员并复用群名数据；不新增权限或群名表 |
| I-02 | `conversation_search.py`、`ports/group_chat.py` | 固定每群快照、授权内精确群名解析、多库合并与完整性状态 |
| I-03 | `group_search_cursor_repository.py`、现有 `agents.sqlite3` | 15 分钟不透明游标、查询与 Agent 绑定、每页重授权；只存摘要和分页元数据 |
| I-04 | `execution_driver.py` | 在 direct_message／group_message Persistent 执行中注入搜索能力，scheduled 和个人版接线不变 |
| I-05 | `test_cross_group_search.py`、`test_session_scheduler.py`、`test_cross_group_search_real_core.py` | 授权隔离、分页失效、模式接线和真实 core PA-23 工具调用 |

公共 DTO 沿用 agent-core PA-23，本仓通过 S_01 维护宿主授权和查询契约，不复制 core Schema。JM-21 仍属扩展，不纳入本期 S2a。整体架构文件未修改。

## 7. 兼容与迁移

依赖本地 PA-23 的新搜索结果，旧仅返回 `GroupMessagesResult` 的宿主不得冒充跨群实现。搜索身份不依赖 Request 的工作空间 scope，不扩大 workspace_read，不引入私有窗口检索。仅使用新版目录与数据库，不读取旧版数据。

每群数据库独立，查询取消后释放各连接；工作线程已开始的只读操作可能完成，但不因此发起新的页读取或写业务 Request。搜索游标清理只清自己的临时记录，不删群消息或 Agent 状态。

