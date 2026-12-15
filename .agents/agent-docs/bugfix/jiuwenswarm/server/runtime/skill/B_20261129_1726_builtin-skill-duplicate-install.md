---
id: B_20261129_1726_builtin-skill-duplicate-install
title: 外部技能可与内置子技能同名安装
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [jiuwenswarm/common, jiuwenswarm/server/runtime/skill, jiuwenswarm/server/runtime/assets]
files: [jiuwenswarm/common/builtin_skills.py, jiuwenswarm/server/runtime/skill/skill_manager.py, jiuwenswarm/server/runtime/skill/skill_sync_http.py, jiuwenswarm/server/runtime/skill/skillpack_install.py, jiuwenswarm/server/runtime/assets/adapters/skill.py, tests/unit_tests/test_builtin_catalog.py]
designs: [D-20261103-1123-builtin-skill-catalog]
---

# 外部技能与内置子技能同名安装

## 现象与根因

GitCode #7288 涉及技能库里出现两个同名能力。以进阶日报为例，内置副本位于 `workswarm-builtin/references/capabilities/advanced-daily-report/`。外部同名包安装时只检查顶层目录，仍能新建 `skills/advanced-daily-report/`。

## 修复范围

在外部技能落盘前，按各入口实际使用的安装名称查询当前工作区已安装的总目录。命中子技能时返回名称冲突，强制安装也会拒绝。普通导入、市场安装、资产导入、技能同步和 SkillPack 独立成员安装共用该判断。技能同步 strict 模式在写入任何条目前完成冲突检查，best_effort 模式跳过冲突项。

当前契约见 `S_01_builtin-catalog`。本次围绕外部安装名称冲突交付，存量迁移和内置安装沿用父提交的实现。

共享检查也保护已安装的内置总目录。目标路径解析后指向总目录时，外部安装在写入前返回冲突，覆盖请求同样被拒绝。0.2.10 的四项定向回归通过，其中验证 ClawHub、marketplace 和 SkillNet 拒绝覆盖后，目录内容和安装账本保持一致。

## 验证

0.2.10 修复提交 `d494004437` 在 Windows、项目 `.venv` 和 Python 3.11 下通过 30 项定向用例。新增用例覆盖目录和单文件同名导入、`force`、不同名导入、市场入口、SkillNet 提交、资产导入、SkillPack 成员计划以及同步 strict 和 best_effort。外部来源相关回归使用本地替身，未连接真实市场服务。

本分支移植核对 Git 差异，未运行本分支的代码或测试。
