---
id: F_20261124_1556_app-market-ai-roles
title: 应用市场 AI 角色清单与接入指引
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/extensions/app_market
  - jiuwenswarm/server/runtime/marketplace
  - jiuwenswarm/channels/web/frontend
  - jiuwenswarm/resources/agent/workspace/skills
files:
  - jiuwenswarm/common/builtin_skills.py
  - jiuwenswarm/extensions/app_market/app_ai_roles.py
  - jiuwenswarm/extensions/app_market/manager.py
  - jiuwenswarm/extensions/app_market/extension.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketAiRoles.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/SKILL.md
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/legacy_versions.json
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md
designs: []
design_note: 依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。
path_time: '15:56'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261124_1556_app-market-ai-roles.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: app-market-ai-roles
path_date: '2026-11-24'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261124_1556_app-market-ai-roles.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: e52bdbc2bb6d20f287b8a01a434f7bc1d121e39a
  migration_sha256: e05b6914541a04718fda79903edfd56159b0ca9172b33590e792acce7d0c8b84
- migration_source: .agents/agent-docs/features/F_20261124_1556_app-market-ai-roles.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: e52bdbc2bb6d20f287b8a01a434f7bc1d121e39a
  migration_sha256: e05b6914541a04718fda79903edfd56159b0ca9172b33590e792acce7d0c8b84
migration_source: .agents/agent-docs/features/F_20261124_1556_app-market-ai-roles.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: e52bdbc2bb6d20f287b8a01a434f7bc1d121e39a
migration_sha256: e05b6914541a04718fda79903edfd56159b0ca9172b33590e792acce7d0c8b84
---

# 应用市场 AI 角色清单与接入指引

## 实施决策

- 单角色接入指南补齐就绪与停止、WebChannel 请求和响应、取消与重试。Skill 校正当前 Gateway 的参数与返回语义，并按静态、单角色 AI 和 Team 的能力组织验收。
- 已确认的角色清单方案作为应用包内元数据。同一校验器在本地登记和 Hub 预检快照读取清单。有效清单生成现有 `ai` 声明，缺少清单时兼容旧应用。
- 本地及已安装 Hub 应用的详情经 `app_market.ai_roles` 懒加载角色卡片。后端按连接所有者读取清单并返回公开字段与受限大小的头像。部署包更新时只刷新匹配可信旧发行指纹的应用开发入口，已自定义的文件保留。
- 角色清单不接管运行授权与会话状态。安装前详情沿用 Hub 现有版本信息。契约见 [应用分发](../specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) 和 [内置能力升级](../specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md)。

## 验证

- Windows 项目 `.venv`，候选基线 `816ee815b`，锁定 Gateway `77c62403`。市场发布及 Skill 相关 pytest 定向用例 24 项通过，能力目录升级用例 6 项通过。覆盖所有者隔离、图片和纯文字角色、无清单兼容、无效清单拒绝以及实际上传请求中的包装 ZIP。Hub 上传使用模拟 HTTP 端点。
- `npm run test:app-market` 81 项通过。覆盖详情按需请求、Team 会话说明、队长标签、角色卡片和头像回退。
- 内置 Chromium 使用模拟应用详情响应核对中文详情页，显示「AI 角色」、团队会话说明、角色卡片和名称头像。
- 审查修订补充 UTF-8 文本校验。Windows 项目 `.venv` 定向 pytest 4 项通过，覆盖未配对 Unicode 代理字符在详情与本地发布入口被拒绝、旧登记保留、补充平面字符正常返回，以及 Hub 发布快照兼容。
- 基于 `upstream/develop` 的 `d5bc9f237` 解决冲突后，Windows 项目 `.venv` 定向 pytest 11 项通过，覆盖内置能力升级与自定义保留、AI 角色详情、无效清单拒绝、Hub 应用转换和发布快照。
- 本次未连接真实模型或实际 Hub 发布服务。

## 2026-11-26 布局修订

- 单角色卡片共享响应式网格，卡片包含角色简介和会话说明。团队继续按会话分组展示，并保留团队说明和队长标记。
- Windows 上 `npm run test:app-market` 90 项通过。使用实际已安装的黄沙镇往事和篝火狼人角色数据，在 Edge 的 1280px 和 390px 视口验证卡片顺序、单角色说明位置、团队的六张头像及窄屏无横向溢出。

## 2026-11-26 上架流程修订

- 首次市场启动依赖已登记的 `app_id`。Skill 先要求从应用目录联调，再在获得本机授权后登记，从市场执行启停验收。Hub 发布使用独立授权。验收按应用类型选择，登记结果不明时查询市场状态，启动验收失败时保留登记供修复。
- 总目录与应用开发入口登记了 `releases/0.2.10` 的历史发行指纹。Windows 项目 `.venv` 的 Skill 契约、按需读取和目录升级定向测试 5 项通过。用本机安装副本在临时目录验证新入口可更新和归档，重复迁移后结果稳定，自定义文本保留。此次验证未执行真实应用上架。
