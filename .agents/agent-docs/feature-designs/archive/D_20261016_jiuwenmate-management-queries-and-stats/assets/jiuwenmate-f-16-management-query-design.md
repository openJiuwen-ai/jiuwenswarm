---
title: JiuwenMate F_16 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_16_management-query
---

# JiuwenMate F_16 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 管理查询与执行统计。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_16_management-query](../../../../implementation-records/F_20261016_jiuwenmate-web-workbench_office-activity.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

办公室「活跃数据」页签目前使用前端样例：热力图、排行榜、工作记录和群聊表都不读取同事、执行或投递记录。查询失败时若继续显示这些样例，会把虚构数字当成当前事实。

### 2.2 目标与关键场景


### 2.3 本次范围与非目标

- 本次包含：只读汇总；办公室「活跃数据」全员与个体视图；权限与现有 Web 入口相同，固定为本地命名空间。
- 本次不包含：任务中心看板；一次 Request 的多次 Execution 展开；排队、执行中、暂停、结束、发送失败的分列（JM-16-V-01）；跨群搜索；修改执行或投递状态。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
    Page["办公室活跃数据"] --> RPC["jiuwenmate.activity.get"]
    RPC --> Query["ActivityQuery"]
    Query --> DB["agents.sqlite3 只读"]
    DB --> Colleagues["同事"]
    DB --> Requests["Request / Execution / Session"]
    DB --> Budget["已结算调用"]
    DB --> Delivery["文件投递"]
```

### 4.2 关键决策

#### D-01 活跃数据由一次只读汇总生成

- 选择与依据：页签需要的是按日、按渠道和按群的计数，不是任务看板。在服务端一次读出并汇总，页面不再保留第二套样例数字。
- 代价与成立条件：任务中心仍用样例，直到单独开工。

#### D-02 忽略的消息不进入任何活跃计数

- 选择与依据：JM-16-V-02 规定 ignored 不计为回复，也不计为失败。它同样不计入处理任务、时长、调用归属和群产物，避免把「未回复」显示成工作量。
- 代价与成立条件：只有已经写入 Execution 且结局不是 ignored 的 Request 才算任务。

### 4.3 替代方案与排除理由

#### R-01 继续由页面用样例，后台只提供 Token 总额

## 5. 详细设计

`ActivityQuery.report(namespace_id, *, now)` 返回 `generated_at` 和 `members`。每个成员包含：


私聊执行历史按 Request 显示各自的请求文本作为简短任务名；当旧记录缺少可用请求文本时，回退到会话标题。该文本仅用于历史行标题，不返回完整消息正文或额外上下文。定时任务仍显示计划名称，群聊仍显示群标识。

群名称使用 `group_details` 中已保存的群名；没有群名时使用平台会话标识，再没有映射时使用 `group_chat_id`。Web 方法不接受调用方传入的命名空间，只查询 `local`。

## 6. 影响面与实施设计

- 新增 `activity_query.py`、`tests/unit_tests/server/jiuwenmate/test_management_query.py`。
- `web_adapter.py` 增加运行时方法；Gateway 转发名单同步。
- 前端办公室「活跃数据」改为消费该查询；任务中心不改。
- 无旧数据迁移。查询失败不写成空成功。

