---
title: JiuwenMate F_19 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_19_scheduled-requests
---

# JiuwenMate F_19 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 定时任务与到期请求派发。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_19_scheduled-requests](../../../../implementation-records/F_20261017_jiuwenmate-request-dispatch-and-control_scheduled-requests.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景、目标与范围

### 2.1 背景与问题

同事详情和办公区已有「定时任务」入口，但页面只有空状态。旧版个人定时任务每次触发另开会话并自行推送，不能作为新版同事的执行路径。新版需要把到期时刻交给已有调度器，由指定同事按普通任务执行，并沿用同一套预算和 Web 投递。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 在定时任务页保存计划 | 无法保存 | 写入该同事的一条计划，并显示下次触发时间 |
| 到达计划时刻且同事已发布 | 无请求 | 该时刻只产生一条 `RequestInput(kind="scheduled")`，进入该同事当前的 Web 聊天窗口 |
| 服务停机期间错过若干时刻，恢复后计划仍启用 | 无补发 | 补发停机期间到期的时刻，已记录的时刻不再接受 |
| 停用后再启用，且原下次时刻已过 | 可能补发停用期间 | 跳到当前之后的下一次，不补发停用期间 |
| 同事尚未发布 | 可能写成失败并跳过 | 下次触发停在该时刻，下一轮再试 |
| 删除同事 | 计划残留 | 该同事的计划和触发记录一并删除 |

### 2.3 本次范围与非目标

- 本次包含：计划的创建、列出、启停和删除；进程内周期扫描；补发与去重；Web 详情页编辑和办公区列表。
- 本次不包含：飞书或群定时投递；复用旧版 cron 的新会话和独立推送；任务中心；知识版本装配。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
    Page["定时任务页"] --> RPC["jiuwenmate.schedule.*"]
    RPC --> Service["ScheduleService"]
    Service --> Plans["scheduled_plans"]
    Sweep["每 30 秒扫描"] --> Service
    Service --> Accept["SessionScheduler.accept"]
    Accept --> Request["RequestInput kind=scheduled"]
    Service --> Fires["scheduled_fires"]
