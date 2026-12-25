---
id: B_20261225_0957_builtin-skill-display
title: 旧工作区独立安装的内置技能缺少双语简介
type: B
author: 垚垚
author_email: 932255951@qq.com
modules: [skill-management]
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - tests/unit_tests/agentserver/test_skill_manager_skill_display.py
designs: []
design_note: 沿用安装账本、内置目录解析和既有双语展示字段，仅修复旧副本的读取路径。
---

# 旧工作区独立安装的内置技能缺少双语简介

## 现象与根因

企业版自动安装会跳过已有副本。旧工作区中独立安装的技能缺少新版 `skill_display.md` 时，原展示逻辑只查包内同名顶层目录，漏掉了内置总目录中的子技能。直接按名称回退还会让同名自建技能显示内置简介。

## 处理与验证

仅在工作区扫描时核实安装来源、目录归属及 `SKILL.md` 内容，再复用安装器的源目录解析逻辑。列表、分页搜索与当前详情使用相同的展示数据。保留本地展示文件，避免覆盖自定义内容或改变模型输入。

`test_skill_manager_skill_display.py` 复现了先安装旧版、再仅向随包目录添加双语简介的升级过程。回归覆盖两种目录布局、同名本地与第三方安装、冲突记录以及手动替换的正文。另在隔离工作区验证四项双语简介，切换语言后模型提示和技能工具返回的正文均与升级前一致。
