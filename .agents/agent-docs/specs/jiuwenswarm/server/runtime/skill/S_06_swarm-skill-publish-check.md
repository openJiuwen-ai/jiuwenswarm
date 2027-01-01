---
id: S_06_swarm-skill-publish-check
title: SwarmSkill 发布时的专家引用检查
type: S
author: wangcan103
author_email: wangcan103@huawei.com
modules:
  - skill-management
  - web-ui
files:
  - jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py
  - jiuwenswarm/server/runtime/marketplace/asset_package_builder.py
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/channels/web/frontend/src/features/assetPublishErrors.ts
  - jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx
---

# SwarmSkill 发布时的专家引用检查

最近修订日期：2026-12-30。

## 范围

WorkSwarm 的统一资产发布和旧 TeamSkills 发布入口检查本次发布快照。根据已解析的 frontmatter 判断 `kind: swarm-skill` 和兼容的 `team-skill`，支持 UTF-8 BOM。普通 Skill 不适用。

## 检查契约

- 递归解析发布快照内的 `.py` 文件，不执行或导入脚本。缓存和历史目录已在快照收集阶段排除。
- AST 中的 `agent_template` 字典键、字符串下标读写或关键字参数触发拒绝。
- 不检查非 Python 文件；脚本中的注释、文档字符串、提示词和普通字符串不因提及字段名而被拒绝。
- 不追踪变量或动态拼接出的字段名；此检查不保证发现所有运行时专家依赖。
- 脚本无法读取或解析时沿用 `INVALID_PACKAGE`；发现直接专家引用时返回 `SWARMSKILL_EXPERT_REFERENCE_UNSUPPORTED`，`field` 为包内相对路径。
- 新建发布草稿前检查，覆盖版本不绕过检查。失败不生成可提交草稿，也不调用远端上传。
- `for_publish=False` 仅由本地打包调用使用；本地安装、运行和打包不因该发布规则受限。该开关不作为发布 RPC 参数开放。

## 消费方

Web 按错误码显示 `assetPublish.errors.swarmSkillExpertReference` 的中英文提示。旧入口返回相同错误码和前端翻译键，并通过 AgentServer catalog 生成当前运行语种的 `detail`。

限制只由更新后的 WorkSwarm 客户端实施，不代表 Hub 服务端、旧客户端或既有发布草稿已执行此检查。
