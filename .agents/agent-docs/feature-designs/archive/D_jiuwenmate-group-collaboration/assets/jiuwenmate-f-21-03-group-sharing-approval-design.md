---
title: JiuwenMate F_21_03 历史设计输入
type: reference
author: yan_zj
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_21_03_group-sharing-approval
---

# JiuwenMate F_21_03 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 群协作、历史检索与来源分享。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_21_03_group-sharing-approval](../../../../implementation-records/F_20261028_jiuwenmate-group-collaboration_sharing-approval.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

## 2. 背景与目标

Agent 具备某来源群的读取权限，不等于所有者同意向其他群或私聊提问者披露内容。保留 `search_group_messages`，在宿主向模型释放跨群候选前增加所有者审批。当前群读取继续按原规则；私聊查询群内容亦需分享授权。

## 3. 方案与取舍

```mermaid
flowchart LR
    Q[跨群查询] --> H[宿主核验并冻结有限候选]
    H --> P[原生工具暂停，无正文返回模型]
    P --> O[所有者 Web 私聊卡片]
    O --> D{一次 / 永久 / 拒绝}
    D --> R[恢复原请求与原配置]
    R --> C[读取与投递前复核]
```

审批和永久授权保存在宿主 SQLite，拒绝 Agent 可写表格和提示词充当授权事实。候选预览只向配置所有者展示，不先进入请求模型。复用原生暂停／恢复，避免批准后创建另一任务而丢失原配置或重复执行。完全访问不跳过业务审批；原 IM 提问者不能使用普通工具批准接口自批。

