---
id: B_20261228_1749_enterprise-expert-chat-create-skill
title: 企业版聊天创建专家预选了不存在的内置总目录技能
type: B
author: whds5279
author_email: 2755136018@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/features/agentManagement/port.ts
  - jiuwenswarm/channels/web/frontend/tests/agentManagement.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/agentManagementLayout.test.mjs
designs: []
design_note: 前端入口预选技能与会话模式的局部修复，无独立设计。
---

# 企业版聊天创建专家预选技能修复记录

## 现象与影响

专家管理页「通过聊天创建」专家和专家团的入口都预选 `workswarm-builtin`。企业版不会把该总目录装进租户技能目录，发送后 `skill_tool` 返回 `Skill not found: workswarm-builtin`。

创建专家入口没有指定会话模式，会沿用当前会话或未发送草稿的模式。进入团队模式时，未安装的预选技能会触发 `team skill not installed`。

## 关联设计与当前契约

[内置能力目录规约](../../../../../specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md) 原约定新建 Agent、专家团的前端入口直接选择总目录。本次在该处补充企业版例外。

## 根因与修复决策

`App.tsx` 中两个入口写死了个人版使用的 `workswarm-builtin`，没有区分企业版。

- 在 `features/agentManagement/port.ts` 新增 `resolveChatCreateSkill`：企业版专家返回 `agent-creator`，企业版专家团返回 `agent-group-creator`，个人版保持 `workswarm-builtin`。
- 两个入口改为调用该函数。
- 创建专家入口增加 `forceMode: 'agent'`，与创建专家团入口一致，个人版和企业版同时生效。

曾考虑由后端按需安装这两个技能，以及由前端在点击时查询技能是否已安装。最终只调整前端预选和会话模式，后端保持不变。

## 回归证据与适用范围

基线为 `release/v0.1.0_enterprise`。环境为 Windows、Node 18.20.8。Node 18 无法直接运行这两组测试，因此在 `npm run test:agent-management` 和 `npm run test:agent-group-management` 生成构建产物后，临时把产物目录标为 ES 模块，并预加载 `navigator` 与 `crypto` 后重跑。

- `tests/agentManagement.test.mjs` 与 `tests/agentManagementLayout.test.mjs`：120 条，119 通过，1 失败。
- `tests/agentGroupManagement.test.mjs`：14 条，13 通过，1 失败。

新增和修改的用例全部通过。两条失败用例分别检查 `InputArea.tsx` 的专家团选择禁用条件和 `AgentManagementPanel/index.tsx` 中的 `window.confirm`，这两个文件本次未修改。

未验证：前端完整构建和浏览器中的实际操作。

## 防错模式与资料同步

已同步内置能力目录规约。JiuwenMate 入口原本就预选独立技能，且企业版无法进入 JiuwenMate，本次未改。

## 遗留与后续

- 企业版启动时不再自动安装内置技能。租户没有 `agent-creator` 或 `agent-group-creator` 时，预选的技能仍不可用，需要由技能广场或管理面预置提供。
- 编辑技能入口仍预选 `workswarm-builtin`。
