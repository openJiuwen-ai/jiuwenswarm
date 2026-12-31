---
id: B_20261226_1606_app-builder-builtin-sync
title: 修复 App Builder 因缺少历史指纹而无法更新
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [builtin-skills]
files:
  - jiuwenswarm/common/builtin_skills.py
  - tests/unit_tests/test_builtin_catalog.py
  - docs/zh/智能体.md
  - docs/en/Agent.md
designs: []
design_note: 用户明确要求内置 App Builder 始终跟随随包版本，无独立设计文档。
---

# 修复 App Builder 因缺少历史指纹而无法更新

## 现象与根因

在 `c4b740dda9` 上，修改前的 App Builder 入口摘要未登记，存量安装会跳过入口更新。逐文件迁移还会因本地指南不同而跳过替换，入口和脚本无法保证属于同一版本。

## 修复与验证

按[内置能力目录规约](../../../../../specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md)复用整目录替换流程。仅 App Builder 跳过历史摘要检查，移除专用的入口和指南更新分支。保留原有历史资料，后续发版无需为该能力补录摘要。旧目录仅用于发布失败时回滚，替换成功后删除，不归档本地修改和新增文件。

取消归档后，Windows 项目 .venv 运行 `test_builtin_catalog.py -k "app_builder or catalog_capability"`，10 项通过，验证了无归档替换和发布失败回滚。临时工作区覆盖无历史文件、入口或指南及脚本变动、新增文件、重复迁移、随包入口缺失和其他技能自定义内容保留。未改动实际用户技能目录。
