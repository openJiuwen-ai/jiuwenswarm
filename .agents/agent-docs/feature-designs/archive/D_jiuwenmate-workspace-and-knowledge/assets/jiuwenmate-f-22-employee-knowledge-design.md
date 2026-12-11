---
title: JiuwenMate F_22 历史设计输入
type: reference
author: cycong_1
author_note: 文字从对应历史 F 原文提取，保留原作者；本次归类不代表原作者重新确认方案
modules:
- jiuwenswarm/server/jiuwenmate
source_id: F_22_employee-knowledge
---

# JiuwenMate F_22 历史设计输入

本附件保存原记录中的目标、约束、方案及预期验收，现归属JiuwenMate 工作空间、资源与知识装配。它是 [所属专题设计](../design.md) 的历史设计输入，不是当前实现或审批结论。

原记录及其后续实施、确认和验证证据见 [F_22_employee-knowledge](../../../../implementation-records/F_20261017_jiuwenmate-workspace-and-knowledge_knowledge-selection.md)。已被后续修订替代的方案只保留历史依据；当前行为及实际开放边界以该 F 的源码核对和对应代码为准，不能直接按历史草案实施。

> 2026-11-06 适用范围核对：原第 3 节“飞书私聊只有 workspace_knowledge_read、群聊无此权限”的渠道限制属于历史方案。当前 resolve_feishu_access 对群聊和私聊均授予 workspace_read，私聊另有 workspace_knowledge_read；HostWorkspaceAccess 优先采用通用读取分支，只有缺少通用读取且知识授权和副本有效时才限定到发布知识根。当前分支及验收条件见 [所属 D 第 5、8 节](../design.md)；原阶段记录保留。

## 2. 背景、目标与范围

员工配置可以保存知识名称，但发布不会使用这些名称，员工也不能读取对应内容。个人上下文已经能采集并发布 Markdown 页面。本特性让员工从这些已发布页面中选择，并在发布时把所选页面复制到自己的办公目录。

本次包含：列出个人上下文根目录下的普通 Markdown 页面；在员工详情增删选择；保存并发布后复制所选页面；系统提示写明副本的相对路径；飞书私聊仅可读取当前发布版本所选页面的副本。

本次不包含：学习、来源失效、知识版本撤权、core 可选知识端口、读取整个个人上下文目录、复制符号链接或根目录之外的文件。

## 3. 方案

`jiuwenmate.knowledge.list` 返回 `~/.jiuwenswarm/.personal_context/workspace/context` 下的普通 `.md` 页面，名称是相对路径，可以包含中文。反斜杠、`..` 和越出根目录的名称不列出。发布时 `assemble_resources` 只复制所选页面到 `resources/knowledge/<内容摘要>/`。摘要变化才生成新目录，已发布版本仍指向原来的副本。修改副本不改原件。未发布名称、`..` 和符号链接拒绝发布。

Web 私聊使用既有 `workspace_read` 读取整个办公目录。飞书私聊不获得通用 `workspace_read`，Request 只冻结 `workspace_knowledge_read`；`ConfigSnapshot` 保存知识根目录的相对路径，`HostWorkspaceAccess` 将允许根限制到该发布版本的 `resources/knowledge/<摘要>/`。飞书群聊没有该权限，飞书私聊也不能读其他办公目录文件或写文件。配置快照随 Request 固定，因此已受理请求只能读其版本中选择的副本；未选择的旧版本副本不进入允许根。

系统提示明确区分飞书私聊和群聊的文件范围，避免同事尝试访问办公目录其他内容。路径仍由 agent-core 的工作空间读取工具做相对路径、越界和符号链接校验。

