---
id: F_20261209_1537_design-dead-code-cleanup
title: Design 废弃编排、旧入口与状态通信清理
type: F
author: 一个不留意
author_email: fhfuih@outlook.com
modules:
  - jiuwenswarm/server/runtime/design
  - jiuwenswarm/server/runtime/designer
  - jiuwenswarm/agents/harness/design
  - jiuwenswarm/channels/web/frontend/src/features/designer
  - jiuwenswarm/common/schema
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/designer/node_agent.py
  - jiuwenswarm/server/runtime/designer/pipeline/director_contract.py
  - jiuwenswarm/server/runtime/design/director_chain.py
  - jiuwenswarm/server/runtime/design/team_bridge.py
  - jiuwenswarm/agents/harness/design/rails/designer_authoring_rail.py
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerRunStore.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerEntry.ts
  - tests/unit_tests/design/test_design_regressions.py
designs: []
design_note: 用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。
path_time: '15:37'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261209_1537_design-dead-code-cleanup.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: design-dead-code-cleanup
path_date: '2026-12-09'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261209_1537_design-dead-code-cleanup.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: e89a207ad16718d91f531aad2ed17a67b4ed3797
  migration_sha256: a2753450e07d1709284775d26df7ad671c00a46ccab4aae31e76ce9e35e3d1e8
- migration_source: .agents/agent-docs/features/F_20261209_1537_design-dead-code-cleanup.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: e89a207ad16718d91f531aad2ed17a67b4ed3797
  migration_sha256: a2753450e07d1709284775d26df7ad671c00a46ccab4aae31e76ce9e35e3d1e8
migration_source: .agents/agent-docs/features/F_20261209_1537_design-dead-code-cleanup.md
migration_revision: 31d13681d06d48e2d8da86201a343159264760ee
migration_blob: e89a207ad16718d91f531aad2ed17a67b4ed3797
migration_sha256: a2753450e07d1709284775d26df7ad671c00a46ccab4aae31e76ce9e35e3d1e8
---

# Design 死代码清理实施记录

## 依据与边界

- 日期：2026-12-09（Asia/Singapore）。基线：`9b75ca6dfc910c1145e00b161fe0f5f2c6ec2033`，分支：`refactor/design-dead-code-cleanup`。
- 仅处理 design/designer 模块及其独占依赖；共享文件仅删除 Design 专用分支、注释或 locale。未改变依赖版本和锁文件。
- 现行参考：[Design 参考图绑定契约](../specs/jiuwenswarm/server/runtime/S_03_design-mode-reference-binding.md)。本次保留参考图、会话归属、生成媒体与历史恢复语义，无需修改该契约。
- 这是针对退役路径的实施决定，不重写历史设计。删除前的完整实现可从上述 Git 基线及原路径追溯，不另存源码快照。

## 判定与实际清理

逐条追踪入口、调用者、动态注册及消费者；测试引用不作为生产入口。清理后再次检索模块名与符号，继续处理失去唯一调用方的依赖。

| 链路 | 判定证据与处理 |
| --- | --- |
| `pipeline/plan_a_v2.py` → `apply_director_contract` | 旧编排无生产调用，实际入口是 `DesignerAuthoringRail` → `run_director_chain` → `Director`。移除旧编排、专属 enrichment/validation、`cast_prop_locks`、`director_clip_sheet`、`movie_consistency_guide`。保留 `director_contract.py` 中现用的镜头数量与叙事预算函数。 |
| `NodeAgentHost` → `build_node_user_query` | 当前节点由团队运行时及 provider 执行，旧 Host 和模板加载/提示词组装仅互相引用或被旧测试调用。移除 Host、query、`leaf_agent_consistency`、专属 lock packet、prior story prompt 及失败/超时辅助逻辑。保留 `DesignerGraphToolkit`、`build_designer_tools` 和现用媒体检查/补产逻辑。 |
| 旧 Design landing | `DesignerLanding` 无导入方，现用入口复用共享 composer。移除旧组件/CSS、孤立 `DesignerModelBadge`、假素材、旧 bootstrap preview 生产逻辑及只被它设置的状态。保留现用模型选择器、共享 landing 分支，以及历史 preview graph 的识别与过滤。 |
| Director 状态条 | `designer.leader.activity` 的前端接收仅写入已无 UI 读取方的 store。移除前端订阅/缓存/selector、后端推送、Director stage 回调、团队消息复制通道和虚拟 leader 节点辅助定义。保留共享聊天事件、`designer.graph.updated`、`designer.run.updated`、`designer.node.updated` 与真实节点 activity UI。 |
| 第二轮：重复聊天缓存 | `designerChatStore` 只有写入，没有页面读取；实际聊天面板使用共享 `chatStore`。删除旧 store、专属历史处理器及写入点；保留 `seedDesignerChatHistory` 对共享聊天历史的恢复，RPC 消息类型移至 `designerGraphClient`。 |
| 后续复扫：专用轨迹记录 | `designer/trajectory.py` 的 `begin_trajectory` 仅测试调用，生产代码没有建立 recorder；现有 span 包装一直走空上下文。删除该 recorder、空包装、仅记录用的 payload 和路径函数。保留实际模型/媒体请求、重试、超时及异常处理，不修改共享 observability，也不删除用户历史轨迹文件。 |

