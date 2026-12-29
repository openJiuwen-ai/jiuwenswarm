---
id: B_20261228_1629_smart-approval-config
title: 智能审批配置模板遗漏五个运行时选项
type: B
author: nypdmax
author_email: chengkunck@gmail.com
modules: [agent-harness]
files:
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/agents/harness/common/rails/permissions/auto_config.py
  - jiuwenswarm/agents/harness/common/rails/permissions/auto_reviewer.py
  - jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/lifecycle.py
designs: []
design_note: 沿用现有智能审批配置契约，迁移 !13497 中的模板与默认值一致性修复。
---

# 智能审批配置模板遗漏五个运行时选项

## 现象与修复

develop 的运行时支持七个选项，但模板只列了两项字符上限。其余选项难以发现，且显式启用 `prune=True` 的模板合并会清理模板外的键。普通合并默认保留用户值，AgentOS 跳过该迁移。

补齐超时、输出格式、持久审计开关和两项自动文件交付限制，同步中英文智能审批指南。模板只列额外排除路径，运行时继续合并内置保护路径。规范化和直接构造共用 60 秒默认值，配置刷新读取规范化结果。保留部署方的显式值，包括 200 秒。

## 回归验证

基于 develop `cb453b0a1a`，cc-server 隔离环境使用 Python 3.11 和冻结依赖，候选树 `57ec595dcc8237623374bdfd34e8dd1e5ecae172` 不含开发记录。使用 `uv run --no-sync pytest --no-cov` 验证配置规范化、模板一致性、普通及清理模式升级、AgentOS 迁移边界、审批构造与热更新、审批路由，186 项通过。超时按 60 → 12 → 60 秒变化。未使用真实模型。
