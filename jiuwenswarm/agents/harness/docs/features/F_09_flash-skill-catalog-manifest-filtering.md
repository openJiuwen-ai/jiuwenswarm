# 技能清单上限上调至 100（云端最小修复）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-31 |
| 范围 | FlashSkillRail 740 技能清单条目上限 |
| 关联 spec | 无 |
| 提交 | a3efc9255（净效果即本文档描述的最小修复） |

## 背景与修复

云端部署不挂 relay 仓、环境里没有 manifest.yaml，技能直接从部署加载（约 70 个）。此形态下 740 技能清单 = 全部已加载技能按扫描序，受 `catalog_max_entries` 上限约束——原上限 50 会把排在约 60 位的 video-generator 截掉，模型不知道该技能存在（云端实际反馈的「技能看不到」）。

修复：上限 50 → 100，两处同步修改：

- `flash_skill_rail.py` `_DEFAULT_MAX_ENTRIES = 100`（代码默认值）
- `resources/config.yaml` `flash.skill_catalog.catalog_max_entries: 100`（模板显式值会覆盖代码默认，只改一处不生效）

附带保留 `interface_flash.py` 中 skills_dirs 解析异常的 exc_info 留痕一行（纯日志，无行为影响）。

## 验证

云端形态模拟（70 个已加载技能、无 manifest）：清单 70 条全展示、video-generator 在列、无截断尾注；96 个原始单测全绿，ruff 通过。

## 已知边界（本次不处理）

- **100 是悬崖**：云端技能数超过 100 后，排序靠后的技能会再次被截。长期解法是发布管线随技能目录下发 manifest.yaml，切换到启用集策展路径。
- 无 manifest 时清单无法区分 default_enabled，默认关闭的技能也会展示。
- 有 manifest 的环境（本地/relay）清单合并存在的禁用技能回流问题维持现状，另开专项提交修复。
