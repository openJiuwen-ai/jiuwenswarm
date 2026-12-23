---
id: F_20261204_1551_skills-list-page
title: 技能列表分页查询实施记录
type: F
author: william9200000
author_email: wangchen309@h-partners.com
modules: [jiuwenswarm/server/runtime/skill, jiuwenswarm/server, jiuwenswarm/common, jiuwenswarm/extensions/runtime_management_extension, jiuwenswarm/channels/web/frontend]
files: [jiuwenswarm/server/runtime/skill/skill_manager.py, jiuwenswarm/common/schema/message.py, jiuwenswarm/server/dispatch.py, jiuwenswarm/server/runtime/agent_adapter/management_routes.py, jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py, jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts, docs/zh/技能.md, docs/en/Skills.md]
designs: [D-20261204-1537-skills-list-page]
path_time: '15:51'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261204_1551_skills-list-page.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: skills-list-page
path_date: '2026-12-04'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261204_1551_skills-list-page.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 1708d9fdb2b2793cde36fca46997239ce41b3fe2
  migration_sha256: 1cb5c9ccb3639862a5f10ec93e7df8ec84b9ce1aa06788b78d0d24133e6171c5
- migration_source: .agents/agent-docs/features/F_20261204_1551_skills-list-page.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 1708d9fdb2b2793cde36fca46997239ce41b3fe2
  migration_sha256: 1cb5c9ccb3639862a5f10ec93e7df8ec84b9ce1aa06788b78d0d24133e6171c5
migration_source: .agents/agent-docs/features/F_20261204_1551_skills-list-page.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 1708d9fdb2b2793cde36fca46997239ce41b3fe2
migration_sha256: 1cb5c9ccb3639862a5f10ec93e7df8ec84b9ce1aa06788b78d0d24133e6171c5
---

# 技能列表分页查询实施记录

## 关联依据

- 设计：[D-20261204-1537-skills-list-page](../designs/active/D_20261204_1537_skills-list-page/design.md)。2026-12-04 用户确认后进入 `active` / `in-development`。
- spec：[S_03_skill-list-page](../specs/jiuwenswarm/server/runtime/skill/S_03_skill-list-page.md)。
- 日期：2026-12-04。
- 实际实施范围：新增 `skills.list_page` 和 `GET /skills/query`。`skills.list` 仍返回全量列表。页面、TUI 和 IM 没有改调用。

## 决策归属与关系

这是新查询入口，不替代 `skills.list`，也不改变 `S_01_builtin-catalog` 的补齐规则。候选集构建抽成 `_collect_listed_skills`，两条接口共用。

## 上下文与跨边界影响（按需）

开源 WebSocket 由 `dispatch` 和 `management_routes` 进入 `SkillManager.handle_skills_list_page`。企业 HTTP 与开源 HTTP 都是 `GET /skills/query`。成功响应只有 `skills`、`total`、`page`、`page_size`。本方法没有加入安装或卸载后的 agent 重建和技能轨刷新。

## 实际实现与开发决策

参数先校验，失败直接抛 `SkillRpcError("invalid_params")`。通过后以 `refresh_marketplaces=False` 收集候选集，再按来源、类型、关键字过滤，按展示名排序并切片。`refresh_marketplaces` 和 `with_installed` 被忽略。

## 与设计的偏差

设计没有限制页码位数。实现拒绝超过 18 位的数字字符串，避免查询串变成超大整数。常规页码不受影响。其余行为按 D-01 至 D-07 实现。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-04，`skills-list-page-V-01` 至 `V-09` | 本地 Windows，仓库 `.venv`，临时技能目录 | `.venv\Scripts\python.exe -m pytest tests/unit_tests/agentserver/test_skill_list_page.py tests/unit_tests/gateway/test_pod_rest_map.py::test_skills_list_uses_the_dedicated_url tests/unit_tests/gateway/test_pod_rest_map.py::test_skills_list_page_uses_the_query_url -q --no-cov` | 12 passed | 未在浏览器或真实企业网关复测 |

来源、类型和排序用例用替换后的候选集检查规则。分页、关键字、企业版跳过未安装技能，以及不刷新市场，走的是真实扫描。

## 验证结论

- 已证明范围：默认分页与全量总数一致；筛选后的页不重复不遗漏；关键字只命中名称、展示名和描述；四种来源和四种类型符合页签判定；非法参数不扫描；`skills.list` 忽略分页字段且仍可刷新市场；企业版分页不含未安装市场和包内未安装内置技能；`GET /skills/query` 已登记。
- 未覆盖或未通过的承诺：页面没有改，因此没有浏览器验收。真实企业网关转发未复测。
- 可支持的交付判断：接口行为有单测支持。现有页面仍使用全量列表。

### 覆盖与资料同步

已更新中英文技能文档各一句，以及 `S_03_skill-list-page`。未改 `SkillPanel`。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 每次翻页仍全量扫描 | 有意取舍 | 分页只减小响应 | 若要降低扫描成本，先改设计 |
| 连续两页不是同一个快照 | 有意取舍 | 期间安装或删除可能让翻页重复或遗漏 | 调用方在筛选条件不变时自行重查 |
| 真实企业网关未复测 | 未验证 | 路由表已登记 `GET /skills/query` | 企业环境发一页合法请求 |

## 实施演进与修订（发生时填写）

无。
