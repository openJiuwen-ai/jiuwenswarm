---
id: B_20261208_1715_issue7543-team-artifact-duplicates
title: Issue 7543：团队历史混流与残缺路径导致产物重复
type: B
author: zhaozixuan
modules:
  - jiuwenswarm/enterprise/team
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/enterprise/team/session_live.py
  - jiuwenswarm/channels/web/frontend/src/features/humanMemberDeliveries.ts
  - tests/unit_tests/agentserver/test_team_session_live_history.py
  - jiuwenswarm/channels/web/frontend/tests/humanMemberDeliveries.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
designs: []
design_note: 修复既有成员输出归属和按完整路径区分产物的行为，不改变协议或新增产品能力，无独立 D。
---

# Issue 7543：团队历史混流与残缺路径导致产物重复

## 现象与证据

集群团队中 B 写文件、A 读文件，依次处理 test_1.txt 和 test_2.txt。
实际 outputs 中每个文件各一份，session_assets.json 也只有两个登记项，
但 Web 产物面板出现两个同名 test_1.txt 或 test_2.txt，刷新后仍可能出现。

用户提供的两份原始提示词异常历史中，存在以下持久化文本：

- 一条记录从 `9a67e_session/team-workspace/artifacts/day/outputs/test_1.txt` 的路径中部开始。
- 另一份历史把路径拆为 `/home/app/.ji` 和
  `uwenswarm/profile/.../team-workspace/artifacts/day/outputs/test_2.txt` 两段；
  同一份历史同时保留成员的完整最终回复。
- 另有历史记录将 A 的说明插入 B 的文件交付文本。

上述片段已脱敏；完整现场记录保留在用户取证目录，不进入仓库。
原始最早的五条产物现场没有历史，不能直接认定与本次根因相同。

## 根因与修复

1. `_LiveHistory` 原来在会话层使用单个 pending 文本缓冲。
   任意成员的工具调用或提问都会清空并写出缓冲，造成跨成员拼接、从路径中部切段；
   任意成员的非空 final 也会清除其他成员未完成的文本。
   修复为按角色、成员、轮次和输出段保存缓冲，边界只处理对应输出，
   流结束逐个写出，并保留原成员和输出段归属。旧的无身份事件仍使用独立默认作用域。
2. `withArtifactReferences` 原先可以从残缺 token 中部重新匹配任意以斜杠开头的后缀。
   例如从 `uwenswarm/profile/...` 提取 `/profile/...`，或从省略路径提取
   `/team-workspace/...`，并添加到 fileItems。
   修复为要求路径前是文本起点或空白/Markdown 标点边界，拒绝 URL/双斜杠，
   不再把已观察到的残缺或省略路径后缀生成文件卡片。

产物仍以完整路径区分身份，不按文件名合并；不同目录中的合法同名文件继续分别显示。
已有可下载 fileItems、正常完整路径和个人版行为保持现有语义。
本修复不检查文本路径的磁盘存在性，也不改写已存的损坏历史文本；
旧会话刷新后通过前端边界检查避免再次生成这些错误产物条目。

## 回归验证

基线：develop `641c39ce53fa500bc8b957539c320a8028f066ca`；候选为 fix/issue7543 工作区。
环境：Windows，仓库 Python 3.11.18、pytest 9.2.0，Node 24.21.0；
测试所需 esbuild 临时装在仓外，不改依赖锁。

- 修复前：新增后端 6 个用例全部失败；新增前端用例中残缺路径与恢复去重 2 个失败。
- 修复后：`test_team_session_live_history.py` 11 个通过，覆盖跨成员工具边界、
  final 作用域、独立轮次/输出段、结束写入的归属、取消队列以及实际直播转发入口。
- `npm run test:human-member-deliveries`：19 个通过，覆盖残缺/省略路径、
  完整路径的 Markdown 边界、历史恢复后两个产物，以及不同目录的合法同名文件。
- `npm run test:artifact-collection`：4 个通过。
- 使用实际前端编译产物回放用户三份异常历史及一份正常历史：四份均得到
  test_1.txt、test_2.txt 各一条，路径均为对应的完整路径。
- 将正常样本的 3227 条 SSE 事件回放到生产历史观察器，最终 12 条文本记录
  均保留 Leader/成员归属，没有匿名混合的 final。

后端单元测试隔离 team_helpers 的组装依赖，仅替代 channel 解析和事件元数据适配；
测试仍使用生产 `_LiveHistory` 和持久化调用边界。仓库现有虚拟环境的 core 缺少
TeamMemberSkillEvolutionRail，直接加载完整 Harness 的原基线测试因此失败；
本修复未通过伪造该 Rail 或修改生产装配绕过依赖问题。

## 适用范围与后续验收

代码级测试与录制历史回放已完成；未部署到真实集群，也未执行浏览器端到端验收。
部署时需同时更新 AgentServer 后端和 Web 前端。
验收应覆盖原始提示词的连续写读、刷新旧异常会话、两个合法同名不同路径产物、
以及成员并发输出且其中一个调用工具的场景。

本次没有独立模块 spec 可续写；归属不变量由历史回归用例固定，协议字段不变。
不增加全仓规则，不将本次修复扩大为其他历史写入器的重构。

文档定向同步已通过；全仓 `sync_documents.py --check` 报告 334 项涉及未修改文档的元数据/断链问题，本次未扩大修订范围。

## 2026-12-09 同步上游后的验证

本地分支已同步到上游 develop `e55edfcf8b3a1d2471f18cf159ee01c5c469e711`。产物重复修复的两处业务源码未因同步而变化。
重新执行 `test_team_session_live_history.py`：11 项通过；`npm run test:human-member-deliveries`：19 项通过。
用户已在服务器原始用例及扩展用例中回归，并报告当前环境用例稳定通过；上述“未部署”的说明记录的是最初代码级验证时点。
本次同步上游后的候选尚未再次部署到服务器，不将原部署的页面结果当作新候选的端到端验证。
文件预览/下载失败另行跟踪；刷新后对话和产物消失的修复已按用户要求撤回，不包含在本次提交。
