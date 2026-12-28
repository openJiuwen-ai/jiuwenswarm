---
id: F_20261103_1149_builtin-skill-catalog
title: 内置能力总目录实施记录
type: F
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [jiuwenswarm/resources/agent/workspace/skills, jiuwenswarm/common, jiuwenswarm/server/runtime/skill, jiuwenswarm/server/runtime/agent_adapter, jiuwenswarm/channels/web/frontend]
files: [jiuwenswarm/common/builtin_skills.py, jiuwenswarm/common/utils.py, jiuwenswarm/server/runtime/skill/skill_manager.py, jiuwenswarm/server/runtime/agent_adapter/user_turn.py, tests/unit_tests/test_builtin_catalog.py]
designs: [D-20261103-1123-builtin-skill-catalog]
path_time: '11:49'
path_time_note: 保留正式原稿稳定 ID 中的原分钟精度，不采用本次迁移时间。
path_date_note: 原稿固定 Git 的 id 字段明确记录原日期与分钟；来源见 migration_revision / migration_blob。
path_topic: builtin-skill-catalog
path_date: '2026-11-03'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/builtin-skill-catalog.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 825f3fe7ba2b04e758544b6bb5955bccf56d7641
  migration_sha256: c3a9ac08b5f855a0f5f6f461c1444dfa5a34f1d432f6a5a019e741b94b6de630
- migration_source: .agents/agent-docs/features/builtin-skill-catalog.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 0eca501477eab40752e6dcf1de936d2cda0482bd
  migration_sha256: 19fe4845e6714ec1880bb756314adcbd8eb765d6dd469b2181ef1fe8d721c18a
migration_source: .agents/agent-docs/features/builtin-skill-catalog.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: 0eca501477eab40752e6dcf1de936d2cda0482bd
migration_sha256: 19fe4845e6714ec1880bb756314adcbd8eb765d6dd469b2181ef1fe8d721c18a
---

# 内置能力总目录实施记录

## 关联依据与范围

用户 2026-11-03 明确授权实施并直接提交中文 commit。设计为 [D-20261103-1123-builtin-skill-catalog](../designs/active/D_20261103_1123_builtin-skill-catalog/design.md)，当前契约见 [内置能力目录规约](../specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md)。实施基于 `codex/builtin-skill-catalog`、父提交 `b74891a6ca533b1ddce862eb84079ef1ea1c06d1`。

## 实际实现与取舍

- 将 35 个包内能力及配套资源移动到 `workswarm-builtin/references/capabilities/`，总目录负责分组导航与按需读取，实际说明仍独立维护。同步固定 Unix/Windows 路径、创建入口、资源测试路径、agent-data 导航和中英文文档。移除 project-maintainer 旧路径的打包排除项，使本次全量目录包含该能力。
- 总目录提示词直接声明应用开发适用于 code 模式，并区分选择总目录、选择应用开发、授权发布；子技能同步声明。没有新增任何模式过滤、Rail 门禁或发布接口限制。
- 默认安装和补齐只安装总目录。首次复制使用临时目录，工作区锁串行处理；现有目录不被启动补齐覆盖。
- 迁移按旧发行内容指纹及 builtin 来源识别，未改动副本归档于父技能 `.legacy/`。不删除用户修改或来源不明副本；旧版本差异不能确认时保留。保存禁用偏好给模型读取；旧名称显式选择补充总目录，保持原任务意图。
- 原有 Skill Creator 仍承担专项 creator 路由，改成同包文件读取。没有增加另一套模型选择器。

## 与设计的偏差和限制

保留旧资源的方式采用总目录内部 `.legacy/` 归档而不是删除，便于核对与中断恢复；它处于父 SKILL.md 边界内，不额外注册。没有尝试为历史版本生成未经核实的指纹，因此内容不匹配的旧副本可能继续作为独立项存在。逐子技能禁用迁入模型可读偏好，无法承诺旧独立执行开关相同强度的拦截，这是提示词方案的已知取舍。

