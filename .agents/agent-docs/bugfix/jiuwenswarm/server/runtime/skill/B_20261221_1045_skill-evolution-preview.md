---
id: B_20261221_1045_skill-evolution-preview
title: 保存技能经验后文件预览与索引仍显示旧内容
type: B
modules:
  - jiuwenswarm/server/runtime/skill
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - tests/unit_tests/agentserver/test_skill_manager_files_rebuild.py
designs: []
design_note: 沿用 EvolutionStore 的经验文件生成规则和现有默认版本保存流程。
author: xiaoxd16
author_email: xiaoxundong@huawei.com
---

# 保存技能经验后文件预览与索引仍显示旧内容

## 现象与根因

在技能详情编辑已有经验后，经验页显示新内容，文件页的 `evolution/troubleshooting.md` 仍显示原文。对没有单独摘要的条目，`SKILL.md` 中的索引也会保留旧标题。保存接口 `skills.evolution.save` 只写了 `evolutions.json`。重新读取经验和打开文件预览用的是不同的文件。

## 修复与验证

保存前对所有操作统一校验经验分组，校验失败不进入渲染。在临时目录用 `EvolutionStore` 生成新索引和分组文件。只替换索引标记之间的内容和带生成标记的文件，保留技能正文、手写笔记和脚本。移除最后一条时清理生成内容。非默认版本在副本中重建，工作区消耗经验时也同步移除生成的预览和索引，保留工作区正文、手写笔记及未参与重建的版本。默认版本副本使用自己的技能正文，写入或更新版本元数据失败时恢复已改动的文件。

在临时工作区编辑、删除分组和清空经验，分别从经验接口与文件接口读回。用有、无默认版本的技能对照，另测未支持分组、渲染产物不完整、已跳过的经验、同名手写文件和版本元数据更新失败。保存后以非默认版本重建，检查工作区及目标副本清理结果。回归入口为 `tests/unit_tests/agentserver/test_skill_manager_files_rebuild.py` 中的 `test_evolution_save_` 系列和 `test_rebuild_non_default_sets_swap_workspace` 用例。
