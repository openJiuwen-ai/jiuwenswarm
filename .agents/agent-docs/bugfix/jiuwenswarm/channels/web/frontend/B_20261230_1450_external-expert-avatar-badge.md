---
id: B_20261230_1450_external-expert-avatar-badge
title: SwarmFlow 第三方 Harness 专家缺少星标
type: B
author: wangcan103
author_email: wangcan103@huawei.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/workflowTypes.ts
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/shared.tsx
  - jiuwenswarm/channels/web/frontend/src/utils/teamMemberAvatar.ts
  - jiuwenswarm/channels/web/frontend/tests/workflowAgentIdentity.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/teamMemberAvatar.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/externalExpertAvatar.test.mjs
designs: []
design_note: 修复已有专家头像标识在外部运行时下的遗漏，不引入独立设计。
---

# SwarmFlow 第三方 Harness 专家缺少星标

## 现象与根因

用户反馈工作流树中第三方 Harness 专家没有原生专家的星标。工作流事件已经携带
`agent_template`；但 `workflowAgentIdentity()` 在存在 `agent_type` 时提前返回，
丢失模板引用。成员列表的 `getMemberAvatarIdentity()` 同样在 CLI 分支丢失该字段。
此外，`resolveTeamMemberAvatar()` 的品牌头像分支未返回专家角标。

## 修复与边界

工作流和成员列表均同时保留 CLI 运行时及专家模板引用；头像解析在 CLI 分支也返回
既有 `badge: expert`。Claude Code、Codex 保留品牌头像，其他 Harness 使用既有
插画回退并显示星标。来自绑定专家团的 CLI 成员也沿用相同星标。

普通 CLI Agent 不加星，原生专家、人类及 Leader 的既有行为保持不变。
复用现有角标组件和事件字段，无需修改后端或 agent-core。
中英文使用说明同步到 `docs/zh/AgentTeam.md` 和 `docs/en/AgentTeam.md`。

## 验证

候选为 `releases/0.2.12` 工作区的本次前端差异，Windows / Node 测试环境。
修改前新增回归分别复现模板引用丢失、CLI 头像角标缺失；修改后：

- `npm run test:workflow-agent-identity`：17 项通过。
- `npm run test:team-member-avatar`：14 项通过。
- `node --test tests/turnElapsedAvatar.test.mjs`：15 项通过。新增组件渲染用例从工作流与
  成员列表身份入口验证最终 DOM 含星标，覆盖独立专家、团内专家、已知及自定义 Harness，
  并验证普通 CLI 不含星标。已有套件输出 JSDOM CSS 解析及 React SSR 警告，但无测试失败。

同样的六个前端文件已同步到 `D:/Program Files/jiuwenswarm` 的 `0.2.12` 工作区，
逐字节比对一致，上述三组测试在该目录也全部通过。全仓文档 `--check` 在源码与调试
目录分别报告 46、48 条待同步或引用诊断，未涉及本次新建记录；本次未扩大范围处理。
调试目录执行 `node node_modules/vite/bin/vite.js build` 成功，更新本地 `dist/`，
仅有依赖注释和包体积警告；按本地约束未执行 TypeScript 静态检查。

未调用真实外部 CLI 或模型，未执行完整服务的端到端验收。事件中缺少
`agent_template` 且无法通过专家团识别的旧数据不做猜测补齐。

## develop 同步验证

目标基线为 `bfb1bfd2ca`。运行时代码沿用上述修复；组件渲染回归移至独立的
`externalExpertAvatar.test.mjs`，不改动原时间线测试的断言和生命周期。

- `npm run test:workflow-agent-identity`：17 项通过。
- `npm run test:team-member-avatar`：14 项通过。
- `node --test tests/externalExpertAvatar.test.mjs`：1 项通过，覆盖工作流与成员列表身份、
  独立及团内模板、Claude/Codex/自定义 Harness，以及普通 CLI 无星标。
- 附带运行原有 `turnElapsedAvatar.test.mjs`：14 个用例断言通过，但文件退出失败，
  主题头像用例在测试结束后产生 `window.clearTimeout` 清理异常。基线原始代码的整套
  和该用例独立执行均通过，尚未确定触发差异；本次不将其标为已修复或全套通过。
- 文档同步按本次三个 B/S 源文档执行；全仓只读检查仍有 7 条既有 F 文档诊断，均不在
  本次变更范围。没有修改这些历史文档以消除诊断。