同时移除失去消费者的 frontend RPC 包装、引用提取函数、两组双语旧文案和对应废弃测试。仍注册的后端 `designer.workspace.create` RPC 保留，不能仅凭当前前端不调用而判定服务入口为死代码。

## 回归与检视

环境：Python 3.12、`uv sync --frozen` 对齐仓库锁文件；Node 24、`npm ci` 按原锁文件安装。镜像地址受环境限制的 7 个包从官方 npm 源缓存同版本后离线安装。没有修改依赖清单或 lock 内容。

- 后端：Design 单测、Design profile 装配和 Web Designer 上传用例；最终结果见下方验证结论。
- 新增 authoring 工具回归：通过真实 Rail 工具入口，mock Director 和存储，断言构图结果被保存，且仍推送正确会话的唯一 `designer.graph.updated`。
- 保留真实节点 activity 的归一化、节流、日志尾部测试；原 `test_leader_activity.py` 调整为 `test_node_activity.py`。
- 前端：`package.json` 全部 `test:designer-*` 加 `test:i18n-locales`，共 22 个脚本、158 项通过；额外 Design 会话/协议测试 11 项通过。
- `vite build --outDir /workspace/work/design-cleanup/frontend-dist` 成功（51.45 秒）；存在既有大 chunk/第三方注解提示。遵守仓库约束，未运行 tsc、lint 或格式化工具。
- `git diff --check` 与已删除符号/模块的全仓引用复查通过。文件名扫描仅用于发现候选，判定结合调用链，不据此声称已证明整个模块不存在任何死代码。
- 文档同步工具成功生成本记录及索引；只保留本次记录的生成条目，撤去工具顺带产生的既有、无关模块索引调整。全仓 `sync_documents.py --check` 返回 17 条既有索引/链接诊断（含 4 个索引未同步），本次新增记录没有诊断；未扩展修复无关资料。
- 已检视 producer → store → UI、工具 → Director → 保存/画布通知、节点工具 → 媒体 handler 的变更；共享 team 流程仅删除 Design 专用状态复制，轮次上下文绑定与清理保留。

## 验证结论与限制

后端最终整轮回归 **808 项通过，154.68 秒**，包含新加的 authoring 画布更新用例。此前独立定向回归 44 项通过。

额外执行的 `tests/designerDuplex.test.mjs` 未通过：其 `sessionStore` mock 缺少现用 `isModelCatalogPending` 导出。在同一依赖环境中还原基线测试和基线 `DesignerChatPanel` 后复现相同构建错误，确认不是本次删除引入。诊断时临时补齐 mock 后又暴露出旧“先保存再启动”断言与现行全双工运行时不一致；没有将该试验修改带入提交，也没有扩展到共享全双工行为改造。

未调用真实 LLM/图片/视频服务，未进行浏览器端到端操作。自动化结果证明上述本地行为与构建边界，不替代真实生成和 UI 全链路验收。首次交付按当时要求仅推送分支；用户随后核验并授权创建 [Issue #8035](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8035) 和 [PR !12079](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/12079)。PR 仅承接弃用逻辑清理，issue 继续跟踪后续工作。

## 2026-12-09 PR 检视跟进

- 采纳交付记录与命名意见：更新上述 PR 状态，将仅用于 workspace 加载失败的 `failBootstrapEntry` 改为 `failWorkspaceLoad`，同步页面调用方，保留原有错误与画布保留行为。
- 保留 `DesignerChatMessageKind` 中的历史值并补充注释：`_design_workspace_messages` 仍透传历史记录的 `design_kind`，`seedDesignerChatHistory` 仍消费这些消息。旧写入入口退役不意味着持久化读取契约也可收窄，本次不移除历史 kind。
- 核对节点活动调用链：engine 活动事件在 `DesignEventBridge.emit` 判断非空节点后转发；工具与媒体 handler 通过已解析的票据/图节点绑定活动回调。生产调用方传入真实字符串 ID，无需恢复虚拟 leader 兜底或新增 guard。`apply_run_activity` 改为 `node_id.strip()`，去掉冗余类型转换和 `or ""`，行尾注明调用方契约；不再宽容违反契约的 `None` 等输入。
- 本轮验证：节点 activity、event bridge、媒体保证及节点工具相关 pytest 共 47 项通过；前端 store 保存与入口测试共 30 项通过。`git diff --check` 通过；文档只读检查仍为上述 17 条既有诊断，未增加本次记录相关问题。此轮未重跑完整构建和真实服务验证。
