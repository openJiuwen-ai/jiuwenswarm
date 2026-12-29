---
title: Release 团队配额修复引用
author: null
author_note: 历史作者待确认；缺少原 owner 和可靠创建署名
id: team-quota-release
type: B
modules: []
files: []
designs: null
design_note: 历史设计关联待核实，不等同于没有关联设计
---

# Release 团队配额修复引用

主记录：agent-gateway 仓 `.agents/agent-docs/bugfix/enterprise/B_20261225_1743_team-quota-int32max.md`。

本仓 `releases/0.2.10` 配合 Gateway `release/0.1.1` 升级：三个配额默认值为 INT32_MAX；用户团队数与团队人数范围为 1–2147483647，组织团队数保留 0 表示不限制。用户面将 INT32_MAX 显示为“不限制”，保留原有配额拦截顺序，并补充旧组织配额和非法值回归测试。实际验证结果统一记录在主 B，不重复维护。

与 quota 展示对齐：成员面板也仅展示用户配额用量，不再追加组织配额；组织超限拦截不变。定向回归通过有限上限与不限制两种场景，浏览器页面复验待完成。
