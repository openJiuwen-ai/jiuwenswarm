---
title: F_22 JiuwenMate 员工知识选择：实施与决策记录
id: F_20261107_1732_jiuwenmate-employee-knowledge
type: F
author: cycong_1
author_note: 按 Git 最早可追溯的文档创建提交署名；保留正文原责任人、确认及验证记录，不代表代码 owner
modules:
- jiuwenmate
legacy_module_refs:
- jiuwenswarm/server/jiuwenmate
files:
- jiuwenswarm/server/jiuwenmate/resource_assembly.py
- jiuwenswarm/server/jiuwenmate/spec_provider.py
- jiuwenswarm/server/jiuwenmate/ports/workspace_access.py
- tests/unit_tests/server/jiuwenmate/test_resource_assembly.py
- tests/unit_tests/server/jiuwenmate/test_resource_scope.py
designs:
- D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge
design_note: 当前按独立目标归属本专题，首次归并标识及拆分沿革见正文；本次从本记录原文显式提取目标方案并建立当前整理关联；不表示原阶段已有该 D 或获得整体审批，原关联保存在
  legacy_designs / legacy_design_note
legacy_title: 员工知识选择
legacy_designs: null
legacy_design_note: 历史设计关联待核实，不等同于没有关联设计；保留正文原架构及计划引用
legacy_files: []
legacy_id: F_22_employee-knowledge
legacy_number: F_22
renamed_at: '2026-11-07T17:32:37+08:00'
id_time_basis: normalization
path_topic: jiuwenmate-workspace-and-knowledge_employee-knowledge
legacy_path: jiuwenswarm/server/jiuwenmate/docs/features/F_22_employee-knowledge.md
migration_source: jiuwenswarm/server/jiuwenmate/docs/features/F_22_employee-knowledge.md
migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
migration_blob: b3e5f4c1c5b07688af13148ad882db12dc6ead1a
migration_sha256: 4e8cca1401d9259f6cd2eed9a37460fb69b48f914602003540a71e0fc1aab1d0
path_date: '2026-10-17'
path_date_note: 原稿 jiuwenswarm/server/jiuwenmate/docs/features/F_22_employee-knowledge.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
---

# 员工知识选择

## 1. 元信息

| 项 | 值 |
| --- | --- |
| 建档日期 | 2026-10-17 |
| 范围 | 员工详情选择已发布的个人上下文页面，并在发布时复制到该员工办公目录 |
| 方案成熟度 | 已确认（按开发计划 JM-22 的责任边界实现；旧发布快照可从已校验 Spec 恢复所选知识目录） |
| 计划条目 | [JM-22](../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-development-plan.md) |
| 负责人 | 常钰聪 |
| 状态 | 进行中（已补飞书私聊对当前发布版本知识副本的只读授权；真实飞书与真实模型读取未验收） |
| 设计依据 | [JiuwenMate 服务端架构设计](../../../jiuwenswarm/server/jiuwenmate/docs/designs/jiuwenmate-architecture.md) 第 10.4 节；开发计划 JM-22 |
| 关联 feature | 前置：[F_02](F_20261013_jiuwenmate-employee-config-and-connections_colleague-management.md)、[F_14](F_20261015_jiuwenmate-workspace-and-knowledge_workspace-read.md) |
| 验证摘要 | 复制、拒绝与目录列举测试随 `test_resource_assembly.py`。前端详情页测试随 `test:jiuwenmate-profile`。浏览器与真实模型未执行。 |
| Refs | 无独立 issue；需求来源为员工详情「知识」分区需要实际生效 |

## 2. 背景、目标与范围

员工配置可以保存知识名称，但发布不会使用这些名称，员工也不能读取对应内容。个人上下文已经能采集并发布 Markdown 页面。本特性让员工从这些已发布页面中选择，并在发布时把所选页面复制到自己的办公目录。

本次包含：列出个人上下文根目录下的普通 Markdown 页面；在员工详情增删选择；保存并发布后复制所选页面；系统提示写明副本的相对路径；飞书私聊仅可读取当前发布版本所选页面的副本。

本次不包含：学习、来源失效、知识版本撤权、core 可选知识端口、读取整个个人上下文目录、复制符号链接或根目录之外的文件。

## 3. 方案

`jiuwenmate.knowledge.list` 返回 `~/.jiuwenswarm/.personal_context/workspace/context` 下的普通 `.md` 页面，名称是相对路径，可以包含中文。反斜杠、`..` 和越出根目录的名称不列出。发布时 `assemble_resources` 只复制所选页面到 `resources/knowledge/<内容摘要>/`。摘要变化才生成新目录，已发布版本仍指向原来的副本。修改副本不改原件。未发布名称、`..` 和符号链接拒绝发布。

Web 私聊使用既有 `workspace_read` 读取整个办公目录。飞书私聊不获得通用 `workspace_read`，Request 只冻结 `workspace_knowledge_read`；`ConfigSnapshot` 保存知识根目录的相对路径，`HostWorkspaceAccess` 将允许根限制到该发布版本的 `resources/knowledge/<摘要>/`。飞书群聊没有该权限，飞书私聊也不能读其他办公目录文件或写文件。配置快照随 Request 固定，因此已受理请求只能读其版本中选择的副本；未选择的旧版本副本不进入允许根。

系统提示明确区分飞书私聊和群聊的文件范围，避免同事尝试访问办公目录其他内容。路径仍由 agent-core 的工作空间读取工具做相对路径、越界和符号链接校验。

## 关联导航（文档迁移补充）

- [D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge](../designs/archive/D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md)
