---
id: F_20261229_1406_hide-enterprise-expert-create
title: v0.1.0 隐藏企业版专家创建入口
type: F
author: whds5279
author_email: 2755136018@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/port.ts
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/CatalogPage.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/GroupCatalogPage.tsx
  - jiuwenswarm/channels/web/frontend/tests/agentManagement.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/agentManagementLayout.test.mjs
  - jiuwenswarm/channels/web/enterprise_web_server/enterprise_catalog.py
  - tests/unit_tests/channels/web/test_web_server_catalog.py
designs: []
design_note: 发布分支上隐藏前端入口的局部改动，无独立设计。
---

# v0.1.0 隐藏企业版专家创建入口

## 关联依据

- 日期：2026-12-29。
- 分支：`release/v0.1.0_enterprise`，基线 `d8f791df72`。
- 范围：v0.1.0 暂不转测企业版专家自建与上传，隐藏用户面 Web 的创建入口，并固定关闭上下文中的上传开关。

## 实现与决策

- `port.ts` 新增 `canCreateExpert()`。个人版恒为 `true`；企业版由 `ENTERPRISE_EXPERT_CREATE_ENABLED` 控制，当前为 `false`。
- 「我的专家」的创建菜单（`AgentManagementPanel/index.tsx`），以及专家、专家团空列表的创建按钮（`CatalogPage.tsx`、`GroupCatalogPage.tsx`）共用该判断。
- 不整体回退 `e692cfee83`：该提交同时包含 Hub 资产放开、头像修复和视图列依赖。
- 专家详情页的「编辑」「删除」是原有按钮，保留。聊天创建预选技能 `resolveChatCreateSkill` 保留，企业版下暂不可达。
- 用户面 Web 后端 `enterprise_catalog.py` 用 `_LOCAL_EXPERT_UPLOAD_ENABLED = False` 让 `allow_local_expert_upload` 固定返回 `false`，与 Manager Server 保持一致。视图列 `upload_local_expert` 仍照常读取。
- 管理面同步隐藏「允许上传本地专家包」开关，并由 Manager Server 固定同一字段，见 agent-runtime `F_20261229_1406_hide-expert-upload-switch`。

## 验证

环境为 Windows、Node 18.20.8。先执行 `npm run test:agent-management` 和 `npm run test:agent-group-management` 生成构建产物，再临时把产物目录标为 ES 模块并预加载 `navigator`、`crypto` 后运行。

- `tests/agentManagement.test.mjs`、`tests/agentManagementLayout.test.mjs`：122 条，121 通过。
- `tests/agentGroupManagement.test.mjs`：14 条，13 通过。
- 新增用例通过：在 JSDOM 中挂载 `AgentManagementPanel`，个人版显示三处入口，企业版全部隐藏。
- 两条失败用例在本次改动前已存在，分别检查 `InputArea.tsx` 的选择禁用条件和卸载确认框。
- `.venv/Scripts/python.exe -m pytest tests/unit_tests/channels/web/test_web_server_catalog.py -q --no-cov`：31 条通过，覆盖 `upload_local_expert` 列为真时上下文字段仍为 `false`。
- 未在部署环境验证。

## 遗留

- `agent_templates.create`、`update`、`delete` 和 `agent_groups.create` 仍可直接调用。这是本次有意保留的范围。
- 上传链路依靠 Manager Server 固定返回 `false` 的 `allow_local_expert_upload`，由用户面 Gateway 的现有门禁拒绝。
- 已安装 `agent-creator` 的用户仍可在聊天中生成专家，已确认不纳入本次范围。