```

`AgentManager.start` 在调度器启动后开始扫描，`aclose` 取消扫描任务。删除同事时，先结束其执行，再删除其计划，然后删除同事本身。

### 4.2 关键决策

#### D-01 提醒进入该同事的聊天窗口

- 选择与依据：到期结果要出现在该员工已有的 Web 聊天里。已有会话时写入置顶会话，否则写入最近一条；还没有会话时使用 `employee:{agent_id}` 并列入聊天列表。同一同事的多次触发共用这个窗口。发生标识仍是 `schedule:{plan_id}:{utc_iso}`，不另建隐藏会话。
- 代价与成立条件：同一同事的多个计划写入同一个聊天窗口。同事还没有聊天时才新建 `employee:{agent_id}`。

#### D-02 一个到期时刻只接受一次

- 选择与依据：`source_ref` 为 `schedule:{plan_id}:{utc_iso}`。触发记录主键为命名空间、计划和该时刻。`accept_request` 对同一 `source_ref` 返回已有 Request。重启后已记录的时刻不再提交。
- 代价与成立条件：补发上限为每轮每计划 48 个时刻。超出的时刻仍保持到期，下一轮继续。

#### D-03 停用期间不欠触发

- 选择与依据：只有启用中的计划进入扫描。重新启用时，若原下次时刻已经过去，则改到当前之后的下一次，不回补。
- 代价与成立条件：停用跨越的时刻不会执行。启用期间进程关闭所错过的时刻仍会补发。

#### D-04 未发布时不推进游标

- 选择与依据：没有发布快照就不能执行。游标停在该时刻，避免把失败当成已触发。
- 代价与成立条件：同事一直不发布时，该计划每轮都会重试同一时刻。

### 4.3 替代方案与排除理由

#### R-01 复用旧版个人定时任务

- 排除理由：旧版每次触发新建会话并独立推送，和「指定同事、同一预算、JM-09 投递」不一致，也会和旧数据混在一起。

## 5. 详细设计

`ScheduleService` 持有会话仓库、调度器、快照函数和时钟。计划方法在调用线程内写库；扫描由 `AgentManager` 的异步任务调用。

| 方法 | 行为 |
| --- | --- |
| `list(namespace_id, agent_id)` | 返回该同事的计划，按创建时间排序 |
| `create(...)` | 校验名称、内容和 Cron；第一次触发取严格晚于当前的下一次 |
| `set_enabled(namespace_id, plan_id, enabled)` | 写入启停。启用且下次时刻已过时，改到下一次 |
| `delete` / `delete_agent` | 删除计划及其触发记录 |
| `sweep(limit=48)` | 为每个已到期且未记录的时刻接受一条 Request |

接受时使用固定主体 `local`，范围为 `scheduled`、工作区读和工作区写。路由快照的渠道为 `web`，目标为该同事的聊天会话键，来源消息标识为 `source_ref`，以便沿用 Web 投递。

Web 方法均固定命名空间 `local`：

| 方法 | 参数 | 响应 |
| --- | --- | --- |
| `jiuwenmate.schedule.list` | `agent_id` | `{ plans }` |
| `jiuwenmate.schedule.create` | `agent_id`、`name`、`prompt`、`cron_expr`；`timezone` 缺省为 `Asia/Shanghai` | `{ plan }` |
| `jiuwenmate.schedule.set_enabled` | `plan_id`、`enabled` | `{ plan }` |
| `jiuwenmate.schedule.delete` | `plan_id` | `{ deleted: true }` |

页面按同事设计稿组织，不直接填写 Cron。新建和编辑使用同一对话框：任务名称、描述、执行计划（周期、按间隔、单次）和可选生效周期。周期支持每天、每周和每月。同事详情列出计划卡片，可启停、立即运行、查看运行历史、编辑和删除。同事记录里的定时任务列出该同事的计划。到期提醒写入该同事的聊天窗口。空状态的「新增定时任务」进入该同事的配置页。左侧「定时任务」打开全部同事的任务表，可按执行者和状态筛选。

## 6. 影响面与实施设计

- 新增 `scheduled_requests.py` 与 `tests/unit_tests/server/jiuwenmate/test_scheduled_requests.py`。
- `AgentManager` 启动和关闭扫描，删除同事时清理计划。
- Gateway 转发名单与 `ReqMethod` 增加四个方法；`web_adapter.py` 调用 `ScheduleService`。
- 前端详情页和办公区消费上述方法。中英文文案同步。
- 不迁移旧版 cron 数据。计划表只在新版同事库中创建。

## 9. 2026-10-17 设计稿对齐（已确认范围，实施中）

- 共用新增/编辑弹窗：名称、描述、周期/间隔/单次、生效起止时间；保留已有 Cron 计划兼容。
- 同事配置页展示卡片、开关、立即运行/历史/编辑/删除；同事工作台左侧展示任务。到期提醒进入该同事的聊天窗口。
- 全局任务页展示执行者、计划、状态、累计次数，提供搜索、执行者及状态筛选；独立历史视图展示真实执行结果与原因。
- 后端沿用 `ScheduleService`、同事 SQLite 和普通 Request 路径，扩展计划字段并迁移旧表；新增 update/run/history，list 允许省略 agent_id。
- 手动执行不改变自动执行游标；单次执行完成后不再自动触发；有效期外不产生请求。启停计划与执行结果分别记录，接收成功不能冒充运行成功。
- 验证包含三类计划、有效期、编辑、立即运行、真实 Request 历史映射、旧数据兼容以及前端入口/表单/状态和浏览器视觉检查。

选择扩展现有计划模型以保留聊天窗口投递、预算和执行语义；不另建个人版 cron 执行路径，不用前端假数据填充运行次数或结果。

