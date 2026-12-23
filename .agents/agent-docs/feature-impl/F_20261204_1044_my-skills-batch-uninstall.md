---
id: F_20261204_1044_my-skills-batch-uninstall
title: 我的技能批量卸载实施记录
type: F
author: william9200000
author_email: wangchen309@h-partners.com
modules: [jiuwenswarm/channels/web/frontend, jiuwenswarm/server, jiuwenswarm/server/runtime/skill, jiuwenswarm/common, jiuwenswarm/extensions/runtime_management_extension]
files: [jiuwenswarm/server/runtime/skill/skill_manager.py, jiuwenswarm/common/schema/message.py, jiuwenswarm/server/dispatch.py, jiuwenswarm/server/runtime/agent_adapter/management_routes.py, jiuwenswarm/server/runtime/agent_adapter/management_requests.py, jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py, jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts, jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx, jiuwenswarm/channels/web/frontend/src/components/SkillPanel/skillBatchUninstall.ts, jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json, jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json, docs/zh/技能.md, docs/en/Skills.md]
designs: [D-20261204-1016-my-skills-batch-uninstall]
path_time: '10:44'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261204_1044_my-skills-batch-uninstall.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: my-skills-batch-uninstall
path_date: '2026-12-04'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261204_1044_my-skills-batch-uninstall.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 843e8919b7530c0a005a23fff4d46e6a1274d211
  migration_sha256: dfa70c2e80a63be93d3d0c482366483dc47f4fb11a6c4f023ec67471b57b0036
- migration_source: .agents/agent-docs/features/F_20261204_1044_my-skills-batch-uninstall.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 843e8919b7530c0a005a23fff4d46e6a1274d211
  migration_sha256: dfa70c2e80a63be93d3d0c482366483dc47f4fb11a6c4f023ec67471b57b0036
migration_source: .agents/agent-docs/features/F_20261204_1044_my-skills-batch-uninstall.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 843e8919b7530c0a005a23fff4d46e6a1274d211
migration_sha256: dfa70c2e80a63be93d3d0c482366483dc47f4fb11a6c4f023ec67471b57b0036
---

# 我的技能批量卸载实施记录

## 关联依据

- 设计：[D-20261204-1016-my-skills-batch-uninstall](../designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md)。2026-12-04 用户确认后进入 `active` / `in-development`。
- spec：[S_02_skill-batch-uninstall](../specs/jiuwenswarm/server/runtime/skill/S_02_skill-batch-uninstall.md)。
- 日期：2026-12-04。
- 实际实施范围：新增 `skills.uninstall_batch`，并在 Web「我的技能」列表提供勾选、确认和逐项结果。单条卸载入口保持原样。

## 决策归属与关系

这是新能力，不替代 `B_20261201_1448_skill-uninstall-remove-failure`、`B_20261124_1704_skills-uninstall-missing-name-400` 和 `B_20261103_0936_skill-action-param-type-validation`。单条卸载仍然在目录没删掉时返回失败，企业单条南向仍然是 `DELETE /skills/{name}`。批量用独立的 POST，避免路径占位符。

## 上下文与跨边界影响（按需）

页面通过 `webRequest('skills.uninstall_batch')` 调用。开源 WebSocket 由 `dispatch` 和 `management_routes` 进入 `SkillManager.handle_skills_uninstall_batch`。企业 HTTP 的南北向都是 `POST /skills/actions/uninstall-batch`。每一项再调用现有 `handle_skills_uninstall`。至少一项成功时，沿用单条卸载的轻量技能轨刷新。

## 实际实现与开发决策

批量校验通过后，先只读区分技能包和其余技能，再按这个顺序调用现有卸载。页面勾选范围与 `isAdminManagedSkill` 相反。确认后一次提交，超时 120 秒。全部成功则退出勾选并刷新；部分失败则留下失败项和原因；请求不合法时不刷新已选；超时或请求异常则提示结果未知、刷新列表并退出勾选。

## 与设计的偏差

设计 D-03 写的是：后续项返回未找到，且删除前引用它的某个包已在本请求卸载成功，就把该项改成成功。实现收紧为：删除前解析到的目录必须位于该包目录之内。这样 origin 对不上而返回未找到时，不会因为同名引用被标成已删除。外部成员仍在包卸掉后按普通卸载删除。`batch-uninstall-V-07` 和 `V-08` 的通过条件不变。当前契约以 spec 为准。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-04，`batch-uninstall-V-01` 至 `V-08`、`V-11`、`V-12` | 本地 Windows，仓库 `.venv`，临时技能目录 | `.venv\Scripts\python.exe -m pytest tests/unit_tests/agentserver/test_skill_uninstall_batch.py tests/unit_tests/agentserver/test_skill_uninstall_remove_failure.py tests/unit_tests/agentserver/test_skills_uninstall_lightweight_reload.py -q --no-cov` | 28 passed | 未连真实企业网关 |
| 2026-12-04，`batch-uninstall-V-09`、`V-10` 的纯函数部分 | 前端 Node 测试 | `npm run test:skill-batch-uninstall` | 5 passed | 未在浏览器里点击列表、确认框和刷新 |

### 可见行为、副作用与证据有效范围

服务端测试直接调用 `SkillManager`，检查目录和账本，不经过浏览器。轻量刷新测试使用假的 agent 适配器，证明有成功项时刷新技能轨、不调用 `create_instance`。前端测试只覆盖可卸载判断、50 项上限、请求去重和失败项回选。

这些证据对应当前工作区代码。页面文案、勾选点击和确认框还没有在运行中的 Web 里看过；改动卡片结构或文案键后需要重看页面。

## 验证结论

- 已证明范围：两项删除、预置拒绝且另一项继续、目录删除失败保留账本、被技能包引用的成员拒绝、非法请求不删除、重复项只处理一次、容器成员随包消失、外部成员在包之后删除、origin 只删匹配的一条、单条卸载仍可用、有成功项时轻量刷新。前端纯函数符合勾选和上限规则。
- 未覆盖或未通过的承诺：`batch-uninstall-V-09`、`V-10` 的真实页面点击尚未执行。企业网关转发未在真实环境复测。
- 可支持的交付判断：接口行为有单测支持。页面主路径还不能据此视为已在浏览器验收。

### 覆盖与资料同步

已核对单条卸载、技能包引用和 HTTP 路由登记。已更新中英文用户文档、前端 locale，以及 `S_02_skill-batch-uninstall`。未改 TUI。未做浏览器验收。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 页面点击、确认和刷新未在浏览器执行 | 未验证 | 纯函数和接口测试不能代替按钮与列表刷新 | 打开「我的技能」，走通勾选、全选、确认、部分失败 |
| 企业网关真实转发未复测 | 未验证 | 路由表已登记无 `{name}` 的 POST | 企业环境对 `/skills/actions/uninstall-batch` 发一项合法请求 |

## 实施演进与修订（发生时填写）

无。