此前应用市场检视的身份缺失、脚本覆盖、数据根隔离、运行态重新打开入口不属于本次 skill 收拢范围，未宣称修复。

## 实际验证

环境：Windows、项目 `.venv` Python 3.12；本地 core 安装的 `direct_url.json` 对应锁定提交 `b2a0a248c554753ba31727415fe17a03eed60b46`，未修改 core。

1. 定向运行 `test_builtin_catalog.py` 最初 6 个行为用例、`test_app_market_skill.py` 和 `test_utils.py` 的两个安装用例，8 通过、1 失败。失败为原应用开发测试使用系统 GBK 解码中文；增加明确 UTF-8 后单独重跑该用例通过。
2. 增加实际 core SkillTool 调用与模型可见 `data.content` 的按需读取验证。模拟文件系统适配器读取真实资源；初次测试断言错误地使用子技能并未完整拼写的环境变量名，改为已有会话契约的断言后通过。总入口读取只请求 SKILL.md，包含 code/发布约束；显式请求子路径后才读取子技能正文。
3. 已证明安装/补齐单入口、两种实际发现器不展开子技能、35 条目录链接可读、子脚本存在、来源/内容识别、禁用偏好、修改与同名本地副本保留、重复迁移、移动后中断恢复和复制失败不迁移。
4. 执行 `node jiuwenswarm/scripts/generate-agent-folders.js` 更新本地资源导航（该生成文件在现有仓库中被忽略，不纳入提交）。
5. 通过现有 setuptools 后端实际构建 wheel，检查产物包含总入口、目录、35 个能力入口、应用发布脚本与 project-maintainer。构建产物仅放临时目录，未提交。未运行格式化、静态检查或全量 UT。

上述通过用例共 10 个不同场景。实际模型自主选择、非 code 场景遵循率、浏览器点击与团队模型执行未做端到端验证；只证明资源结构、工具可见文本及本地迁移行为，不声称完成真实模型或浏览器验收。

## 交付与复查

2026-11-03 后续修复：实际工作区中 8 个历史原版未被单版本指纹覆盖，重复安装副本又因已有归档留下独立卡片；修改副本继续以 builtin 来源展示，总目录导航升级也未显式提供 app-market 检索词。修复及真实运行服务取证见 `B_20261103_1636_builtin-catalog-upgrade`。此前“内容不匹配的旧副本可能继续作为独立项”的历史验证结论保留，当前可验证旧发行已扩展迁移范围，无法确认原版的副本改以本地技能保留。

复查重点是新的目录资源均进入提交与打包范围、已有用户资产无损、提示词加载边界和新旧创建入口。状态与索引由文档同步工具维护；提交不包含真实配置、密钥、日志或覆盖率产物。实际提交 SHA 由 Git 提交结果提供，不在提交前编造。

## 2026-12-19 系统插件转换入口合并

系统插件开发和 DSH 转换共用同一份模板、验证脚本和安装流程。沿用总目录的单一注册方式，由 `jiuwen-system-plugin-dev` 根据任务按需加载文件。

旧转换技能通过相对路径读取旧开发技能的指南。单独升级开发技能会让这些链接失效。`jiuwenswarm/common/builtin_skills.py` 在发布前一起检查两个目录和入口，保留仍被定制内容依赖的旧文件。`legacy_versions.json` 收录了上一版统一技能的目录指纹，已安装的原版可继续升级。详见[内置能力目录规约](../specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md)。

在 `8b793163d` 基线和 Windows、Python 3.12 环境下，对 11 个历史版本的目录和技能文件分别执行两次 `ensure_default_builtin_skills()`。原版均切换到统一入口，第二次运行未重复归档。定制副本仍能打开原指南。交付脚本使用宿主的事件类型注册函数，同时订阅 `ui.ready` 和 `context.usage.updated` 的插件通过了首条文字检查。该检查只触发 `ui.ready`。组合包使用成员 ID 查询，使用根 ID 重载和卸载。未验证真实模型自主选择或浏览器显示。
