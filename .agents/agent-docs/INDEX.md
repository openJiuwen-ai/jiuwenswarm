---
title: 文档总索引
author: sync_documents.py
generated: true
---

# 文档总索引

由 sync_documents.py 从源文档元数据自动生成；请修改源文档后重新生成，不手工维护。

逻辑模块来自 modules，代码范围来自 files。历史模块声明保留旧名称或路径，不代表已核实的当前代码范围；待映射不按目录推断归属。

每篇文档仅列一次，多模块与多路径表示该文档的关联范围，不推导路径的唯一所属模块。

## 文档映射

## agent_gateway/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |

<a id="module-agent_gateway-message_handler"></a>

## agent_gateway/message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261028_1445_xiaoyi-team-join-delivery](bugfix/gateway/channel_manager/im_platforms/xiaoyi/B_20261028_1445_xiaoyi-team-join-delivery.md) | B | 小艺成员加入团队后仅在通知栏收到 Team Leader 消息 | zhongxiaotian | 无独立 D：当前团队席位和 fan-out 契约未变化，本次仅修复小艺平台任务生命周期。 |

<a id="module-agent_teams"></a>

## agent_teams

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0029](designs/proposals/SDD-0029-team-session-runtime-integration/design.md) | D | Team 模式接入统一 Session Runtime | @zhanglongmin | — |

<a id="module-agent_teams-workflow"></a>

## agent_teams/workflow

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0009](designs/archive/SDD-0009-jiuwen-tui-swarmflow-human-session-adaptation/design.md) | D | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | @chenchunzhou | — |
| [SDD-0010](designs/archive/SDD-0010-jiuwen-tui-nested-workflow-and-budget-observability/design.md) | D | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | @chenchunzhou | — |
| [SDD-0028](designs/archive/SDD-0028-swarmflow-verify-fork-observability/design.md) | D | swarmflow verify / fork 可观测与前端呈现 | @xiajing | — |

<a id="module-channels-web-frontend"></a>

## channels/web/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-deploy-adx-conf"></a>

## deploy/adx/conf

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261201_1200_todo-write-consumer-migration](features/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |

<a id="module-deploy-yuanrong"></a>

## deploy/yuanrong

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |

<a id="module-docker-jiuwenswarm-ee"></a>

## docker/jiuwenswarm-ee

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261201_1515_enterprise-link-mtls](features/F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |

<a id="module-docs"></a>

## docs

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261120_1707_multica_acp](features/F_20261120_1707_multica_acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | 无独立 D：DEV-3 的首版接入方案记录在事项讨论中。 |

<a id="module-extension-runtime"></a>

## extension-runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261214_1520_request-method](features/F_20261214_1520_request-method.md) | F | request.method / ops.request.method 自定义方法分发 | 刘瑜 | 无独立 D：用户明确要求在 develop 实现自定义方法命名空间；沿用既有 EventBus 与 Ops Builder，不另设独立架构设计或审批结论。 |
| [S_25_request-method](specs/jiuwenswarm/extensions_v2/S_25_request-method.md) | S | 自定义方法命名空间与 request.method 分发规约 | 刘瑜 | — |
| [F_20261214_1720_session-measure](features/F_20261214_1720_session-measure.md) | F | session.measure / ops.session.measure 会话用量变化通知 | 刘瑜 | 无独立 D：沿用会话用量读取和 EventBus 的现有设计，增加快照变化通知与无参检查，保留旧事件。 |
| [S_26_session-measure](specs/jiuwenswarm/extensions_v2/S_26_session-measure.md) | S | session.measure / ops.session.measure 会话用量变化通知契约 | 刘瑜 | — |

<a id="module-gateway"></a>

## gateway

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-gateway-channel_manager-web"></a>

## gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261031_1139_gateway-session-e2a](features/F_20261031_1139_gateway-session-e2a.md) | F | Web 会话管理统一经 E2A 交由 Server 执行 | ruiqiang2 | 无独立 D：用户确认的 Gateway 解耦任务 4.1，沿用 develop 个人版现有链路，无独立设计编号。 |
| [B_20261102_1644_cron-web-default-project-id](bugfix/gateway/channel_manager/B_20261102_1644_cron-web-default-project-id.md) | B | 前端未选项目创建定时任务落库 project_id 回退为空串 | kdgmpw | 无独立 D：恢复 4b00671f6（#5713）已实现的行为，属于对该修复在企业版合入后被回退的局部回归修复，无独立设计。 |
| [B_20261223_2004_rea-mcp-status-downgrade](bugfix/gateway/channel_manager/B_20261223_2004_rea-mcp-status-downgrade.md) | B | rea.status.get 瞬态探针失败持久降级 MCP 状态且无自愈路径 | gunner_beat | 无独立 D：局部缺陷修复，无独立设计；降级写本身是既有设计（有单测钉死），本修复只收敛读路径副作用并补恢复路径。 |
| [B_20261225_1542_rea-transition-steps-parallel](bugfix/gateway/channel_manager/B_20261225_1542_rea-transition-steps-parallel.md) | B | 并行安装的阶段切换全局清扫误收尾其它组件运行中步骤与未注册 stage 所属步骤 | gunner_beat | 无独立 D：局部缺陷修复，无独立设计；清扫语义按「组件级并行、作业级顺序」收窄，复用既有步骤状态机，不改变 RPC 与前端契约。 |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |

<a id="module-jiuwenbox-src-jiuwenbox-proxy"></a>

## jiuwenbox/src/jiuwenbox/proxy

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_0538_proxy-route-lifecycle](bugfix/jiuwenbox/proxy/B_20261204_0538_proxy-route-lifecycle.md) | B | 修复推理隐私代理路由生命周期（删除、删除最后路由、更新、停止与监听关停） | yuanyujie1993 | 无独立 D：针对 InferencePrivacyProxyManager 路由增删改停与 InferencePrivacyProxy 监听关停的一组缺陷修复，不修改 REST 接口与路由状态语义，未配置代理时仍返回 503。 |

<a id="module-jiuwenbox-src-jiuwenbox-server"></a>

## jiuwenbox/src/jiuwenbox/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_2040_sandbox-idle-reaper-busy-guard](bugfix/jiuwenbox/server/B_20261124_2040_sandbox-idle-reaper-busy-guard.md) | B | 沙箱空闲回收补齐忙状态判定与在途操作保护 | Xiangju Zhu | 无独立 D：针对 jiuwenbox SandboxManager 空闲回收判定与活跃时间戳更新的最小修复，不修改对外 HTTP 协议与默认 TTL 配置，无独立设计文档。 |

<a id="module-jiuwenswarm"></a>

## jiuwenswarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0009](designs/archive/SDD-0009-jiuwen-tui-swarmflow-human-session-adaptation/design.md) | D | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | @chenchunzhou | — |
| [SDD-0010](designs/archive/SDD-0010-jiuwen-tui-nested-workflow-and-budget-observability/design.md) | D | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | @chenchunzhou | — |
| [SDD-0028](designs/archive/SDD-0028-swarmflow-verify-fork-observability/design.md) | D | swarmflow verify / fork 可观测与前端呈现 | @xiajing | — |
| [F_20261030_2018_teammate-swarmflow-adaptation](features/F_20261030_2018_teammate-swarmflow-adaptation.md) | F | 集群模式teammate支持swarmflow工具（jiuwenswarm 侧适配） | @xiajing | 无独立 D：本仓侧为 teammate 接入 swarmflow 的适配与硬化，无独立设计文档。 |
| [F_20261120_1534_session-default-equipment](features/F_20261120_1534_session-default-equipment.md) | F | 全局默认装备（SDD-0030）：新会话自动挂载默认 MCP | @StoneChan_ | [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) |
| [F_20261127_1419_enterprise-swarmflow-policy](features/F_20261127_1419_enterprise-swarmflow-policy.md) | F | 企业Swarmflow策略接入（expert_package_template.swarmflow） | @taoliankuan123 | 无独立 D：企业最小接入设计方案（外部文档 §4.2），仓内无独立设计文档；本文档为仓内行为契约的唯一维护位置。 |
| [B_20261030_2020_pause-refires-consumed-popups](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261030_2020_pause-refires-consumed-popups.md) | B | 暂停/取消后已消费的 human 弹窗被重放层重投 | xiajing | 无独立 D：重放层过滤由主干既有机制承载，本修复补触发层清场与消费层去重两段。 |
| [B_20261031_0946_ttse-codecheck-boundaries](bugfix/jiuwenswarm/B_20261031_0946_ttse-codecheck-boundaries.md) | B | TTSE 相关 CodeCheck 受保护访问与关闭条件复杂度修复 | xinyang_bali | 无独立 D：按用户提供的 20 项 CodeCheck 清单修复实现边界，沿用当前 TTSE 通用运行契约，无独立 D。 |
| [B_20261031_1053_atomgit-review](bugfix/jiuwenswarm/server/B_20261031_1053_atomgit-review.md) | B | PR 9317 AtomGit 取消、补丁兼容与注销恢复修复 | xinyang_bali | 无独立 D：根据机器人检视修复现有资源生命周期和可选补丁边界，不引入独立方案。 |
| [B_20261118_1127_tui-env-atomic-write](bugfix/jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261201_1112_debug-state-atomic-write](bugfix/jiuwenswarm/B_20261201_1112_debug-state-atomic-write.md) | B | 调试服务状态文件采用先删除后重命名导致状态丢失 | openjiuwen_ai | 无独立 D：与 instance_manager.lock 的 PID 文件修复同构的局部缺陷修复，无独立设计文档。 |
| [B_20261210_2120_debug-ptc-native-build](bugfix/jiuwenswarm/B_20261210_2120_debug-ptc-native-build.md) | B | PTC-enabled debug startup builds and verifies the native V8 module | yangzequ | 无独立 D：No independent design; follow the native PTC build contract in scripts/build-ptc-v8.psm1. |

<a id="module-jiuwenswarm-agents-harness"></a>

## jiuwenswarm/agents/harness

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](features/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261117_2300_conflict-free-tool-registry](features/F_20261117_2300_conflict-free-tool-registry.md) | F | 内置工具声明式自发现注册表与文档索引无冲突合并机制 | zhuxiangju | 无独立 D：架构级消除多分支并行开发工具与文档时的中心注册表及索引冲突热点。 |
| [F_20261124_1130_prompt-source-consolidation](features/F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| [F_20261201_1200_todo-write-consumer-migration](features/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261204_1150_tool-call-timeout](features/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261124_1717_main-agent-template-trace](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261124_1717_main-agent-template-trace.md) | B | 企业版 Work、Code 的主 Agent Trace 显示默认名 | 垚垚 | 无独立 D：本次修复企业版 Work、Code 主 Agent 的 Trace 展示名，沿用现有会话配置与观测接口，无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-code"></a>

## jiuwenswarm/agents/harness/code

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_06_tool-call-timeouts](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md) | S | 单工具与子任务超时配置 | lizhiyuan | — |
| [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |

<a id="module-jiuwenswarm-agents-harness-code-rails-heartbeat"></a>

## jiuwenswarm/agents/harness/code/rails/heartbeat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261027_1553_reminder-tool-routing](bugfix/jiuwenswarm/agents/harness/common/tools/cron/B_20261027_1553_reminder-tool-routing.md) | B | Code 模式中文提醒错误路由到 heartbeat | MengHan18 | 无独立 D：针对 Issue 5615 的局部工具选路缺陷修复，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common"></a>

## jiuwenswarm/agents/harness/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |

<a id="module-jiuwenswarm-agents-harness-common-memory"></a>

## jiuwenswarm/agents/harness/common/memory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](features/F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F-20261118-1150-team-document-memory](features/F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261123_1526_bundled-agent-memory](features/F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [B_20261128_1329_group-reinstall-team-memory](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261128_1329_group-reinstall-team-memory.md) | B | 专家团重装后恢复团队记忆访问 | zhengpeng | 无独立 D：沿用稳定团队身份和显式成员管理契约。 |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](bugfix/jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261210_1112_config-string-boolean-boundaries](bugfix/jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |
| [S_04_coding-document-memory](specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md) | S | Coding 文档记忆接入契约 | Wang Tao | — |

<a id="module-jiuwenswarm-agents-harness-common-plugins"></a>

## jiuwenswarm/agents/harness/common/plugins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_1820_rail-extensions-config-atomic-write](bugfix/jiuwenswarm/agents/harness/common/plugins/B_20261204_1820_rail-extensions-config-atomic-write.md) | B | Rail 扩展配置单条损坏清空整表且写入非原子 | openjiuwen_ai | 无独立 D：局部修复沿用仓库既有的唯一临时文件 + os.replace 原子写约定，并把加载改为逐条容错，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common-prompt"></a>

## jiuwenswarm/agents/harness/common/prompt

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261128_1501_thinking-language-match-content](bugfix/jiuwenswarm/agents/harness/common/prompt/B_20261128_1501_thinking-language-match-content.md) | B | 思考过程语言不跟随 match / 输出语言规则 | whds5279 | 无独立 D：无独立 D；对既有 preferred_response_language（en/zh/match）输出语言契约的小范围补强，使可见思考叙述与最终回复同语。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261209_2119_response-language-auto-single-entry](bugfix/jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| [F_20261210_1050_deferred_tool_catalog_prefix](features/F_20261210_1050_deferred_tool_catalog_prefix.md) | F | 默认渐进式工具目录前置与短描述 | yanzhijun | 无独立 D：用户明确指定仅调整默认延迟工具的首份逐项目录，未独立建 D。 |
| [F_20261210_1702_request-time-runtime-attachment](features/F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
| [S_01_tool-discovery-language](specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md) | S | 渐进式工具发现语言与原始执行契约 | MengHan18 | — |
| [B_20261211_1518_auto-follows-instruction-span](bugfix/jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |
| [B_20261214_1944_user-origin-after-compaction](bugfix/jiuwenswarm/agents/harness/common/prompt/B_20261214_1944_user-origin-after-compaction.md) | B | 修复压缩后用户来源附件被清除 | yanzhijun | 无独立 D：沿用现行模型请求中的用户消息契约。本次修复压缩窗口中的消息识别。 |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-agents-harness-common-rails"></a>

## jiuwenswarm/agents/harness/common/rails

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](features/F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F_20261027_2015_bilingual-progressive-tool-discovery](features/jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261130_1419_ag-ui-host-execution](features/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261210_1702_request-time-runtime-attachment](features/F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |
| [B_20261117_2001_deferred-memory-failure](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261117_2001_deferred-memory-failure.md) | B | 延迟调用记忆工具时传播失败状态 | ToNy_St4rk | 无独立 D：修复 Issue 6151 和 7320 中已有工具结果契约的状态传播，无独立设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1414_call-goal-ui-language](bugfix/jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261128_1816_ask-user-disposition-sentinel](bugfix/jiuwenswarm/agents/harness/common/B_20261128_1816_ask-user-disposition-sentinel.md) | B | ask_user Skip/Cancel 改为语言无关 disposition 哨兵 | whds5279 | 无独立 D：无独立 D；对既有 ask_user 答案协议做语言解耦：Skip/Cancel 从写入中英固定文案改为 disposition 字段 + 裸哨兵，legacy 短语仅识别兼容。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261201_1127_subagent-dispatch-registration-order](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261201_1127_subagent-dispatch-registration-order.md) | B | 恢复晚注册浏览器的同步派发 | ShowHsiang | 无独立 D：恢复已约定的同步子代理与专家计划共用 task_tool 的行为，不增加工具或模型协议。 |
| [B_20261214_1544_subagent-parent-permission-approval](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261214_1544_subagent-parent-permission-approval.md) | B | 子代理工具审批改由父会话弹卡 | cycong_1 | 无独立 D：沿用现有子代理审批注册表和父会话卡片通道，不新增独立设计。 |
| [B_20261202_1418_cron-local-tool-calls](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261202_1418_cron-local-tool-calls.md) | B | 恢复 LOCAL 定时任务会话的工具调用 | XinchenZzz | 无独立 D：恢复 LOCAL 会话已有的工具调用语义，延续原有沙箱保护。 |
| [B_20261203_1126_symphony-beam-history](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261203_1126_symphony-beam-history.md) | B | 恢复 Symphony Beam 编排卡片的历史回放 | lin-xiaoyu | 无独立 D：恢复现有工具结果和历史回放契约，修复方案在 Issue 排查中确认。 |
| [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
| [S_01_tool-discovery-language](specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md) | S | 渐进式工具发现语言与原始执行契约 | MengHan18 | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-agents-harness-common-rails-eternal_conversation"></a>

## jiuwenswarm/agents/harness/common/rails/eternal_conversation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |

<a id="module-jiuwenswarm-agents-harness-common-recommendation"></a>

## jiuwenswarm/agents/harness/common/recommendation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-agents-harness-common-rsi"></a>

## jiuwenswarm/agents/harness/common/rsi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261114_1302_terminal-metrics-and-model-errors](bugfix/jiuwenswarm/agents/harness/common/rsi/B_20261114_1302_terminal-metrics-and-model-errors.md) | B | RSI 终态统计、侧栏运行态和论文模型错误修复 | l_x_d | 无独立 D：按用户确认修复现有行为及 Issue 6558、6539、6532，无独立设计。 |
| [B_20261119_1104_paper-snapshot-restart](bugfix/jiuwenswarm/agents/harness/common/rsi/B_20261119_1104_paper-snapshot-restart.md) | B | 论文优化历史快照的重启恢复 | l_x_d | 无独立 D：按确认的重启恢复用例修复既有行为，无独立设计。 |
| [S_01_observation-projection](specs/jiuwenswarm/agents/harness/common/rsi/S_01_observation-projection.md) | S | RSI 进度、报告与前端终态投影 | l_x_d | — |

<a id="module-jiuwenswarm-agents-harness-common-tools"></a>

## jiuwenswarm/agents/harness/common/tools

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_2015_bilingual-progressive-tool-discovery](features/jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261116_0500_office-document-reader-tools](features/F_20261116_0500_office-document-reader-tools.md) | F | 补齐结构化办公文档只读工具 (read_docx 与 read_spreadsheet) | zhuxiangju | 无独立 D：补齐办公文档 Word 与 Excel/CSV 结构化只读能力的工程落地。 |
| [F_20261116_2130_safe-archive-tools](features/F_20261116_2130_safe-archive-tools.md) | F | 补齐安全归档与压缩包工具集 (inspect_archive 与 extract_archive) | zhuxiangju | 无独立 D：安全高效的压缩包预览与解压工具落地，严密防范路径穿越。 |
| [F_20261116_2200_pptx-reading-tool](features/F_20261116_2200_pptx-reading-tool.md) | F | read_pptx PowerPoint Presentation Reading Tool | zhuxiangju | 无独立 D：Atomic tool addition for PowerPoint presentation ingestion |
| [B_20261126_0210_enterprise-team-file-live-delivery](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261126_0210_enterprise-team-file-live-delivery.md) | B | 企业版团队会话文件卡片丢失：投递优先级反转与网关补发 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_0956_spreadsheet-out-of-range-paging](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261126_0956_spreadsheet-out-of-range-paging.md) | B | read_spreadsheet 越界分页与仅表头文件的矛盾提示 | openjiuwen_ai | 无独立 D：内置工具只读分页提示的缺陷修复，无独立设计方案，按 Issue |
| [B_20261201_1112_user-todos-atomic-write](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261201_1112_user-todos-atomic-write.md) | B | 用户待办文件直接截断写导致写入失败时整份清单丢失 | openjiuwen_ai | 无独立 D：单函数原子写改造，无契约变化，无独立设计文档。 |
| [B_20261203_2354_diff-ignore-blank-line-numbers](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261203_2354_diff-ignore-blank-line-numbers.md) | B | diff_files 在 ignore_blank_lines=true 时输出的行号不是文件真实行号 | yuanyujie1993 | 无独立 D：内置工具输出行号的缺陷修复，不改变工具参数、描述与提示词，无独立设计方案。 |
| [B_20261203_2355_user-todos-separator-data-loss](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261203_2355_user-todos-separator-data-loss.md) | B | 用户待办描述含 '---' 行或标题含换行时被截断并在下次写入时永久丢失 | yuanyujie1993 | 无独立 D：待办文件格式的向后兼容转义，旧文件读法不变，无契约变化。 |
| [B_20261224_1416_skill-delivery-metadata](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261224_1416_skill-delivery-metadata.md) | B | 技能包交付前缺少 SKILL.md 元数据校验 | zhangmeiliang | 无独立 D：交付前复用既有导入元数据校验，沿用文件卡片和下载令牌协议。 |
| [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
| [S_01_tool-discovery-language](specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md) | S | 渐进式工具发现语言与原始执行契约 | MengHan18 | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-agents-harness-common-tools-cron"></a>

## jiuwenswarm/agents/harness/common/tools/cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261027_1553_reminder-tool-routing](bugfix/jiuwenswarm/agents/harness/common/tools/cron/B_20261027_1553_reminder-tool-routing.md) | B | Code 模式中文提醒错误路由到 heartbeat | MengHan18 | 无独立 D：针对 Issue 5615 的局部工具选路缺陷修复，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-design"></a>

## jiuwenswarm/agents/harness/design

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1537_design-dead-code-cleanup](features/F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-ptc"></a>

## jiuwenswarm/agents/harness/ptc

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |

<a id="module-jiuwenswarm-agents-harness-team"></a>

## jiuwenswarm/agents/harness/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261205_1755_session-leader-harness](features/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [B_20261112_1405_stop-btn-stuck-after-skip](bugfix/jiuwenswarm/B_20261112_1405_stop-btn-stuck-after-skip.md) | B | 集群模式跳过后停止按钮永久卡死：interrupt 收尾窗口护栏 | xiajing | 无独立 D：依据现场日志与轨迹定位，无独立设计文档；修复范围限定前端状态机护栏，并补后端判据不变量测试。 |
| [B_20261117_0452_team-attach-subscription-inflight](bugfix/jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261121_1545_team-pause-teardown-admission-race](bugfix/jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261121_1817_parked-team-busy-snapshot-reseed](bugfix/jiuwenswarm/B_20261121_1817_parked-team-busy-snapshot-reseed.md) | B | 暂停后页面持续转圈：挂起团队忙闲快照读到内存名册残留 | zhanglongmin | 无独立 D：依据运行日志与逐跳代码核实定位，无独立设计文档；修复走 Core 既有公开契约，不修改 agent-core。 |
| [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261130_1450_design-paused-follow-up](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1450_design-paused-follow-up.md) | B | Design 暂停后追加消息，完成后画布仍只读 | Huang, Zeyu | 无独立 D：修复已有 Design 回合与画布编辑锁的状态衔接。 |
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261208_0913_7871-team-stream-cleanup](bugfix/jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_1446_team-pause-mailbox-round-fence](bugfix/jiuwenswarm/B_20261208_1446_team-pause-mailbox-round-fence.md) | B | 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内 | zhanglongmin | 无独立 D：无独立设计文档；依据运行日志时间线与代码逐跳核实定位。围栏机制来源于 B_20261121_1545_team-pause-teardown-admission-race（e4ce18dedd），本次不改变其防误杀语义，仅补全围栏快照对"回合世界"的采集口径。 |
| [B_20261208_2127_enterprise-team-model-selection](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261208_2127_enterprise-team-model-selection.md) | B | 企业版 Team 模型选择被本地目录 restore 成幽灵模型 | zmingh | 无独立 D：无独立 D；修复分两半：网关侧见 agent-gateway 仓 B_20261208_2134（企业模型目录，前端拿到正确模板 UUID）；本仓承担服务端选择透传主体修复。 |
| [B_20261210_1112_config-string-boolean-boundaries](bugfix/jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |

<a id="module-jiuwenswarm-agents-harness-team-rails"></a>

## jiuwenswarm/agents/harness/team/rails

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |

<a id="module-jiuwenswarm-agents-swarm"></a>

## jiuwenswarm/agents/swarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| [F-20261118-1150-team-document-memory](features/F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](features/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [B_20261106_1132_organization-round-cleanup](bugfix/jiuwenswarm/agents/swarm/B_20261106_1132_organization-round-cleanup.md) | B | 组织回合澄清等待、失败尝试与初次建卡取消的收尾修复 | “ZhangRan-Zora | 无独立 D：按 PR 9636 三条检视意见修复既有组织生命周期边界，无独立设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261130_1717_group-turn-member-mentions](bugfix/jiuwenswarm/agents/swarm/B_20261130_1717_group-turn-member-mentions.md) | B | 群聊轮次校验放行合法群成员显式 @ 走 direct 路由 | weichenhao | 无独立 D：无独立 D：日常明确缺陷修复，对齐 S_02_colleague-swarmchat.md 与 group_role.md 允许群成员通过结构化 mentions 互相唤醒协作的既有契约，同时保持“仅用户消息可触发 Team Organization”的不变量。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261203_2247_policy-flags-per-message](bugfix/jiuwenswarm/agents/swarm/B_20261203_2247_policy-flags-per-message.md) | B | 群聊策略 Rail 的委派与组织决策标志按群消息重置 | yuanyujie1993 | 无独立 D：局部缺陷修复。_deliver_pending_owner_answer 的 docstring 与委派拒绝语义本就按“当前消息”定义，修复只让标志的作用域与之一致，不改变契约。 |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |

<a id="module-jiuwenswarm-channels-desktop"></a>

## jiuwenswarm/channels/desktop

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [B_20261119_1416_builtin-extension-discovery](bugfix/jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |

<a id="module-jiuwenswarm-channels-desktop-electron"></a>

## jiuwenswarm/channels/desktop/electron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1106_app-market-containers-and-editing](features/app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261126_1110_presentation-team-companion](features/F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |
| [B_20261126_1634_desktop-app-permissions](bugfix/jiuwenswarm/channels/desktop/electron/B_20261126_1634_desktop-app-permissions.md) | B | 桌面应用鼠标锁定与全屏权限 | kdgmpw | 无独立 D：局部修复以应用市场分端展示契约和网页版已有权限为依据。 |
| [B_20261201_1615_browser-download-filename](bugfix/jiuwenswarm/channels/desktop/B_20261201_1615_browser-download-filename.md) | B | 内置浏览器下载记录显示实际保存名 | taozhenyu | 无独立 D：修正现有下载记录的名称展示，沿用 Electron 保存路径和下载记录 IPC 契约。 |
| [B_20261208_1357_browser-member-busy](bugfix/jiuwenswarm/channels/desktop/B_20261208_1357_browser-member-busy.md) | B | 集群浏览器任务结束后成员页签持续忙碌 | ShowHsiang | 无独立 D：用户确认 issue 14233 现场分析后要求同步分支并修复，沿用现有生命周期及面板状态契约，无独立设计。 |
| [S_01_app-market-browser-containers](specs/jiuwenswarm/channels/desktop/app-market-browser-containers.md) | S | 应用市场分端展示契约 | default | — |

<a id="module-jiuwenswarm-channels-desktop-office_addins"></a>

## jiuwenswarm/channels/desktop/office_addins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261128_1728_addin-atomic-write](bugfix/jiuwenswarm/channels/desktop/office_addins/B_20261128_1728_addin-atomic-write.md) | B | Office 加载项文件写入并发与占用失败 | openjiuwen_ai | 无独立 D：局部修复以仓库既有的唯一临时文件 + os.replace 原子写约定为依据，无独立设计。 |
| [B_20261201_1720_pane-borrows-desktop-login](bugfix/jiuwenswarm/channels/web/B_20261201_1720_pane-borrows-desktop-login.md) | B | Office 侧边栏连接不带登录身份，登录送的免费模型不可选 | zhiwen | 无独立 D：网关按握手读取登录身份的既有约定不变；桌面本地服务在转发侧边栏握手时补上桌面窗口的登录。无独立设计文档，取舍记录在本文。 |

<a id="module-jiuwenswarm-channels-process_cli"></a>

## jiuwenswarm/channels/process_cli

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |

<a id="module-jiuwenswarm-channels-tui"></a>

## jiuwenswarm/channels/tui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [B_20261103_1451_hub-default-url-consistency](bugfix/jiuwenswarm/channels/web/B_20261103_1451_hub-default-url-consistency.md) | B | Swarm Skills Hub 默认地址前后端/文档不一致导致回退域名不可达 | openjiuwen_ai | 无独立 D：纯默认值与文档文案对齐修复，无独立设计；后端默认值（hub_client.DEFAULT_HUB_BASE_URL）与 README 已是正确口径。 |

<a id="module-jiuwenswarm-channels-tui-frontend"></a>

## jiuwenswarm/channels/tui/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |

<a id="module-jiuwenswarm-channels-web"></a>

## jiuwenswarm/channels/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) | D | 会话执行状态、事件缓冲与故障恢复分层设计 | douran | — |
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261130_1549_tool-undo-drawer](features/F_20261130_1549_tool-undo-drawer.md) | F | 工具撤销清单的摘要与命令详情 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [F_20261201_1515_enterprise-link-mtls](features/F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |
| [F_20261205_1817_user-backend-passthrough](features/F_20261205_1817_user-backend-passthrough.md) | F | 企业版 user-backend 的数据路径改为原样转发 | yechenzhen | 无独立 D：依据跨仓设计实施，设计在 agent-gateway 仓库 D-20261205-1646-enterprise-user-plane-auth（.agents/agent-docs/designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md）及其二期实现计划 G2 到 G6、W1，本仓不另建设计。 |
| [B_20261031_1146_chat-cold-load](bugfix/jiuwenswarm/channels/web/B_20261031_1146_chat-cold-load.md) | B | 会话嵌套路由冷加载白屏修复 | kdgmpw | 无独立 D：对已有静态服务契约的局部修复，与 nginx 的资源别名保持兼容，无独立设计。 |
| [B_20261102_1104_cron-stable-model-selection](bugfix/jiuwenswarm/channels/web/B_20261102_1104_cron-stable-model-selection.md) | B | 定时任务模型选择丢失稳定 ID 与执行失败报错不可见修复 | kdgmpw | 无独立 D：稳定选择契约（ModelPicker selection/onSelectionChange、CronJob.model_selection、 chat.error 去重窗口）均为既有实现，本次是 cron 抽屉这一旧契约调用方的迁移补接与 去重键缺维修复，无独立设计。 |
| [B_20261103_1112_raw-file-range-seek](bugfix/jiuwenswarm/channels/web/B_20261103_1112_raw-file-range-seek.md) | B | /file-api/raw-file 不支持 Range 请求导致 design 模式视频预览进度条不可快进 | openjiuwen_ai | 无独立 D：根因与修法均为标准 HTTP 单区间 Range 语义（对齐 gateway 既有 serve_file_chunks 实现），无独立设计。 |
| [B_20261103_1451_hub-default-url-consistency](bugfix/jiuwenswarm/channels/web/B_20261103_1451_hub-default-url-consistency.md) | B | Swarm Skills Hub 默认地址前后端/文档不一致导致回退域名不可达 | openjiuwen_ai | 无独立 D：纯默认值与文档文案对齐修复，无独立设计；后端默认值（hub_client.DEFAULT_HUB_BASE_URL）与 README 已是正确口径。 |
| [B_20261117_1019_skill-upload-temp-leak](bugfix/jiuwenswarm/server/runtime/skill/B_20261117_1019_skill-upload-temp-leak.md) | B | 技能导入的两阶段上传临时目录永久残留 | mengliang0116 | 无独立 D：两阶段上传缺少文件生命周期归属，属实现缺陷的小范围修复，不引入新的架构设计；接口与生命周期契约记录在本文。 |
| [B_20261124_1943_personal-context-failure-detail](bugfix/jiuwenswarm/server/B_20261124_1943_personal-context-failure-detail.md) | B | 个人知识空间采集失败只显示「采集失败」，无法定位失败阶段与失败文件 | openjiuwen_ai | 无独立 D：只修采集失败诊断信息的透出与展示，不改变采集调度、存储契约和授权流程；无独立设计。 |
| [B_20261126_2042_skill-panel-race-family](bugfix/jiuwenswarm/channels/web/B_20261126_2042_skill-panel-race-family.md) | B | 技能面板过期回写与专家编辑入口断链修复 | gunner_beat | 无独立 D：对技能/专家面板既有交互契约的局部修复（请求-回写时序与 props 传递），无跨模块契约变化，无独立设计。 |
| [B_20261126_2214_skill-search-race-family](bugfix/jiuwenswarm/channels/web/B_20261126_2214_skill-search-race-family.md) | B | 在线技能搜索竞态与预览反馈定时器修复 | gunner_beat | 无独立 D：对搜索/预览既有交互契约的局部修复（晚到响应丢弃与定时器互斥），无跨模块契约变化，无独立设计。 |
| [B_20261126_2347_proxy-download-partial-response](bugfix/jiuwenswarm/channels/web/B_20261126_2347_proxy-download-partial-response.md) | B | 代理下载残响应粘包与 AgentOS 下载整包缓存修复 | gunner_beat | 无独立 D：对 /file-api 代理既有行为的局部修复（响应头写出后的失败处理与响应体转发方式），无跨模块契约变化，无独立设计。 |
| [B_20261201_1720_pane-borrows-desktop-login](bugfix/jiuwenswarm/channels/web/B_20261201_1720_pane-borrows-desktop-login.md) | B | Office 侧边栏连接不带登录身份，登录送的免费模型不可选 | zhiwen | 无独立 D：网关按握手读取登录身份的既有约定不变；桌面本地服务在转发侧边栏握手时补上桌面窗口的登录。无独立设计文档，取舍记录在本文。 |
| [B_20261201_1756_startup-spinner-reduced-motion](bugfix/jiuwenswarm/channels/web/B_20261201_1756_startup-spinner-reduced-motion.md) | B | 关闭 Windows 动画效果后启动加载圆圈停转 | Song Haoran | 无独立 D：沿用现有启动流程，修复首屏交接时的加载反馈。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261202_1118_system-plugin-version-confirm-contrast](bugfix/jiuwenswarm/channels/web/B_20261202_1118_system-plugin-version-confirm-contrast.md) | B | 系统插件版本切换确认框在壁纸上难以辨认 | Song Haoran | 无独立 D：确认框沿用主题卡片色，只调整面板底色的透明度。 |
| [B_20261202_1458_plugin-settings-menu-cache](bugfix/jiuwenswarm/channels/web/B_20261202_1458_plugin-settings-menu-cache.md) | B | 返回设置时插件菜单延迟出现 | Song Haoran | 无独立 D：沿用 S_18 设置目录契约，调整宿主前端持有目录的生命周期。 |
| [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| [B_20261209_0843_revert-panel-and-request-errors](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_0843_revert-panel-and-request-errors.md) | B | 撤销面板的取消与入口、标点和原因的语言、请求错误码 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261208_1105_mcp-unbind-confirm-wording](bugfix/jiuwenswarm/channels/web/B_20261208_1105_mcp-unbind-confirm-wording.md) | B | 自定义连接器解绑确认弹窗飞行中翻成卸载文案修复 | yuhaiquan | 无独立 D：沿用 2026-08-19 按钮矩阵既定语义（解绑=disconnect 可重连、断联态卸载=delete_custom 不可逆），仅修弹窗语义来源，无独立 D。 |
| [B_20261208_2038_user-backend-proxy-link-binding](bugfix/jiuwenswarm/B_20261208_2038_user-backend-proxy-link-binding.md) | B | 企业版 user-backend 合入原样转发后转发请求报 NameError | yechenzhen | 无独立 D：两个已合入的改动在同一个函数上的合并缺陷，没有独立设计；原样转发的设计见 F_20261205_1817_user-backend-passthrough。 |
| [B_20261211_1843_webui-single-startup-splash](bugfix/jiuwenswarm/channels/web/frontend/B_20261211_1843_webui-single-startup-splash.md) | B | WebUI 开场先于工作台配置，单次启动只选一个动画 | xiaoyao42 | 无独立 D：依据明确的网页开场时序和优先级要求修复，沿用现有清单与插件宿主，无独立设计。 |
| [B_20261204_0130_artifact-download-keyboard](bugfix/jiuwenswarm/channels/web/B_20261204_0130_artifact-download-keyboard.md) | B | 产物列表下载按钮的键盘操作触发预览 | taozhenyu | 无独立 D：修复产物行的事件处理范围，沿用原生按钮动作和现有预览、下载流程。 |
| [B_20261214_1205_team-execution-events-indexed-store](bugfix/jiuwenswarm/channels/web/B_20261214_1205_team-execution-events-indexed-store.md) | B | 团队成员执行事件去掉 300 全局截断并改为按成员索引存储 | weixin_44262710 | 无独立 D：修复团队成员执行事件全局 300 上限导致的工具调用计数不增反减缺陷，并将前端存储重构为按 id 与成员索引的结构（P0 + P1），不涉及前后端协议变更（P2 按需分页与虚拟化另行立项）。 |
| [B_20261210_1038_file-api-root-canonicalization](bugfix/jiuwenswarm/channels/web/B_20261210_1038_file-api-root-canonicalization.md) | B | file-api allowlist 根未 canonical 化，数据目录非规范形态时 auto-harness/.organizations 全 403 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视 A-C5，后端棒）执行，无新增设计文档。 |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |

<a id="module-jiuwenswarm-channels-web-frontend"></a>

## jiuwenswarm/channels/web/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [SDD-0026](designs/proposals/SDD-0026-trajectory-observability-web-ui/design.md) | D | 轨迹观测前端：单 Agent、Subagent 与 Team 多 Agent 轨迹 UI | @alan_cheng | — |
| [F_20261029_1757_mcp-app-agent-stack-refresh](features/F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| [F_20261103_1106_app-market-containers-and-editing](features/app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261117_1730_diff-files-tool](features/F_20261117_1730_diff-files-tool.md) | F | 新增跨平台文件与文本结构化差异对比工具 (diff_files) | zhuxiangju | 无独立 D：新增基于标准库 difflib 的跨平台文件与文本差异比对工具 diff_files，无独立前置设计文档。 |
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261119_1039_app-hub](features/F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261121_0906_swarmchat-auto-reply](features/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261126_1110_presentation-team-companion](features/F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |
| [F_20261129_2306_host-plugin-panel-auto-open](features/F_20261129_2306_host-plugin-panel-auto-open.md) | F | 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起 | kusanagima | 无独立 D：对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。 |
| [F_20261201_1200_todo-write-consumer-migration](features/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261202_1429_private-web-reasoning-and-tool-activity](features/F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261203_1441_federation-session-expiry](features/F_20261203_1441_federation-session-expiry.md) | F | 企业用户登录授权到期与静默续期 | u010240195 | 无独立 D：需求方直接确认了续期默认值、退出条件和登录页提示的交互。 |
| [F_20261204_1022_session-hitt-toggle](features/F_20261204_1022_session-hitt-toggle.md) | F | 会话级人类成员（HITT）开关 | alan_cheng | 无独立 D：照搬会话级调度模式 / 启动即建队开关的既有链路，只多一个布尔字段，无独立设计文档。 |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [F_20261205_1755_session-leader-harness](features/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [F_20261207_0143_external-cli-history-and-hint-fixes](features/F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| [F_20261208_2115_web-background-notification](features/F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |
| [F_20261209_1122_mcp-api-v2](features/F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | ray_le | 无独立 D：接口契约整理，无独立设计文档；依据 2026-12-08 v2.4 接口文档并与实现核对。 |
| [F_20261209_1122_plugin-package-api-v2](features/F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | ray_le | 无独立 D：接口契约整理，无独立设计文档；依据 2026-12-08 v2.4 接口文档并与实现核对。 |
| [F_20261210_1701_web-project-workspace-snapshot](features/F_20261210_1701_web-project-workspace-snapshot.md) | F | Web 项目多目录与聊天目录快照 | zhongxiaotian | D-20261208-1508-multi-root-workspace（非本仓或待定位） |
| [F_20261207_1601_session_state_demolition](features/F_20261207_1601_session_state_demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [F_20261209_1122_mcp-api-v2](features/F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | 待确认 | 无独立 D：— |
| [F_20261209_1122_plugin-package-api-v2](features/F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | 待确认 | 无独立 D：— |
| [F_20261207_1220_webui-package-local-storage](features/F_20261207_1220_webui-package-local-storage.md) | F | 页内插件本地存储与设置项挂载 | xiaoyao42 | 无独立 D：延续 0.2.10 拆分方案 A9 和已有设置槽位规约，按 07 分块评审确认的职责实施。 |
| [B_20261030_1250_org-snapshot-removes-mirrored-workers](bugfix/jiuwenswarm/channels/web/frontend/B_20261030_1250_org-snapshot-removes-mirrored-workers.md) | B | 组织 UI 快照投影整表覆盖导致镜像 workflow worker 从成员面板消失 | xiajing | 无独立 D：对既有"快照完整替换"契约（跨 Team 切换不串数据）的成员级例外修复，属 F_20261027_1026 特性线的验证期 bugfix，无独立设计文档。 |
| [B_20261103_1112_raw-file-range-seek](bugfix/jiuwenswarm/channels/web/B_20261103_1112_raw-file-range-seek.md) | B | /file-api/raw-file 不支持 Range 请求导致 design 模式视频预览进度条不可快进 | openjiuwen_ai | 无独立 D：根因与修法均为标准 HTTP 单区间 Range 语义（对齐 gateway 既有 serve_file_chunks 实现），无独立设计。 |
| [B_20261105_0941_app-stop-graceful-and-page-close](bugfix/jiuwenswarm/extensions/app_market/app-stop-graceful-and-page-close.md) | B | 应用市场停止强杀跳过应用清理与页面关闭无感知 | kdgmpw | 无独立 D：修复依据既有契约（app-builder SKILL.md 的"应用负责优雅退出和会话清理、市场只终止进程"与扩展 README 的运行描述），无独立 D；新增契约已固化为 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md。 |
| [B_20261105_1500_start-completion-steals-view](bugfix/jiuwenswarm/extensions/app_market/start-completion-steals-view.md) | B | 应用启动完成抢走用户后来切换的页面 | kdgmpw | 无独立 D：依据 S_01_app-market-browser-containers 与 S_02_app-market-stop-and-page-lifecycle 的“按稳定 app_id 复用页面、失败/停止不误关其他页面”契约；本次修复补充用户意图排序，无独立 D。 |
| [B_20261107_1505_6226-forwarding-replay](bugfix/jiuwenswarm/server/supervisor/B_20261107_1505_6226-forwarding-replay.md) | B | 历史回放触发转发队列溢出及前端计时不收尾 | kdgmpw | 无独立 D：对现有有界转发及前端终态处理的小范围修复，无独立设计。 |
| [B_20261112_1405_stop-btn-stuck-after-skip](bugfix/jiuwenswarm/B_20261112_1405_stop-btn-stuck-after-skip.md) | B | 集群模式跳过后停止按钮永久卡死：interrupt 收尾窗口护栏 | xiajing | 无独立 D：依据现场日志与轨迹定位，无独立设计文档；修复范围限定前端状态机护栏，并补后端判据不变量测试。 |
| [B_20261113_1416_cron-drawer-double-submit](bugfix/jiuwenswarm/channels/web/frontend/B_20261113_1416_cron-drawer-double-submit.md) | B | 定时任务抽屉确认按钮无提交中防护，慢响应窗口内双击创建重复任务 | gunner_beat | 无独立 D：交互层缺陷修复，复用同仓库 HeartbeatPanel 既有 submitting 机制，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261116_1652_cli-auth-effect-loop](bugfix/jiuwenswarm/channels/web/B_20261116_1652_cli-auth-effect-loop.md) | B | CLI MCP 授权因父级重渲染重复开窗和请求 | TwZhang | 无独立 D：用户明确授权修复现有 CLI 授权生命周期缺陷，无独立设计。 |
| [B_20261116_1701_my-plugin-installed-only](bugfix/jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261117_1522_team-plan-toggle-lock](bugfix/jiuwenswarm/B_20261117_1522_team-plan-toggle-lock.md) | B | 集群会话计划模式开关是假开关：建队后冻结并让位动态工作流 | chenchunzhou | 无独立 D：由 issue 6361 现象逆向定位，无独立设计文档；方案与取舍记录在 OpenSpec 变更 issue-6361-team-plan-toggle-lock 的 proposal/design/specs，修复范围限定 Web 前端开关闸门与提示文案。 |
| [B_20261117_2001_deferred-memory-failure](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261117_2001_deferred-memory-failure.md) | B | 延迟调用记忆工具时传播失败状态 | ToNy_St4rk | 无独立 D：修复 Issue 6151 和 7320 中已有工具结果契约的状态传播，无独立设计。 |
| [B_20261118_0611_session-mode-switch-retry-and-draft](bugfix/jiuwenswarm/channels/web/B_20261118_0611_session-mode-switch-retry-and-draft.md) | B | Web 会话内模式切换：重试遇忙核对模式，失败不清空已选技能 | Yanqing-Shi | 无独立 D：共享会话检视（2026-11-17）的两个 P2 问题；实现见 F_20261116_1710_web-session-mode-switch，无独立 D。 |
| [B_20261118_1055_worker-close-after-final-error](bugfix/jiuwenswarm/channels/web/frontend/B_20261118_1055_worker-close-after-final-error.md) | B | 任务正常收尾后 worker 关闭被渲染为对话错误 | openjiuwen_ai | 无独立 D：只在 Web 前端区分「本轮已收尾」与「处理中失败」，不改 supervisor/gateway 的错误码与生命周期协议；无独立设计。 |
| [B_20261118_1527_session-delete-plan-runtime](bugfix/jiuwenswarm/channels/web/frontend/B_20261118_1527_session-delete-plan-runtime.md) | B | 侧边栏删除会话漏清 planStore runtime，Plan 模式状态在内存永久残留 | gunner_beat | 无独立 D：会话生命周期清理的一致性补齐，复用 usePlanStore 既有 removeRuntime，无独立设计文档。缺陷检视清单 |
| [B_20261119_1039_video-memory-submit-pending](bugfix/jiuwenswarm/channels/web/frontend/B_20261119_1039_video-memory-submit-pending.md) | B | 视频记忆任务 pending 导致提交工具持续执行中 | ToNy_St4rk | 无独立 D：现有工具结果状态的局部修复，无独立设计。 |
| [B_20261119_1150_chat-terminal-reasoning-close](bugfix/jiuwenswarm/channels/web/frontend/B_20261119_1150_chat-terminal-reasoning-close.md) | B | 消息出错后思考段不收口，「思考中…」永久转圈直到下次发消息 | gunner_beat | 无独立 D：交互层缺陷修复，复用同文件 chat.processing_status(false) 分支已有的「终态兜底收口」口径（幂等空操作），无独立设计文档。 |
| [B_20261121_1529_skill-install-toast-display-name-width](bugfix/jiuwenswarm/channels/web/frontend/B_20261121_1529_skill-install-toast-display-name-width.md) | B | 技能安装成功提示显示英文 slug 与提示条固定过宽修复 | yuhaiquan | 无独立 D：由 issue |
| [B_20261125_0115_cron-pin-sidebar-blackhole](bugfix/jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |
| [B_20261125_1146_design-shared-path-regressions](bugfix/jiuwenswarm/channels/web/B_20261125_1146_design-shared-path-regressions.md) | B | Design 公共路径历史回归防护 | Huang, Zeyu | 无独立 D：依据历史 issue 和当前公共路径契约补回归测试，无独立设计方案；不重构产品代码。 |
| [B_20261125_1157_chat-session-viewport-restore](bugfix/jiuwenswarm/channels/web/frontend/B_20261125_1157_chat-session-viewport-restore.md) | B | 跨主导航返回会话时恢复阅读位置 | taozhenyu | 无独立 D：局部体验缺陷修复，沿用现有虚拟时间线和会话滚动恢复契约，无独立设计文档。 |
| [B_20261126_1221_team-file-card-duplicate](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_1221_team-file-card-duplicate.md) | B | 团队模式 chat.file 二次投递使文件卡片重复渲染为两张 | chen hui | 无独立 D：事件时序契约缺陷修复，无独立 D；依据前端 team-leader 消息按 teamStream.requestId 关联的既有契约与各事件处理器的去重守卫约定。 |
| [B_20261126_1420_channel-settings-failure-feedback](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_1420_channel-settings-failure-feedback.md) | B | 渠道设置页保存/加载失败反馈缺失——保存失败零提示、单渠道加载失败整列表永久骨架 | gunner_beat | 无独立 D：交互反馈层缺陷修复，复用 FormDialog 既有 status 插槽与骨架/横幅/toast 三层反馈位，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261126_1628_upload-doc-block-auto-title](bugfix/jiuwenswarm/B_20261126_1628_upload-doc-block-auto-title.md) | B | 会话自动标题被【上传文档】协议块污染 | whds5279 | 无独立 D：修复既有标题生成与上传协议块注入的跨层契约冲突，不引入新方案。 |
| [B_20261126_1750_source-skill-display-name-ledger](bugfix/jiuwenswarm/server/runtime/skill/B_20261126_1750_source-skill-display-name-ledger.md) | B | 企业源技能广场改名后账本 display_name 冻结及前后端展示优先级不一致 | meizi6 | 无独立 D：线上缺陷（Issue |
| [B_20261126_1940_enterprise-agent-switch-route](bugfix/jiuwenswarm/channels/web/B_20261126_1940_enterprise-agent-switch-route.md) | B | Open a new conversation after an enterprise Agent switch | linda | 无独立 D：Minimal fix explicitly approved in the task; no separate design document. |
| [B_20261126_2000_agent-mgmt-confirm-dialog-i18n](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_2000_agent-mgmt-confirm-dialog-i18n.md) | B | 专家团卸载与专家删除确认框原生 window.confirm 按钮文案无法随应用 i18n 切换 | whds5279 | 无独立 D：交互层缺陷修复，复用既有 ConfirmDialog 组件与 agentManagement.confirm / common.cancel\|confirm\|loading 文案契约，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261126_2208_application-menu-slot-flicker](bugfix/jiuwenswarm/extensions_v2/B_20261126_2208_application-menu-slot-flicker.md) | B | 左侧导航栏 application.menu 槽位切换会话时入口闪烁 | kusanagima | 无独立 D：依据 GitCode issue |
| [B_20261127_1143_chat-reply-loss](bugfix/jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1515_restore-chat-error-indicator](bugfix/jiuwenswarm/channels/web/frontend/B_20261127_1515_restore-chat-error-indicator.md) | B | 恢复失败轮次的会话侧栏错误标记 | lizhiyuan | 无独立 D：复用现有 chat.error 事件和侧栏失败状态，修复历史恢复遗漏。 |
| [B_20261127_1547_webui-slot-capacity](bugfix/extensions/B_20261127_1547_webui-slot-capacity.md) | B | WebUI 槽位容量与投递回滚修复 | kusanagima | 无独立 D：基于现有 WebUI 槽位和投递契约的缺陷修复，无独立设计文档。 |
| [B_20261128_0922_external-cli-switch-save-loading](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_0922_external-cli-switch-save-loading.md) | B | 三方 CLI agent 开关保存往返期间仅置灰无处理中反馈，被读成状态延迟 | yuhaiquan | 无独立 D：由 GitCode issue |
| [B_20261128_0955_local-app-delete-safeguards](bugfix/jiuwenswarm/extensions/app_market/B_20261128_0955_local-app-delete-safeguards.md) | B | 本地应用删除确认、目录保护与清理反馈 | kdgmpw | 无独立 D：在允许删除本地应用目录之后收紧同一删除路径的确认与保护条件，沿用 S_03 契约，无独立设计。 |
| [B_20261128_1027_skill-graph-disabled-state](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_1027_skill-graph-disabled-state.md) | B | 技能图谱开关关闭时的页面误报 | lin-xiaoyu | 无独立 D：按现有编排开关和技能检索状态契约修复 Web 消费方。 |
| [B_20261128_1406_system-plugin-zip-confirmation](bugfix/jiuwenswarm/extensions_v2/B_20261128_1406_system-plugin-zip-confirmation.md) | B | 上传系统插件 ZIP 时缺少多插件开启提醒 | lizhiyuan | 无独立 D：沿用插件广场已有的启用状态判断与确认弹窗，在上传入口补齐同一交互。 |
| [B_20261128_1430_webui-filetree-stale-receipt](bugfix/extensions/B_20261128_1430_webui-filetree-stale-receipt.md) | B | WebUI FileTree 帧先于回执到达导致 stale 误报与状态机加固 | kusanagima | 无独立 D：基于现有 WebUI 组件交互与渲染帧契约的缺陷修复，无独立设计文档。 |
| [B_20261128_1659_team-sidebar-spin-idle-sync](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_1659_team-sidebar-spin-idle-sync.md) | B | 专家团结束后侧栏空转——metadata idle 强制灭本地处理中灯 | zhangxiangyu52 | 无独立 D：事件丢帧 / 守卫过严导致的运行态校正缺口修复，无独立 D；依据既有 session.get_metadata 运行态校正与 chat.processing_status 终态契约。 |
| [B_20261130_0936_free-model-campaign-error-display](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_0936_free-model-campaign-error-display.md) | B | 免费模型配置获取失败被误报为“活动已结束”——四态横幅与错误分类修复 | weixin_44262710 | 无独立 D：前端展示层缺陷修复，复用现有免费模型横幅、authStore 与模型选择器；无独立设计文档。社区 issue |
| [B_20261130_1225_team-worker-interruption](bugfix/jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](bugfix/jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261130_1450_design-paused-follow-up](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1450_design-paused-follow-up.md) | B | Design 暂停后追加消息，完成后画布仍只读 | Huang, Zeyu | 无独立 D：修复已有 Design 回合与画布编辑锁的状态衔接。 |
| [B_20261130_1519_app-publish-version-authority](bugfix/jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261130_2154_goal-stream-terminal-busy](bugfix/jiuwenswarm/B_20261130_2154_goal-stream-terminal-busy.md) | B | Web 单 Agent Goal 已完成但输入区仍显示执行中 | lizhiyuan | 无独立 D：本次为既有 Web Goal 流状态机的竞态修复，沿用 goal.updated、chat.processing_status、request_id 与 metadata settle barrier 的现有契约，无独立设计文档。 |
| [B_20261201_1009_approval-resume-session-input](bugfix/jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |
| [B_20261201_1423_launcher-composer-overlap](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1423_launcher-composer-overlap.md) | B | 应用形态悬浮启动器遮挡会话输入框的发送按钮与模型选择器 | weixin_44262710 | 无独立 D：复用悬浮启动器既有的视口约束与拖动持久化契约，新增基于控件自标记的角位避让，不改拖动位置语义。 |
| [B_20261201_1918_iframe-bridge-session-isolation](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1918_iframe-bridge-session-isolation.md) | B | 插件桥接来源校验及轨迹选择会话隔离修复 | wangcan103 | 无独立 D：根据用户确认的四条检视意见修复现有宿主集成，无独立设计文档。 |
| [B_20261202_1139_composer-model-name-overflow](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1139_composer-model-name-overflow.md) | B | 过长模型名称撑破输入框操作行并挤压发送按钮 | weixin_44262710 | 无独立 D：纯前端弹性布局缺陷修复，约束模型选择器宽度并固定图标按钮尺寸，不新增组件或状态。 |
| [B_20261202_1208_todo-progress-stuck](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1208_todo-progress-stuck.md) | B | 对话结束后右侧「最近任务」进度条永久旋转：todo 终态无收敛写入点 | ZHANgPP_ | 无独立 D：依据会话轨迹（history.jsonl）、gateway 日志与前端源码定位；修复范围限定前端 todo 终态收敛与渲染门控。 |
| [B_20261202_1530_session-error-lifecycle](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1530_session-error-lifecycle.md) | B | 会话条目红叹号在任务成功收尾后不消失——会话级错误的四处收尾清理修复 | gunner_beat | 无独立 D：前端展示层缺陷修复，复用现有 setSessionError / sidebar indicator 数据链；无独立设计文档。 |
| [B_20261202_1702_macos-git-availability](bugfix/jiuwenswarm/server/runtime/session/B_20261202_1702_macos-git-availability.md) | B | 修复 macOS 项目 Git 不可用时的分支名误报 | kdgmpw | 无独立 D：修复现有项目 Git 接口的错误归类，沿用项目与会话管理文档定义的 Git 状态。 |
| [B_20261202_1811_team-turn-end-history-replay-timeline](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1811_team-turn-end-history-replay-timeline.md) | B | 集群轮末历史回放抹掉实时 team 成员消息时间线 | weixin_44262710 | 无独立 D：前端历史回放合并策略修复，复用现有 team 消息形态与 history 恢复路径，无独立设计文档。 |
| [B_20261203_0854_team-reply-history](bugfix/jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](bugfix/jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261203_1615_team-round-status-owner](bugfix/jiuwenswarm/channels/web/frontend/B_20261203_1615_team-round-status-owner.md) | B | Team 终态恢复与下一轮状态归属修复 | 刘瑜 | 无独立 D：修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。 |
| [B_20261209_1046_background-output-phase](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |
| [B_20261207_1500_updater-config-single-source](bugfix/jiuwenswarm/common/B_20261207_1500_updater-config-single-source.md) | B | 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂） | zhuxiangju | 无独立 D：常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。 |
| [B_20261208_0917_design-landing-model-validation-draft](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_0917_design-landing-model-validation-draft.md) | B | 设计欢迎页在模型校验期间丢失编辑 | xiaoxd16 | 无独立 D：修复沿用设计欢迎页首条提示一次提交的既有交互约定。 |
| [B_20261208_1109_skill-card-export-entry](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1109_skill-card-export-entry.md) | B | 「我的技能」卡片缺少导出入口（仅详情页可导出） | zhuxiangju | 无独立 D：常规前端缺陷修复，复用既有统一资产导出（assets.export）与详情页菜单约定，无独立 D 文档。 |
| [B_20261209_0945_web-request-id-collision](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_0945_web-request-id-collision.md) | B | Web 多页面并发请求 ID 撞号导致 session.get_metadata 被拒、模式误显示为单 Agent | zhuxiangju | 无独立 D：常规前端缺陷修复，不改变请求 ID 的使用契约（仍以 req_ 开头的不透明字符串），无独立 D 文档。 |
| [B_20261203_0854_team-reply-history](bugfix/jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](bugfix/jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261203_1615_team-round-status-owner](bugfix/jiuwenswarm/channels/web/frontend/B_20261203_1615_team-round-status-owner.md) | B | Team 终态恢复与下一轮状态归属修复 | 刘瑜 | 无独立 D：修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。 |
| [B_20261209_1555_mcp-connect-flow-single-flight](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_1555_mcp-connect-flow-single-flight.md) | B | MCP 连接续跑流程无并发守卫，两条 connectNext 链交错静默漏连 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 首项 B-M8）执行，无新增设计文档。 |
| [B_20261211_1800_webui-versions-and-disabled-reload](bugfix/jiuwenswarm/extensions_v2/B_20261211_1800_webui-versions-and-disabled-reload.md) | B | WebUI 插件版本读取与禁用后的重载 | xiaoyao42 | 无独立 D：修复既有 V2 插件发布与重载行为，沿用 S_02 包管理协议，无独立设计。 |
| [B_20261211_1843_webui-single-startup-splash](bugfix/jiuwenswarm/channels/web/frontend/B_20261211_1843_webui-single-startup-splash.md) | B | WebUI 开场先于工作台配置，单次启动只选一个动画 | xiaoyao42 | 无独立 D：依据明确的网页开场时序和优先级要求修复，沿用现有清单与插件宿主，无独立设计。 |
| [B_20261214_2132_connector-connect-failure-visibility](bugfix/jiuwenswarm/channels/web/frontend/B_20261214_2132_connector-connect-failure-visibility.md) | B | 连接器连接失败可见化三连修复（失败红提示/探测期卡片可见/失败态不被刷新冲掉） | joker320 | 无独立 D：对齐 install() 既有失败态约定与后端 connect_failed 响应契约的局部修复。 |
| [B_20261215_0852_connector-detail-cache-after-save](bugfix/jiuwenswarm/channels/web/frontend/B_20261215_0852_connector-detail-cache-after-save.md) | B | 自定义连接器保存后 detail 缓存不失效，详情页与编辑表单回填旧值 | joker320 | 无独立 D：补齐 invalidateDetail 注释既有操作清单在 registerCustom 的漏调，无独立设计。 |
| [B_20261215_1436_agent-group-connector-install](bugfix/jiuwenswarm/server/runtime/B_20261215_1436_agent-group-connector-install.md) | B | 专家团成员缺少连接器时导入仍显示已安装 | weichenhao | 无独立 D：依据 GitCode 8164 号工单修复既有导入与安装流程。 |
| [B_20261215_1612_connector-edit-success-toast](bugfix/jiuwenswarm/channels/web/frontend/B_20261215_1612_connector-edit-success-toast.md) | B | 自定义连接器编辑保存成功 Toast 恒提示"已创建成功"，文案不分编辑/创建场景 | joker320 | 无独立 D：对齐 successKey 常量表既有分场景 i18n 文案键惯例的局部修复，无独立设计。 |
| [B_20261214_1525_calendar-modal-month-reset](bugfix/jiuwenswarm/channels/web/frontend/B_20261214_1525_calendar-modal-month-reset.md) | B | 日期范围日历翻月后关闭再打开不回当前月，翻页状态跨开关残留 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 B-L9④）执行，无新增设计文档。 |
| [B_20261214_1138_skill-tooltip-stale-lifecycle](bugfix/jiuwenswarm/channels/web/frontend/B_20261214_1138_skill-tooltip-stale-lifecycle.md) | B | 悬停中卸载的合成按钮把 fixed tooltip 永久留在屏幕上 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 B-L9②）执行，无新增设计文档。 |
| [S_01_app-agent-interaction](specs/mcpApps/S_01_app-agent-interaction.md) | S | MCP App 到 Agent 交互规约 | LI Jinyang | — |
| [S_01_iframe-message-bridge](specs/jiuwenswarm/channels/web/frontend/webui/S_01_iframe-message-bridge.md) | S | 插件 Iframe 消息桥与轨迹选区归属规约 | wangcan103 | — |
| [S_01_plugin-marketplace](specs/jiuwenswarm/server/runtime/S_01_plugin-marketplace.md) | S | 插件市场列表归属与操作契约 | lizhiyuan | — |
| [S_02_app-market-stop-and-page-lifecycle](specs/jiuwenswarm/extensions/app_market/app-market-lifecycle.md) | S | 应用停止协议与页面联动 | kdgmpw | — |
| [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |
| [S_02_skill-batch-uninstall](specs/jiuwenswarm/server/runtime/skill/S_02_skill-batch-uninstall.md) | S | 技能批量卸载规约 | william9200000 | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |
| [S_03_app-hub-distribution](specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) | S | Hub 应用分发与本地安装契约 | kdgmpw | — |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |
| [S_03_skill-list-page](specs/jiuwenswarm/server/runtime/skill/S_03_skill-list-page.md) | S | 技能列表分页查询规约 | william9200000 | — |
| [S_06_web-background-notification](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_web-background-notification.md) | S | Web 空闲后台结果接流规约 | dingchi | — |
| [S_05_agent-group-connector-install](specs/jiuwenswarm/server/runtime/S_05_agent-group-connector-install.md) | S | 专家团导入与连接器安装校验规约 | weichenhao | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-applicationPlugins"></a>

## jiuwenswarm/channels/web/frontend/src/applicationPlugins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1130_duplex-error-coverage](features/F_20261204_1130_duplex-error-coverage.md) | F | 补齐全双工错误展示入口与诊断详情 | yzdnh123 | 无独立 D：根据本次会话确认的分域状态诊断、普通用户原因说明和默认展开技术详情要求完善。 |
| [S_01_failure_states](specs/jiuwenswarm/video_duplex/S_01_failure_states.md) | S | 全双工状态与结构化错误契约 | yzdnh123 | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-components"></a>

## jiuwenswarm/channels/web/frontend/src/components

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](bugfix/jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |
| [B_20261130_1120_agent-uninstall-confirm](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1120_agent-uninstall-confirm.md) | B | 专家详情页卸载缺二次确认 | gunner_beat | 无独立 D：对既有确认弹窗契约的局部补齐（卸载入口对齐既有确认模式），无跨模块契约变化，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel-index-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AppMarketPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |
| [S_01_app-market-browser-containers](specs/jiuwenswarm/channels/desktop/app-market-browser-containers.md) | S | 应用市场分端展示契约 | default | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ArtifactsPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0806_xlsx-preview-timezone](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_0806_xlsx-preview-timezone.md) | B | XLSX 产物预览保留工作簿中的日期时间 | taozhenyu | 无独立 D：XLSX 预览中日期序列的局部格式化修复，沿用现有预览入口和工作簿格式。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ChatPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/ChatPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1120_rea-assigned-issue-closure](bugfix/jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261201_1627_skill-description-scalar-coercion](bugfix/jiuwenswarm/server/B_20261201_1627_skill-description-scalar-coercion.md) | B | 技能 description 为 YAML 对象时前端渲染崩溃 | gunner_beat | 无独立 D：对 SKILL.md frontmatter 解析契约的坏数据防御补齐，无跨模块契约变化，无独立设计。 |
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ConnectorMarket"></a>

## jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](bugfix/jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |
| [B_20261130_1129_plugin-uninstall-confirm-busy](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1129_plugin-uninstall-confirm-busy.md) | B | 插件卸载确认弹窗飞行中可重复提交 | gunner_beat | 无独立 D：对既有确认弹窗契约的局部补齐（busy 透传对齐 MCP 详情页同款），无跨模块契约变化，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-CronPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/CronPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1753_cron-expression-tab-draft](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1753_cron-expression-tab-draft.md) | B | 定时任务切换执行计划标签时恢复手写 Cron 表达式 | taozhenyu | 无独立 D：补齐执行计划编辑器的标签页草稿行为，沿用已有表单和调度协议。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-DesktopBrowserPane"></a>

## jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |
| [B_20261208_1357_browser-member-busy](bugfix/jiuwenswarm/channels/desktop/B_20261208_1357_browser-member-busy.md) | B | 集群浏览器任务结束后成员页签持续忙碌 | ShowHsiang | 无独立 D：用户确认 issue 14233 现场分析后要求同步分支并修复，沿用现有生命周期及面板状态契约，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-InteractionSlot"></a>

## jiuwenswarm/channels/web/frontend/src/components/InteractionSlot

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-PersonalContext-AddContentDrawer-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-SkillGraphPanel-index-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-SkillPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/SkillPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261121_1529_skill-install-toast-display-name-width](bugfix/jiuwenswarm/channels/web/frontend/B_20261121_1529_skill-install-toast-display-name-width.md) | B | 技能安装成功提示显示英文 slug 与提示条固定过宽修复 | yuhaiquan | 无独立 D：由 issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-UpdatePanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/UpdatePanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowGraphView-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowTreeView-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ui-EntityHeader"></a>

## jiuwenswarm/channels/web/frontend/src/components/ui/EntityHeader

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261120_1024_entity-header-tag-overflow](bugfix/jiuwenswarm/channels/web/frontend/B_20261120_1024_entity-header-tag-overflow.md) | B | 实体头部标签溢出处理 | 待确认 | 无独立 D：按用户确认的 jiuwenclaw 修复方案迁入同源缺陷修复，无独立设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-designer"></a>

## jiuwenswarm/channels/web/frontend/src/features/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1537_design-dead-code-cleanup](features/F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |
| [B_20261210_1507_compose-audio-edges](bugfix/jiuwenswarm/server/runtime/designer/B_20261210_1507_compose-audio-edges.md) | B | 修复断开音乐连线后成片仍混入 BGM | 一个不留意 | 无独立 D：用户明确要求以当前连边作为所有音乐来源参与成片的唯一拓扑依据，直接修复 Issue 8081，无独立设计。 |
| [S_01_compose-audio-edges](specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md) | S | 成片音频输入的连边契约 | 一个不留意 | — |
| [B_20261214_0918_designer-mention-scroll](bugfix/jiuwenswarm/channels/web/frontend/B_20261214_0918_designer-mention-scroll.md) | B | 设计模式使用方向键时保持高亮素材可见 | xiaoxd16 | 无独立 D：恢复现有键盘选择的可见性，沿用素材过滤、排序、数量上限和插入规则。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-designer-components"></a>

## jiuwenswarm/channels/web/frontend/src/features/designer/components

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-groupChat"></a>

## jiuwenswarm/channels/web/frontend/src/features/groupChat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](bugfix/jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-reaSetup"></a>

## jiuwenswarm/channels/web/frontend/src/features/reaSetup

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261127_1021_rea-offline-cancel-recovery](bugfix/jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1120_rea-assigned-issue-closure](bugfix/jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-rsi"></a>

## jiuwenswarm/channels/web/frontend/src/features/rsi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261114_1302_terminal-metrics-and-model-errors](bugfix/jiuwenswarm/agents/harness/common/rsi/B_20261114_1302_terminal-metrics-and-model-errors.md) | B | RSI 终态统计、侧栏运行态和论文模型错误修复 | l_x_d | 无独立 D：按用户确认修复现有行为及 Issue 6558、6539、6532，无独立设计。 |
| [S_01_observation-projection](specs/jiuwenswarm/agents/harness/common/rsi/S_01_observation-projection.md) | S | RSI 进度、报告与前端终态投影 | l_x_d | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-sessionAssets"></a>

## jiuwenswarm/channels/web/frontend/src/features/sessionAssets

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1036_asset-mention-email-boundary](bugfix/jiuwenswarm/channels/web/B_20261126_1036_asset-mention-email-boundary.md) | B | 素材 @ 引用在邮箱地址中误匹配 | openjiuwen_ai | 无独立 D：前端文本解析边界缺陷，无独立设计方案，按 Issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | D | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | chickeyton | — |
| [F_20261110_2026_affinity-settings](features/F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261202_2305_vllm-omni-duplex-protocol](features/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) |
| [B_20261112_1716_affinity-status-read](bugfix/jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| [S_01_affinity-settings](specs/jiuwenswarm/common/kv_cache_affinity_config/S_01_affinity-settings.md) | S | 算力亲和设置与模型能力契约 | MengHan18 | — |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings-modules-models"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings/modules/models

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261116_1636_custom-model-reasoning-policy](bugfix/jiuwenswarm/channels/web/frontend/B_20261116_1636_custom-model-reasoning-policy.md) | B | 自定义模型误展示推理配置修复 | lizhiyuan | 无独立 D：用户已确认的既有设置页能力边界收敛；不新增模型发现或跨仓接口，属于局部回归修复。 |
| [B_20261117_1727_model-output-token-limit](bugfix/jiuwenswarm/channels/web/frontend/B_20261117_1727_model-output-token-limit.md) | B | 模型单次最大输出配置修复 | lizhiyuan | 无独立 D：用户在本轮会话确认的模型设置范围调整，未形成独立设计文档。 |
| [B_20261201_1510_free-model-quota-label](bugfix/jiuwenswarm/channels/web/B_20261201_1510_free-model-quota-label.md) | B | 免费模型额度标签写明为剩余额度 | weixin_44262710 | 无独立 D：仅修正现有免费模型卡片的额度文案歧义，不涉及新契约，无独立设计。 |
| [B_20261201_1617_free-model-quota-refresh-text](bugfix/jiuwenswarm/B_20261201_1617_free-model-quota-refresh-text.md) | B | 免费模型卡片写死“每周一8点刷新”，与后端每日刷新策略不符 | weixin_44262710 | 无独立 D：恢复已约定的“按额度接口 reset_period/reset_at 展示刷新节奏”契约，仅改前端展示，不调整后端额度策略。 |
| [B_20261207_1055_models-group-default-feedback](bugfix/jiuwenswarm/channels/web/frontend/B_20261207_1055_models-group-default-feedback.md) | B | 模型组设为默认保存失败静默吞与保存后目录刷新竞态 | gunner_beat | 无独立 D：对既有模型设置保存链路的局部缺陷修复（失败反馈就近可见 + 刷新守卫对齐 loadModels 既有模式），无跨模块契约变化，无独立设计。 |
| [B_20261209_1758_realtime-config-validation](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_1758_realtime-config-validation.md) | B | 实时全双工配置在保存前显示重名和必填校验 | yzdnh123 | 无独立 D：按用户要求沿用配置界面的 Form 字段错误，不另建报错系统。 |
| [B_20261214_1013_multimodal-card-action-tooltips](bugfix/jiuwenswarm/channels/web/B_20261214_1013_multimodal-card-action-tooltips.md) | B | 多模态模型卡片修改和删除按钮补充悬停提示 | weixin_44262710 | 无独立 D：仅补齐现有多模态模型卡片图标按钮缺失的原生 title 悬停提示，不涉及新契约，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-trajectory"></a>

## jiuwenswarm/channels/web/frontend/src/features/trajectory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261112_1120_goal-assessment-view](features/F_20261112_1120_goal-assessment-view.md) | F | Goal 评估轨迹独立展示与回放隔离 | alan_cheng | agent-core:D-20261112-1120-goal-assessment-isolation（非本仓或待定位） |
| [S_01_goal-assessment-trajectory](specs/jiuwenswarm/observability/S_01_goal-assessment-trajectory.md) | S | Goal 评估轨迹的宿主投影契约 | alan_cheng | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-workspace"></a>

## jiuwenswarm/channels/web/frontend/src/features/workspace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-i18n-locales"></a>

## jiuwenswarm/channels/web/frontend/src/i18n/locales

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1510_free-model-quota-label](bugfix/jiuwenswarm/channels/web/B_20261201_1510_free-model-quota-label.md) | B | 免费模型额度标签写明为剩余额度 | weixin_44262710 | 无独立 D：仅修正现有免费模型卡片的额度文案歧义，不涉及新契约，无独立设计。 |
| [B_20261201_1617_free-model-quota-refresh-text](bugfix/jiuwenswarm/B_20261201_1617_free-model-quota-refresh-text.md) | B | 免费模型卡片写死“每周一8点刷新”，与后端每日刷新策略不符 | weixin_44262710 | 无独立 D：恢复已约定的“按额度接口 reset_period/reset_at 展示刷新节奏”契约，仅改前端展示，不调整后端额度策略。 |

<a id="module-jiuwenswarm-common"></a>

## jiuwenswarm/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) | D | Server 内存优化设计 | kdgmpw | — |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261110_2026_affinity-settings](features/F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261124_1130_prompt-source-consolidation](features/F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [F_20261202_2305_vllm-omni-duplex-protocol](features/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) |
| [F_20261203_1735_macos-hopper-manual-configuration](features/F_20261203_1735_macos-hopper-manual-configuration.md) | F | macOS Hopper 改为手动下载与配置 | xiaotian077 | 无独立 D：这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。 |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1150_tool-call-timeout](features/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [F_20261204_1654_mcp-server-tls](features/F_20261204_1654_mcp-server-tls.md) | F | AgentServer 的 MCP 服务端证书配置 | hemxzp | 无独立 D：按公仓 issue 7795 确认的范围直接实施。 |
| [F_20261205_0004_session-model-mode](features/F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261205_1755_session-leader-harness](features/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [F_20261207_0143_external-cli-history-and-hint-fixes](features/F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| [F_20261209_1900_browser-query-deadlines](features/F_20261209_1900_browser-query-deadlines.md) | F | 通过用户配置调整浏览器整任务时限 | ShowHsiang | 无独立 D：两仓按已确认方案直接实施，无独立设计文档。 |
| [B_20261103_1636_builtin-catalog-upgrade](bugfix/jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261112_1716_affinity-status-read](bugfix/jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| [B_20261112_2025_permission-profile-refresh](bugfix/jiuwenswarm/server/B_20261112_2025_permission-profile-refresh.md) | B | 刷新后智能审批档位错误回显为默认权限 | nypdmax | 无独立 D：补齐既有 config.get/config.set 权限档位回显契约，无独立设计；审批决策与持久化格式不变。 |
| [B_20261119_1416_builtin-extension-discovery](bugfix/jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261120_1735_upsert-empty-temperature](bugfix/jiuwenswarm/common/B_20261120_1735_upsert-empty-temperature.md) | B | models.upsert 将空串 temperature 原样落库，与文档约定的空串转 null 不符 | openjiuwen_ai | 无独立 D：仅统一 upsert 与 replace_all 对空串 temperature 的归一化口径，不改模型配置结构与合并语义；无独立设计。 |
| [B_20261120_2339_singleton-model-is-default](bugfix/jiuwenswarm/common/B_20261120_2339_singleton-model-is-default.md) | B | models.upsert 对单条 model_name 强制 is_default=true，请求 false 被静默改写 | openjiuwen_ai | 无独立 D：仅调整 is_default 的读取推断规则，不改变写入契约、模型分组结构与选择兜底；无独立设计。 |
| [B_20261121_0108_pypi-update-version-baseline](bugfix/jiuwenswarm/common/B_20261121_0108_pypi-update-version-baseline.md) | B | 更新检查用打包源版本比较、并展示非最新版本的 whl，导致每日构建显示可升级到更旧的版本 | openjiuwen_ai | 无独立 D：仅修正更新检查的版本基线取值与 PyPI 源对最新版本文件的归属判定，不改变更新源配置、安装方式与前端展示契约；无独立设计。 |
| [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261124_2201_rea-npx-readiness](bugfix/jiuwenswarm/common/B_20261124_2201_rea-npx-readiness.md) | B | 系统 Node 安装后 REA 被误判未就绪并反复回到一键安装 | xiaotian077 | 无独立 D：对既有 REA 安装就绪判定的局部缺陷修复，不新增架构方案。 |
| [B_20261125_1146_design-shared-path-regressions](bugfix/jiuwenswarm/channels/web/B_20261125_1146_design-shared-path-regressions.md) | B | Design 公共路径历史回归防护 | Huang, Zeyu | 无独立 D：依据历史 issue 和当前公共路径契约补回归测试，无独立设计方案；不重构产品代码。 |
| [B_20261125_2150_windows-installer-restore-bootstrap](bugfix/scripts/B_20261125_2150_windows-installer-restore-bootstrap.md) | B | Windows 安装器恢复进程隔离初始化与分派测试修正 | XinchenZzz | 无独立 D：对 Issue 7056 已有恢复事务的局部故障修复及测试适配，没有新增独立设计。 |
| [B_20261126_1631_shared-workspace-dir-metadata](bugfix/jiuwenswarm/common/B_20261126_1631_shared-workspace-dir-metadata.md) | B | 共享卷上工作区准备因已存在目录元数据 EPERM 导致 AgentServer 启动失败 | wangmingqi | 无独立 D：对既有工作区模板播种行为的局部缺陷修复与语义收紧，不新增架构方案。 |
| [B_20261127_1021_rea-offline-cancel-recovery](bugfix/jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](bugfix/jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261128_0953_symphony-init-logs](bugfix/jiuwenswarm/common/B_20261128_0953_symphony-init-logs.md) | B | 全新初始化在 wheel 所在目录生成 logs | lin-xiaoyu | 无独立 D：修复配置迁移的导入时机，沿用现有的迁移和校验契约。 |
| [B_20261128_1100_legacy-skill-graph-migration](bugfix/jiuwenswarm/runtime/B_20261128_1100_legacy-skill-graph-migration.md) | B | 升级后导入旧版技能图谱 | lin-xiaoyu | 无独立 D：恢复技能图谱的升级兼容，由现有 Core 发布流程维护新版图谱。 |
| [B_20261128_1414_call-goal-ui-language](bugfix/jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261129_1726_builtin-skill-duplicate-install](bugfix/jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261130_1120_rea-assigned-issue-closure](bugfix/jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [B_20261130_1533_team-migration-links](bugfix/jiuwenswarm/common/B_20261130_1533_team-migration-links.md) | B | 团队 Skill 视图迁移兼容根内成员工作区链接 | 刘瑜 | 无独立 D：修正迁移校验与既有 Core 成员工作区链接布局的兼容性，无独立设计。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](bugfix/jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261207_1500_updater-config-single-source](bugfix/jiuwenswarm/common/B_20261207_1500_updater-config-single-source.md) | B | 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂） | zhuxiangju | 无独立 D：常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261208_1704_login-model-same-name](bugfix/jiuwenswarm/common/B_20261208_1704_login-model-same-name.md) | B | 登录免费模型与自配模型同名时并存 | zhangfuzhi | 无独立 D：局部修复登录模型与自配模型的合并规则，沿用按名字选登录模型、请求级凭据的既有契约，没有独立设计。 |
| [B_20261209_1453_enterprise_export_download_routing_triple](bugfix/jiuwenswarm/common/B_20261209_1453_enterprise_export_download_routing_triple.md) | B | 企业版资产导出签发 verified 下载并补齐路由三元组 | whds5279 | 无独立 D：与 agent-gateway B_20261209_1436_enterprise_export_download 配套。企业导出避开 AgentOS 路径根，并把 group/bot/user 写入短效 URL。 |
| [B_20261210_1112_config-string-boolean-boundaries](bugfix/jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [B_20261130_1533_team-migration-links](bugfix/jiuwenswarm/common/B_20261130_1533_team-migration-links.md) | B | 团队 Skill 视图迁移兼容根内成员工作区链接 | 刘瑜 | 无独立 D：修正迁移校验与既有 Core 成员工作区链接布局的兼容性，无独立设计。 |
| [B_20261218_1115_litellm-agent-id-spend-attribution](bugfix/jiuwenswarm/common/B_20261218_1115_litellm-agent-id-spend-attribution.md) | B | 一体机模型调用未携带 agent_id，LiteLLM 消费日志无法按产品线归因 | liangfuqi | 无独立 D：仅在一体机的 LiteLLM 请求体上补齐归因字段，不改模型选择、路由、计费与请求参数语义；无独立设计。 |
| [B_20261209_1932_session_startup_latency](bugfix/jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| [B_20261223_1439_workspace-secrets](bugfix/jiuwenswarm/server/runtime/B_20261223_1439_workspace-secrets.md) | B | 修复市场发布密钥明文存储与 MCP 凭据弱密钥问题 | kdgmpw | 无独立 D：用户确认方案 A，参照 GitCode PR 13020、13021，未单独立项设计。 |
| [S_01_affinity-settings](specs/jiuwenswarm/common/kv_cache_affinity_config/S_01_affinity-settings.md) | S | 算力亲和设置与模型能力契约 | MengHan18 | — |
| [S_01_builtin-catalog](specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md) | S | 内置能力目录规约 | kdgmpw | — |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_01_rea-macos-hopper-configuration](specs/jiuwenswarm/common/S_01_rea-macos-hopper-configuration.md) | S | macOS Hopper 手动配置规约 | xiaotian077 | — |
| [S_01_vllm-omni-duplex](specs/jiuwenswarm/extensions/video_duplex/S_01_vllm-omni-duplex.md) | S | vLLM-Omni 受管双工会话与工具调用契约 | chickeyton | — |
| [S_06_tool-call-timeouts](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md) | S | 单工具与子任务超时配置 | lizhiyuan | — |
| [S_04_workspace-secrets](specs/jiuwenswarm/server/runtime/S_04_workspace-secrets.md) | S | 发布密钥与 MCP 凭据存储契约 | kdgmpw | — |
| [S_06_normal-evaluation](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_normal-evaluation.md) | S | 单智能体 Normal、Work 和 Code 评测会话的生命周期 | kdgmpw | — |

<a id="module-jiuwenswarm-common-config_panel"></a>

## jiuwenswarm/common/config_panel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261207_0143_external-cli-history-and-hint-fixes](features/F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| [B_20261117_1727_model-output-token-limit](bugfix/jiuwenswarm/channels/web/frontend/B_20261117_1727_model-output-token-limit.md) | B | 模型单次最大输出配置修复 | lizhiyuan | 无独立 D：用户在本轮会话确认的模型设置范围调整，未形成独立设计文档。 |
| [B_20261118_1127_tui-env-atomic-write](bugfix/jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261210_1112_config-string-boolean-boundaries](bugfix/jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |

<a id="module-jiuwenswarm-common-credentials"></a>

## jiuwenswarm/common/credentials

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1422_exec-windows-argv](bugfix/jiuwenswarm/common/credentials/B_20261201_1422_exec-windows-argv.md) | B | exec 凭据命令在 Windows 上被 POSIX 规则拆分导致反斜杠路径失效 | openjiuwen_ai | 无独立 D：平台相关的命令拆分缺陷修复，接口与配置形态不变，无独立设计文档。 |
| [B_20261201_1438_exec-stdout-decoding](bugfix/jiuwenswarm/common/credentials/B_20261201_1438_exec-stdout-decoding.md) | B | exec 凭据命令的 stdout 使用文本模式解码导致非 UTF-8 密钥静默为空 | openjiuwen_ai | 无独立 D：与 exec 命令拆分修复同模块的第二个缺陷，聚焦解码路径，无独立设计文档。 |

<a id="module-jiuwenswarm-common-e2a"></a>

## jiuwenswarm/common/e2a

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261116_2021_local-req-method](features/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |

<a id="module-jiuwenswarm-common-i18n"></a>

## jiuwenswarm/common/i18n

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261211_1518_auto-follows-instruction-span](bugfix/jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |

<a id="module-jiuwenswarm-common-schema"></a>

## jiuwenswarm/common/schema

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261116_2021_local-req-method](features/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |
| [F_20261209_1122_mcp-api-v2](features/F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | 待确认 | 无独立 D：— |
| [F_20261209_1122_plugin-package-api-v2](features/F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | 待确认 | 无独立 D：— |
| [F_20261209_1537_design-dead-code-cleanup](features/F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |
| [B_20261209_2119_response-language-auto-single-entry](bugfix/jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| [B_20261210_1507_compose-audio-edges](bugfix/jiuwenswarm/server/runtime/designer/B_20261210_1507_compose-audio-edges.md) | B | 修复断开音乐连线后成片仍混入 BGM | 一个不留意 | 无独立 D：用户明确要求以当前连边作为所有音乐来源参与成片的唯一拓扑依据，直接修复 Issue 8081，无独立设计。 |
| [S_01_compose-audio-edges](specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md) | S | 成片音频输入的连边契约 | 一个不留意 | — |
| [B_20261211_1518_auto-follows-instruction-span](bugfix/jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |

<a id="module-jiuwenswarm-debug_launcher-py"></a>

## jiuwenswarm/debug_launcher.py

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261120_1958_debug-worker-shutdown-budget](bugfix/jiuwenswarm/B_20261120_1958_debug-worker-shutdown-budget.md) | B | Debug 重启提前终止正常清理中的 Worker | alan_cheng | 无独立 D：用户确认经真实子进程对照验证的局部修复；保留已有生命周期和身份保护，无独立设计文档。 |
| [S_01_debug-shutdown](specs/jiuwenswarm/debug_launcher/S_01_debug-shutdown.md) | S | Debug 服务最终停止的预算与旧 Worker 选择 | alan_cheng | — |

<a id="module-jiuwenswarm-enterprise"></a>

## jiuwenswarm/enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261126_0957_enterprise-execution-guard](features/F_20261126_0957_enterprise-execution-guard.md) | F | 企业级执行护栏改为独立模板槽位 | hanjiahui | 无独立 D：2026-11-25 已确认的企业执行护栏配置方案。本仓没有对应 D 编号。 |
| [F_20261130_enterprise-advanced-config](features/F_20261130_enterprise-advanced-config.md) | F | 企业级高级配置改为独立模板槽位（四开关） | hanjiahui | 无独立 D：2026-11 企业高级配置模板方案（Manager/Gateway/本仓三仓）；本仓无对应 D 编号。工作区设计说明见仓库外「高级配置企业配置设计」。 |

<a id="module-jiuwenswarm-enterprise-capabilities-workspace"></a>

## jiuwenswarm/enterprise/capabilities/workspace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|

<a id="module-jiuwenswarm-enterprise-config"></a>

## jiuwenswarm/enterprise/config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261128_1414_call-goal-ui-language](bugfix/jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261209_2119_response-language-auto-single-entry](bugfix/jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| [B_20261210_2146_team-quota-notice-ui-language](bugfix/jiuwenswarm/enterprise/config/B_20261210_2146_team-quota-notice-ui-language.md) | B | Team 配额 notice 跟随 UI 语言，不跟会话锁 | whds5279 | 无独立 D：无独立 D。沿用 preferred_language 偏好轨道与 chat.send ui_language；配额类 chat.notice 按操作者界面语拼句，不进入 resolve_turn_language_state。 |
| [B_20261211_1518_auto-follows-instruction-span](bugfix/jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |

<a id="module-jiuwenswarm-enterprise-team"></a>

## jiuwenswarm/enterprise/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [B_20261126_0210_enterprise-team-file-live-delivery](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261126_0210_enterprise-team-file-live-delivery.md) | B | 企业版团队会话文件卡片丢失：投递优先级反转与网关补发 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_0212_team-delete-partial-quota-release](bugfix/jiuwenswarm/server/B_20261126_0212_team-delete-partial-quota-release.md) | B | 团队部分删除后配额占用残留：按会话清理与实体保留 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261210_2146_team-quota-notice-ui-language](bugfix/jiuwenswarm/enterprise/config/B_20261210_2146_team-quota-notice-ui-language.md) | B | Team 配额 notice 跟随 UI 语言，不跟会话锁 | whds5279 | 无独立 D：无独立 D。沿用 preferred_language 偏好轨道与 chat.send ui_language；配额类 chat.notice 按操作者界面语拼句，不进入 resolve_turn_language_state。 |

<a id="module-jiuwenswarm-enterprise-tenant"></a>

## jiuwenswarm/enterprise/tenant

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_2207_agent-pool-aging-limits](bugfix/jiuwenswarm/enterprise/tenant/B_20261130_2207_agent-pool-aging-limits.md) | B | 企业版 AgentManager 池不会老化：补容量/TTL 可配与默认槽 pin | hjh0606 | 无独立 D：对齐 issue |

<a id="module-jiuwenswarm-extensions-app_market"></a>

## jiuwenswarm/extensions/app_market

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| [F_20261103_1106_app-market-containers-and-editing](features/app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261116_2021_local-req-method](features/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |
| [F_20261119_1039_app-hub](features/F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [B_20261103_1433_npc-session-project](bugfix/jiuwenswarm/extensions/app_market/npc-session-project.md) | B | 微缩生活岛 NPC 会话归属错误 | kdgmpw | 无独立 D：根据明确的故障修复要求落实既有项目绑定接口，无独立设计。 |
| [B_20261105_0941_app-stop-graceful-and-page-close](bugfix/jiuwenswarm/extensions/app_market/app-stop-graceful-and-page-close.md) | B | 应用市场停止强杀跳过应用清理与页面关闭无感知 | kdgmpw | 无独立 D：修复依据既有契约（app-builder SKILL.md 的"应用负责优雅退出和会话清理、市场只终止进程"与扩展 README 的运行描述），无独立 D；新增契约已固化为 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md。 |
| [B_20261105_1130_stale-page-cache-port-reuse](bugfix/jiuwenswarm/extensions/app_market/stale-page-cache-port-reuse.md) | B | 端口复用后启动新应用显示上一个应用的缓存页面 | kdgmpw | 无独立 D：依据页面容器契约（specs/jiuwenswarm/channels/desktop/S_01_app-market-browser-containers.md 与 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md）；缓存约束已补入 S_02 不变量与应用开发技能，无独立 D。 |
| [B_20261105_1459_web-url-host-403](bugfix/jiuwenswarm/extensions/app_market/web-url-host-403.md) | B | Web 应用入口 403：静态服务未放行应用专属 localhost 主机 | kdgmpw | 无独立 D：依据 S_02_app-market-stop-and-page-lifecycle 的 Web 入口与来源隔离契约；本次修复使实现重新满足既有契约，无独立 D。 |
| [B_20261119_1416_builtin-extension-discovery](bugfix/jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261124_1429_local-app-removal-and-conversion](bugfix/jiuwenswarm/extensions/app_market/B_20261124_1429_local-app-removal-and-conversion.md) | B | 应用市场本地清理和 Hub 转换的一致性 | kdgmpw | 无独立 D：本次修正应用市场登记、目录归属与转换行为，沿用 S_03 契约和现有项目接口，无独立设计。 |
| [B_20261126_2025_installed-app-icon-expiry](bugfix/jiuwenswarm/extensions/app_market/B_20261126_2025_installed-app-icon-expiry.md) | B | Hub 应用安装后的图标链接过期 | kdgmpw | 无独立 D：修复本地展示依赖临时链接的问题，沿用 S_03 的 Hub 应用包装和登记契约。 |
| [B_20261128_0955_local-app-delete-safeguards](bugfix/jiuwenswarm/extensions/app_market/B_20261128_0955_local-app-delete-safeguards.md) | B | 本地应用删除确认、目录保护与清理反馈 | kdgmpw | 无独立 D：在允许删除本地应用目录之后收紧同一删除路径的确认与保护条件，沿用 S_03 契约，无独立设计。 |
| [B_20261130_0958_app-reinstall-isolation](bugfix/jiuwenswarm/extensions/app_market/B_20261130_0958_app-reinstall-isolation.md) | B | 应用重新下载时的任务互斥和目录归属 | kdgmpw | 无独立 D：沿用 S_03 的本地转换和安装事务契约，补充 #7346 的重新下载规则。 |
| [B_20261130_1519_app-publish-version-authority](bugfix/jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| [S_01_app-session-project](specs/jiuwenswarm/extensions/app_market/app-session-project.md) | S | 应用角色会话的项目归属 | kdgmpw | — |
| [S_02_app-market-stop-and-page-lifecycle](specs/jiuwenswarm/extensions/app_market/app-market-lifecycle.md) | S | 应用停止协议与页面联动 | kdgmpw | — |
| [S_03_app-hub-distribution](specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) | S | Hub 应用分发与本地安装契约 | kdgmpw | — |

<a id="module-jiuwenswarm-extensions-runtime_management_extension"></a>

## jiuwenswarm/extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [B_20261124_1704_skills-uninstall-missing-name-400](bugfix/extensions/B_20261124_1704_skills-uninstall-missing-name-400.md) | B | 企业版 Skill 卸载缺 name/null 返回 HTTP 500 改为 400 | meizi6 | 无独立 D：无独立 D；依据现有北向 POST /skills/actions/uninstall 与南向 DELETE /skills/{name} 契约，将路径占位符缺失归类为客户端入参错误。 |
| [S_02_skill-batch-uninstall](specs/jiuwenswarm/server/runtime/skill/S_02_skill-batch-uninstall.md) | S | 技能批量卸载规约 | william9200000 | — |
| [S_03_skill-list-page](specs/jiuwenswarm/server/runtime/skill/S_03_skill-list-page.md) | S | 技能列表分页查询规约 | william9200000 | — |

<a id="module-jiuwenswarm-extensions-sdk"></a>

## jiuwenswarm/extensions/sdk

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](features/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [S_03_native-plugin-runtime](specs/jiuwenswarm/server/runtime/agent_adapter/S_03_native-plugin-runtime.md) | S | 原生插件通用运行服务与生命周期 | xinyang_bali | — |

<a id="module-jiuwenswarm-extensions-tool_revert"></a>

## jiuwenswarm/extensions/tool_revert

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_0849_revert-gateway-plugin-proxy](bugfix/jiuwenswarm/extensions/tool_revert/B_20261209_0849_revert-gateway-plugin-proxy.md) | B | 撤销的 Gateway 插件改用公共转发、不再改协议枚举、复用开关解析 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |

<a id="module-jiuwenswarm-extensions-video_duplex"></a>

## jiuwenswarm/extensions/video_duplex

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | D | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | chickeyton | — |
| [F_20261116_2021_local-req-method](features/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |
| [F_20261202_2305_vllm-omni-duplex-protocol](features/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) |
| [S_01_vllm-omni-duplex](specs/jiuwenswarm/extensions/video_duplex/S_01_vllm-omni-duplex.md) | S | vLLM-Omni 受管双工会话与工具调用契约 | chickeyton | — |

<a id="module-jiuwenswarm-extensions-video_duplex-frontend"></a>

## jiuwenswarm/extensions/video_duplex/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1130_duplex-error-coverage](features/F_20261204_1130_duplex-error-coverage.md) | F | 补齐全双工错误展示入口与诊断详情 | yzdnh123 | 无独立 D：根据本次会话确认的分域状态诊断、普通用户原因说明和默认展开技术详情要求完善。 |
| [S_01_failure_states](specs/jiuwenswarm/video_duplex/S_01_failure_states.md) | S | 全双工状态与结构化错误契约 | yzdnh123 | — |

<a id="module-jiuwenswarm-extensions_v2"></a>

## jiuwenswarm/extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261207_1540_session-state](features/F_20261207_1540_session-state.md) | F | session.state / ops.session.state 会话运行状态只读查询 | 刘瑜 | 无独立 D：用户已确认本地《会话状态查询方案.html》的 01、04、05、06、08 节并要求开发；没有独立 D 标识，不补造历史设计编号。 |
| [F_20261207_1220_webui-package-local-storage](features/F_20261207_1220_webui-package-local-storage.md) | F | 页内插件本地存储与设置项挂载 | xiaoyao42 | 无独立 D：延续 0.2.10 拆分方案 A9 和已有设置槽位规约，按 07 分块评审确认的职责实施。 |
| [B_20261126_2208_application-menu-slot-flicker](bugfix/jiuwenswarm/extensions_v2/B_20261126_2208_application-menu-slot-flicker.md) | B | 左侧导航栏 application.menu 槽位切换会话时入口闪烁 | kusanagima | 无独立 D：依据 GitCode issue |
| [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1406_system-plugin-zip-confirmation](bugfix/jiuwenswarm/extensions_v2/B_20261128_1406_system-plugin-zip-confirmation.md) | B | 上传系统插件 ZIP 时缺少多插件开启提醒 | lizhiyuan | 无独立 D：沿用插件广场已有的启用状态判断与确认弹窗，在上传入口补齐同一交互。 |
| [B_20261130_1035_command-session-context](bugfix/jiuwenswarm/server/B_20261130_1035_command-session-context.md) | B | server.run_command 未传递会话目录和模型快照 | 刘瑜 | 无独立 D：按现有会话查询和命令事件契约修复入口资料采集，无独立设计变更。 |
| [B_20261130_1423_web-composer-command-text](bugfix/jiuwenswarm/server/B_20261130_1423_web-composer-command-text.md) | B | Web 带正文的 plan 与 fork 被误判为未知命令 | 刘瑜 | 无独立 D：修复 Web 普通消息与 Worker 命令入口冲突；2026-12-02 按明确需求扩展为恢复 0.2.8 的原文与未命中回退语义，无独立设计文档。 |
| [S_22_session-state](specs/jiuwenswarm/extensions_v2/S_22_session-state.md) | S | session.state / ops.session.state 会话运行状态查询契约 | 刘瑜 | — |
| [B_20261211_1800_webui-versions-and-disabled-reload](bugfix/jiuwenswarm/extensions_v2/B_20261211_1800_webui-versions-and-disabled-reload.md) | B | WebUI 插件版本读取与禁用后的重载 | xiaoyao42 | 无独立 D：修复既有 V2 插件发布与重载行为，沿用 S_02 包管理协议，无独立设计。 |
| [B_20261211_1843_webui-single-startup-splash](bugfix/jiuwenswarm/channels/web/frontend/B_20261211_1843_webui-single-startup-splash.md) | B | WebUI 开场先于工作台配置，单次启动只选一个动画 | xiaoyao42 | 无独立 D：依据明确的网页开场时序和优先级要求修复，沿用现有清单与插件宿主，无独立设计。 |
| [F_20261208_1630_session-tag](features/F_20261208_1630_session-tag.md) | F | session.tag / ops.session.tag 当前会话标签写入与重命名 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的本地 HTML 方案实施；无独立编号 D 文档。添加、删除及用户后续追加的原子重命名共用一个带 action 的 Ops/Event，列表查询与筛选排除。 |
| [F_20261208_1630_session-tags](features/F_20261208_1630_session-tags.md) | F | session.tags / ops.session.tags 当前会话标签查询 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的会话标签 HTML 方案实施；无独立编号 D 文档。范围为当前会话标签读取、添加、删除及用户追加的原子重命名。 |
| [S_23_session-tags](specs/jiuwenswarm/extensions_v2/S_23_session-tags.md) | S | 当前会话标签 Ops 与事件规约 | 刘瑜 | — |
| [F_20261214_1744_session-metadata](features/F_20261214_1744_session-metadata.md) | F | session.metadata 事件与会话属性查询 Ops | 刘瑜 | 无独立 D：沿用会话查询链和已有关联记录，公开当前会话的基础属性与宿主版本。 |
| [S_27_session-metadata](specs/jiuwenswarm/extensions_v2/S_27_session-metadata.md) | S | 会话属性查询契约（session.metadata、id、surfaces、version） | 刘瑜 | — |

<a id="module-jiuwenswarm-extensions_v2-webui"></a>

## jiuwenswarm/extensions_v2/webui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261129_2306_host-plugin-panel-auto-open](features/F_20261129_2306_host-plugin-panel-auto-open.md) | F | 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起 | kusanagima | 无独立 D：对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。 |
| [B_20261127_1547_webui-slot-capacity](bugfix/extensions/B_20261127_1547_webui-slot-capacity.md) | B | WebUI 槽位容量与投递回滚修复 | kusanagima | 无独立 D：基于现有 WebUI 槽位和投递契约的缺陷修复，无独立设计文档。 |

<a id="module-jiuwenswarm-gateway-channel_manager-web"></a>

## jiuwenswarm/gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0025](designs/proposals/SDD-0025-trajectory-session-store-and-serving/design.md) | D | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | @alan_cheng | — |
| [B_20261127_1021_rea-offline-cancel-recovery](bugfix/jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [B_20261203_2355_rea-install-single-runner](bugfix/jiuwenswarm/gateway/channel_manager/web/B_20261203_2355_rea-install-single-runner.md) | B | 并发 REA 安装请求为同一安装任务启动两个 runner | yuanyujie1993 | 无独立 D：安装任务去重的局部并发缺陷修复，不改变任务协议与前端交互。 |

<a id="module-jiuwenswarm-instance_manager"></a>

## jiuwenswarm/instance_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261128_1746_pid-file-atomic-write](bugfix/jiuwenswarm/instance_manager/B_20261128_1746_pid-file-atomic-write.md) | B | 实例 PID 文件写入非原子与占用失败 | openjiuwen_ai | 无独立 D：局部修复以仓库既有的唯一临时文件 + os.replace 原子写约定为依据，无独立设计。 |
| [B_20261210_1144_default-instance-persisted-ports](bugfix/jiuwenswarm/instance_manager/B_20261210_1144_default-instance-persisted-ports.md) | B | default 实例状态只探基组端口不读持久化回退端口，回退启动后 --status 误报 stopped、--stop 空转 | gunner_heart | 无独立 D：按后端模块检视第一轮 IM-H1（唯一高危）执行，无新增设计文档。 |
| [B_20261225_1514_windows-stop-owned-listener-fallback](bugfix/jiuwenswarm/instance_manager/B_20261225_1514_windows-stop-owned-listener-fallback.md) | B | Windows 下 launcher 已死而子服务存活时 stop 永远失败且不清理孤儿 | gunner_beat | 无独立 D：局部缺陷修复，无独立设计；修复将 Windows 停止分支对齐到 POSIX 已有的 owned-listener 兜底语义，复用既有归属校验机制。 |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |

<a id="module-jiuwenswarm-observability"></a>

## jiuwenswarm/observability

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [SDD-0025](designs/proposals/SDD-0025-trajectory-session-store-and-serving/design.md) | D | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | @alan_cheng | — |
| [F_20261112_1120_goal-assessment-view](features/F_20261112_1120_goal-assessment-view.md) | F | Goal 评估轨迹独立展示与回放隔离 | alan_cheng | agent-core:D-20261112-1120-goal-assessment-isolation（非本仓或待定位） |
| [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261224_1147_trajectory-archive-recycle](bugfix/observability/B_20261224_1147_trajectory-archive-recycle.md) | B | 会话轨迹库 schema 归档目录无删除路径导致磁盘只增不减 | xuxiangdong1 | 无独立 D：修复 observability schema 归档生命周期缺陷，无独立 D 文档。 |
| [S_01_goal-assessment-trajectory](specs/jiuwenswarm/observability/S_01_goal-assessment-trajectory.md) | S | Goal 评估轨迹的宿主投影契约 | alan_cheng | — |

<a id="module-jiuwenswarm-office"></a>

## jiuwenswarm/office

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261208_1650_server-memory-equivalent-changes](features/F_20261208_1650_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) |

<a id="module-jiuwenswarm-office-word"></a>

## jiuwenswarm/office/word

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0036_rewording-goes-through-cards](bugfix/jiuwenswarm/office/word/B_20261202_0036_rewording-goes-through-cards.md) | B | Word 里要求把一段改得更简洁，直接改了正文而没有先给建议卡片 | zhiwen | 无独立 D：Word 人设"改动含义的修改走建议卡片"的既有规则不变，本次只把改写措辞明确归入该规则。无独立设计文档，取舍记录在本文。 |

<a id="module-jiuwenswarm-resources"></a>

## jiuwenswarm/resources

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261209_1900_browser-query-deadlines](features/F_20261209_1900_browser-query-deadlines.md) | F | 通过用户配置调整浏览器整任务时限 | ShowHsiang | 无独立 D：两仓按已确认方案直接实施，无独立设计文档。 |
| [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261207_1500_updater-config-single-source](bugfix/jiuwenswarm/common/B_20261207_1500_updater-config-single-source.md) | B | 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂） | zhuxiangju | 无独立 D：常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。 |

<a id="module-jiuwenswarm-resources-agent-workspace-plugins-agent_groups-designer"></a>

## jiuwenswarm/resources/agent/workspace/plugins/agent_groups/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1150_tool-call-timeout](features/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills"></a>

## jiuwenswarm/resources/agent/workspace/skills

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [B_20261103_1636_builtin-catalog-upgrade](bugfix/jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261104_1509_catalog-script-paths](bugfix/jiuwenswarm/resources/B_20261104_1509_catalog-script-paths.md) | B | 内置能力搬迁后的生成目录与 PPT 同步路径回归 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261127_1452_builtin-catalog-direct-naming](bugfix/jiuwenswarm/server/runtime/skill/B_20261127_1452_builtin-catalog-direct-naming.md) | B | 内置能力总目录未列出子技能名称导致点名失效 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [S_01_builtin-catalog](specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md) | S | 内置能力目录规约 | kdgmpw | — |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [B_20261103_1433_npc-session-project](bugfix/jiuwenswarm/extensions/app_market/npc-session-project.md) | B | 微缩生活岛 NPC 会话归属错误 | kdgmpw | 无独立 D：根据明确的故障修复要求落实既有项目绑定接口，无独立设计。 |
| [S_01_app-session-project](specs/jiuwenswarm/extensions/app_market/app-session-project.md) | S | 应用角色会话的项目归属 | kdgmpw | — |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-advanced-daily-report"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261119_1547_daily-report-todo-collection](bugfix/jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report/B_20261119_1547_daily-report-todo-collection.md) | B | 日报技能的待办采集始终为空 | liujiayu75 | 无独立 D：采集路径与现行存储契约不一致导致的实现缺陷；按 workspace todo.json 契约修复，无独立设计。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-workswarm-app-builder"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261105_1459_web-url-host-403](bugfix/jiuwenswarm/extensions/app_market/web-url-host-403.md) | B | Web 应用入口 403：静态服务未放行应用专属 localhost 主机 | kdgmpw | 无独立 D：依据 S_02_app-market-stop-and-page-lifecycle 的 Web 入口与来源隔离契约；本次修复使实现重新满足既有契约，无独立 D。 |

<a id="module-jiuwenswarm-resources-plugins-ttse"></a>

## jiuwenswarm/resources/plugins/ttse

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](features/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [S_02_ttse-plugin-runtime](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_ttse-plugin-runtime.md) | S | TTSE Coding 插件运行契约 | xinyang_bali | — |

<a id="module-jiuwenswarm-resources-rea"></a>

## jiuwenswarm/resources/rea

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261203_1735_macos-hopper-manual-configuration](features/F_20261203_1735_macos-hopper-manual-configuration.md) | F | macOS Hopper 改为手动下载与配置 | xiaotian077 | 无独立 D：这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [S_01_rea-macos-hopper-configuration](specs/jiuwenswarm/common/S_01_rea-macos-hopper-configuration.md) | S | macOS Hopper 手动配置规约 | xiaotian077 | — |

<a id="module-jiuwenswarm-runtime"></a>

## jiuwenswarm/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | D | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | chickeyton | — |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261123_1526_bundled-agent-memory](features/F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261130_1419_ag-ui-host-execution](features/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261208_1655_revert-session-purge](features/F_20261208_1655_revert-session-purge.md) | F | 永久删除聊天时清理撤销快照 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [F_20261205_0004_session-model-mode](features/F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [F_20261210_1701_web-project-workspace-snapshot](features/F_20261210_1701_web-project-workspace-snapshot.md) | F | Web 项目多目录与聊天目录快照 | zhongxiaotian | D-20261208-1508-multi-root-workspace（非本仓或待定位） |
| [B_20261117_0452_team-attach-subscription-inflight](bugfix/jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261120_0927_unknown-answer-source-hang](bugfix/jiuwenswarm/runtime/B_20261120_0927_unknown-answer-source-hang.md) | B | 未知 source 的 answers 请求在团队会话中排队死锁、无终止帧 | openjiuwen_ai | 无独立 D：仅收紧既有 chat.send answers 校验的适用条件，不改变交互恢复协议、source 白名单与会话 lane 语义；无独立设计。 |
| [B_20261121_1545_team-pause-teardown-admission-race](bugfix/jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261121_1817_parked-team-busy-snapshot-reseed](bugfix/jiuwenswarm/B_20261121_1817_parked-team-busy-snapshot-reseed.md) | B | 暂停后页面持续转圈：挂起团队忙闲快照读到内存名册残留 | zhanglongmin | 无独立 D：依据运行日志与逐跳代码核实定位，无独立设计文档；修复走 Core 既有公开契约，不修改 agent-core。 |
| [B_20261128_1105_npc-team-attachment-mode](bugfix/jiuwenswarm/runtime/B_20261128_1105_npc-team-attachment-mode.md) | B | 原生 NPC Team 只读订阅模式错配 | kdgmpw | 无独立 D：修复现有原生 NPC Team 的只读观察契约。 |
| [B_20261130_1225_team-worker-interruption](bugfix/jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](bugfix/jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261208_0913_7871-team-stream-cleanup](bugfix/jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_1446_team-pause-mailbox-round-fence](bugfix/jiuwenswarm/B_20261208_1446_team-pause-mailbox-round-fence.md) | B | 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内 | zhanglongmin | 无独立 D：无独立设计文档；依据运行日志时间线与代码逐跳核实定位。围栏机制来源于 B_20261121_1545_team-pause-teardown-admission-race（e4ce18dedd），本次不改变其防误杀语义，仅补全围栏快照对"回合世界"的采集口径。 |
| [B_20261214_1931_session-equipment-stateless](bugfix/runtime/B_20261214_1931_session-equipment-stateless.md) | B | 默认 MCP 配置查询产生未命名会话 | kdgmpw | 无独立 D：恢复默认配置接口已有的无状态语义。 |
| [B_20261208_1745_revert-delete-abort](bugfix/jiuwenswarm/runtime/B_20261208_1745_revert-delete-abort.md) | B | 放弃删除后恢复聊天接纳，向页面说明撤销依赖缺失 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261216_1459_plan-approval-wait](bugfix/jiuwenswarm/server/runtime/session/B_20261216_1459_plan-approval-wait.md) | B | 单 Agent 计划审批等待时持续显示处理中 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [B_20261216_1159_team-request-stream-outcome](bugfix/jiuwenswarm/server/runtime/session/B_20261216_1159_team-request-stream-outcome.md) | B | 团队业务请求交付终止性错误后误记成功 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |

<a id="module-jiuwenswarm-runtime-session"></a>

## jiuwenswarm/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261208_2115_web-background-notification](features/F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |
| [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) | D | 会话执行状态、事件缓冲与故障恢复分层设计 | douran | — |
| [F_20261207_1601_session_state_demolition](features/F_20261207_1601_session_state_demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [B_20261201_1009_approval-resume-session-input](bugfix/jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |
| [S_06_web-background-notification](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_web-background-notification.md) | S | Web 空闲后台结果接流规约 | dingchi | — |

<a id="module-jiuwenswarm-runtime-symphony"></a>

## jiuwenswarm/runtime/symphony

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1147_skillpack-candidate-storage](bugfix/jiuwenswarm/runtime/B_20261202_1147_skillpack-candidate-storage.md) | B | 修复个人版 SkillPack 候选重复落盘 | lin-xiaoyu | 无独立 D：本次根据已确认的 SkillPack 修复计划调整宿主侧候选存储与确认回放。 |
| [B_20261203_2355_symphony-snapshot-off-loop](bugfix/jiuwenswarm/runtime/B_20261203_2355_symphony-snapshot-off-loop.md) | B | 修复 SkillPack 证据快照在事件循环上哈希成员技能 | yuanyujie1993 | 无独立 D：对既有 SkillPack 经验沉淀流程的小范围修复，仅把只读的成员哈希移出事件循环，不改变契约。 |

<a id="module-jiuwenswarm-runtime-tool_calls"></a>

## jiuwenswarm/runtime/tool_calls

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_2305_vllm-omni-duplex-protocol](features/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) |
| [S_01_vllm-omni-duplex](specs/jiuwenswarm/extensions/video_duplex/S_01_vllm-omni-duplex.md) | S | vLLM-Omni 受管双工会话与工具调用契约 | chickeyton | — |

<a id="module-jiuwenswarm-server"></a>

## jiuwenswarm/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) | D | Server 内存优化设计 | kdgmpw | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261201_1515_enterprise-link-mtls](features/F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [F_20261208_1650_server-memory-equivalent-changes](features/F_20261208_1650_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) |
| [F_20261209_1122_mcp-api-v2](features/F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | 待确认 | 无独立 D：— |
| [F_20261209_1122_plugin-package-api-v2](features/F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | 待确认 | 无独立 D：— |
| [B_20261029_0927_missing-supervisor-entry](bugfix/jiuwenswarm/server/B_20261029_0927_missing-supervisor-entry.md) | B | 重启 AgentServer 时缺少 supervisor 启动函数 | xinyang_bali | 无独立 D：用户请求重启时发现当前工作区入口不完整，恢复既有 Front/Worker 启动契约。 |
| [B_20261031_1042_pr9317-review](bugfix/jiuwenswarm/server/B_20261031_1042_pr9317-review.md) | B | PR 9317 插件模式校验与 Front 遗留启动链清理 | xinyang_bali | 无独立 D：根据 openJiuwen-bot 检视意见清理现有实现，不引入新接口或架构方案，无独立 D。 |
| [B_20261116_1540_interrupt-intent-contract](bugfix/jiuwenswarm/server/B_20261116_1540_interrupt-intent-contract.md) | B | chat.interrupt 未知 intent 静默假成功：WS/HTTP 双入口统一契约校验 | ZHANGPP_ | 无独立 D：依据联调现场与 PR 检视意见定位，无独立设计文档；修复限定 intent 契约校验范围，并补回归测试。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261125_1412_personal-edition-enterprise-team-methods](bugfix/jiuwenswarm/server/B_20261125_1412_personal-edition-enterprise-team-methods.md) | B | 个人版收到企业 team 控制面方法时落入聊天分支：服务端入口补 edition 闸门 | mingo007 | 无独立 D：依据代码逐跳核实定位，无独立设计文档；修复只在服务端入口补一次 edition 判定，不改企业 handler 与协议枚举。 |
| [B_20261125_1658_unhandled-known-method-no-chat-fallback](bugfix/jiuwenswarm/server/B_20261125_1658_unhandled-known-method-no-chat-fallback.md) | B | 枚举内未接 handler 的方法落入聊天分支：runtime 两个入口补通用兜底 | mingo007 | 无独立 D：静态审计全部枚举成员的认领层，确认只有 4 个聊天入口方法允许落入 chat 执行器；兜底不维护 175 方法白名单，而是挂在两个入口的收口点上。 |
| [B_20261126_0212_team-delete-partial-quota-release](bugfix/jiuwenswarm/server/B_20261126_0212_team-delete-partial-quota-release.md) | B | 团队部分删除后配额占用残留：按会话清理与实体保留 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_1621_health-native-telemetry-exclusion](bugfix/jiuwenswarm/server/B_20261126_1621_health-native-telemetry-exclusion.md) | B | 健康探测排除 FastAPI 原生遥测 | jrr | 无独立 D：对既有健康接口的小范围修复，无独立设计文档；依据 Issue 7091 及已确认的精确路径排除方案。 |
| [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1225_team-worker-interruption](bugfix/jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261216_1459_plan-approval-wait](bugfix/jiuwenswarm/server/runtime/session/B_20261216_1459_plan-approval-wait.md) | B | 单 Agent 计划审批等待时持续显示处理中 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |

<a id="module-jiuwenswarm-server-control"></a>

## jiuwenswarm/server/control

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [B_20261112_1716_affinity-status-read](bugfix/jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| [B_20261112_2025_permission-profile-refresh](bugfix/jiuwenswarm/server/B_20261112_2025_permission-profile-refresh.md) | B | 刷新后智能审批档位错误回显为默认权限 | nypdmax | 无独立 D：补齐既有 config.get/config.set 权限档位回显契约，无独立设计；审批决策与持久化格式不变。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](bugfix/jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-server-control-store"></a>

## jiuwenswarm/server/control/store

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261125_0115_cron-pin-sidebar-blackhole](bugfix/jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |

<a id="module-jiuwenswarm-server-front"></a>

## jiuwenswarm/server/front

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) | D | 会话执行状态、事件缓冲与故障恢复分层设计 | douran | — |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261207_1601_session_state_demolition](features/F_20261207_1601_session_state_demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |

<a id="module-jiuwenswarm-server-handlers"></a>

## jiuwenswarm/server/handlers

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|

<a id="module-jiuwenswarm-server-ipc"></a>

## jiuwenswarm/server/ipc

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261110_1042_issue6191-ipc-recovery](bugfix/jiuwenswarm/server/ipc/B_20261110_1042_issue6191-ipc-recovery.md) | B | IPC 突发积压与降级就绪重连导致 Runtime 失败 | 刘瑜 | 无独立 D：对现有有界 IPC 和 Runtime 恢复状态机的小范围修复，无独立设计。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](bugfix/jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261204_1057_control-thread-isolation](bugfix/jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](bugfix/jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [B_20261214_1425_session-burst-backpressure](bugfix/jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |
| [S_01_control-thread-isolation](specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md) | S | IPC 控制流线程隔离与业务接收容量 | 刘瑜 | — |
| [S_02_stream-completion-retention](specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md) | S | 驻留 Worker 流完成确认与恢复记录回收 | 刘瑜 | — |

<a id="module-jiuwenswarm-server-jiuwenmate"></a>

## jiuwenswarm/server/jiuwenmate

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](features/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261202_1429_private-web-reasoning-and-tool-activity](features/F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |
| [S_01_feishu-trigger-images](specs/jiuwenswarm/server/jiuwenmate/S_01_feishu-trigger-images.md) | S | HyperAgent 飞书触发图片输入 | huanghongyun | — |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |

<a id="module-jiuwenswarm-server-management"></a>

## jiuwenswarm/server/management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |

<a id="module-jiuwenswarm-server-personal_context"></a>

## jiuwenswarm/server/personal_context

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1943_personal-context-failure-detail](bugfix/jiuwenswarm/server/B_20261124_1943_personal-context-failure-detail.md) | B | 个人知识空间采集失败只显示「采集失败」，无法定位失败阶段与失败文件 | openjiuwen_ai | 无独立 D：只修采集失败诊断信息的透出与展示，不改变采集调度、存储契约和授权流程；无独立设计。 |

<a id="module-jiuwenswarm-server-runtime"></a>

## jiuwenswarm/server/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](features/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261130_1549_tool-undo-drawer](features/F_20261130_1549_tool-undo-drawer.md) | F | 工具撤销清单的摘要与命令详情 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261204_1150_tool-call-timeout](features/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| [F_20261209_1122_plugin-package-api-v2](features/F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | 待确认 | 无独立 D：— |
| [F_20261208_1655_revert-session-purge](features/F_20261208_1655_revert-session-purge.md) | F | 永久删除聊天时清理撤销快照 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261110_1849_group-lock-cancellation](bugfix/jiuwenswarm/server/runtime/B_20261110_1849_group-lock-cancellation.md) | B | 群任务取消期间等待文件锁清理完成 | ShowHsiang | 无独立 D：修复现有群锁的取消清理契约，不新增管理器或调整任务并发策略。 |
| [B_20261116_1701_my-plugin-installed-only](bugfix/jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261128_1329_group-reinstall-team-memory](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261128_1329_group-reinstall-team-memory.md) | B | 专家团重装后恢复团队记忆访问 | zhengpeng | 无独立 D：沿用稳定团队身份和显式成员管理契约。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](bugfix/jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](bugfix/jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261203_2358_expert-batch-metadata-off-loop](bugfix/jiuwenswarm/server/runtime/B_20261203_2358_expert-batch-metadata-off-loop.md) | B | 批量邀请专家团的会话元数据读写移出事件循环 | yuanyujie1993 | 无独立 D：只把 expert_team_batch.py 中已有的同步会话元数据读写移到工作线程（读用 asyncio.to_thread，写在取消时等待完成），不改 team_helpers、锁、协议与读写顺序。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261202_2318_agent-template-import-package-id](bugfix/jiuwenswarm/server/runtime/B_20261202_2318_agent-template-import-package-id.md) | B | 专家导出后导入把显示名当包 ID 导致非法名导入失败且标识漂移 | CharlesWang2030 | 无独立 D：本次为专家包身份解析缺陷修复，沿用既有 agent_template 包规范，无独立设计文档 |
| [B_20261210_2036_portal-local-operator-session](bugfix/jiuwenswarm/server/runtime/B_20261210_2036_portal-local-operator-session.md) | B | 个人版 Local Portal 未签发本机 Operator 会话 | xwh | 无独立 D：修复个人版 Local 连接未按现有 Portal 契约签发本机 Operator 会话的局部缺陷。 |
| [B_20261208_1745_revert-delete-abort](bugfix/jiuwenswarm/runtime/B_20261208_1745_revert-delete-abort.md) | B | 放弃删除后恢复聊天接纳，向页面说明撤销依赖缺失 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_0831_revert-lock-cron-code-mode](bugfix/jiuwenswarm/server/runtime/B_20261209_0831_revert-lock-cron-code-mode.md) | B | 工具撤销的工作区锁随轮次释放，定时任务不记录，code 模式接入 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_0843_revert-panel-and-request-errors](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_0843_revert-panel-and-request-errors.md) | B | 撤销面板的取消与入口、标点和原因的语言、请求错误码 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_0947_revert-action-text-in-page-language](bugfix/jiuwenswarm/server/runtime/B_20261209_0947_revert-action-text-in-page-language.md) | B | 中文页面的撤销单和结果里动作说明、结果消息仍是英文 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261209_1031_revert-reason-list](bugfix/jiuwenswarm/server/runtime/B_20261209_1031_revert-reason-list.md) | B | 中文页面里含分号的撤销原因仍显示英文 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| [B_20261215_1436_agent-group-connector-install](bugfix/jiuwenswarm/server/runtime/B_20261215_1436_agent-group-connector-install.md) | B | 专家团成员缺少连接器时导入仍显示已安装 | weichenhao | 无独立 D：依据 GitCode 8164 号工单修复既有导入与安装流程。 |
| [S_01_plugin-marketplace](specs/jiuwenswarm/server/runtime/S_01_plugin-marketplace.md) | S | 插件市场列表归属与操作契约 | lizhiyuan | — |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |
| [S_05_agent-group-connector-install](specs/jiuwenswarm/server/runtime/S_05_agent-group-connector-install.md) | S | 专家团导入与连接器安装校验规约 | weichenhao | — |

<a id="module-jiuwenswarm-server-runtime-agent_adapter"></a>

## jiuwenswarm/server/runtime/agent_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F-20261107-1700-coding-document-memory](features/F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F-20261118-1150-team-document-memory](features/F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261027_1843_ttse-plugin-rail](features/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [F_20261027_2015_bilingual-progressive-tool-discovery](features/jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261029_1757_mcp-app-agent-stack-refresh](features/F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261123_1526_bundled-agent-memory](features/F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261130_1419_ag-ui-host-execution](features/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261201_1200_todo-write-consumer-migration](features/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261202_1533_managed-chat-chrome](features/F_20261202_1533_managed-chat-chrome.md) | F | 外部 Chrome 按单 Agent 会话并行 | ShowHsiang | 无独立 D：用户明确选择每个会话独立进程和登录态，复用已有 SDK 实例机制，无独立设计文档。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261204_1022_session-hitt-toggle](features/F_20261204_1022_session-hitt-toggle.md) | F | 会话级人类成员（HITT）开关 | alan_cheng | 无独立 D：照搬会话级调度模式 / 启动即建队开关的既有链路，只多一个布尔字段，无独立设计文档。 |
| [F_20261205_1755_session-leader-harness](features/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [F_20261208_2115_web-background-notification](features/F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |
| [F_20261209_1122_plugin-package-api-v2](features/F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | 待确认 | 无独立 D：— |
| [F_20261209_1537_design-dead-code-cleanup](features/F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |
| [F_20261210_1050_deferred_tool_catalog_prefix](features/F_20261210_1050_deferred_tool_catalog_prefix.md) | F | 默认渐进式工具目录前置与短描述 | yanzhijun | 无独立 D：用户明确指定仅调整默认延迟工具的首份逐项目录，未独立建 D。 |
| [F_20261210_1702_request-time-runtime-attachment](features/F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |
| [F_20261207_1540_session-state](features/F_20261207_1540_session-state.md) | F | session.state / ops.session.state 会话运行状态只读查询 | 刘瑜 | 无独立 D：用户已确认本地《会话状态查询方案.html》的 01、04、05、06、08 节并要求开发；没有独立 D 标识，不补造历史设计编号。 |
| [B_20261031_0946_ttse-codecheck-boundaries](bugfix/jiuwenswarm/B_20261031_0946_ttse-codecheck-boundaries.md) | B | TTSE 相关 CodeCheck 受保护访问与关闭条件复杂度修复 | xinyang_bali | 无独立 D：按用户提供的 20 项 CodeCheck 清单修复实现边界，沿用当前 TTSE 通用运行契约，无独立 D。 |
| [B_20261031_1042_pr9317-review](bugfix/jiuwenswarm/server/B_20261031_1042_pr9317-review.md) | B | PR 9317 插件模式校验与 Front 遗留启动链清理 | xinyang_bali | 无独立 D：根据 openJiuwen-bot 检视意见清理现有实现，不引入新接口或架构方案，无独立 D。 |
| [B_20261031_1053_atomgit-review](bugfix/jiuwenswarm/server/B_20261031_1053_atomgit-review.md) | B | PR 9317 AtomGit 取消、补丁兼容与注销恢复修复 | xinyang_bali | 无独立 D：根据机器人检视修复现有资源生命周期和可选补丁边界，不引入独立方案。 |
| [B_20261106_1132_organization-round-cleanup](bugfix/jiuwenswarm/agents/swarm/B_20261106_1132_organization-round-cleanup.md) | B | 组织回合澄清等待、失败尝试与初次建卡取消的收尾修复 | “ZhangRan-Zora | 无独立 D：按 PR 9636 三条检视意见修复既有组织生命周期边界，无独立设计。 |
| [B_20261117_0452_team-attach-subscription-inflight](bugfix/jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261119_2249_deep-adapter-sync-build](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261119_2249_deep-adapter-sync-build.md) | B | DeepAdapter 冷启动同步构建阻塞事件循环 | yangzequ | 无独立 D：本次是对现有 DeepAdapter 创建链路的局部阻塞修复，无独立设计文档。 |
| [B_20261121_1545_team-pause-teardown-admission-race](bugfix/jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261124_1214_skill-index-refresh-event-loop-block](bugfix/jiuwenswarm/server/runtime/skill/B_20261124_1214_skill-index-refresh-event-loop-block.md) | B | Skill 安装与索引刷新同步 rglob 扫描阻塞 Worker 事件循环 | Xiangju Zhu | 无独立 D：针对异步事件循环被同步磁盘扫描阻塞的运行时缺陷修复，不改变外部 RPC 协议与 agent-data.json 产物格式，无独立前置设计文档。 |
| [B_20261124_1717_main-agent-template-trace](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261124_1717_main-agent-template-trace.md) | B | 企业版 Work、Code 的主 Agent Trace 显示默认名 | 垚垚 | 无独立 D：本次修复企业版 Work、Code 主 Agent 的 Trace 展示名，沿用现有会话配置与观测接口，无独立设计文档。 |
| [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261126_1052_team-memory-rail-race](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261126_1052_team-memory-rail-race.md) | B | Team 订阅与用户请求并发卸载记忆 Rail | Wang Tao | 无独立 D：按已确认的最小修复方案恢复被动订阅和记忆生命周期契约，无独立新设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261127_1143_chat-reply-loss](bugfix/jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1245_minimal-workspace-binding](bugfix/jiuwenswarm/B_20261128_1245_minimal-workspace-binding.md) | B | minimal 首次请求的工作目录绑定与实际输入不一致 | MengHan18 | 无独立 D：修正 minimal 首次目录绑定实现；不改变运行后禁止切换会话根目录的契约，不恢复旧 E2A 导入入口，无独立设计。 |
| [B_20261130_1527_manual-compact-tool-schema](bugfix/jiuwenswarm/server/B_20261130_1527_manual-compact-tool-schema.md) | B | 手动压缩兼容无参数定义的智能体卡片 | l_x_d | 无独立 D：延续现有的手动压缩与用量查询契约，修正工具定义的统计转换。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261130_2154_goal-stream-terminal-busy](bugfix/jiuwenswarm/B_20261130_2154_goal-stream-terminal-busy.md) | B | Web 单 Agent Goal 已完成但输入区仍显示执行中 | lizhiyuan | 无独立 D：本次为既有 Web Goal 流状态机的竞态修复，沿用 goal.updated、chat.processing_status、request_id 与 metadata settle barrier 的现有契约，无独立设计文档。 |
| [B_20261201_1009_approval-resume-session-input](bugfix/jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |
| [B_20261201_1432_existing-session-login-model-switch](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261201_1432_existing-session-login-model-switch.md) | B | 已有单 Agent 会话切换登录模型时清除旧模型选择 | XinchenZzz | 无独立 D：恢复单 Agent 会话已有选模契约，沿用请求级鉴权和会话元数据写入机制。 |
| [B_20261201_2001_code-capability-search](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261201_2001_code-capability-search.md) | B | Code 会话能力检索的恢复与热重载 | lin-xiaoyu | 无独立 D：依据对话中确认的修复方案与现有 Symphony 会话冻结约定，无独立设计文档。 |
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261203_0854_team-reply-history](bugfix/jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261203_2259_resolve-selection-live-config](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261203_2259_resolve-selection-live-config.md) | B | 个人版 resolve_selection 恢复按实时配置解析模型 | yuanyujie1993 | 无独立 D：恢复 `_resolve_stable_model` 已有的“编辑无需重启即生效”契约，企业版模板 catalog 行为不变，无独立设计。 |
| [B_20261209_1046_background-output-phase](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261208_0913_7871-team-stream-cleanup](bugfix/jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_2127_enterprise-team-model-selection](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261208_2127_enterprise-team-model-selection.md) | B | 企业版 Team 模型选择被本地目录 restore 成幽灵模型 | zmingh | 无独立 D：无独立 D；修复分两半：网关侧见 agent-gateway 仓 B_20261208_2134（企业模型目录，前端拿到正确模板 UUID）；本仓承担服务端选择透传主体修复。 |
| [B_20261209_2119_response-language-auto-single-entry](bugfix/jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| [B_20261210_1554_ag-ui-synthetic-final](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261210_1554_ag-ui-synthetic-final.md) | B | AG-UI 客户端工具等待时的文本收尾冲突 | yukuanj | 无独立 D：局部修复，沿用宿主通过 execution.status 确认执行结果的契约。 |
| [B_20261210_1112_config-string-boolean-boundaries](bugfix/jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| [B_20261210_2146_team-quota-notice-ui-language](bugfix/jiuwenswarm/enterprise/config/B_20261210_2146_team-quota-notice-ui-language.md) | B | Team 配额 notice 跟随 UI 语言，不跟会话锁 | whds5279 | 无独立 D：无独立 D。沿用 preferred_language 偏好轨道与 chat.send ui_language；配额类 chat.notice 按操作者界面语拼句，不进入 resolve_turn_language_state。 |
| [B_20261211_1518_auto-follows-instruction-span](bugfix/jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |
| [S_01_app-agent-interaction](specs/mcpApps/S_01_app-agent-interaction.md) | S | MCP App 到 Agent 交互规约 | LI Jinyang | — |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| [S_01_tool-discovery-language](specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md) | S | 渐进式工具发现语言与原始执行契约 | MengHan18 | — |
| [B_20261216_1159_team-request-stream-outcome](bugfix/jiuwenswarm/server/runtime/session/B_20261216_1159_team-request-stream-outcome.md) | B | 团队业务请求交付终止性错误后误记成功 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |
| [S_03_native-plugin-runtime](specs/jiuwenswarm/server/runtime/agent_adapter/S_03_native-plugin-runtime.md) | S | 原生插件通用运行服务与生命周期 | xinyang_bali | — |
| [S_04_coding-document-memory](specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md) | S | Coding 文档记忆接入契约 | Wang Tao | — |
| [S_05_managed-chat-browser](specs/jiuwenswarm/server/runtime/agent_adapter/S_05_managed-chat-browser.md) | S | 单 Agent 会话的托管 Chrome | ShowHsiang | — |
| [S_06_web-background-notification](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_web-background-notification.md) | S | Web 空闲后台结果接流规约 | dingchi | — |
| [S_06_tool-call-timeouts](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md) | S | 单工具与子任务超时配置 | lizhiyuan | — |
| [S_22_session-state](specs/jiuwenswarm/extensions_v2/S_22_session-state.md) | S | session.state / ops.session.state 会话运行状态查询契约 | 刘瑜 | — |

<a id="module-jiuwenswarm-server-runtime-assets"></a>

## jiuwenswarm/server/runtime/assets

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261129_1726_builtin-skill-duplicate-install](bugfix/jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261209_1453_enterprise_export_download_routing_triple](bugfix/jiuwenswarm/common/B_20261209_1453_enterprise_export_download_routing_triple.md) | B | 企业版资产导出签发 verified 下载并补齐路由三元组 | whds5279 | 无独立 D：与 agent-gateway B_20261209_1436_enterprise_export_download 配套。企业导出避开 AgentOS 路径根，并把 group/bot/user 写入短效 URL。 |

<a id="module-jiuwenswarm-server-runtime-commands"></a>

## jiuwenswarm/server/runtime/commands

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1035_command-session-context](bugfix/jiuwenswarm/server/B_20261130_1035_command-session-context.md) | B | server.run_command 未传递会话目录和模型快照 | 刘瑜 | 无独立 D：按现有会话查询和命令事件契约修复入口资料采集，无独立设计变更。 |
| [B_20261130_1423_web-composer-command-text](bugfix/jiuwenswarm/server/B_20261130_1423_web-composer-command-text.md) | B | Web 带正文的 plan 与 fork 被误判为未知命令 | 刘瑜 | 无独立 D：修复 Web 普通消息与 Worker 命令入口冲突；2026-12-02 按明确需求扩展为恢复 0.2.8 的原文与未命中回退语义，无独立设计文档。 |

<a id="module-jiuwenswarm-server-runtime-design"></a>

## jiuwenswarm/server/runtime/design

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1537_design-dead-code-cleanup](features/F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |
| [B_20261202_1755_canvas-runtime-push](bugfix/jiuwenswarm/server/runtime/design/B_20261202_1755_canvas-runtime-push.md) | B | 建图成功后画布没有收到图和执行进度 | Huang, Zeyu | 无独立 D：沿用 Worker 已安装的运行时推送接口和既有画布事件协议。 |

<a id="module-jiuwenswarm-server-runtime-designer"></a>

## jiuwenswarm/server/runtime/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1537_design-dead-code-cleanup](features/F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |
| [B_20261130_1156_design-mode-user-reference](bugfix/jiuwenswarm/server/runtime/B_20261130_1156_design-mode-user-reference.md) | B | 设计模式下的用户参考图问题记录 | Huang, Zeyu | 无独立 D：按接手讨论沿用统一工作流，修复新建项目的参考图绑定、无人镜头、首帧及拒图错误处理。 |
| [B_20261202_1753_plan-validation-retry](bugfix/jiuwenswarm/server/runtime/designer/B_20261202_1753_plan-validation-retry.md) | B | 建图最终校验遇到残缺 JSON 后直接结束 | Huang, Zeyu | 无独立 D：沿用建图校验与模型调用的既有契约。 |
| [B_20261210_1507_compose-audio-edges](bugfix/jiuwenswarm/server/runtime/designer/B_20261210_1507_compose-audio-edges.md) | B | 修复断开音乐连线后成片仍混入 BGM | 一个不留意 | 无独立 D：用户明确要求以当前连边作为所有音乐来源参与成片的唯一拓扑依据，直接修复 Issue 8081，无独立设计。 |
| [S_01_compose-audio-edges](specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md) | S | 成片音频输入的连边契约 | 一个不留意 | — |
| [S_03_design-mode-reference-binding](specs/jiuwenswarm/server/runtime/S_03_design-mode-reference-binding.md) | S | 设计模式下的参考图绑定 | Huang, Zeyu | — |

<a id="module-jiuwenswarm-server-runtime-gateway_adapter"></a>

## jiuwenswarm/server/runtime/gateway_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |

<a id="module-jiuwenswarm-server-runtime-marketplace"></a>

## jiuwenswarm/server/runtime/marketplace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1039_app-hub](features/F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [B_20261116_2059_hub-package-root](bugfix/jiuwenswarm/server/runtime/B_20261116_2059_hub-package-root.md) | B | Hub 安装把包内子资产 manifest 误判为多个包根 | openjiuwen_ai | 无独立 D：仅修正包根识别的深度判定，不改变 Hub 包格式、安装状态机与 marketplace 契约；无独立设计。 |
| [B_20261130_1519_app-publish-version-authority](bugfix/jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| [B_20261201_1050_hub-install-state-lock](bugfix/jiuwenswarm/server/runtime/marketplace/B_20261201_1050_hub-install-state-lock.md) | B | Hub 安装账本读-改-写缺乏跨进程锁导致安装记录丢失 | openjiuwen_ai | 无独立 D：复用同目录 extension_install_state 已有的事务与 portalocker 锁实现，属缺陷修复，无独立设计文档。 |
| [B_20261223_1439_workspace-secrets](bugfix/jiuwenswarm/server/runtime/B_20261223_1439_workspace-secrets.md) | B | 修复市场发布密钥明文存储与 MCP 凭据弱密钥问题 | kdgmpw | 无独立 D：用户确认方案 A，参照 GitCode PR 13020、13021，未单独立项设计。 |
| [S_03_app-hub-distribution](specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) | S | Hub 应用分发与本地安装契约 | kdgmpw | — |
| [S_04_workspace-secrets](specs/jiuwenswarm/server/runtime/S_04_workspace-secrets.md) | S | 发布密钥与 MCP 凭据存储契约 | kdgmpw | — |

<a id="module-jiuwenswarm-server-runtime-mcp"></a>

## jiuwenswarm/server/runtime/mcp

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261223_1439_workspace-secrets](bugfix/jiuwenswarm/server/runtime/B_20261223_1439_workspace-secrets.md) | B | 修复市场发布密钥明文存储与 MCP 凭据弱密钥问题 | kdgmpw | 无独立 D：用户确认方案 A，参照 GitCode PR 13020、13021，未单独立项设计。 |
| [S_04_workspace-secrets](specs/jiuwenswarm/server/runtime/S_04_workspace-secrets.md) | S | 发布密钥与 MCP 凭据存储契约 | kdgmpw | — |

<a id="module-jiuwenswarm-server-runtime-mcp"></a>

## jiuwenswarm/server/runtime/mcp

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261209_1122_mcp-api-v2](features/F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | 待确认 | 无独立 D：— |

<a id="module-jiuwenswarm-server-runtime-session"></a>

## jiuwenswarm/server/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261130_1419_ag-ui-host-execution](features/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261205_0004_session-model-mode](features/F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261208_1650_server-memory-equivalent-changes](features/F_20261208_1650_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) |
| [F_20261209_0920_committed-history-memory](features/F_20261209_0920_committed-history-memory.md) | F | 已提交会话历史的读取峰值优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) |
| [F_20261210_1701_web-project-workspace-snapshot](features/F_20261210_1701_web-project-workspace-snapshot.md) | F | Web 项目多目录与聊天目录快照 | zhongxiaotian | D-20261208-1508-multi-root-workspace（非本仓或待定位） |
| [F_20261207_1540_session-state](features/F_20261207_1540_session-state.md) | F | session.state / ops.session.state 会话运行状态只读查询 | 刘瑜 | 无独立 D：用户已确认本地《会话状态查询方案.html》的 01、04、05、06、08 节并要求开发；没有独立 D 标识，不补造历史设计编号。 |
| [B_20261125_0115_cron-pin-sidebar-blackhole](bugfix/jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |
| [B_20261126_0954_native-npc-team-first-turn](bugfix/jiuwenswarm/server/runtime/session/B_20261126_0954_native-npc-team-first-turn.md) | B | 原生 NPC 队伍首轮发言失败 | kdgmpw | 无独立 D：修复现有原生 NPC Team 装配契约。 |
| [B_20261126_1308_session-metadata-corrupted-marker](bugfix/jiuwenswarm/server/runtime/session/B_20261126_1308_session-metadata-corrupted-marker.md) | B | 损坏 metadata.json 的会话在列表中伪装成合法旧会话，团队身份字段静默丢失 | zhangpu | 无独立 D：防御性呈现契约修复，复用 _read_metadata 既有读路径补显式失败状态并在合成层打标、投影层透传，无独立设计文档。 |
| [B_20261126_1628_upload-doc-block-auto-title](bugfix/jiuwenswarm/B_20261126_1628_upload-doc-block-auto-title.md) | B | 会话自动标题被【上传文档】协议块污染 | whds5279 | 无独立 D：修复既有标题生成与上传协议块注入的跨层契约冲突，不引入新方案。 |
| [B_20261127_1143_chat-reply-loss](bugfix/jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261130_1415_windows-project-dir-alias](bugfix/jiuwenswarm/server/runtime/session/B_20261130_1415_windows-project-dir-alias.md) | B | Windows 项目目录尾点/尾空格别名绕过创建查重 | taozhenyu | 无独立 D：对现有项目目录唯一性契约的小范围实现修复，无独立设计文档。 |
| [B_20261130_1510_context-snapshot-lock](bugfix/jiuwenswarm/server/runtime/session/B_20261130_1510_context-snapshot-lock.md) | B | 上下文快照慢刷盘占用会话锁，导致原生消息落盘超时 | 刘瑜 | 无独立 D：修正现有持久化锁的范围，保留快照格式、原生 checkpoint 提交权威及生命周期围栏，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261201_1550_cross-session-reply](bugfix/jiuwenswarm/server/runtime/session/B_20261201_1550_cross-session-reply.md) | B | 跨会话消息的结果只靠目标模型自觉回传，发送方等不到下文 | zhiwen | 无独立 D：在跨会话消息既有设计（单向投递、目标需要回信时自行调用发送工具）之上，新增由平台保证的可选回传；无独立设计文档，取舍记录在本文。 |
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_0036_closed-document-rejects-messages](bugfix/jiuwenswarm/server/runtime/session/B_20261202_0036_closed-document-rejects-messages.md) | B | 文档关闭后，另一个文档仍能给它的对话发任务 | zhiwen | 无独立 D：会话间消息的既有校验链不变，在发送入口和执行前各加一项文档是否打开的检查。无独立设计文档，取舍记录在本文。 |
| [B_20261202_1702_macos-git-availability](bugfix/jiuwenswarm/server/runtime/session/B_20261202_1702_macos-git-availability.md) | B | 修复 macOS 项目 Git 不可用时的分支名误报 | kdgmpw | 无独立 D：修复现有项目 Git 接口的错误归类，沿用项目与会话管理文档定义的 Git 状态。 |
| [B_20261203_0854_team-reply-history](bugfix/jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261208_1431_session-list-prewarm](bugfix/jiuwenswarm/server/runtime/session/B_20261208_1431_session-list-prewarm.md) | B | 预热标记目录进入会话列表 | kdgmpw | 无独立 D：恢复现有会话 ID 契约的小范围修复。 |
| [B_20261214_1425_session-burst-backpressure](bugfix/jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| [B_20261208_1431_session-list-prewarm](bugfix/jiuwenswarm/server/runtime/session/B_20261208_1431_session-list-prewarm.md) | B | 预热标记目录进入会话列表 | kdgmpw | 无独立 D：恢复现有会话 ID 契约的小范围修复。 |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_22_session-state](specs/jiuwenswarm/extensions_v2/S_22_session-state.md) | S | session.state / ops.session.state 会话运行状态查询契约 | 刘瑜 | — |
| [F_20261208_1630_session-tag](features/F_20261208_1630_session-tag.md) | F | session.tag / ops.session.tag 当前会话标签写入与重命名 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的本地 HTML 方案实施；无独立编号 D 文档。添加、删除及用户后续追加的原子重命名共用一个带 action 的 Ops/Event，列表查询与筛选排除。 |
| [F_20261208_1630_session-tags](features/F_20261208_1630_session-tags.md) | F | session.tags / ops.session.tags 当前会话标签查询 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的会话标签 HTML 方案实施；无独立编号 D 文档。范围为当前会话标签读取、添加、删除及用户追加的原子重命名。 |
| [S_23_session-tags](specs/jiuwenswarm/extensions_v2/S_23_session-tags.md) | S | 当前会话标签 Ops 与事件规约 | 刘瑜 | — |
| [F_20261214_1744_session-metadata](features/F_20261214_1744_session-metadata.md) | F | session.metadata 事件与会话属性查询 Ops | 刘瑜 | 无独立 D：沿用会话查询链和已有关联记录，公开当前会话的基础属性与宿主版本。 |
| [S_27_session-metadata](specs/jiuwenswarm/extensions_v2/S_27_session-metadata.md) | S | 会话属性查询契约（session.metadata、id、surfaces、version） | 刘瑜 | — |

<a id="module-jiuwenswarm-server-runtime-skill"></a>

## jiuwenswarm/server/runtime/skill

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [B_20261103_0936_skill-action-param-type-validation](bugfix/jiuwenswarm/server/runtime/skill/B_20261103_0936_skill-action-param-type-validation.md) | B | 技能安装/更新/卸载入口参数类型校验缺失修复 | openjiuwen_ai | 无独立 D：三个入口的参数契约（string 标识、boolean force）已由前端 webHttpClient 与 EnterpriseSkillSourcePanel 既有调用形态声明，本次为入口 类型校验层缺失的补接，无独立设计。 |
| [B_20261103_1636_builtin-catalog-upgrade](bugfix/jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261116_1412_skill-import-validation-and-list](bugfix/jiuwenswarm/server/runtime/skill/B_20261116_1412_skill-import-validation-and-list.md) | B | 技能导入元数据与 ZIP 路径安全校验修复 | zhangzhongteng | 无独立 D：用户确认统一个人版技能导入和市场安装的元数据校验，并修复 ZIP 原始文件名及路径检查；无独立设计。 |
| [B_20261117_1019_skill-upload-temp-leak](bugfix/jiuwenswarm/server/runtime/skill/B_20261117_1019_skill-upload-temp-leak.md) | B | 技能导入的两阶段上传临时目录永久残留 | mengliang0116 | 无独立 D：两阶段上传缺少文件生命周期归属，属实现缺陷的小范围修复，不引入新的架构设计；接口与生命周期契约记录在本文。 |
| [B_20261124_1214_skill-index-refresh-event-loop-block](bugfix/jiuwenswarm/server/runtime/skill/B_20261124_1214_skill-index-refresh-event-loop-block.md) | B | Skill 安装与索引刷新同步 rglob 扫描阻塞 Worker 事件循环 | Xiangju Zhu | 无独立 D：针对异步事件循环被同步磁盘扫描阻塞的运行时缺陷修复，不改变外部 RPC 协议与 agent-data.json 产物格式，无独立前置设计文档。 |
| [B_20261126_1750_source-skill-display-name-ledger](bugfix/jiuwenswarm/server/runtime/skill/B_20261126_1750_source-skill-display-name-ledger.md) | B | 企业源技能广场改名后账本 display_name 冻结及前后端展示优先级不一致 | meizi6 | 无独立 D：线上缺陷（Issue |
| [B_20261129_1726_builtin-skill-duplicate-install](bugfix/jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261201_1448_skill-uninstall-remove-failure](bugfix/jiuwenswarm/server/runtime/skill/B_20261201_1448_skill-uninstall-remove-failure.md) | B | 技能卸载删除目录失败仍返回成功 | liujiayu75 | 无独立 D：无独立 D；在既有 skills.uninstall 返回契约内补齐删除失败语义，不改变成功路径。 |
| [B_20261201_1627_skill-description-scalar-coercion](bugfix/jiuwenswarm/server/B_20261201_1627_skill-description-scalar-coercion.md) | B | 技能 description 为 YAML 对象时前端渲染崩溃 | gunner_beat | 无独立 D：对 SKILL.md frontmatter 解析契约的坏数据防御补齐，无跨模块契约变化，无独立设计。 |
| [B_20261207_1111_batch-shared-origin](bugfix/jiuwenswarm/server/runtime/skill/B_20261207_1111_batch-shared-origin.md) | B | 批量卸载把共享 local 来源当成唯一身份 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [B_20261207_1715_teamskills-force-remove-failure](bugfix/jiuwenswarm/server/runtime/skill/B_20261207_1715_teamskills-force-remove-failure.md) | B | Team Skills Hub force 初始化删除失败仍返回成功 | liujiayu75 | 无独立 D：无独立 D；在既有 Team Skills Hub init 返回契约内补齐删除失败语义，不改变成功路径。 |
| [B_20261224_1416_skill-delivery-metadata](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261224_1416_skill-delivery-metadata.md) | B | 技能包交付前缺少 SKILL.md 元数据校验 | zhangmeiliang | 无独立 D：交付前复用既有导入元数据校验，沿用文件卡片和下载令牌协议。 |
| [S_01_builtin-catalog](specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md) | S | 内置能力目录规约 | kdgmpw | — |
| [S_02_skill-batch-uninstall](specs/jiuwenswarm/server/runtime/skill/S_02_skill-batch-uninstall.md) | S | 技能批量卸载规约 | william9200000 | — |
| [S_03_skill-list-page](specs/jiuwenswarm/server/runtime/skill/S_03_skill-list-page.md) | S | 技能列表分页查询规约 | william9200000 | — |

<a id="module-jiuwenswarm-server-supervisor"></a>

## jiuwenswarm/server/supervisor

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) | D | 会话执行状态、事件缓冲与故障恢复分层设计 | douran | — |
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261207_1601_session_state_demolition](features/F_20261207_1601_session_state_demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [B_20261107_1505_6226-forwarding-replay](bugfix/jiuwenswarm/server/supervisor/B_20261107_1505_6226-forwarding-replay.md) | B | 历史回放触发转发队列溢出及前端计时不收尾 | kdgmpw | 无独立 D：对现有有界转发及前端终态处理的小范围修复，无独立设计。 |
| [B_20261110_1042_issue6191-ipc-recovery](bugfix/jiuwenswarm/server/ipc/B_20261110_1042_issue6191-ipc-recovery.md) | B | IPC 突发积压与降级就绪重连导致 Runtime 失败 | 刘瑜 | 无独立 D：对现有有界 IPC 和 Runtime 恢复状态机的小范围修复，无独立设计。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](bugfix/jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261204_1054_worker-fingerprint-retirement-restart](bugfix/jiuwenswarm/server/supervisor/B_20261204_1054_worker-fingerprint-retirement-restart.md) | B | Worker 指纹变化后退役完成仍阻断重启 | 刘瑜 | 无独立 D：修复现有常驻 Worker 替换路径，不改变进程归属验证、IPC 协议或最终关闭的成功标准，无独立设计。 |
| [B_20261204_1057_control-thread-isolation](bugfix/jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](bugfix/jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [B_20261204_2243_worker-lease-release-race](bugfix/jiuwenswarm/server/supervisor/B_20261204_2243_worker-lease-release-race.md) | B | 强制结束 Worker 后立即检查生命周期租约导致替换偶发失败 | zzhang-fr | 无独立 D：只把退役后的租约检查从单次尝试改为在原有截止时间内轮询，不改变进程归属验证、IPC 协议或关闭成功标准，无独立设计。 |
| [B_20261214_1425_session-burst-backpressure](bugfix/jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |
| [S_01_control-thread-isolation](specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md) | S | IPC 控制流线程隔离与业务接收容量 | 刘瑜 | — |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_02_stream-completion-retention](specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md) | S | 驻留 Worker 流完成确认与恢复记录回收 | 刘瑜 | — |

<a id="module-jiuwenswarm-server-utils"></a>

## jiuwenswarm/server/utils

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_1046_background-output-phase](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |
| [B_20261204_1840_diff-git-output-utf8-decoding](bugfix/jiuwenswarm/server/utils/B_20261204_1840_diff-git-output-utf8-decoding.md) | B | DiffService 的 git 输出严格 UTF-8 解码导致变更信息丢失 | openjiuwen_ai | 无独立 D：局部修复对齐同文件与 project_git.py 既有的 errors="replace" 约定，无独立设计。 |

<a id="module-jiuwenswarm-server-worker"></a>

## jiuwenswarm/server/worker

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) | D | 会话执行状态、事件缓冲与故障恢复分层设计 | douran | — |
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261208_2115_web-background-notification](features/F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |
| [F_20261207_1601_session_state_demolition](features/F_20261207_1601_session_state_demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [B_20261105_1518_worker-dispatch-slot-accounting](bugfix/jiuwenswarm/server/worker/B_20261105_1518_worker-dispatch-slot-accounting.md) | B | Worker 派发容量排除已返回的 handler | kdgmpw | 无独立 D：按会话中确认的最小修复方案调整 Worker 内部计数。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](bugfix/jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261202_1713_frozen-management-adapter-imports](bugfix/scripts/B_20261202_1713_frozen-management-adapter-imports.md) | B | 修复冻结包缺失按模块名加载的管理适配器 | jackma547 | 无独立 D：打包配置遗漏动态导入模块的缺陷修复，沿用既有 hidden imports 契约，无独立设计文档。 |
| [B_20261203_1615_team-round-status-owner](bugfix/jiuwenswarm/channels/web/frontend/B_20261203_1615_team-round-status-owner.md) | B | Team 终态恢复与下一轮状态归属修复 | 刘瑜 | 无独立 D：修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。 |
| [B_20261222_1534_designer-chat-drafts](bugfix/jiuwenswarm/channels/web/frontend/B_20261222_1534_designer-chat-drafts.md) | B | Keep unsent Designer chat drafts with their canvas session | BarakeelFanseuKamhoua | 无独立 D：Reuse the existing in-memory chat session lifecycle. |
| [B_20261204_1057_control-thread-isolation](bugfix/jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](bugfix/jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [B_20261209_1046_background-output-phase](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261214_1425_session-burst-backpressure](bugfix/jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |
| [B_20261208_1200_cron-command-replayed-on-chat-reopen](bugfix/jiuwenswarm/server/worker/B_20261208_1200_cron-command-replayed-on-chat-reopen.md) | B | 重开聊天使已撤销的定时提醒重新出现 | Song Haoran | 无独立 D：修复会话恢复时重复投递定时命令的实际故障。 |
| [B_20261221_1122_team-catalog-quota-deleted-session](bugfix/jiuwenswarm/B_20261221_1122_team-catalog-quota-deleted-session.md) | B | 企业版新建任务与团队面板报「配额状态不可用 / session was permanently deleted」 | zmingh | 无独立 D，跨两仓定点修复；网关侧目录态分流见 agent-gateway B_20261221_1122_team-catalog-quota-deleted-session。 |
| [S_01_control-thread-isolation](specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md) | S | IPC 控制流线程隔离与业务接收容量 | 刘瑜 | — |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_02_stream-completion-retention](specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md) | S | 驻留 Worker 流完成确认与恢复记录回收 | 刘瑜 | — |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |
| [S_06_web-background-notification](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_web-background-notification.md) | S | Web 空闲后台结果接流规约 | dingchi | — |

<a id="module-observability"></a>

## observability

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261208_0202_logs-by-service-and-agentcore-handlers](features/F_20261208_0202_logs-by-service-and-agentcore-handlers.md) | F | 服务日志与配置 | hh0205 | 无独立 D：服务日志的目录、格式、轮转和配置方法见日志指南。 |

<a id="module-openjiuwen-agent_teams"></a>

## openjiuwen/agent_teams

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |

<a id="module-packages-jiuwenswarm-office-addin"></a>

## packages/jiuwenswarm-office-addin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0036_slash-command-plain-notice](bugfix/packages/jiuwenswarm-office-addin/B_20261202_0036_slash-command-plain-notice.md) | B | 侧边栏输入 /plan、/fork 显示红色 COMMAND_UNKNOWN 错误 | zhiwen | 无独立 D：侧边栏把一轮失败映射为提示的既有方式不变，只新增一种普通提示。无独立设计文档，取舍记录在本文。 |
| [B_20261202_1120_wps-closed-document-leaves](bugfix/packages/jiuwenswarm-office-addin/B_20261202_1120_wps-closed-document-leaves.md) | B | WPS 关闭的文档仍挂在打开的文件列表里，名称显示为 null | zhiwen | 无独立 D：文档登记靠侧边栏续租、租约到期即撤销的既有约定不变；WPS 侧边栏在文档关闭后自己停止续租，文档再打开时重新登记。无独立设计文档，取舍记录在本文。 |
| [B_20261204_1500_word-edit-card-undo](bugfix/packages/jiuwenswarm-office-addin/B_20261204_1500_word-edit-card-undo.md) | B | Office Word 中"直接修改"的建议卡片点撤销报"edited since"，撤不回 | zhiwen | 无独立 D：建议卡片用书签记下改动范围、撤销时按书签恢复的既有方式不变，只修正书签覆盖的范围。无独立设计文档，取舍记录在本文。 |

<a id="module-packages-ptc-v8-native"></a>

## packages/ptc-v8-native

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |

<a id="module-scripts"></a>

## scripts

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261120_1707_multica_acp](features/F_20261120_1707_multica_acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | 无独立 D：DEV-3 的首版接入方案记录在事项讨论中。 |
| [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |
| [B_20261118_1150_memory-frozen-registration](bugfix/scripts/B_20261118_1150_memory-frozen-registration.md) | B | 修复冻结后端中 JiuwenMemory 动态实现漏包 | ToNy_St4rk | 无独立 D：按已确认的发布包故障进行局部打包修复，不改变 Memory 的公共接口或运行时配置契约。 |
| [B_20261125_2150_windows-installer-restore-bootstrap](bugfix/scripts/B_20261125_2150_windows-installer-restore-bootstrap.md) | B | Windows 安装器恢复进程隔离初始化与分派测试修正 | XinchenZzz | 无独立 D：对 Issue 7056 已有恢复事务的局部故障修复及测试适配，没有新增独立设计。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261202_1713_frozen-management-adapter-imports](bugfix/scripts/B_20261202_1713_frozen-management-adapter-imports.md) | B | 修复冻结包缺失按模块名加载的管理适配器 | jackma547 | 无独立 D：打包配置遗漏动态导入模块的缺陷修复，沿用既有 hidden imports 契约，无独立设计文档。 |
| [B_20261203_1908_frozen-python-script-import](bugfix/jiuwenswarm/channels/desktop/B_20261203_1908_frozen-python-script-import.md) | B | 桌面 EXE 启动 Python 脚本时恢复同目录导入 | kdgmpw | 无独立 D：局部修复使现有冻结脚本执行入口沿用 Python 的脚本目录搜索行为。 |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-server-runtime-agent_adapter"></a>

## server/runtime/agent_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-server-runtime-mcp"></a>

## server/runtime/mcp

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-server-runtime-session"></a>

## server/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-session-management"></a>

## session-management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261215_1039_team-observer-round-state](bugfix/jiuwenswarm/server/runtime/session/B_20261215_1039_team-observer-round-state.md) | B | 集群首轮挂流提前置闲与后续轮次恢复漏提交 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D-20261207-1057-session-execution-state-boundaries/design.md) |
| [B_20261218_1013_web-unanswered-clarification-admission](bugfix/jiuwenswarm/server/runtime/B_20261218_1013_web-unanswered-clarification-admission.md) | B | Unanswered clarification blocks fresh Web chat input | Chu Phan Hien | 无独立 D：Restores existing fresh-input and explicit-answer semantics using the existing continuation recovery path. No independent design or wire contract change. |

<a id="module-tests"></a>

## tests

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261113_1040_del-ut-slim](features/F_20261113_1040_del-ut-slim.md) | F | develop 测试库瘦身第一批：删除 agent-gateway 镜像测试层与死代码副本 | kdgmpw | 无独立 D：基于会话内对 develop 测试库的两轮静态扫描（10 个分组深扫 + 17,316 个用例级 AST 指纹比对）与上游 agent-gateway 仓的逐字节校验，用户在会话中直接确认执行，无独立设计编号。 |

<a id="module-tests-fixtures-ttse_plugin"></a>

## tests/fixtures/ttse_plugin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |

<a id="module-tests-unit_tests-agentserver"></a>

## tests/unit_tests/agentserver

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |
| [B_20261031_1048_ttse-core-dependent-ut](bugfix/tests/unit_tests/agentserver/B_20261031_1048_ttse-core-dependent-ut.md) | B | 暂时移除依赖未合入 core 工厂能力的插件 UT | xinyang_bali | 无独立 D：用户明确要求暂时删除依赖 core 的相关 UT，不调整依赖或运行实现，无独立 D。 |
| [B_20261116_1701_my-plugin-installed-only](bugfix/jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261117_1050_adapter-ut-fixtures](bugfix/tests/unit_tests/agentserver/B_20261117_1050_adapter-ut-fixtures.md) | B | 图片降级提示与付费搜索 UT 的测试替身和断言漂移 | TwZhang | 无独立 D：根据用户提供的 UT 报告修正测试替身及副作用断言，无独立设计。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261203_2358_expert-batch-metadata-off-loop](bugfix/jiuwenswarm/server/runtime/B_20261203_2358_expert-batch-metadata-off-loop.md) | B | 批量邀请专家团的会话元数据读写移出事件循环 | yuanyujie1993 | 无独立 D：只把 expert_team_batch.py 中已有的同步会话元数据读写移到工作线程（读用 asyncio.to_thread，写在取消时等待完成），不改 team_helpers、锁、协议与读写顺序。 |

<a id="module-tests-unit_tests-common"></a>

## tests/unit_tests/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261118_1127_tui-env-atomic-write](bugfix/jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |

<a id="module-tests-unit_tests-gateway"></a>

## tests/unit_tests/gateway

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1038_cron-migration-ut](bugfix/tests/unit_tests/B_20261031_1038_cron-migration-ut.md) | B | cron 会话迁移的实时流测试与类清点兼容修复 | kdgmpw | 无独立 D：对现有测试契约和解释器兼容性的小范围修复，无独立设计。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |

<a id="module-tests-unit_tests-personal_context"></a>

## tests/unit_tests/personal_context

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1038_cron-migration-ut](bugfix/tests/unit_tests/B_20261031_1038_cron-migration-ut.md) | B | cron 会话迁移的实时流测试与类清点兼容修复 | kdgmpw | 无独立 D：对现有测试契约和解释器兼容性的小范围修复，无独立设计。 |

<a id="module-tests-unit_tests-server"></a>

## tests/unit_tests/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261110_1849_group-lock-cancellation](bugfix/jiuwenswarm/server/runtime/B_20261110_1849_group-lock-cancellation.md) | B | 群任务取消期间等待文件锁清理完成 | ShowHsiang | 无独立 D：修复现有群锁的取消清理契约，不新增管理器或调整任务并发策略。 |

<a id="module-tests-unit_tests-server-extensions"></a>

## tests/unit_tests/server/extensions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |

<a id="module-unclassified"></a>

## 未分类

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [README](designs/README.md) | D | 设计资产 | 待确认 | — |
| [REGISTRY](designs/REGISTRY.md) | D | SDD 编号台账 (REGISTRY) | 待确认 | — |
| [legacy-documents](designs/legacy-documents.md) | D | 旧格式设计资料 | 待确认 | — |
| [migration-20261026](designs/migration-20261026.md) | D | 设计文档迁移与跨仓引用 | 待确认 | — |
| [team_expert_group_manifest_design](designs/archive/team_expert_group_manifest_design.md) | D | Team 模式接入专家团 Manifest 加载设计 | 待确认 | — |
| [team_permission_design](designs/archive/team_permission_design.md) | D | Team 模式 Permissions 设计方案 | 待确认 | — |
| [team_plan_design](designs/archive/team_plan_design.md) | D | Team Plan 模式设计文档 | 待确认 | — |
| [team_worktree_isolation_agenttool_cn](designs/archive/team_worktree_isolation_agenttool_cn.md) | D | Team Teammate Worktree Isolation 设计文档 | 待确认 | — |
| [B_20261026_1602_code-multimodal-loading](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261026_1602_code-multimodal-loading.md) | B | 配置多模态模型后，Code 未按 Work 规则加载工具 | 待确认 | 待核实 |
| [B_20261026_1602_code-multimodal-loading](bugfix/jiuwenswarm/server/runtime/agent_adapter/code-multimodal-loading.md) | B | 配置多模态模型后，Code 未按 Work 规则加载工具 | 待确认 | 待核实 |
| [B_20261026_1606_issue-5753-session-project-binding](bugfix/jiuwenswarm/server/runtime/session/B_20261026_1606_issue-5753-session-project-binding.md) | B | Issue #5753：普通会话发送消息后混入全局项目目录 | 待确认 | 待核实 |
| [B_20261026_1606_issue-5753-session-project-binding](bugfix/jiuwenswarm/server/runtime/session/issue-5753-session-project-binding.md) | B | Issue #5753：普通会话发送消息后混入全局项目目录 | 待确认 | 待核实 |
| [B_20261026_2035_gateway-contract-collection](bugfix/tests/unit_tests/common/B_20261026_2035_gateway-contract-collection.md) | B | Gateway 拆包后协议契约测试无法收集 | 待确认 | 待核实 |
| [B_20261026_2035_gateway-contract-collection](bugfix/tests/unit_tests/common/gateway-contract-collection.md) | B | Gateway 拆包后协议契约测试无法收集 | 待确认 | 待核实 |
| [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
# 文档总索引

由 sync_documents.py 从源文档元数据自动生成；请修改源文档后重新生成，不手工维护。

逻辑模块来自 modules，代码范围来自 files。历史模块声明保留旧名称或路径，不代表已核实的当前代码范围；待映射不按目录推断归属。

每篇文档仅列一次，多模块与多路径表示该文档的关联范围，不推导路径的唯一所属模块。

## 文档映射

旧声明的明确关系复用[历史登记映射](architecture/DOCUMENT_MODULE_MAP.yaml)，保留固定 Git 来源、原登记依据与歧义候选；不代表当前代码归属。 文档级关联、补充关联、不适用与外仓引用按具体文档记录，保留原文、代码路径及历史声明；源文档变化后需重新核对，不推广为目录全局别名。外仓未提供模块登记时只注明来源范围；跨仓新模块仅兼容已核实的旧登记版本。 已确认的逻辑模块更名由 module_renames 承接旧 ID，不改写冻结映射与源文档；具体文档的已核实职责关联优先。

| 逻辑模块 | 代码路径及来源 | ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|---|---|
| <a id="module-jiuwenmate"></a><a id="module-jiuwenswarm-server-jiuwenmate"></a>`jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明） | [jiuwenmate-architecture](architecture/jiuwenmate/architecture.md) | architecture | JiuwenMate 服务端详细架构设计 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明） | [jiuwenmate-overview](architecture/jiuwenmate/overview.md) | overview | JiuwenMate 服务端设计概览 | henry hu | — |
| <a id="module-jiuwenswarm-channels-web-frontend"></a>`jiuwenmate`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/jiuwenmate/service.py`（files）<br>`jiuwenswarm/server/jiuwenmate/web_adapter.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/jiuwenmateApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/components/ColleagueModelPicker.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/tests/unit_tests/server/runtime/test_jiuwenmate_placeholder_models.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/jiuwenmateApi.test.mjs`（files）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261217_1343_jiuwenmate-placeholder-model-hint](bugfix/B_20261217_1343_jiuwenmate-placeholder-model-hint.md) | B | 小九模型选择器静默丢弃未生效模型连接（占位 api_key 命中黑名单无引导） | ZHANgPP_ | 无独立 D：目录静默过滤契约（holes 保位 + name#index 寻址）不变的局部修复，仅透出被丢弃条目。 |
| <a id="module-unclassified"></a>待映射（未声明） | —（未声明） | [RECHECK_20261209_live-stack-bugs](bugfix/RECHECK_20261209_live-stack-bugs.md) | 说明 | — | 待确认 | 待核实 |
| <a id="module-extension-runtime"></a>`extension-runtime` | `jiuwenswarm/channels/cli/extension.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_local_cli.py`（files）<br>`tests/unit_tests/extensions_v2/management/support.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_webui_conflicts.py`（files） | [B_20261221_1938_extension-cli-install](bugfix/extension-runtime/B_20261221_1938_extension-cli-install.md) | B | 终端无法安装独立 WebUI 插件和组合包 | lizhiyuan | 无独立 D：修复现有终端入口与宿主安装协议的差异，沿用包管理器和本机连接，无独立设计。 |
| `extension-runtime` | `examples/extensions_v2/session_state/extension.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_state.py`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md`（files） | [B_20261222_1517_session-state-command-errors](bugfix/extension-runtime/B_20261222_1517_session-state-command-errors.md) | B | /session_state 查询失败时返回错误码 | 刘瑜 | 无独立 D：沿用 S_08 会话查询和 S_22 状态查询契约，修正已有示例的错误处理。 |
| <a id="module-agent-gateway-extensions-runtime_management_extension"></a><a id="module-jiuwenswarm-extensions-runtime_management_extension"></a><a id="module-agent-gateway-channel_manager-web"></a>`agent-server/skill-management`（文档级关联）<br>`channel-access/web-gateway`（文档级关联）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `agent-gateway/agent_gateway/extensions/runtime_management_extension/pod_http_client.py`（files）<br>`agent-gateway/agent_gateway/channel_manager/web/web_http_routes.py`（files）<br>`jiuwenswarm/extensions/runtime_management_extension/pod_http_client.py`（files）<br>`tests/unit_tests/gateway/test_pod_rest_map.py`（files）<br>`agent-gateway/tests/unit_tests/extensions/test_rest_assembly_bad_request.py`（files）<br>`agent-gateway/extensions/runtime_management_extension`（历史模块声明）<br>`jiuwenswarm/extensions/runtime_management_extension`（历史模块声明）<br>`agent-gateway/channel_manager/web`（历史模块声明） | [B_20261124_1704_skills-uninstall-missing-name-400](bugfix/extensions/B_20261124_1704_skills-uninstall-missing-name-400.md) | B | 企业版 Skill 卸载缺 name/null 返回 HTTP 500 改为 400 | meizi6 | 无独立 D：无独立 D；依据现有北向 POST /skills/actions/uninstall 与南向 DELETE /skills/{name} 契约，将路径占位符缺失归类为客户端入参错误。 |
| <a id="module-jiuwenswarm-extensions_v2-webui"></a>`extension-runtime/extension-webui`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions_v2/webui/constants.py`（files）<br>`jiuwenswarm/extensions_v2/webui/registry.py`（files）<br>`jiuwenswarm/extensions_v2/webui/core_handlers/render_core.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/catalog/slots.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SessionSidebar/SessionSidebar.css`（files）<br>`tests/unit_tests/extensions_v2/webui/test_webui_runtime.py`（files）<br>`jiuwenswarm/extensions_v2/webui`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261127_1547_webui-slot-capacity](bugfix/extensions/B_20261127_1547_webui-slot-capacity.md) | B | WebUI 槽位容量与投递回滚修复 | kusanagima | 无独立 D：基于现有 WebUI 槽位和投递契约的缺陷修复，无独立设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/webui/contracts/interaction.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/runtime/createWebUIRuntime.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiFileTree/FileTree.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiFileImport/WebUIFileImport.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiButton/WebUIButton.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiEvents.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261128_1430_webui-filetree-stale-receipt](bugfix/extensions/B_20261128_1430_webui-filetree-stale-receipt.md) | B | WebUI FileTree 帧先于回执到达导致 stale 误报与状态机加固 | kusanagima | 无独立 D：基于现有 WebUI 组件交互与渲染帧契约的缺陷修复，无独立设计文档。 |
| <a id="module-gateway-channel_manager-web"></a>`channel-access/web-gateway`（文档级关联） | `gateway/channel_manager/web/app_web_handlers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/cronProjectDisplay.ts`（files）<br>`tests/unit_tests/gateway/test_app_web_handlers.py`（files）<br>`gateway/channel_manager/web`（历史模块声明） | [B_20261102_1644_cron-web-default-project-id](bugfix/gateway/channel_manager/B_20261102_1644_cron-web-default-project-id.md) | B | 前端未选项目创建定时任务落库 project_id 回退为空串 | kdgmpw | 无独立 D：恢复 4b00671f6（#5713）已实现的行为，属于对该修复在企业版合入后被回退的局部回归修复，无独立设计。 |
| 待映射（原声明：`gateway/channel_manager/web`） | `jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py`（files）<br>`tests/unit_tests/gateway/test_rea_setup_handlers.py`（files）<br>`gateway/channel_manager/web`（历史模块声明） | [B_20261223_2004_rea-mcp-status-downgrade](bugfix/gateway/channel_manager/B_20261223_2004_rea-mcp-status-downgrade.md) | B | rea.status.get 瞬态探针失败持久降级 MCP 状态且无自愈路径 | gunner_beat | 无独立 D：局部缺陷修复，无独立设计；降级写本身是既有设计（有单测钉死），本修复只收敛读路径副作用并补恢复路径。 |
| <a id="module-agent_gateway-channel_manager-im_platforms-xiaoyi"></a><a id="module-agent_gateway-message_handler"></a>`channel-access/xiaoyi-channel`（文档级关联）<br>`channel-access/gateway-messaging`（文档级关联） | `agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py`（files）<br>`agent_gateway/message_handler/join_exit_handlers.py`（files）<br>`tests/unit_tests/gateway/test_xiaoyi_team_delivery.py`（files）<br>`agent_gateway/channel_manager/im_platforms/xiaoyi`（历史模块声明）<br>`agent_gateway/message_handler`（历史模块声明） | [B_20261028_1445_xiaoyi-team-join-delivery](bugfix/gateway/channel_manager/im_platforms/xiaoyi/B_20261028_1445_xiaoyi-team-join-delivery.md) | B | 小艺成员加入团队后仅在通知栏收到 Team Leader 消息 | zhongxiaotian | 无独立 D：当前团队席位和 fan-out 契约未变化，本次仅修复小艺平台任务生命周期。 |
| <a id="module-jiuwenbox-src-jiuwenbox-proxy"></a>`privacy-proxy`（文档级关联） | `jiuwenbox/src/jiuwenbox/proxy/inference_privacy_proxy_manager.py`（files）<br>`jiuwenbox/src/jiuwenbox/proxy/inference_privacy_proxy.py`（files）<br>`jiuwenbox/tests/unit/test_proxy_manager_delete_clears_route_state.py`（files）<br>`jiuwenbox/tests/unit/test_proxy_manager_readd_after_last_delete.py`（files）<br>`jiuwenbox/tests/unit/test_proxy_manager_update_keeps_routes.py`（files）<br>`jiuwenbox/tests/unit/test_inference_privacy_proxy_stop.py`（files）<br>`jiuwenbox/src/jiuwenbox/proxy`（历史模块声明） | [B_20261204_0538_proxy-route-lifecycle](bugfix/jiuwenbox/proxy/B_20261204_0538_proxy-route-lifecycle.md) | B | 修复推理隐私代理路由生命周期（删除、删除最后路由、更新、停止与监听关停） | yuanyujie1993 | 无独立 D：针对 InferencePrivacyProxyManager 路由增删改停与 InferencePrivacyProxy 监听关停的一组缺陷修复，不修改 REST 接口与路由状态语义，未配置代理时仍返回 503。 |
| <a id="module-jiuwenbox-src-jiuwenbox-server"></a>`sandbox-service`（文档级关联） | `jiuwenbox/src/jiuwenbox/server/sandbox_manager.py`（files）<br>`tests/unit_tests/test_jiuwenbox_idle_reaper.py`（files）<br>`jiuwenbox/src/jiuwenbox/server`（历史模块声明） | [B_20261124_2040_sandbox-idle-reaper-busy-guard](bugfix/jiuwenbox/server/B_20261124_2040_sandbox-idle-reaper-busy-guard.md) | B | 沙箱空闲回收补齐忙状态判定与在途操作保护 | Xiangju Zhu | 无独立 D：针对 jiuwenbox SandboxManager 空闲回收判定与活跃时间戳更新的最小修复，不修改对外 HTTP 协议与默认 TTL 配置，无独立设计文档。 |
| <a id="module-jiuwenswarm"></a><a id="module-jiuwenswarm-server-runtime-agent_adapter"></a>`agent-runtime`（文档级关联）<br>`agent-runtime/agent-harness/agent-plugin-runtime`（文档级关联） | `jiuwenswarm/openjiuwen_fs_rwlock_patch.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/test_openjiuwen_fs_rwlock_patch.py`（files）<br>`tests/unit_tests/agentserver/test_ttse_plugin_runtime.py`（files）<br>`scripts/package_ttse_plugin.py`（files）<br>`tests/unit_tests/server/extensions/test_ttse_plugin_package.py`（files）<br>`jiuwenswarm`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261031_0946_ttse-codecheck-boundaries](bugfix/jiuwenswarm/B_20261031_0946_ttse-codecheck-boundaries.md) | B | TTSE 相关 CodeCheck 受保护访问与关闭条件复杂度修复 | xinyang_bali | 无独立 D：按用户提供的 20 项 CodeCheck 清单修复实现边界，沿用当前 TTSE 通用运行契约，无独立 D。 |
| <a id="module-jiuwenswarm-agents-harness-team"></a>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/interruptSettleGuard.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/interruptSettleGuard.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`tests/unit_tests/agentserver/test_team_manager_registry.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明） | [B_20261112_1405_stop-btn-stuck-after-skip](bugfix/jiuwenswarm/B_20261112_1405_stop-btn-stuck-after-skip.md) | B | 集群模式跳过后停止按钮永久卡死：interrupt 收尾窗口护栏 | xiajing | 无独立 D：依据现场日志与轨迹定位，无独立设计文档；修复范围限定前端状态机护栏，并补后端判据不变量测试。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/planMode/planModeGate.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/permissionAnswerTransport.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261117_1522_team-plan-toggle-lock](bugfix/jiuwenswarm/B_20261117_1522_team-plan-toggle-lock.md) | B | 集群会话计划模式开关是假开关：建队后冻结并让位动态工作流 | chenchunzhou | 无独立 D：由 issue 6361 现象逆向定位，无独立设计文档；方案与取舍记录在 OpenSpec 变更 issue-6361-team-plan-toggle-lock 的 proposal/design/specs，修复范围限定 Web 前端开关闸门与提示文案。 |
| <a id="module-jiuwenswarm-debug_launcher-py"></a>`agent-server`（文档级关联） | `jiuwenswarm/debug_launcher.py`（files）<br>`Makefile`（files）<br>`tests/unit_tests/test_debug_launcher.py`（files）<br>`tests/unit_tests/test_debug_makefile.py`（files）<br>`tests/unit_tests/agentserver/test_debug_worker_shutdown_budget.py`（files）<br>`jiuwenswarm/debug_launcher.py`（历史模块声明） | [B_20261120_1958_debug-worker-shutdown-budget](bugfix/jiuwenswarm/B_20261120_1958_debug-worker-shutdown-budget.md) | B | Debug 重启提前终止正常清理中的 Worker | alan_cheng | 无独立 D：用户确认经真实子进程对照验证的局部修复；保留已有生命周期和身份保护，无独立设计文档。 |
| <a id="module-jiuwenswarm-runtime"></a>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/runtime/session/model.py`（files）<br>`jiuwenswarm/runtime/session_lifecycle.py`（files）<br>`jiuwenswarm/runtime/team_session_lifecycle.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`tests/unit_tests/runtime/test_runtime_service.py`（files）<br>`tests/unit_tests/runtime/test_team_session_lifecycle.py`（files）<br>`tests/unit_tests/agentserver/test_team_manager_registry.py`（files）<br>`tests/unit_tests/agentserver/test_interface_interrupts.py`（files）<br>`tests/unit_tests/agentserver/test_team_helpers.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明） | [B_20261121_1545_team-pause-teardown-admission-race](bugfix/jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联） | `jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/runtime/team_session_lifecycle.py`（files）<br>`tests/unit_tests/agentserver/test_team_manager_registry.py`（files）<br>`tests/unit_tests/runtime/test_team_session_lifecycle.py`（files）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明） | [B_20261121_1817_parked-team-busy-snapshot-reseed](bugfix/jiuwenswarm/B_20261121_1817_parked-team-busy-snapshot-reseed.md) | B | 暂停后页面持续转圈：挂起团队忙闲快照读到内存名册残留 | zhanglongmin | 无独立 D：依据运行日志与逐跳代码核实定位，无独立设计文档；修复走 Core 既有公开契约，不修改 agent-core。 |
| <a id="module-jiuwenswarm-server-runtime-session"></a>`agent-runtime/session-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/documentMessage.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/uploadDocumentBlock.test.mjs`（files）<br>`tests/unit_tests/server/test_session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261126_1628_upload-doc-block-auto-title](bugfix/jiuwenswarm/B_20261126_1628_upload-doc-block-auto-title.md) | B | 会话自动标题被【上传文档】协议块污染 | whds5279 | 无独立 D：修复既有标题生成与上传协议块注入的跨层契约冲突，不引入新方案。 |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py`（files）<br>`tests/unit_tests/agentserver/test_minimal_runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261128_1245_minimal-workspace-binding](bugfix/jiuwenswarm/B_20261128_1245_minimal-workspace-binding.md) | B | minimal 首次请求的工作目录绑定与实际输入不一致 | MengHan18 | 无独立 D：修正 minimal 首次目录绑定实现；不改变运行后禁止切换会话根目录的契约，不恢复旧 E2A 导入入口，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/interruptSettleGuard.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/wsEventDedup.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/interruptSettleGuard.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/sessionInput.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamSidebarSpinIdleSync.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/wsEventDedup.test.mjs`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/stream_execution.py`（files）<br>`tests/unit_tests/agentserver/test_goal_runtime_adapter.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261130_2154_goal-stream-terminal-busy](bugfix/jiuwenswarm/B_20261130_2154_goal-stream-terminal-busy.md) | B | Web 单 Agent Goal 已完成但输入区仍显示执行中 | lizhiyuan | 无独立 D：本次为既有 Web Goal 流状态机的竞态修复，沿用 goal.updated、chat.processing_status、request_id 与 metadata settle barrier 的现有契约，无独立设计文档。 |
| `agent-server`（文档级关联） | `jiuwenswarm/debug_launcher.py`（files）<br>`tests/unit_tests/test_debug_launcher.py`（files）<br>`jiuwenswarm`（历史模块声明） | [B_20261201_1112_debug-state-atomic-write](bugfix/jiuwenswarm/B_20261201_1112_debug-state-atomic-write.md) | B | 调试服务状态文件采用先删除后重命名导致状态丢失 | openjiuwen_ai | 无独立 D：与 instance_manager.lock 的 PID 文件修复同构的局部缺陷修复，无独立设计文档。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-features-settings-modules-models"></a><a id="module-jiuwenswarm-channels-web-frontend-src-i18n-locales"></a>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/FreeModelsSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/freeModelsQuotaDescription.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales`（历史模块声明） | [B_20261201_1617_free-model-quota-refresh-text](bugfix/jiuwenswarm/B_20261201_1617_free-model-quota-refresh-text.md) | B | 免费模型卡片写死“每周一8点刷新”，与后端每日刷新策略不符 | weixin_44262710 | 无独立 D：恢复已约定的“按额度接口 reset_period/reset_at 展示刷新节奏”契约，仅改前端展示，不调整后端额度策略。 |
| <a id="module-jiuwenswarm-common"></a><a id="module-jiuwenswarm-common-config_panel"></a><a id="module-jiuwenswarm-server-control"></a><a id="module-jiuwenswarm-agents-harness-ptc"></a>`agent-runtime/agent-harness/ptc-runtime`（文档级关联）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射） | `jiuwenswarm/common/ptc_config.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/agents/harness/ptc/config.py`（files）<br>`jiuwenswarm/server/control/config_service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server/control`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/ptc`（历史模块声明） | [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D_20261202_1105_ptc-mode/design.md) |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`tests/unit_tests/runtime/test_runtime_service.py`（files）<br>`tests/unit_tests/agentserver/test_team_manager_registry.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明） | [B_20261208_1446_team-pause-mailbox-round-fence](bugfix/jiuwenswarm/B_20261208_1446_team-pause-mailbox-round-fence.md) | B | 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内 | zhanglongmin | 无独立 D：无独立设计文档；依据运行日志时间线与代码逐跳核实定位。围栏机制来源于 B_20261121_1545_team-pause-teardown-admission-race（e4ce18dedd），本次不改变其防误杀语义，仅补全围栏快照对"回合世界"的采集口径。 |
| <a id="module-jiuwenswarm-channels-web"></a>`channel-access/web-channel`（历史登记映射）<br>`agent-server/enterprise/enterprise-access`（文档级补充关联）<br>`agent-server/enterprise/enterprise-transport`（文档级补充关联） | `jiuwenswarm/channels/web/enterprise_backend.py`（files）<br>`tests/unit_tests/channels/web/test_web_server_catalog.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261208_2038_user-backend-proxy-link-binding](bugfix/jiuwenswarm/B_20261208_2038_user-backend-proxy-link-binding.md) | B | 企业版 user-backend 合入原样转发后转发请求报 NameError | yechenzhen | 无独立 D：两个已合入的改动在同一个函数上的合并缺陷，没有独立设计；原样转发的设计见 F_20261205_1817_user-backend-passthrough。 |
| <a id="module-jiuwenswarm-server-supervisor"></a><a id="module-jiuwenswarm-server-worker"></a><a id="module-jiuwenswarm-agents-harness-code"></a><a id="module-jiuwenswarm-agents-harness-common"></a><a id="module-jiuwenswarm-agents-harness-minimal"></a><a id="module-jiuwenswarm-enterprise-config"></a><a id="module-jiuwenswarm-extensions_v2-event_handlers"></a>待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-runtime/agent-harness/code-agent`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/agents/harness/minimal`）<br>待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/enterprise/config`）<br>待映射（原声明：`jiuwenswarm/extensions_v2/event_handlers`） | `jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/common/model_selection_store.py`（files）<br>`jiuwenswarm/agents/harness/common/session_ops_service.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/model_compiler_adapter.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/session/history_io.py`（files）<br>`jiuwenswarm/server/runtime/session/history_events.py`（files）<br>`jiuwenswarm/server/runtime/session/history_stream.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/worker/runtime_backend.py`（files）<br>`jiuwenswarm/server/worker/runtime_bootstrap.py`（files）<br>`jiuwenswarm/enterprise/config/preferred_language.py`（files）<br>`jiuwenswarm/common/team_memory_binding.py`（files）<br>`jiuwenswarm/extensions_v2/event_handlers/session_history.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history_ops.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py`（files）<br>`jiuwenswarm/server/runtime/session/context_snapshot.py`（files）<br>`jiuwenswarm/server/runtime/session/history_artifacts.py`（files）<br>`jiuwenswarm/server/runtime/session/project_store.py`（files）<br>`jiuwenswarm/agents/harness/code/rails/agent_md_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/code/prompt/code_prompt_builder.py`（files）<br>`jiuwenswarm/agents/harness/code/spec.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt/prompt_builder.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/plugin.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py`（files）<br>`jiuwenswarm/agents/harness/minimal/spec.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/background_logging.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/agents/harness/code`（历史模块声明）<br>`jiuwenswarm/agents/harness/common`（历史模块声明）<br>`jiuwenswarm/agents/harness/minimal`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/enterprise/config`（历史模块声明）<br>`jiuwenswarm/extensions_v2/event_handlers`（历史模块声明） | [B_20261209_1932_session_startup_latency](bugfix/jiuwenswarm/B_20261209_1932_session_startup_latency.md) | B | Work、Code、Minimal 新会话首条消息的前处理耗时 | kdgmpw | 无独立 D：根据本地首条消息性能分析和用户明确的开发任务实施局部修复。 |
| 待映射（原声明：`jiuwenswarm`） | `jiuwenswarm/debug_launcher.py`（files）<br>`jiuwenswarm`（历史模块声明） | [B_20261210_2120_debug-ptc-native-build](bugfix/jiuwenswarm/B_20261210_2120_debug-ptc-native-build.md) | B | PTC-enabled debug startup builds and verifies the native V8 module | yangzequ | 无独立 D：No independent design; follow the native PTC build contract in scripts/build-ptc-v8.psm1. |
| `agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射） | `jiuwenswarm/agents/harness/code/spec.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/stream_execution.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/control_input_execution.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_requests.py`（files）<br>`tests/unit_tests/test_web_plan_mode.py`（files）<br>`tests/unit_tests/agentserver/test_chat_turn_method_guard.py`（files）<br>`tests/unit_tests/agents/harness/code/test_code_deep_agent_spec.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/ptc`（历史模块声明） | [B_20261212_1634_ptc-code-adapter-composition](bugfix/jiuwenswarm/B_20261212_1634_ptc-code-adapter-composition.md) | B | PTC Code 模式懒初始化丢失 PTCRail | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D_20261202_1105_ptc-mode/design.md) |
| <a id="module-symphony-integration"></a>`agent-runtime/symphony-integration` | `jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/session_assembler.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/skill_retrieval_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/skill_retrieval_toolkits.py`（files）<br>`jiuwenswarm/agents/swarm/context.py`（files）<br>`jiuwenswarm/agents/swarm/providers/tools.py`（files）<br>`jiuwenswarm/runtime/symphony/skill_retrieval/runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`tests/unit_tests/agentserver/test_team_manager_registry.py`（files）<br>`tests/unit_tests/symphony/test_skill_retrieval_runtime.py`（files） | [B_20261216_1145_skill-retrieval-loop](bugfix/jiuwenswarm/B_20261216_1145_skill-retrieval-loop.md) | B | 团队恢复期间 Skill 扫描占用业务事件循环 | lin-xiaoyu | 无独立 D：按用户已确认的跨仓修复方案实施，未独立创建 D 文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261217_1159_permission-switch-silent-failure](bugfix/jiuwenswarm/B_20261217_1159_permission-switch-silent-failure.md) | B | Web 权限档位切换静默失败无反馈、提交失败后乐观档位残留 | GYHHelloworld | 无独立 D：无独立 D；会话权限档（permission_selection）契约沿用 12-14 会话权限档隔离提交的既有设计，本修复不改契约只补失败反馈与显示回滚。 |
| `agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/server/management/teams.py`（files）<br>`tests/unit_tests/agentserver/test_team_catalog_quota_worker_dispatch.py`（files）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261221_1122_team-catalog-quota-deleted-session](bugfix/jiuwenswarm/B_20261221_1122_team-catalog-quota-deleted-session.md) | B | 企业版新建任务与团队面板报「配额状态不可用 / session was permanently deleted」 | zmingh | 无独立 D：无独立 D，跨两仓定点修复；网关侧目录态分流见 agent-gateway B_20261221_1122_team-catalog-quota-deleted-session。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/services/userPlaneAccess.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/fileDownload.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/gatewayFetch.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/client/GatewayResources.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/FilePreview.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/auth/manager/authSession.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/EnterpriseEntry.tsx`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261224_1746_enterprise-file-download-cookie-dead](bugfix/jiuwenswarm/B_20261224_1746_enterprise-file-download-cookie-dead.md) | B | 企业版文件下载与预览纯靠登录 cookie，cookie 失效后 401 | zmingh | 无独立 D：用户面门禁凭据契约沿用 S_01（agent-gateway 仓）；续期与失效重登提示复用 managerAuthenticatedFetch 刷新通道与 F_20261203_1441 静默续期先例，本次为前端接线缺陷修复，未立独立 D。 |
| <a id="module-jiuwenswarm-agents-harness-common-rails"></a>`agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/rails/ask_user_disposition.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/ask_user_contract.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/agents/harness/code/rails/sdd/design_rail/rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/symphony/orchestration_rail.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/askUserDisposition.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/InteractionSlot/InteractionPrompt.tsx`（files）<br>`tests/unit_tests/agentserver/test_ask_user_disposition.py`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明） | [B_20261128_1816_ask-user-disposition-sentinel](bugfix/jiuwenswarm/agents/harness/common/B_20261128_1816_ask-user-disposition-sentinel.md) | B | ask_user Skip/Cancel 改为语言无关 disposition 哨兵 | whds5279 | 无独立 D：无独立 D；对既有 ask_user 答案协议做语言解耦：Skip/Cancel 从写入中英固定文案改为 disposition 字段 + 裸哨兵，legacy 短语仅识别兼容。 |
| `agent-runtime/agent-harness`（历史登记映射） | `pyproject.toml`（files）<br>`uv.lock`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/before_tool.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/bash_tool_safety.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/command_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/windows_elevation.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_auto_permission_pipeline.py`（files）<br>`tests/unit_tests/agents/test_windows_elevation.py`（files）<br>`docs/zh/工具权限与安全防护.md`（files）<br>`docs/en/ToolPermissionsSecurity.md`（files）<br>`jiuwenswarm/agents/harness/common`（历史模块声明） | [B_20261218_1152_windows-elevation-retry](bugfix/jiuwenswarm/agents/harness/common/B_20261218_1152_windows-elevation-retry.md) | B | Windows 管理员授权后重复请求与结果误判 | ShowHsiang | 无独立 D：用户确认直接修复现有命令执行与审批行为，不新增权限模式。 |
| <a id="module-jiuwenswarm-agents-harness-common-memory"></a><a id="module-jiuwenswarm-server-runtime"></a>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联） | `jiuwenswarm/agents/harness/common/memory/plugin.py`（files）<br>`jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agentserver/memory/test_bundled_memory_plugin.py`（files）<br>`tests/unit_tests/server/extensions/test_extension_package_manager.py`（files）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明） | [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](bugfix/jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/plugin.py`（files）<br>`jiuwenswarm/server/runtime/managed_memory_http.py`（files）<br>`jiuwenswarm/server/runtime/managed_memory_models.py`（files）<br>`tests/unit_tests/agentserver/memory/test_http_memory_connection.py`（files）<br>`tests/agents/swarm/test_team_memory_runtime.py`（files）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261223_2339_work-http-video-memory](bugfix/jiuwenswarm/agents/harness/common/memory/B_20261223_2339_work-http-video-memory.md) | B | Work 在 HTTP 连接初始化后补注册视频记忆工具 | ToNy_St4rk | 无独立 D：修复现有 Work 视频记忆工具在 HTTP 路径的装配和注册，无独立设计。 |
| <a id="module-jiuwenswarm-agents-harness-common-plugins"></a>`agent-runtime/agent-harness/agent-plugin-runtime`（文档级关联） | `jiuwenswarm/agents/harness/common/plugins/rail_manager.py`（files）<br>`tests/unit_tests/test_rail_manager_session_scope.py`（files）<br>`jiuwenswarm/agents/harness/common/plugins`（历史模块声明） | [B_20261204_1820_rail-extensions-config-atomic-write](bugfix/jiuwenswarm/agents/harness/common/plugins/B_20261204_1820_rail-extensions-config-atomic-write.md) | B | Rail 扩展配置单条损坏清空整表且写入非原子 | openjiuwen_ai | 无独立 D：局部修复沿用仓库既有的唯一临时文件 + os.replace 原子写约定，并把加载改为逐条容错，无独立设计。 |
| <a id="module-jiuwenswarm-agents-harness-common-prompt"></a>`agent-runtime/agent-harness`（历史登记映射） | `jiuwenswarm/agents/harness/common/prompt/prompt_builder.py`（files）<br>`tests/unit_tests/agents/harness/common/prompt/test_output_language_rules.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明） | [B_20261128_1501_thinking-language-match-content](bugfix/jiuwenswarm/agents/harness/common/prompt/B_20261128_1501_thinking-language-match-content.md) | B | 思考过程语言不跟随 match / 输出语言规则 | whds5279 | 无独立 D：无独立 D；对既有 preferred_response_language（en/zh/match）输出语言契约的小范围补强，使可见思考叙述与最终回复同语。 |
| `agent-runtime/agent-harness`（历史登记映射） | `jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py`（files）<br>`tests/unit_tests/agents/harness/common/prompt/test_user_origin_after_compaction.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明） | [B_20261214_1944_user-origin-after-compaction](bugfix/jiuwenswarm/agents/harness/common/prompt/B_20261214_1944_user-origin-after-compaction.md) | B | 修复压缩后用户来源附件被清除 | yanzhijun | 无独立 D：沿用现行模型请求中的用户消息契约。本次修复压缩窗口中的消息识别。 |
| <a id="module-agent-harness"></a>`agent-runtime/agent-harness` | `jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py`（files）<br>`tests/unit_tests/agents/harness/test_native_image_run_context.py`（files） | [B_20261215_2007_remote-image-reference](bugfix/jiuwenswarm/agents/harness/common/prompt/B_20261215_2007_remote-image-reference.md) | B | 保留用户消息中的远程图片引用 | zhongxiaotian | 无独立 D：恢复既有图片引用的可见性，沿用 Work 和 Code 的消息投影契约。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/tool-events/toolEventNormalizer.ts`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261117_2001_deferred-memory-failure](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261117_2001_deferred-memory-failure.md) | B | 延迟调用记忆工具时传播失败状态 | ToNy_St4rk | 无独立 D：修复 Issue 6151 和 7320 中已有工具结果契约的状态传播，无独立设计。 |
| <a id="module-jiuwenswarm-agents-swarm"></a>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-server/enterprise/enterprise-policy`（文档级补充关联） | `jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py`（files）<br>`jiuwenswarm/agents/swarm/providers/code_rails.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`docs/zh/A4P预授权.md`（files）<br>`docs/en/A4P-Preauthorization.md`（files）<br>`tests/unit_tests/agentserver/test_a4p_cron_permission.py`（files）<br>`tests/unit_tests/agentserver/test_a4p_cron_rail_registration.py`（files）<br>`tests/unit_tests/agentserver/test_cron_skip_permission_interrupt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/rails/browser_task_prompt_rail.py`（files）<br>`tests/unit_tests/agentserver/test_symphony_expert_task_dispatch.py`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明） | [B_20261201_1127_subagent-dispatch-registration-order](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261201_1127_subagent-dispatch-registration-order.md) | B | 恢复晚注册浏览器的同步派发 | ShowHsiang | 无独立 D：恢复已约定的同步子代理与专家计划共用 task_tool 的行为，不增加工具或模型协议。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/rails/cron_storage_rail.py`（files）<br>`tests/unit_tests/agentserver/test_cron_storage_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明） | [B_20261202_1418_cron-local-tool-calls](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261202_1418_cron-local-tool-calls.md) | B | 恢复 LOCAL 定时任务会话的工具调用 | XinchenZzz | 无独立 D：恢复 LOCAL 会话已有的工具调用语义，延续原有沙箱保护。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/symphony/tool_stream_events.py`（files）<br>`tests/unit_tests/agentserver/test_stream_event_rail_symphony.py`（files）<br>`tests/unit_tests/test_history_rich_results.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolGroupDisplayOrder.test.mjs`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明） | [B_20261203_1126_symphony-beam-history](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261203_1126_symphony-beam-history.md) | B | 恢复 Symphony Beam 编排卡片的历史回放 | lin-xiaoyu | 无独立 D：恢复现有工具结果和历史回放契约，修复方案在 Issue 排查中确认。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/rails/permissions/subagent_approval.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/permission_interrupt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/skill_authorization/subagents.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agentserver/test_subagent_permission_approval.py`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明） | [B_20261214_1544_subagent-parent-permission-approval](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261214_1544_subagent-parent-permission-approval.md) | B | 子代理工具审批改由父会话弹卡 | cycong_1 | 无独立 D：沿用现有子代理审批注册表和父会话卡片通道，不新增独立设计。 |
| <a id="module-agent-server"></a>`agent-runtime/symphony-integration`<br>`agent-server` | `jiuwenswarm/agents/harness/common/rails/symphony/task_tool.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/task_tool_events.py`（files）<br>`tests/unit_tests/agentserver/test_symphony_expert_task_dispatch.py`（files）<br>`tests/unit_tests/test_task_tool_event_forwarding.py`（files） | [B_20261215_1544_symphony-subagent-todo](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261215_1544_symphony-subagent-todo.md) | B | Symphony 子智能体提交产物后待办仍显示进行中 | lin-xiaoyu | 无独立 D：复用子智能体已有的待办存储和活动事件，沿用节点产物提交契约。 |
| <a id="module-jiuwenswarm-agents-harness-common-rsi"></a><a id="module-jiuwenswarm-channels-web-frontend-src-features-rsi"></a>`agent-runtime/agent-harness`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/agents/harness/common/rsi/services.py`（files）<br>`jiuwenswarm/agents/harness/common/rsi/artifact_adapter.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/rsi/rsiStore.ts`（files）<br>`jiuwenswarm/agents/harness/common/rsi`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/rsi`（历史模块声明） | [B_20261114_1302_terminal-metrics-and-model-errors](bugfix/jiuwenswarm/agents/harness/common/rsi/B_20261114_1302_terminal-metrics-and-model-errors.md) | B | RSI 终态统计、侧栏运行态和论文模型错误修复 | l_x_d | 无独立 D：按用户确认修复现有行为及 Issue 6558、6539、6532，无独立设计。 |
| `agent-runtime/agent-harness`（历史登记映射） | `jiuwenswarm/agents/harness/common/rsi/paper_workspace_provider.py`（files）<br>`jiuwenswarm/agents/harness/common/rsi/provider_factory.py`（files）<br>`tests/unit_tests/rsi/test_provider_snapshot_restart.py`（files）<br>`jiuwenswarm/agents/harness/common/rsi`（历史模块声明） | [B_20261119_1104_paper-snapshot-restart](bugfix/jiuwenswarm/agents/harness/common/rsi/B_20261119_1104_paper-snapshot-restart.md) | B | 论文优化历史快照的重启恢复 | l_x_d | 无独立 D：按确认的重启恢复用例修复既有行为，无独立设计。 |
| <a id="module-jiuwenswarm-agents-harness-common-tools"></a><a id="module-jiuwenswarm-enterprise-team"></a>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-server/enterprise/enterprise-team`（文档级关联） | `jiuwenswarm/agents/harness/common/tools/send_file_to_user.py`（files）<br>`tests/unit_tests/agentserver/test_team_session_file_delivery.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明）<br>`jiuwenswarm/enterprise/team`（历史模块声明） | [B_20261126_0210_enterprise-team-file-live-delivery](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261126_0210_enterprise-team-file-live-delivery.md) | B | 企业版团队会话文件卡片丢失：投递优先级反转与网关补发 | hanxinyang | 无独立 D：针对 Issue |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/spreadsheet_tools.py`（files）<br>`tests/unit_tests/agents/test_spreadsheet_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明） | [B_20261126_0956_spreadsheet-out-of-range-paging](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261126_0956_spreadsheet-out-of-range-paging.md) | B | read_spreadsheet 越界分页与仅表头文件的矛盾提示 | openjiuwen_ai | 无独立 D：内置工具只读分页提示的缺陷修复，无独立设计方案，按 Issue |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/user_todo_tool.py`（files）<br>`tests/unit_tests/test_user_todo_writes.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明） | [B_20261201_1112_user-todos-atomic-write](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261201_1112_user-todos-atomic-write.md) | B | 用户待办文件直接截断写导致写入失败时整份清单丢失 | openjiuwen_ai | 无独立 D：单函数原子写改造，无契约变化，无独立设计文档。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/diff_tools.py`（files）<br>`tests/unit_tests/agents/test_diff_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明） | [B_20261203_2354_diff-ignore-blank-line-numbers](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261203_2354_diff-ignore-blank-line-numbers.md) | B | diff_files 在 ignore_blank_lines=true 时输出的行号不是文件真实行号 | yuanyujie1993 | 无独立 D：内置工具输出行号的缺陷修复，不改变工具参数、描述与提示词，无独立设计方案。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/user_todo_tool.py`（files）<br>`tests/unit_tests/test_user_todo_writes.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明） | [B_20261203_2355_user-todos-separator-data-loss](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261203_2355_user-todos-separator-data-loss.md) | B | 用户待办描述含 '---' 行或标题含换行时被截断并在下次写入时永久丢失 | yuanyujie1993 | 无独立 D：待办文件格式的向后兼容转义，旧文件读法不变，无契约变化。 |
| <a id="module-jiuwenswarm-server-runtime-skill"></a>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-server/skill-management`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/send_file_to_user.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`tests/unit_tests/agentserver/test_looks_like_skill_package.py`（files）<br>`tests/unit_tests/test_send_file_session_dedup.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明） | [B_20261224_1416_skill-delivery-metadata](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261224_1416_skill-delivery-metadata.md) | B | 技能包交付前缺少 SKILL.md 元数据校验 | zhangmeiliang | 无独立 D：交付前复用既有导入元数据校验，沿用文件卡片和下载令牌协议。 |
| <a id="module-jiuwenswarm-agents-harness-common-tools-cron"></a><a id="module-jiuwenswarm-agents-harness-code-rails-heartbeat"></a>`cron`（历史登记映射）<br>`agent-server/heartbeat`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`tests/unit_tests/agentserver/test_tool_discovery_language.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/cron`（历史模块声明）<br>`jiuwenswarm/agents/harness/code/rails/heartbeat`（历史模块声明） | [B_20261027_1553_reminder-tool-routing](bugfix/jiuwenswarm/agents/harness/common/tools/cron/B_20261027_1553_reminder-tool-routing.md) | B | Code 模式中文提醒错误路由到 heartbeat | MengHan18 | 无独立 D：针对 Issue 5615 的局部工具选路缺陷修复，无独立设计。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/agents/swarm/group_execution.py`（files）<br>`jiuwenswarm/agents/swarm/group_org_bootstrap.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`tests/agents/swarm/test_group_org_bootstrap.py`（files）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261106_1132_organization-round-cleanup](bugfix/jiuwenswarm/agents/swarm/B_20261106_1132_organization-round-cleanup.md) | B | 组织回合澄清等待、失败尝试与初次建卡取消的收尾修复 | “ZhangRan-Zora | 无独立 D：按 PR 9636 三条检视意见修复既有组织生命周期边界，无独立设计。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/agents/swarm/group_turn.py`（files）<br>`tests/agents/swarm/test_group_turn.py`（files）<br>`jiuwenswarm/agents/swarm`（历史模块声明） | [B_20261130_1717_group-turn-member-mentions](bugfix/jiuwenswarm/agents/swarm/B_20261130_1717_group-turn-member-mentions.md) | B | 群聊轮次校验放行合法群成员显式 @ 走 direct 路由 | weichenhao | 无独立 D：无独立 D：日常明确缺陷修复，对齐 S_02_colleague-swarmchat.md 与 group_role.md 允许群成员通过结构化 mentions 互相唤醒协作的既有契约，同时保持“仅用户消息可触发 Team Organization”的不变量。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/agents/swarm/group_execution.py`（files）<br>`tests/agents/swarm/test_group_turn.py`（files）<br>`tests/agents/swarm/test_group_route.py`（files）<br>`jiuwenswarm/agents/swarm`（历史模块声明） | [B_20261203_2247_policy-flags-per-message](bugfix/jiuwenswarm/agents/swarm/B_20261203_2247_policy-flags-per-message.md) | B | 群聊策略 Rail 的委派与组织决策标志按群消息重置 | yuanyujie1993 | 无独立 D：局部缺陷修复。_deliver_pending_owner_answer 的 docstring 与委派拒绝语义本就按“当前消息”定义，修复只让标志的作用域与之一致，不改变契约。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/agents/swarm/group_task_control.py`（files）<br>`jiuwenswarm/agents/swarm/group_execution.py`（files）<br>`jiuwenswarm/server/runtime/group_execution.py`（files）<br>`tests/unit_tests/server/test_group_task_control.py`（files）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261214_1948_single-expert-pause-resume](bugfix/jiuwenswarm/agents/swarm/B_20261214_1948_single-expert-pause-resume.md) | B | 单专家暂停后旧回合将群聊任务卡改为中断 | weichenhao | D-20261208-0953-swarmchat-subtask-control（非本仓或待定位） |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/agents/swarm/group_chat.py`（files）<br>`jiuwenswarm/server/runtime/group_execution.py`（files）<br>`tests/unit_tests/server/test_group_task_continuation.py`（files）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261214_2013_expert-team-pause-publication](bugfix/jiuwenswarm/agents/swarm/B_20261214_2013_expert-team-pause-publication.md) | B | 专家团暂停时进度回复误作最终交付 | weichenhao | D-20261208-0953-swarmchat-subtask-control（非本仓或待定位） |
| <a id="module-jiuwenswarm-channels-cli"></a>待映射（原声明：`jiuwenswarm/channels/cli`） | `jiuwenswarm/channels/cli/extension.py`（files）<br>`tests/unit_tests/channels/cli/test_extension_read_state.py`（files）<br>`jiuwenswarm/channels/cli`（历史模块声明） | [B_20261216_2042_extension-read-state-installed-paths](bugfix/jiuwenswarm/channels/cli/B_20261216_2042_extension-read-state-installed-paths.md) | B | CLI 扩展 read_state 未校验 installed 元素类型导致后续 TypeError | xiaozou-second | 无独立 D：补全既有协议响应校验分支，不改变正常状态契约，无独立设计。 |
| <a id="module-jiuwenswarm-channels-desktop-electron"></a>`channel-access/desktop`（文档级关联） | `jiuwenswarm/channels/desktop/electron/browser_downloads.cjs`（files）<br>`tests/electron/browser_downloads.test.cjs`（files）<br>`jiuwenswarm/channels/desktop/electron`（历史模块声明） | [B_20261201_1615_browser-download-filename](bugfix/jiuwenswarm/channels/desktop/B_20261201_1615_browser-download-filename.md) | B | 内置浏览器下载记录显示实际保存名 | taozhenyu | 无独立 D：修正现有下载记录的名称展示，沿用 Electron 保存路径和下载记录 IPC 契约。 |
| <a id="module-jiuwenswarm-channels-desktop"></a><a id="module-jiuwenswarm-server-runtime-gateway_adapter"></a>`channel-access`（文档级关联）<br>`channel-access/web-channel`（历史登记映射）<br>`channel-access/desktop`（文档级关联）<br>`agent-server`（历史登记映射） | `jiuwenswarm/common/file_download_token.py`（files）<br>`jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/desktop/desktop_app.py`（files）<br>`jiuwenswarm/channels/desktop/electron/main.cjs`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/workspace_file_adapter.py`（files）<br>`tests/unit_tests/channels/web/test_web_file_download.py`（files）<br>`tests/unit_tests/test_desktop_blob_save.py`（files）<br>`tests/unit_tests/test_desktop_electron_contract.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/channels/desktop`（历史模块声明）<br>`jiuwenswarm/server/runtime/gateway_adapter`（历史模块声明） | [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| <a id="module-scripts"></a>不适用（辅助/治理范围） | `scripts/jiuwenswarm_exe_entry.py`（files）<br>`scripts`（历史模块声明） | [B_20261203_1908_frozen-python-script-import](bugfix/jiuwenswarm/channels/desktop/B_20261203_1908_frozen-python-script-import.md) | B | 桌面 EXE 启动 Python 脚本时恢复同目录导入 | kdgmpw | 无独立 D：局部修复使现有冻结脚本执行入口沿用 Python 的脚本目录搜索行为。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-DesktopBrowserPane"></a>待映射（原声明：`jiuwenswarm/channels/desktop/electron`）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `pyproject.toml`（files）<br>`uv.lock`（files）<br>`jiuwenswarm/channels/desktop/electron/main.cjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/browserReopen.test.mjs`（files）<br>`tests/electron/browser_panels.test.cjs`（files）<br>`jiuwenswarm/channels/desktop/electron`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane`（历史模块声明） | [B_20261208_1357_browser-member-busy](bugfix/jiuwenswarm/channels/desktop/B_20261208_1357_browser-member-busy.md) | B | 集群浏览器任务结束后成员页签持续忙碌 | ShowHsiang | 无独立 D：用户确认 issue 14233 现场分析后要求同步分支并修复，沿用现有生命周期及面板状态契约，无独立设计。 |
| <a id="module-desktop"></a>`channel-access/desktop` | `jiuwenswarm/channels/desktop/electron/app_market_windows.cjs`（files）<br>`tests/electron/app_market_windows.test.cjs`（files） | [B_20261211_1511_app-market-pending-open](bugfix/jiuwenswarm/channels/desktop/B_20261211_1511_app-market-pending-open.md) | B | 应用市场重复打开等待原生窗口实际加载结果 | taozhenyu | 无独立 D：局部修复桌面窗口打开结果，沿用应用市场窗口和导航所有权规约。 |
| `channel-access/desktop`（文档级关联） | `jiuwenswarm/channels/desktop/electron/app_market_windows.cjs`（files）<br>`tests/electron/app_market_windows.test.cjs`（files）<br>`jiuwenswarm/channels/desktop/electron`（历史模块声明） | [B_20261126_1634_desktop-app-permissions](bugfix/jiuwenswarm/channels/desktop/electron/B_20261126_1634_desktop-app-permissions.md) | B | 桌面应用鼠标锁定与全屏权限 | kdgmpw | 无独立 D：局部修复以应用市场分端展示契约和网页版已有权限为依据。 |
| <a id="module-jiuwenswarm-channels-desktop-office_addins"></a>`office-integration`（文档级关联） | `jiuwenswarm/channels/desktop/office_addins/files.py`（files）<br>`tests/unit_tests/test_office_addins.py`（files）<br>`jiuwenswarm/channels/desktop/office_addins`（历史模块声明） | [B_20261128_1728_addin-atomic-write](bugfix/jiuwenswarm/channels/desktop/office_addins/B_20261128_1728_addin-atomic-write.md) | B | Office 加载项文件写入并发与占用失败 | openjiuwen_ai | 无独立 D：局部修复以仓库既有的唯一临时文件 + os.replace 原子写约定为依据，无独立设计。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/frontend/vite.config.ts`（files）<br>`tests/unit_tests/channels/web/test_web_static_cache_headers.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261031_1146_chat-cold-load](bugfix/jiuwenswarm/channels/web/B_20261031_1146_chat-cold-load.md) | B | 会话嵌套路由冷加载白屏修复 | kdgmpw | 无独立 D：对已有静态服务契约的局部修复，与 nginx 的资源别名保持兼容，无独立设计。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/types/cron.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/CronTaskDrawer.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/cronModelSelection.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/wsEventDedup.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/free-models/chatError.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/cronModelSelection.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/modelPicker.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/wsEventDedup.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/chatError.test.mjs`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261102_1104_cron-stable-model-selection](bugfix/jiuwenswarm/channels/web/B_20261102_1104_cron-stable-model-selection.md) | B | 定时任务模型选择丢失稳定 ID 与执行失败报错不可见修复 | kdgmpw | 无独立 D：稳定选择契约（ModelPicker selection/onSelectionChange、CronJob.model_selection、 chat.error 去重窗口）均为既有实现，本次是 cron 抽屉这一旧契约调用方的迁移补接与 去重键缺维修复，无独立设计。 |
| `channel-access/web-channel`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/frontend/vite.config.ts`（files）<br>`tests/unit_tests/test_app_web_raw_file.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261103_1112_raw-file-range-seek](bugfix/jiuwenswarm/channels/web/B_20261103_1112_raw-file-range-seek.md) | B | /file-api/raw-file 不支持 Range 请求导致 design 模式视频预览进度条不可快进 | openjiuwen_ai | 无独立 D：根因与修法均为标准 HTTP 单区间 Range 语义（对齐 gateway 既有 serve_file_chunks 实现），无独立设计。 |
| <a id="module-jiuwenswarm-channels-tui"></a>`channel-access/web-channel`（历史登记映射）<br>`channel-access/tui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/TeamSkillsHubModal/index.tsx`（files）<br>`jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/teamskills.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillHubEndpointContract.test.mjs`（files）<br>`docs/en/SwarmSkills.md`（files）<br>`docs/zh/SwarmSkills.md`（files）<br>`docs/en/Configuration.md`（files）<br>`docs/zh/配置信息.md`（files）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/channels/tui`（历史模块声明） | [B_20261103_1451_hub-default-url-consistency](bugfix/jiuwenswarm/channels/web/B_20261103_1451_hub-default-url-consistency.md) | B | Swarm Skills Hub 默认地址前后端/文档不一致导致回退域名不可达 | openjiuwen_ai | 无独立 D：纯默认值与文档文案对齐修复，无独立设计；后端默认值（hub_client.DEFAULT_HUB_BASE_URL）与 README 已是正确口径。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/CliAuthModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/cliAuthModal.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/hostOAuthConnectorModal.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`docs/zh/MCP配置.md`（files）<br>`docs/en/MCPConfiguration.md`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261116_1652_cli-auth-effect-loop](bugfix/jiuwenswarm/channels/web/B_20261116_1652_cli-auth-effect-loop.md) | B | CLI MCP 授权因父级重渲染重复开窗和请求 | TwZhang | 无独立 D：用户明确授权修复现有 CLI 授权生命周期缺陷，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/sessionMode/commitSessionMode.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/commitSessionMode.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/inputAreaPermissionMerge.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261118_0611_session-mode-switch-retry-and-draft](bugfix/jiuwenswarm/channels/web/B_20261118_0611_session-mode-switch-retry-and-draft.md) | B | Web 会话内模式切换：重试遇忙核对模式，失败不清空已选技能 | Yanqing-Shi | 无独立 D：共享会话检视（2026-11-17）的两个 P2 问题；实现见 F_20261116_1710_web-session-mode-switch，无独立 D。 |
| 不适用（辅助/治理范围）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `tests/unit_tests/common/test_design_data_root_compatibility.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerFileApi.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261125_1146_design-shared-path-regressions](bugfix/jiuwenswarm/channels/web/B_20261125_1146_design-shared-path-regressions.md) | B | Design 公共路径历史回归防护 | Huang, Zeyu | 无独立 D：依据历史 issue 和当前公共路径契约补回归测试，无独立设计方案；不重构产品代码。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-features-sessionAssets"></a>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/sessionAssets/assetReferences.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/sessionAssetReferences.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/sessionAssets`（历史模块声明） | [B_20261126_1036_asset-mention-email-boundary](bugfix/jiuwenswarm/channels/web/B_20261126_1036_asset-mention-email-boundary.md) | B | 素材 @ 引用在邮箱地址中误匹配 | openjiuwen_ai | 无独立 D：前端文本解析边界缺陷，无独立设计方案，按 Issue |
| <a id="module-jiuwenswarm-channels-web-frontend-src-features-groupChat"></a><a id="module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel"></a><a id="module-jiuwenswarm-channels-web-frontend-src-components-ConnectorMarket"></a>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/groupChat/state.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentUploadDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentGroupUploadDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/UploadFileCreateModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/groupChat.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/groupChat`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket`（历史模块声明） | [B_20261126_1055_file-size-unit-rounding](bugfix/jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-access`（文档级补充关联） | `jiuwenswarm/channels/web/frontend/src/EnterpriseEntry.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/enterpriseUserEntry.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261126_1940_enterprise-agent-switch-route](bugfix/jiuwenswarm/channels/web/B_20261126_1940_enterprise-agent-switch-route.md) | B | Open a new conversation after an enterprise Agent switch | linda | 无独立 D：Minimal fix explicitly approved in the task; no separate design document. |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/useHubMarketplace.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/skillPanelGuards.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/skillRebuildWait.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/DefinitionDetailPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-agent-definition-detail.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillPanelGuards.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillRebuildWait.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/agentDefinitionDetailPage.test.mjs`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261126_2042_skill-panel-race-family](bugfix/jiuwenswarm/channels/web/B_20261126_2042_skill-panel-race-family.md) | B | 技能面板过期回写与专家编辑入口断链修复 | gunner_beat | 无独立 D：对技能/专家面板既有交互契约的局部修复（请求-回写时序与 props 传递），无跨模块契约变化，无独立设计。 |
| `channel-access/web-channel`（历史登记映射）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/channels/web/frontend/src/features/ClawHubSearchModal/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/SkillNetSearchModal/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/TeamSkillsHubModal/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/EnterpriseSkillSourcePanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ui/FilePreviewPanel/FilePreviewContent.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-skill-search-races.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/clawHubSearchModal.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillSourceModalsEmbedded.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/enterpriseSourcePanel.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/filePreviewContent.test.mjs`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261126_2214_skill-search-race-family](bugfix/jiuwenswarm/channels/web/B_20261126_2214_skill-search-race-family.md) | B | 在线技能搜索竞态与预览反馈定时器修复 | gunner_beat | 无独立 D：对搜索/预览既有交互契约的局部修复（晚到响应丢弃与定时器互斥），无跨模块契约变化，无独立设计。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/app_web.py`（files）<br>`tests/unit_tests/channels/web/test_web_file_download.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261126_2347_proxy-download-partial-response](bugfix/jiuwenswarm/channels/web/B_20261126_2347_proxy-download-partial-response.md) | B | 代理下载残响应粘包与 AgentOS 下载整包缓存修复 | gunner_beat | 无独立 D：对 /file-api 代理既有行为的局部修复（响应头写出后的失败处理与响应体转发方式），无跨模块契约变化，无独立设计。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-features-reaSetup"></a><a id="module-jiuwenswarm-gateway-channel_manager-web"></a>`channel-access/web-channel/web-ui`（历史登记映射）<br>`rea-integration`（文档级关联）<br>`channel-access/web-gateway`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/reaSetup/ReaSetupPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupProgress.ts`（files）<br>`jiuwenswarm/common/rea_setup.py`（files）<br>`jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`tests/unit_tests/gateway/test_rea_setup_handlers.py`（files）<br>`tests/reaSetupProgress.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/gateway/channel_manager/web`（历史模块声明） | [B_20261127_1021_rea-offline-cancel-recovery](bugfix/jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| <a id="module-jiuwenswarm-server"></a>`channel-access/web-channel/web-ui`（历史登记映射）<br>`rea-integration`（文档级关联）<br>`channel-access/web-gateway`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/reaSetup/ReaSetupPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupProgress.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/reaSetupFilePicker.test.mjs`（files）<br>`jiuwenswarm/common/rea_capability.py`（files）<br>`jiuwenswarm/common/rea_mcp_probe.py`（files）<br>`jiuwenswarm/common/rea_setup.py`（files）<br>`jiuwenswarm/resources/rea/capability-cards.json`（files）<br>`jiuwenswarm/resources/rea/component-manifest.json`（files）<br>`jiuwenswarm/extensions/rea_setup/extension.py`（files）<br>`jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/server/handlers/mcp.py`（files）<br>`jiuwenswarm/server/handlers/mcp_hub.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/mcp/apps.py`（files）<br>`jiuwenswarm/server/runtime/mcp/control.py`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`tests/unit_tests/gateway/test_rea_setup_handlers.py`（files）<br>`tests/unit_tests/test_mcp_apps.py`（files）<br>`tests/reaSetupProgress.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/gateway/channel_manager/web`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明） | [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-ChatPanel"></a>`channel-access/web-channel/web-ui`（历史登记映射）<br>`rea-integration`（文档级关联） | `jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/composerDraftHydrate.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/ReaSetupPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupProgress.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/common/rea_setup.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/newConversationDraftPreserveExports.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillDraftHandoff.test.mjs`（files）<br>`tests/reaSetupProgress.test.mjs`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261130_1120_rea-assigned-issue-closure](bugfix/jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-InteractionSlot"></a><a id="module-jiuwenswarm-resources-rea"></a>`channel-access/web-channel/web-ui`（历史登记映射）<br>`rea-integration`（文档级关联）<br>`channel-access/web-gateway`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/channels/web/frontend/src/components/InteractionSlot/InteractionPrompt.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/ReaSetupPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetup.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupProgress.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/types.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/interactionPromptAnswers.test.mjs`（files）<br>`jiuwenswarm/common/rea_capability.py`（files）<br>`jiuwenswarm/common/rea_mcp_probe.py`（files）<br>`jiuwenswarm/common/rea_setup.py`（files）<br>`jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py`（files）<br>`jiuwenswarm/resources/rea/capability-cards.json`（files）<br>`jiuwenswarm/resources/rea/component-manifest.json`（files）<br>`tests/reaSetupProgress.test.mjs`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/InteractionSlot`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/gateway/channel_manager/web`（历史模块声明）<br>`jiuwenswarm/resources/rea`（历史模块声明） | [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/FreeModelsSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/i18nLocales.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales`（历史模块声明） | [B_20261201_1510_free-model-quota-label](bugfix/jiuwenswarm/channels/web/B_20261201_1510_free-model-quota-label.md) | B | 免费模型额度标签写明为剩余额度 | weixin_44262710 | 无独立 D：仅修正现有免费模型卡片的额度文案歧义，不涉及新契约，无独立设计。 |
| `channel-access/web-channel`（历史登记映射）<br>`office-integration`（文档级关联） | `jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/pane_logins.py`（files）<br>`jiuwenswarm/channels/desktop/office_addins/__init__.py`（files）<br>`jiuwenswarm/channels/desktop/office_addins/listener.py`（files）<br>`tests/unit_tests/channels/web/test_app_web_pane_login.py`（files）<br>`packages/jiuwenswarm-office-addin/src/clientAttachment.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/sessionFacade.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/paneController.ts`（files）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/channels/desktop/office_addins`（历史模块声明） | [B_20261201_1720_pane-borrows-desktop-login](bugfix/jiuwenswarm/channels/web/B_20261201_1720_pane-borrows-desktop-login.md) | B | Office 侧边栏连接不带登录身份，登录送的免费模型不可选 | zhiwen | 无独立 D：网关按握手读取登录身份的既有约定不变；桌面本地服务在转发侧边栏握手时补上桌面窗口的登录。无独立设计文档，取舍记录在本文。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUISplashGate.css`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261201_1756_startup-spinner-reduced-motion](bugfix/jiuwenswarm/channels/web/B_20261201_1756_startup-spinner-reduced-motion.md) | B | 关闭 Windows 动画效果后启动加载圆圈停转 | Song Haoran | 无独立 D：沿用现有启动流程，修复首屏交接时的加载反馈。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/ConfirmDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/common/ConfirmDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/ConfirmDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/CliAuthModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/ConnectTokenModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/UploadFileCreateModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/CronTaskDrawer.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/pluginMineActions.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/themedPanels.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/themedPanels.html`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/themedPanels.tsx`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261202_1118_system-plugin-version-confirm-contrast](bugfix/jiuwenswarm/channels/web/B_20261202_1118_system-plugin-version-confirm-contrast.md) | B | 系统插件版本切换确认框在壁纸上难以辨认 | Song Haoran | 无独立 D：确认框沿用主题卡片色，只调整面板底色的透明度。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/registry/pluginSettingsCatalog.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/registry/usePluginSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/extensionsV2Api.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/webuiComponents.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/pluginSettingsCatalogCache.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/pluginSettingsPage.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261202_1458_plugin-settings-menu-cache](bugfix/jiuwenswarm/channels/web/B_20261202_1458_plugin-settings-menu-cache.md) | B | 返回设置时插件菜单延迟出现 | Song Haoran | 无独立 D：沿用 S_18 设置目录契约，调整宿主前端持有目录的生命周期。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/artifactListDom.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261204_0130_artifact-download-keyboard](bugfix/jiuwenswarm/channels/web/B_20261204_0130_artifact-download-keyboard.md) | B | 产物列表下载按钮的键盘操作触发预览 | taozhenyu | 无独立 D：修复产物行的事件处理范围，沿用原生按钮动作和现有预览、下载流程。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/McpDetailPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/mcpUnbindConfirm.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-mcp-unbind-confirm.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261208_1105_mcp-unbind-confirm-wording](bugfix/jiuwenswarm/channels/web/B_20261208_1105_mcp-unbind-confirm-wording.md) | B | 自定义连接器解绑确认弹窗飞行中翻成卸载文案修复 | yuhaiquan | 无独立 D：沿用 2026-08-19 按钮矩阵既定语义（解绑=disconnect 可重连、断联态卸载=delete_custom 不可逆），仅修弹窗语义来源，无独立 D。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/app_web.py`（files）<br>`tests/unit_tests/channels/web/test_web_file_api_errors.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261210_1038_file-api-root-canonicalization](bugfix/jiuwenswarm/channels/web/B_20261210_1038_file-api-root-canonicalization.md) | B | file-api allowlist 根未 canonical 化，数据目录非规范形态时 auto-harness/.organizations 全 403 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视 A-C5，后端棒）执行，无新增设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/MultimodalModelsSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/multimodalModelDialog.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models`（历史模块声明） | [B_20261214_1013_multimodal-card-action-tooltips](bugfix/jiuwenswarm/channels/web/B_20261214_1013_multimodal-card-action-tooltips.md) | B | 多模态模型卡片修改和删除按钮补充悬停提示 | weixin_44262710 | 无独立 D：仅补齐现有多模态模型卡片图标按钮缺失的原生 title 悬停提示，不涉及新契约，无独立设计。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/teamMemberExecutionMerge.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamOrganization/memberToolEvents.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/browserAgentActivity.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/TeamMembersPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/AgentDetailModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/TeamEventGroupDisplay.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamMemberExecutionMerge.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/browserAgentActivity.test.mjs`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261214_1205_team-execution-events-indexed-store](bugfix/jiuwenswarm/channels/web/B_20261214_1205_team-execution-events-indexed-store.md) | B | 团队成员执行事件去掉 300 全局截断并改为按成员索引存储 | weixin_44262710 | 无独立 D：修复团队成员执行事件全局 300 上限导致的工具调用计数不增反减缺陷，并将前端存储重构为按 id 与成员索引的结构（P0 + P1），不涉及前后端协议变更（P2 按需分页与虚拟化另行立项）。 |
| `channel-access/web-channel`（历史登记映射） | `jiuwenswarm/channels/web/memory_portal_proxy.py`（files）<br>`tests/unit_tests/channels/web/test_memory_portal_proxy.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261217_1458_memory-portal-video-proxy](bugfix/jiuwenswarm/channels/web/B_20261217_1458_memory-portal-video-proxy.md) | B | 同源 Portal 代理漏转发视频资源接口导致视频记忆入口隐藏 | ToNy_St4rk | 无独立 D：对现有同源 Portal 接入契约的局部修复，沿用 Memory 视频资源 HTTP 协议，无独立设计。 |
| <a id="module-web-ui"></a>`channel-access/web-channel/web-ui` | `jiuwenswarm/channels/web/frontend/src/features/tool-events/toolEventNormalizer.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolEventNormalizer.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files） | [B_20261224_2002_symphony-mermaid-labels](bugfix/jiuwenswarm/channels/web/B_20261224_2002_symphony-mermaid-labels.md) | B | 编排流程图遇到带引号的节点标签时回退为源码 | lin-xiaoyu | 无独立 D：修复既有编排工具结果的前端展示，沿用 planned_graph 数据格式，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/stores/teamSliceApply.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/teamSelectorStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamSliceApply.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261030_1250_org-snapshot-removes-mirrored-workers](bugfix/jiuwenswarm/channels/web/frontend/B_20261030_1250_org-snapshot-removes-mirrored-workers.md) | B | 组织 UI 快照投影整表覆盖导致镜像 workflow worker 从成员面板消失 | xiajing | 无独立 D：对既有"快照完整替换"契约（跨 Team 切换不串数据）的成员级例外修复，属 F_20261027_1026 特性线的验证期 bugfix，无独立设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/CronPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/CronTaskDrawer.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/drawerSubmitGuard.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/cronDrawerSubmitGuard.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261113_1416_cron-drawer-double-submit](bugfix/jiuwenswarm/channels/web/frontend/B_20261113_1416_cron-drawer-double-submit.md) | B | 定时任务抽屉确认按钮无提交中防护，慢响应窗口内双击创建重复任务 | gunner_beat | 无独立 D：交互层缺陷修复，复用同仓库 HeartbeatPanel 既有 submitting 机制，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelAdapters.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelReasoning.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelValidation.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/modelReasoning.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/modelSettings.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models`（历史模块声明） | [B_20261116_1636_custom-model-reasoning-policy](bugfix/jiuwenswarm/channels/web/frontend/B_20261116_1636_custom-model-reasoning-policy.md) | B | 自定义模型误展示推理配置修复 | lizhiyuan | 无独立 D：用户已确认的既有设置页能力边界收敛；不新增模型发现或跨仓接口，属于局部回归修复。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/model-management`（文档级关联） | `jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelsSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/OutputTokenField.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/OutputTokenField.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/outputTokens.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelAdapters.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelValidation.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsContract.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/index.ts`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/config_panel/models_handlers.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/modelSettings.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/settingsRefactor.test.mjs`（files）<br>`tests/unit_tests/common/test_config_validate_model_mcc.py`（files）<br>`tests/unit_tests/gateway/test_app_web_handlers.py`（files）<br>`tests/unit_tests/test_model_resource_fixes.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明） | [B_20261117_1727_model-output-token-limit](bugfix/jiuwenswarm/channels/web/frontend/B_20261117_1727_model-output-token-limit.md) | B | 模型单次最大输出配置修复 | lizhiyuan | 无独立 D：用户在本轮会话确认的模型设置范围调整，未形成独立设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/free-models/chatError.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/chatError.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webSocketStreamBoundary.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261118_1055_worker-close-after-final-error](bugfix/jiuwenswarm/channels/web/frontend/B_20261118_1055_worker-close-after-final-error.md) | B | 任务正常收尾后 worker 关闭被渲染为对话错误 | openjiuwen_ai | 无独立 D：只在 Web 前端区分「本轮已收尾」与「处理中失败」，不改 supervisor/gateway 的错误码与生命周期协议；无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useSidebarMenu.tsx`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261118_1527_session-delete-plan-runtime](bugfix/jiuwenswarm/channels/web/frontend/B_20261118_1527_session-delete-plan-runtime.md) | B | 侧边栏删除会话漏清 planStore runtime，Plan 模式状态在内存永久残留 | gunner_beat | 无独立 D：会话生命周期清理的一致性补齐，复用 usePlanStore 既有 removeRuntime，无独立设计文档。缺陷检视清单 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/tool-events/toolEventNormalizer.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolEventNormalizer.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/videoMemoryToolLifecycle.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/videoMemoryToolExports.ts`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261119_1039_video-memory-submit-pending](bugfix/jiuwenswarm/channels/web/frontend/B_20261119_1039_video-memory-submit-pending.md) | B | 视频记忆任务 pending 导致提交工具持续执行中 | ToNy_St4rk | 无独立 D：现有工具结果状态的局部修复，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/chatTerminalReasoningClose.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261119_1150_chat-terminal-reasoning-close](bugfix/jiuwenswarm/channels/web/frontend/B_20261119_1150_chat-terminal-reasoning-close.md) | B | 消息出错后思考段不收口，「思考中…」永久转圈直到下次发消息 | gunner_beat | 无独立 D：交互层缺陷修复，复用同文件 chat.processing_status(false) 分支已有的「终态兜底收口」口径（幂等空操作），无独立设计文档。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-ui-EntityHeader"></a>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ui/EntityHeader/EntityHeader.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ui/EntityHeader/EntityHeader.css`（files）<br>`jiuwenswarm/channels/web/frontend/tests/entityHeaderTags.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ui/EntityHeader`（历史模块声明） | [B_20261120_1024_entity-header-tag-overflow](bugfix/jiuwenswarm/channels/web/frontend/B_20261120_1024_entity-header-tag-overflow.md) | B | 实体头部标签溢出处理 | 待确认 | 无独立 D：按用户确认的 jiuwenclaw 修复方案迁入同源缺陷修复，无独立设计文档。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-SkillPanel"></a>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillToasts.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/ClawHubSearchModal/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/TeamSkillsHubModal/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/OnlineSkillSearchPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/EnterpriseSkillSourcePanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/SkillNetSearchModal/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillInstallToast.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel`（历史模块声明） | [B_20261121_1529_skill-install-toast-display-name-width](bugfix/jiuwenswarm/channels/web/frontend/B_20261121_1529_skill-install-toast-display-name-width.md) | B | 技能安装成功提示显示英文 slug 与提示条固定过宽修复 | yuhaiquan | 无独立 D：由 issue |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageList.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/VirtualTimeline.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SessionsPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/chatTimeline/sessionViewportCache.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/archivedTasks/ArchivedTasksSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useSidebarMenu.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/sessionViewportCache.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/sessionViewportLifecycle.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/virtualTimeline.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261125_1157_chat-session-viewport-restore](bugfix/jiuwenswarm/channels/web/frontend/B_20261125_1157_chat-session-viewport-restore.md) | B | 跨主导航返回会话时恢复阅读位置 | taozhenyu | 无独立 D：局部体验缺陷修复，沿用现有虚拟时间线和会话滚动恢复契约，无独立设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamLeaderMessages.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/wsEventDedup.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/fileDownloadDedup.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamLeaderMessages.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/wsEventDedup.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261126_1221_team-file-card-duplicate](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_1221_team-file-card-duplicate.md) | B | 团队模式 chat.file 二次投递使文件卡片重复渲染为两张 | chen hui | 无独立 D：事件时序契约缺陷修复，无独立 D；依据前端 team-leader 消息按 teamStream.requestId 关联的既有契约与各事件处理器的去重守卫约定。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/settings/modules/channels/useChannelForm.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/channels/useSettingsChannelsController.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/channels/useChannelControllersStatus.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/channels/SettingsChannelsPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/channels/SettingsChannelsPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/channels/components/ChannelConfigDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/channels/components/ChannelErrorBars.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/settingsChannelsErrorFeedback.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-channels-error-feedback.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261126_1420_channel-settings-failure-feedback](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_1420_channel-settings-failure-feedback.md) | B | 渠道设置页保存/加载失败反馈缺失——保存失败零提示、单渠道加载失败整列表永久骨架 | gunner_beat | 无独立 D：交互反馈层缺陷修复，复用 FormDialog 既有 status 插槽与骨架/横幅/toast 三层反馈位，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/agentGroupManagement.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/agentGroupUninstall.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261126_2000_agent-mgmt-confirm-dialog-i18n](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_2000_agent-mgmt-confirm-dialog-i18n.md) | B | 专家团卸载与专家删除确认框原生 window.confirm 按钮文案无法随应用 i18n 切换 | whds5279 | 无独立 D：交互层缺陷修复，复用既有 ConfirmDialog 组件与 agentManagement.confirm / common.cancel\|confirm\|loading 文案契约，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/sidebarModel.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/message.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/historyRestorePagination.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261127_1515_restore-chat-error-indicator](bugfix/jiuwenswarm/channels/web/frontend/B_20261127_1515_restore-chat-error-indicator.md) | B | 恢复失败轮次的会话侧栏错误标记 | lizhiyuan | 无独立 D：复用现有 chat.error 事件和侧栏失败状态，修复历史恢复遗漏。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ExternalCliAgentsSection.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ui/Switch/Switch.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ui/Switch/Switch.css`（files）<br>`jiuwenswarm/channels/web/frontend/tests/externalCliInstallState.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261128_0922_external-cli-switch-save-loading](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_0922_external-cli-switch-save-loading.md) | B | 三方 CLI agent 开关保存往返期间仅置灰无处理中反馈，被读成状态延迟 | yuhaiquan | 无独立 D：由 GitCode issue |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillGraphTab.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/skillRetrievalStatus.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillGraphPanel.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261128_1027_skill-graph-disabled-state](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_1027_skill-graph-disabled-state.md) | B | 技能图谱开关关闭时的页面误报 | lin-xiaoyu | 无独立 D：按现有编排开关和技能检索状态契约修复 Web 消费方。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-team`（文档级补充关联） | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamSidebarSpinIdleSync.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261128_1659_team-sidebar-spin-idle-sync](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_1659_team-sidebar-spin-idle-sync.md) | B | 专家团结束后侧栏空转——metadata idle 强制灭本地处理中灯 | zhangxiangyu52 | 无独立 D：事件丢帧 / 守卫过严导致的运行态校正缺口修复，无独立 D；依据既有 session.get_metadata 运行态校正与 chat.processing_status 终态契约。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ModelPicker/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/free-models/campaign.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/free-models/campaignError.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/FreeModelsSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/authClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/authStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/freeModelCampaignError.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261130_0936_free-model-campaign-error-display](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_0936_free-model-campaign-error-display.md) | B | 免费模型配置获取失败被误报为“活动已结束”——四态横幅与错误分类修复 | weixin_44262710 | 无独立 D：前端展示层缺陷修复，复用现有免费模型横幅、authStore 与模型选择器；无独立设计文档。社区 issue |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/common/ConfirmDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-agent-uninstall-confirm.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/agentUninstallConfirm.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel`（历史模块声明） | [B_20261130_1120_agent-uninstall-confirm](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1120_agent-uninstall-confirm.md) | B | 专家详情页卸载缺二次确认 | gunner_beat | 无独立 D：对既有确认弹窗契约的局部补齐（卸载入口对齐既有确认模式），无跨模块契约变化，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/PluginDetailPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-plugin-uninstall-confirm.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/pluginUninstallConfirm.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket`（历史模块声明） | [B_20261130_1129_plugin-uninstall-confirm-busy](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1129_plugin-uninstall-confirm-busy.md) | B | 插件卸载确认弹窗飞行中可重复提交 | gunner_beat | 无独立 D：对既有确认弹窗契约的局部补齐（busy 透传对齐 MCP 详情页同款），无跨模块契约变化，无独立设计。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`tests/unit_tests/agentserver/test_session_pause_persist.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerEntry.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerEntry.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261130_1450_design-paused-follow-up](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1450_design-paused-follow-up.md) | B | Design 暂停后追加消息，完成后画布仍只读 | Huang, Zeyu | 无独立 D：修复已有 Design 回合与画布编辑锁的状态衔接。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/webui/presentation/PresentationLauncher.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/presentation/launcherState.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/presentationLauncherObstacle.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261201_1423_launcher-composer-overlap](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1423_launcher-composer-overlap.md) | B | 应用形态悬浮启动器遮挡会话输入框的发送按钮与模型选择器 | weixin_44262710 | 无独立 D：复用悬浮启动器既有的视口约束与拖动持久化契约，新增基于控件自标记的角位避让，不改拖动位置语义。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-CronPanel"></a>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/components/CronPanel`） | `jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/ScheduleEditor.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/cronScheduleEditor.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel`（历史模块声明） | [B_20261201_1753_cron-expression-tab-draft](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1753_cron-expression-tab-draft.md) | B | 定时任务切换执行计划标签时恢复手写 Cron 表达式 | taozhenyu | 无独立 D：补齐执行计划编辑器的标签页草稿行为，沿用已有表单和调度协议。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/TrajectoryAnalysisPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/usePluginTrajectorySelection.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/iframeMessageBridge.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIInstanceView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiIframe/Iframe.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiIframe/WebUIIframe.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/renderer/types.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/webuiComponents.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261201_1918_iframe-bridge-session-isolation](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1918_iframe-bridge-session-isolation.md) | B | 插件桥接来源校验及轨迹选择会话隔离修复 | wangcan103 | 无独立 D：根据用户确认的四条检视意见修复现有宿主集成，无独立设计文档。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-ArtifactsPanel"></a>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel`） | `jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/spreadsheetWorkbookParser.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/spreadsheetPreview.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel`（历史模块声明） | [B_20261202_0806_xlsx-preview-timezone](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_0806_xlsx-preview-timezone.md) | B | XLSX 产物预览保留工作簿中的日期时间 | taozhenyu | 无独立 D：XLSX 预览中日期序列的局部格式化修复，沿用现有预览入口和工作簿格式。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-AppMarketPanel"></a><a id="module-jiuwenswarm-channels-web-frontend-src-components-UpdatePanel"></a><a id="module-jiuwenswarm-channels-web-frontend-src-components"></a><a id="module-jiuwenswarm-channels-web-frontend-src-features-designer-components"></a><a id="module-jiuwenswarm-channels-web-frontend-src-features-workspace"></a>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane/DownloadPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/UpdatePanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ExternalCliInstallProgress.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerAssetsPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/workspace/workspaceApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/updatePanel.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/workspaceStore.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/UpdatePanel`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/components`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/workspace`（历史模块声明） | [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/tests/chatLayoutReference.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261202_1139_composer-model-name-overflow](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1139_composer-model-name-overflow.md) | B | 过长模型名称撑破输入框操作行并挤压发送按钮 | weixin_44262710 | 无独立 D：纯前端弹性布局缺陷修复，约束模型选择器宽度并固定图标按钮尺寸，不新增组件或状态。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/stores/todoStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/todoTerminalSettle.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/CompactTaskList.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/TaskPlanningPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/todoSettleRunning.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/todoTerminalSettle.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/todoTerminalSettleGuard.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/todoTerminalSettleExports.ts`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261202_1208_todo-progress-stuck](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1208_todo-progress-stuck.md) | B | 对话结束后右侧「最近任务」进度条永久旋转：todo 终态无收敛写入点 | ZHANgPP_ | 无独立 D：依据会话轨迹（history.jsonl）、gateway 日志与前端源码定位；修复范围限定前端 todo 终态收敛与渲染门控。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-session-error-lifecycle.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/sessionErrorLifecycle.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261202_1530_session-error-lifecycle](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1530_session-error-lifecycle.md) | B | 会话条目红叹号在任务成功收尾后不消失——会话级错误的四处收尾清理修复 | gunner_beat | 无独立 D：前端展示层缺陷修复，复用现有 setSessionError / sidebar indicator 数据链；无独立设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-team`（文档级补充关联） | `jiuwenswarm/channels/web/frontend/src/services/sessionLive.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/sessionLive.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261202_1811_team-turn-end-history-replay-timeline](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1811_team-turn-end-history-replay-timeline.md) | B | 集群轮末历史回放抹掉实时 team 成员消息时间线 | weixin_44262710 | 无独立 D：前端历史回放合并策略修复，复用现有 team 消息形态与 history 恢复路径，无独立设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/interruptSettleGuard.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/wsEventDedup.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/wsEventDedup.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/interruptSettleGuard.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webClientRuntimeAck.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamLiveRecovery.test.mjs`（files）<br>`jiuwenswarm/server/worker/event_store.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`tests/unit_tests/agentserver/test_worker_question_recovery.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261203_1615_team-round-status-owner](bugfix/jiuwenswarm/channels/web/frontend/B_20261203_1615_team-round-status-owner.md) | B | Team 终态恢复与下一轮状态归属修复 | 刘瑜 | 无独立 D：修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelsSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelGroupsSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/modelGroupsSettings.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/modelSettings.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models`（历史模块声明） | [B_20261207_1055_models-group-default-feedback](bugfix/jiuwenswarm/channels/web/frontend/B_20261207_1055_models-group-default-feedback.md) | B | 模型组设为默认保存失败静默吞与保存后目录刷新竞态 | gunner_beat | 无独立 D：对既有模型设置保存链路的局部缺陷修复（失败反馈就近可见 + 刷新守卫对齐 loadModels 既有模式），无跨模块契约变化，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-input-area-permission-merge.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/inputAreaPermissionMerge.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261208_0917_design-landing-model-validation-draft](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_0917_design-landing-model-validation-draft.md) | B | 设计欢迎页在模型校验期间丢失编辑 | xiaoxd16 | 无独立 D：修复沿用设计欢迎页首条提示一次提交的既有交互约定。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-components-PersonalContext-AddContentDrawer-tsx"></a><a id="module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowGraphView-tsx"></a><a id="module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowTreeView-tsx"></a><a id="module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel-index-tsx"></a><a id="module-jiuwenswarm-channels-web-frontend-src-components-SkillGraphPanel-index-tsx"></a>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx`（历史模块声明） | [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillCardExport.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261208_1109_skill-card-export-entry](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1109_skill-card-export-entry.md) | B | 「我的技能」卡片缺少导出入口（仅详情页可导出） | zhuxiangju | 无独立 D：常规前端缺陷修复，复用既有统一资产导出（assets.export）与详情页菜单约定，无独立 D 文档。 |
| `channel-access/web-channel`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/toolRevert/RevertPlanView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/toolRevert/toolRevertApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolRevertPanel.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolRevertResult.test.mjs`（files）<br>`jiuwenswarm/server/runtime/tool_revert_runtime.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/tool_revert_adapter.py`（files）<br>`tests/unit_tests/test_tool_revert_web_requests.py`（files）<br>`tests/unit_tests/test_tool_revert_runtime.py`（files）<br>`docs/zh/项目与会话管理.md`（files）<br>`docs/en/Project-Session-Management.md`（files）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261209_0843_revert-panel-and-request-errors](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_0843_revert-panel-and-request-errors.md) | B | 撤销面板的取消与入口、标点和原因的语言、请求错误码 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/scripts/test-input-area-permission-merge.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/inputAreaPermissionMerge.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261209_0915_queue-edit-draft-skills](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_0915_queue-edit-draft-skills.md) | B | 编辑排队任务后下一条消息携带旧草稿技能 | xiaoxd16 | 无独立 D：队列编辑恢复任务正文及原有技能标签，附件仍须经确认舍弃。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/services/requestId.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/requestId.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261209_0945_web-request-id-collision](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_0945_web-request-id-collision.md) | B | Web 多页面并发请求 ID 撞号导致 session.get_metadata 被拒、模式误显示为单 Agent | zhuxiangju | 无独立 D：常规前端缺陷修复，不改变请求 ID 的使用契约（仍以 req_ 开头的不透明字符串），无独立 D 文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/usePendingConnectorFlow.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/McpPickerDrawer.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ExtensionPickerPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/pendingConnectorFlow.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261209_1555_mcp-connect-flow-single-flight](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_1555_mcp-connect-flow-single-flight.md) | B | MCP 连接续跑流程无并发守卫，两条 connectNext 链交错静默漏连 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 首项 B-M8）执行，无新增设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/RealtimeModelDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/MultimodalModelDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/multimodalModelDialog.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models`（历史模块声明） | [B_20261209_1758_realtime-config-validation](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_1758_realtime-config-validation.md) | B | 实时全双工配置在保存前显示重名和必填校验 | yzdnh123 | 无独立 D：按用户要求沿用配置界面的 Form 字段错误，不另建报错系统。 |
| <a id="module-jiuwenswarm-extensions_v2"></a>`channel-access/web-channel`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/extensions_v2`） | `jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/webui_startup.py`（files）<br>`jiuwenswarm/extensions_v2/manifest_io.py`（files）<br>`jiuwenswarm/extensions_v2/management/containers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIAppRoot.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUISplashGate.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/splash/controller.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/splash/launch.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/WebUIExtensionRoot.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/readInstalledExtensions.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/webuiRegistry.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiDevelopIntegration.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiExtensionLifecycle.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiDevServer.test.mjs`（files）<br>`tests/unit_tests/channels/web/test_app_web_splash_hint.py`（files）<br>`tests/integration/test_webui_background_publication.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/extensions_v2`（历史模块声明） | [B_20261211_1843_webui-single-startup-splash](bugfix/jiuwenswarm/channels/web/frontend/B_20261211_1843_webui-single-startup-splash.md) | B | WebUI 开场先于工作台配置，单次启动只选一个动画 | xiaoyao42 | 无独立 D：依据明确的网页开场时序和优先级要求修复，沿用现有清单与插件宿主，无独立设计。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-features-designer"></a>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/features/designer`） | `jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerChatPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerMentions.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerMentions.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer`（历史模块声明） | [B_20261214_0918_designer-mention-scroll](bugfix/jiuwenswarm/channels/web/frontend/B_20261214_0918_designer-mention-scroll.md) | B | 设计模式使用方向键时保持高亮素材可见 | xiaoxd16 | 无独立 D：恢复现有键盘选择的可见性，沿用素材过滤、排序、数量上限和插入规则。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillPanelWidgets.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillDetailView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillSynthesizeTooltipLifecycle.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261214_1138_skill-tooltip-stale-lifecycle](bugfix/jiuwenswarm/channels/web/frontend/B_20261214_1138_skill-tooltip-stale-lifecycle.md) | B | 悬停中卸载的合成按钮把 fixed tooltip 永久留在屏幕上 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 B-L9②）执行，无新增设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/personalContextAddContentDateRange.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261214_1525_calendar-modal-month-reset](bugfix/jiuwenswarm/channels/web/frontend/B_20261214_1525_calendar-modal-month-reset.md) | B | 日期范围日历翻月后关闭再打开不回当前月，翻页状态跨开关残留 | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批7 B-L9④）执行，无新增设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts`（files）<br>`jiuwenswarm/server/runtime/mcp/state_store.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/connectorStoreFriendlyErrors.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/connectorStoreSilentRefresh.test.mjs`（files）<br>`tests/unit_tests/agentserver/mcp/test_mcp_state_store.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261214_2132_connector-connect-failure-visibility](bugfix/jiuwenswarm/channels/web/frontend/B_20261214_2132_connector-connect-failure-visibility.md) | B | 连接器连接失败可见化三连修复（失败红提示/探测期卡片可见/失败态不被刷新冲掉） | joker320 | 无独立 D：对齐 install() 既有失败态约定与后端 connect_failed 响应契约的局部修复。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/connectorStoreDetailCache.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261215_0852_connector-detail-cache-after-save](bugfix/jiuwenswarm/channels/web/frontend/B_20261215_0852_connector-detail-cache-after-save.md) | B | 自定义连接器保存后 detail 缓存不失效，详情页与编辑表单回填旧值 | joker320 | 无独立 D：补齐 invalidateDetail 注释既有操作清单在 registerCustom 的漏调，无独立设计。 |
| 待映射（原声明：`jiuwenswarm/channels/web/frontend/src/features/designer`） | `jiuwenswarm/channels/web/frontend/src/features/designer/designerAssetUrl.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/components/nodes/designerNodes.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/components/nodes/DesignerAudioPreview.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerAudioPreview.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer`（历史模块声明） | [B_20261215_1021_design-audio-preview-rerun-playback](bugfix/jiuwenswarm/channels/web/frontend/B_20261215_1021_design-audio-preview-rerun-playback.md) | B | 设计模式音频预览：重跑换源时丢失播放点击或误恢复播放 | BarakeelFanseuKamhoua | 无独立 D：只调整媒体节点缓存键状态机和音频预览播放意图的清理时机，不改动画布布局、节点生成链路和互斥播放仲裁。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-styles"></a><a id="module-jiuwenswarm-channels-web-frontend-src"></a>待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/styles`）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src`） | `jiuwenswarm/common/system_plugin_recovery_sidecar.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/styles/foundation.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/index.css`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/styles`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src`（历史模块声明） | [B_20261215_1242_prefer-system-ui-font](bugfix/jiuwenswarm/channels/web/frontend/B_20261215_1242_prefer-system-ui-font.md) | B | 界面字体改为系统 UI 优先并移除全局负字距 | yuhaiquan | 无独立 D：按外部字体显示优化提案与 WorkBuddy 同机对比结论直接实施，无独立设计文档；取舍决策记录于正文。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/RegisterMcpPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/connectorStoreEditToast.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261215_1612_connector-edit-success-toast](bugfix/jiuwenswarm/channels/web/frontend/B_20261215_1612_connector-edit-success-toast.md) | B | 自定义连接器编辑保存成功 Toast 恒提示"已创建成功"，文案不分编辑/创建场景 | joker320 | 无独立 D：对齐 successKey 常量表既有分场景 i18n 文案键惯例的局部修复，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/connectorStoreDetailCache.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261215_1940_connector-register-connect-background](bugfix/jiuwenswarm/channels/web/frontend/B_20261215_1940_connector-register-connect-background.md) | B | 连接器保存同步等待 connect 阻塞界面，感知"保存不起" | joker320 | 无独立 D：复用 connect() 既有状态机把 registerCustom 的自动连接后台化的局部修复，无独立设计。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/agentFilePreviewRetry.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261217_2012_expert-plaza-search](bugfix/jiuwenswarm/channels/web/frontend/B_20261217_2012_expert-plaza-search.md) | B | 专家广场按关键词搜索时混入无关的已安装专家 | dingchi | 无独立 D：修复现有广场搜索与个人目录的展示边界，沿用 agent_templates.list 契约，无独立设计。 |
| <a id="module-extension-webui"></a>`channel-access/web-channel/web-ui`<br>`extension-runtime/extension-webui` | `jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/appearance/appearance.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/appearance/derive.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/index.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/styles/themes/default/light.css`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/gatewayAppearanceCases.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs`（files） | [B_20261221_1625_theme-surface-slots](bugfix/jiuwenswarm/channels/web/frontend/B_20261221_1625_theme-surface-slots.md) | B | 主题壁纸下项目目录条透明度与输入框不一致，侧栏、悬停和对话气泡不跟随主题 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 的配色部件，只扩展其 tokens 白名单并修正样式读取的变量，无独立 D。 |
| 待映射（原声明：`jiuwenswarm/channels/web/frontend/src/features/designer`） | `jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerChatPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerEntry.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerReferences.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/taskFullDuplexRuntimeStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerDuplex.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerEntry.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/taskDuplexLifecycle.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appDesignerMoaRouting.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer`（历史模块声明） | [B_20261222_1534_designer-chat-drafts](bugfix/jiuwenswarm/channels/web/frontend/B_20261222_1534_designer-chat-drafts.md) | B | Keep unsent Designer chat drafts with their canvas session | BarakeelFanseuKamhoua | 无独立 D：Reuse the existing in-memory chat session lifecycle. |
| `channel-access/web-channel/web-ui` | `jiuwenswarm/channels/web/frontend/src/assets/rea/step-call.png`（files）<br>`jiuwenswarm/channels/web/frontend/src/assets/rea/step-enhance.png`（files）<br>`jiuwenswarm/channels/web/frontend/src/assets/rea/step-install.png`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetup.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/rsi/styles/rsi.css`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs`（files） | [B_20261222_1604_rsi-rea-theme-background](bugfix/jiuwenswarm/channels/web/frontend/B_20261222_1604_rsi-rea-theme-background.md) | B | 主题壁纸下 RSI 与逆向工程页面不显示背景，抽屉和全屏画布透出下层内容 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 的半透明派生，只把两个页面写死的颜色改为读取已有的表面变量，无独立 D。 |
| `channel-access/web-channel/web-ui` | `jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/PersonalContext/GraphPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/PersonalContext/Intro.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/PersonalContext/ServicesPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/PersonalContext/index.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/memory/MemoryPage.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/memory/MemoryPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/memory/portalClipboard.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/memory/portalDocument.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/memory/portalSurface.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/personalContextSurfaces.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/portalSurface.test.mjs`（files） | [B_20261222_1803_knowledge-memory-theme-background](bugfix/jiuwenswarm/channels/web/frontend/B_20261222_1803_knowledge-memory-theme-background.md) | B | 主题壁纸下知识页与记忆管理页不显示背景 | Song Haoran | 无独立 D：沿用 agent-gateway Extension V2 受控外观规约 S_08 的半透明派生，知识页改读已有的表面变量，记忆页把同一组变量传给内嵌的 Portal 文档，无独立 D。 |
| `channel-access/web-channel/web-ui` | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/state/createConversationSession.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/createConversationSession.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/i18nLocales.test.mjs`（files） | [B_20261222_1818_capacity-notice-on-session-create](bugfix/jiuwenswarm/channels/web/frontend/B_20261222_1818_capacity-notice-on-session-create.md) | B | 并发名额已满时新建对话只提示创建失败，不给容量原因 | wangmingqi | 无独立 D：只在 Web 界面给已有的容量类错误补一条可辨认的提示，不改前后端契约，无独立设计。 |
| `agent-server/model-management`（文档级关联） | `jiuwenswarm/common/config.py`（files）<br>`tests/unit_tests/test_model_resource_fixes.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261120_1735_upsert-empty-temperature](bugfix/jiuwenswarm/common/B_20261120_1735_upsert-empty-temperature.md) | B | models.upsert 将空串 temperature 原样落库，与文档约定的空串转 null 不符 | openjiuwen_ai | 无独立 D：仅统一 upsert 与 replace_all 对空串 temperature 的归一化口径，不改模型配置结构与合并语义；无独立设计。 |
| `agent-server/model-management`（文档级关联） | `jiuwenswarm/common/config.py`（files）<br>`tests/unit_tests/test_model_resource_fixes.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261120_2339_singleton-model-is-default](bugfix/jiuwenswarm/common/B_20261120_2339_singleton-model-is-default.md) | B | models.upsert 对单条 model_name 强制 is_default=true，请求 false 被静默改写 | openjiuwen_ai | 无独立 D：仅调整 is_default 的读取推断规则，不改变写入契约、模型分组结构与选择兜底；无独立设计。 |
| `application-update`（文档级关联） | `jiuwenswarm/common/updater.py`（files）<br>`jiuwenswarm/common/version_source.py`（files）<br>`tests/unit_tests/common/test_updater_release_metadata.py`（files）<br>`tests/unit_tests/test_updater_install_mode.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261121_0108_pypi-update-version-baseline](bugfix/jiuwenswarm/common/B_20261121_0108_pypi-update-version-baseline.md) | B | 更新检查用打包源版本比较、并展示非最新版本的 whl，导致每日构建显示可升级到更旧的版本 | openjiuwen_ai | 无独立 D：仅修正更新检查的版本基线取值与 PyPI 源对最新版本文件的归属判定，不改变更新源配置、安装方式与前端展示契约；无独立设计。 |
| `rea-integration`（文档级关联） | `jiuwenswarm/common/rea_setup.py`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261124_2201_rea-npx-readiness](bugfix/jiuwenswarm/common/B_20261124_2201_rea-npx-readiness.md) | B | 系统 Node 安装后 REA 被误判未就绪并反复回到一键安装 | xiaotian077 | 无独立 D：对既有 REA 安装就绪判定的局部缺陷修复，不新增架构方案。 |
| `agent-server`（文档级关联） | `jiuwenswarm/common/utils.py`（files）<br>`tests/unit_tests/test_utils.py`（files）<br>`docker/start.sh`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261126_1631_shared-workspace-dir-metadata](bugfix/jiuwenswarm/common/B_20261126_1631_shared-workspace-dir-metadata.md) | B | 共享卷上工作区准备因已存在目录元数据 EPERM 导致 AgentServer 启动失败 | wangmingqi | 无独立 D：对既有工作区模板播种行为的局部缺陷修复与语义收紧，不新增架构方案。 |
| `agent-runtime/symphony-integration`（文档级关联） | `jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/symphony_config.py`（files）<br>`tests/unit_tests/test_config.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261128_0953_symphony-init-logs](bugfix/jiuwenswarm/common/B_20261128_0953_symphony-init-logs.md) | B | 全新初始化在 wheel 所在目录生成 logs | lin-xiaoyu | 无独立 D：修复配置迁移的导入时机，沿用现有的迁移和校验契约。 |
| `agent-runtime/agent-harness`（文档级关联）<br>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`language-context`（文档级关联）<br>`agent-server/enterprise/enterprise-language-preferences`（文档级关联） | `jiuwenswarm/common/tool_display.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`tests/unit_tests/common/test_tool_display_call_goal.py`（files）<br>`tests/unit_tests/enterprise/test_preferred_language_memo.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/enterprise/config`（历史模块声明） | [B_20261128_1414_call-goal-ui-language](bugfix/jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| `agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-runtime/session-management`（文档级关联） | `jiuwenswarm/common/utils.py`（files）<br>`tests/unit_tests/agentserver/test_skill_view_migration.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261130_1533_team-migration-links](bugfix/jiuwenswarm/common/B_20261130_1533_team-migration-links.md) | B | 团队 Skill 视图迁移兼容根内成员工作区链接 | 刘瑜 | 无独立 D：修正迁移校验与既有 Core 成员工作区链接布局的兼容性，无独立设计。 |
| `channel-access/web-channel`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-runtime/agent-harness`（文档级关联）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-server/enterprise/enterprise-access`（文档级补充关联）<br>`agent-server/enterprise/enterprise-team`（文档级补充关联） | `jiuwenswarm/channels/web/enterprise_catalog.py`（files）<br>`jiuwenswarm/common/team_mcp_auth.py`（files）<br>`jiuwenswarm/common/mcp_config.py`（files）<br>`jiuwenswarm/common/mcp_dynamic_token_patch.py`（files）<br>`jiuwenswarm/agents/swarm/assembly.py`（files）<br>`jiuwenswarm/agents/swarm/context.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`tests/unit_tests/agents/swarm/test_team_mcp_round_auth.py`（files）<br>`tests/unit_tests/channels/web/test_web_server_catalog.py`（files）<br>`tests/integration/test_mcp_dynamic_token_enterprise_e2e.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| `rea-integration`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/rea_setup.py`（files）<br>`jiuwenswarm/common/runtime_platform.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/resources/rea/node-runtime-manifest.json`（files）<br>`jiuwenswarm/server/control/config_service.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/frontendPlatform.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/reaSetup/featureConfig.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/SettingsPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/SettingsPageLayout.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/registry/types.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/reaPlatformVisibility.test.mjs`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`tests/unit_tests/common/test_experimental_ui_switch_config.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/control`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261203_1615_rea-linux-runtime-and-entry](bugfix/jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| <a id="module-jiuwenswarm-resources"></a>待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/resources`）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/updater.py`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/UpdatePanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`docs/zh/windows自动更新设计.md`（files）<br>`docs/en/WindowsAutoUpdateDesign.md`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/resources`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261207_1500_updater-config-single-source](bugfix/jiuwenswarm/common/B_20261207_1500_updater-config-single-source.md) | B | 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂） | zhuxiangju | 无独立 D：常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。 |
| 待映射（原声明：`jiuwenswarm/common`） | `jiuwenswarm/common/login_model_name.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/runtime/cron/models.py`（files）<br>`jiuwenswarm/runtime/request.py`（files）<br>`jiuwenswarm/agents/harness/team/config_loader.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/team_binding_store.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/free-models/loginModelName.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/CronPanel/CronTaskDrawer.tsx`（files）<br>`tests/unit_tests/common/test_login_model_name.py`（files）<br>`tests/unit_tests/common/test_available_models_merge.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261208_1704_login-model-same-name](bugfix/jiuwenswarm/common/B_20261208_1704_login-model-same-name.md) | B | 登录免费模型与自配模型同名时并存 | zhangfuzhi | 无独立 D：局部修复登录模型与自配模型的合并规则，沿用按名字选登录模型、请求级凭据的既有契约，没有独立设计。 |
| <a id="module-jiuwenswarm-server-runtime-assets"></a>待映射（原声明：`jiuwenswarm/common`）<br>`agent-server`（历史登记映射） | `jiuwenswarm/common/file_download_token.py`（files）<br>`jiuwenswarm/server/runtime/assets/service.py`（files）<br>`tests/unit_tests/agentserver/test_verified_web_file_download.py`（files）<br>`tests/unit_tests/server/assets/test_service.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/assets`（历史模块声明） | [B_20261209_1453_enterprise_export_download_routing_triple](bugfix/jiuwenswarm/common/B_20261209_1453_enterprise_export_download_routing_triple.md) | B | 企业版资产导出签发 verified 下载并补齐路由三元组 | whds5279 | 无独立 D：与 agent-gateway B_20261209_1436_enterprise_export_download 配套。企业导出避开 AgentOS 路径根，并把 group/bot/user 写入短效 URL。 |
| <a id="module-jiuwenswarm-server-handlers"></a><a id="module-jiuwenswarm-server-management"></a>待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/common/config_panel`）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/config_panel/models_handlers.py`（files）<br>`jiuwenswarm/common/config_panel/tui_models_handlers.py`（files）<br>`jiuwenswarm/common/hooks_config.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/dreaming/sweeper.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/external_memory_builder.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/handlers/mcp.py`（files）<br>`jiuwenswarm/server/management/mcp.py`（files）<br>`tests/unit_tests/common/test_config_string_boolean_boundaries.py`（files）<br>`tests/unit_tests/agentserver/mcp/test_mcp_dual_source_routing.py`（files）<br>`tests/unit_tests/agentserver/memory/test_external_memory_builder.py`（files）<br>`tests/unit_tests/agentserver/test_session_swarmflow_config.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/handlers`（历史模块声明）<br>`jiuwenswarm/server/management`（历史模块声明） | [B_20261210_1112_config-string-boolean-boundaries](bugfix/jiuwenswarm/common/B_20261210_1112_config-string-boolean-boundaries.md) | B | 配置读取边界的字符串 "false" 被解析为 true | liujiayu75 | 无独立 D：沿用既有 coerce_config_bool 解析契约，只把配置读取入口接到该函数，不改变配置项默认值。 |
| 待映射（原声明：`jiuwenswarm/common`） | `jiuwenswarm/common/mcp_config.py`（files）<br>`jiuwenswarm/server/handlers/mcp.py`（files）<br>`jiuwenswarm/server/management/mcp.py`（files）<br>`tests/unit_tests/agentserver/mcp/test_mcp_config_placeholder.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261215_1433_mcp-env-resolver-empty-store](bugfix/jiuwenswarm/common/B_20261215_1433_mcp-env-resolver-empty-store.md) | B | 凭证库为空时 ${VAR} 占位符不回退系统环境变量，连接器把字面量发出去 | joker320 | 无独立 D：对齐 build_mcp_credential_resolver 与 connect_mcp 预检既有口径的一致性局部修复。 |
| 待映射（原声明：`jiuwenswarm/common`） | `jiuwenswarm/common/safe_archive.py`（files）<br>`tests/unit_tests/test_safe_archive.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261217_1524_mixed-root-archive-reject](bugfix/jiuwenswarm/common/B_20261217_1524_mixed-root-archive-reject.md) | B | 混合根资产包被当作单根包接受，顶层散落文件被静默忽略 | owen_20251203 | 无独立 D：无独立设计文档；属既有单根包判定契约的小范围修复，只补全判定口径，不改变解包流程与产物结构。 |
| 待映射（原声明：`jiuwenswarm/common`） | `jiuwenswarm/common/llm_provider_compat_patch.py`（files）<br>`tests/unit_tests/test_llm_provider_compat_patch.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261218_1115_litellm-agent-id-spend-attribution](bugfix/jiuwenswarm/common/B_20261218_1115_litellm-agent-id-spend-attribution.md) | B | 一体机模型调用未携带 agent_id，LiteLLM 消费日志无法按产品线归因 | liangfuqi | 无独立 D：仅在一体机的 LiteLLM 请求体上补齐归因字段，不改模型选择、路由、计费与请求参数语义；无独立设计。 |
| 待映射（原声明：`jiuwenswarm/common`） | `jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/auth/model_catalog.py`（files）<br>`jiuwenswarm/server/worker/execution_host.py`（files）<br>`tests/unit_tests/common/test_available_models_merge.py`（files）<br>`tests/unit_tests/agentserver/test_login_models_updated_push.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261218_1600_login-models-block-model-list](bugfix/jiuwenswarm/common/B_20261218_1600_login-models-block-model-list.md) | B | 登录服务卡住时自定义模型列表超时 | zhangfuzhi | 无独立 D：局部修复，方案由用户确认后直接实施，没有独立设计；主要改动见 agent-gateway 仓同名记录。 |
| <a id="module-tests-unit_tests-common"></a>`channel-access/tui`（文档级关联）<br>不适用（辅助/治理范围） | `jiuwenswarm/common/config_panel/tui_models_handlers.py`（files）<br>`tests/unit_tests/common/test_tui_env_atomic.py`（files）<br>`jiuwenswarm`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`tests/unit_tests/common`（历史模块声明） | [B_20261118_1127_tui-env-atomic-write](bugfix/jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |
| <a id="module-jiuwenswarm-common-credentials"></a>`agent-server/credential-resolution`（文档级关联） | `jiuwenswarm/common/credentials/resolver.py`（files）<br>`tests/unit_tests/common/test_exec_secret_resolve.py`（files）<br>`jiuwenswarm/common/credentials`（历史模块声明） | [B_20261201_1422_exec-windows-argv](bugfix/jiuwenswarm/common/credentials/B_20261201_1422_exec-windows-argv.md) | B | exec 凭据命令在 Windows 上被 POSIX 规则拆分导致反斜杠路径失效 | openjiuwen_ai | 无独立 D：平台相关的命令拆分缺陷修复，接口与配置形态不变，无独立设计文档。 |
| `agent-server/credential-resolution`（文档级关联） | `jiuwenswarm/common/credentials/resolver.py`（files）<br>`tests/unit_tests/common/test_exec_secret_resolve.py`（files）<br>`jiuwenswarm/common/credentials`（历史模块声明） | [B_20261201_1438_exec-stdout-decoding](bugfix/jiuwenswarm/common/credentials/B_20261201_1438_exec-stdout-decoding.md) | B | exec 凭据命令的 stdout 使用文本模式解码导致非 UTF-8 密钥静默为空 | openjiuwen_ai | 无独立 D：与 exec 命令拆分修复同模块的第二个缺陷，聚焦解码路径，无独立设计文档。 |
| <a id="module-jiuwenswarm-agents-harness-common-recommendation"></a>`language-context`（文档级关联）<br>`agent-server/enterprise/enterprise-language-preferences`（文档级关联）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/enterprise/config/preferred_language.py`（files）<br>`jiuwenswarm/agents/harness/common/recommendation/topic_controls.py`（files）<br>`jiuwenswarm/agents/harness/team/config_loader.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/designer/pipeline/content_language.py`（files）<br>`jiuwenswarm/runtime/symphony/service.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/settings.py`（files）<br>`tests/unit_tests/enterprise/test_preferred_language_memo.py`（files）<br>`tests/unit_tests/agentserver/test_team_config_loader.py`（files）<br>`jiuwenswarm/enterprise/config`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/recommendation`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| <a id="module-jiuwenswarm-common-i18n"></a>待映射（文档已变更，需复核；原声明：`jiuwenswarm/enterprise/config`）<br>待映射（文档已变更，需复核；原声明：`jiuwenswarm/common/i18n`）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/common/i18n/translate.py`（files）<br>`jiuwenswarm/common/i18n/__init__.py`（files）<br>`jiuwenswarm/common/schema/chat_send.py`（files）<br>`jiuwenswarm/enterprise/config/preferred_language.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/request_context.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/user_turn.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/agents/harness/team/config_loader.py`（files）<br>`tests/unit_tests/agentserver/test_request_language_context.py`（files）<br>`tests/unit_tests/agentserver/test_team_config_loader.py`（files）<br>`tests/unit_tests/agentserver/test_team_helpers.py`（files）<br>`tests/unit_tests/common/test_i18n_translate.py`（files）<br>`tests/unit_tests/common/test_i18n_language_defaults.py`（files）<br>`tests/unit_tests/enterprise/test_preferred_language_memo.py`（files）<br>`tests/unit_tests/server/test_session_metadata.py`（files）<br>`tests/unit_tests/server/test_user_turn.py`（files）<br>`jiuwenswarm/enterprise/config`（历史模块声明）<br>`jiuwenswarm/common/i18n`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明） | [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| <a id="module-jiuwenswarm-common-schema"></a>待映射（原声明：`jiuwenswarm/enterprise/config`）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/common/schema`） | `jiuwenswarm/enterprise/config/preferred_language.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/user_turn.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt/prompt_builder.py`（files）<br>`jiuwenswarm/common/schema/chat_send.py`（files）<br>`tests/unit_tests/enterprise/test_preferred_language_memo.py`（files）<br>`tests/unit_tests/common/test_i18n_language_defaults.py`（files）<br>`tests/unit_tests/agents/harness/common/prompt/test_output_language_rules.py`（files）<br>`tests/unit_tests/server/test_user_turn.py`（files）<br>`tests/unit_tests/agentserver/test_request_language_context.py`（files）<br>`jiuwenswarm/enterprise/config`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/common/schema`（历史模块声明） | [B_20261209_2119_response-language-auto-single-entry](bugfix/jiuwenswarm/enterprise/config/B_20261209_2119_response-language-auto-single-entry.md) | B | 回复语言单入口，信封 auto，思考语言放开 | whds5279 | 无独立 D：无独立 D。收敛既有 preferred_response_language 契约：决议入口改为 resolve_turn_language_state，模型信封使用 auto/zh/en，显式 zh/en 约束最终回复，思考语言不再要求与回复同语。 |
| 待映射（原声明：`jiuwenswarm/enterprise/config`）<br>`agent-runtime`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/enterprise/team`） | `jiuwenswarm/enterprise/config/preferred_language.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/enterprise/team/handlers.py`（files）<br>`jiuwenswarm/server/handlers/team.py`（files）<br>`tests/unit_tests/enterprise/test_preferred_language_memo.py`（files）<br>`jiuwenswarm/enterprise/config`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/enterprise/team`（历史模块声明） | [B_20261210_2146_team-quota-notice-ui-language](bugfix/jiuwenswarm/enterprise/config/B_20261210_2146_team-quota-notice-ui-language.md) | B | Team 配额 notice 跟随 UI 语言，不跟会话锁 | whds5279 | 无独立 D：无独立 D。沿用 preferred_language 偏好轨道与 chat.send ui_language；配额类 chat.notice 按操作者界面语拼句，不进入 resolve_turn_language_state。 |
| 待映射（原声明：`jiuwenswarm/common/i18n`）<br>待映射（原声明：`jiuwenswarm/enterprise/config`）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/common/schema`） | `jiuwenswarm/common/i18n/translate.py`（files）<br>`jiuwenswarm/common/i18n/__init__.py`（files）<br>`jiuwenswarm/enterprise/config/preferred_language.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt/prompt_builder.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/user_turn.py`（files）<br>`jiuwenswarm/common/schema/chat_send.py`（files）<br>`tests/unit_tests/common/test_i18n_translate.py`（files）<br>`tests/unit_tests/agents/harness/common/prompt/test_output_language_rules.py`（files）<br>`tests/unit_tests/enterprise/test_preferred_language_memo.py`（files）<br>`jiuwenswarm/common/i18n`（历史模块声明）<br>`jiuwenswarm/enterprise/config`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/common/schema`（历史模块声明） | [B_20261211_1518_auto-follows-instruction-span](bugfix/jiuwenswarm/enterprise/config/B_20261211_1518_auto-follows-instruction-span.md) | B | auto 跟随本轮指令段，材料不决定回复语言 | whds5279 | 无独立 D：无独立 D。接替 B_20261209_2119 中 auto 跟随 content 的现行语义；25% 检测规则仍以 B_20261201_2100 为准，本记录只改无锁调用方传入的字符串。 |
| <a id="module-jiuwenswarm-enterprise-tenant"></a>`agent-server/enterprise/tenant-management`（文档级关联） | `jiuwenswarm/enterprise/tenant/async_lru_cache.py`（files）<br>`jiuwenswarm/enterprise/tenant/tenant_agent_pool.py`（files）<br>`tests/unit_tests/enterprise/test_tenant_agent_pool_limits.py`（files）<br>`jiuwenswarm/enterprise/tenant`（历史模块声明） | [B_20261130_2207_agent-pool-aging-limits](bugfix/jiuwenswarm/enterprise/tenant/B_20261130_2207_agent-pool-aging-limits.md) | B | 企业版 AgentManager 池不会老化：补容量/TTL 可配与默认槽 pin | hjh0606 | 无独立 D：对齐 issue |
| <a id="module-jiuwenswarm-extensions-app_market"></a>`app-market`（文档级关联）<br>`channel-access/desktop`（文档级关联） | `jiuwenswarm/app.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/channels/desktop/desktop_app.py`（files）<br>`jiuwenswarm/channels/desktop/electron/main.cjs`（files）<br>`jiuwenswarm/channels/desktop/gateway_entry.py`（files）<br>`scripts/jiuwenswarm_exe_entry.py`（files）<br>`tests/electron/startup_shutdown.test.cjs`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/resources/.env.template`（files）<br>`tests/unit_tests/test_builtin_extension_dirs.py`（files）<br>`tests/unit_tests/test_config.py`（files）<br>`tests/unit_tests/test_personal_deploy_init.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/desktop`（历史模块声明）<br>`jiuwenswarm/extensions/app_market`（历史模块声明） | [B_20261119_1416_builtin-extension-discovery](bugfix/jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| `app-market`（文档级关联） | `jiuwenswarm/extensions/app_market/extension.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/storage.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/models.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/market_service.py`（files）<br>`tests/unit_tests/test_app_market_hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明） | [B_20261124_1429_local-app-removal-and-conversion](bugfix/jiuwenswarm/extensions/app_market/B_20261124_1429_local-app-removal-and-conversion.md) | B | 应用市场本地清理和 Hub 转换的一致性 | kdgmpw | 无独立 D：本次修正应用市场登记、目录归属与转换行为，沿用 S_03 契约和现有项目接口，无独立设计。 |
| `app-market`（文档级关联） | `jiuwenswarm/extensions/app_market/app_icon.py`（files）<br>`jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`tests/unit_tests/test_app_market_hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明） | [B_20261126_2025_installed-app-icon-expiry](bugfix/jiuwenswarm/extensions/app_market/B_20261126_2025_installed-app-icon-expiry.md) | B | Hub 应用安装后的图标链接过期 | kdgmpw | 无独立 D：修复本地展示依赖临时链接的问题，沿用 S_03 的 Hub 应用包装和登记契约。 |
| `app-market`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/extensions/app_market/extension.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/models.py`（files）<br>`jiuwenswarm/extensions/app_market/README.md`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`tests/unit_tests/test_app_market_hub_install.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261128_0955_local-app-delete-safeguards](bugfix/jiuwenswarm/extensions/app_market/B_20261128_0955_local-app-delete-safeguards.md) | B | 本地应用删除确认、目录保护与清理反馈 | kdgmpw | 无独立 D：在允许删除本地应用目录之后收紧同一删除路径的确认与保护条件，沿用 S_03 契约，无独立设计。 |
| `app-market`（文档级关联） | `jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market/README.md`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs`（files）<br>`tests/unit_tests/test_app_market_hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明） | [B_20261130_0958_app-reinstall-isolation](bugfix/jiuwenswarm/extensions/app_market/B_20261130_0958_app-reinstall-isolation.md) | B | 应用重新下载时的任务互斥和目录归属 | kdgmpw | 无独立 D：沿用 S_03 的本地转换和安装事务契约，补充 #7346 的重新下载规则。 |
| <a id="module-jiuwenswarm-server-runtime-marketplace"></a>`app-market`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_api.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/style.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/assetPublishErrors.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/assetPublishDrawer.test.mjs`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`tests/unit_tests/server/marketplace/test_asset_publish_api.py`（files）<br>`tests/unit_tests/test_app_market_hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/server/runtime/marketplace`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261130_1519_app-publish-version-authority](bugfix/jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| <a id="module-app-market"></a>`app-market` | `jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/extensions/app_market/README.md`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs`（files）<br>`tests/unit_tests/test_app_market_hub_install.py`（files） | [B_20261226_1122_app-market-transient-backups](bugfix/jiuwenswarm/extensions/app_market/B_20261226_1122_app-market-transient-backups.md) | B | 应用市场取消长期归档并保留更新回滚 | kdgmpw | 无独立 D：用户在会话中确认取消长期备份、保留临时回滚及历史归档，无独立设计文档。 |
| `app-market`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions/app_market/app_market/static_server.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/status_manager.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/market_service.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/process_supervisor.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261105_0941_app-stop-graceful-and-page-close](bugfix/jiuwenswarm/extensions/app_market/app-stop-graceful-and-page-close.md) | B | 应用市场停止强杀跳过应用清理与页面关闭无感知 | kdgmpw | 无独立 D：修复依据既有契约（app-builder SKILL.md 的"应用负责优雅退出和会话清理、市场只终止进程"与扩展 README 的运行描述），无独立 D；新增契约已固化为 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md。 |
| <a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin"></a>`app-market`（文档级关联）<br>不适用（辅助/治理范围） | `jiuwenswarm/extensions/app_market/app_market/market_service.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`tests/unit_tests/test_app_market_runtime.py`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin`（历史模块声明） | [B_20261103_1433_npc-session-project](bugfix/jiuwenswarm/extensions/app_market/npc-session-project.md) | B | 微缩生活岛 NPC 会话归属错误 | kdgmpw | 无独立 D：根据明确的故障修复要求落实既有项目绑定接口，无独立设计。 |
| `app-market`（文档级关联） | `jiuwenswarm/extensions/app_market/app_market/static_server.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明） | [B_20261105_1130_stale-page-cache-port-reuse](bugfix/jiuwenswarm/extensions/app_market/stale-page-cache-port-reuse.md) | B | 端口复用后启动新应用显示上一个应用的缓存页面 | kdgmpw | 无独立 D：依据页面容器契约（specs/jiuwenswarm/channels/desktop/S_01_app-market-browser-containers.md 与 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md）；缓存约束已补入 S_02 不变量与应用开发技能，无独立 D。 |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261105_1500_start-completion-steals-view](bugfix/jiuwenswarm/extensions/app_market/start-completion-steals-view.md) | B | 应用启动完成抢走用户后来切换的页面 | kdgmpw | 无独立 D：依据 S_01_app-market-browser-containers 与 S_02_app-market-stop-and-page-lifecycle 的“按稳定 app_id 复用页面、失败/停止不误关其他页面”契约；本次修复补充用户意图排序，无独立 D。 |
| <a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-workswarm-app-builder"></a>`app-market`（文档级关联）<br>不适用（辅助/治理范围） | `jiuwenswarm/extensions/app_market/app_market/static_server.py`（files）<br>`tests/unit_tests/test_app_market_runtime.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder`（历史模块声明） | [B_20261105_1459_web-url-host-403](bugfix/jiuwenswarm/extensions/app_market/web-url-host-403.md) | B | Web 应用入口 403：静态服务未放行应用专属 localhost 主机 | kdgmpw | 无独立 D：依据 S_02_app-market-stop-and-page-lifecycle 的 Web 入口与来源隔离契约；本次修复使实现重新满足既有契约，无独立 D。 |
| <a id="module-jiuwenswarm-extensions-tool_revert"></a>待映射（原声明：`jiuwenswarm/extensions/tool_revert`） | `jiuwenswarm/extensions/tool_revert/extension.py`（files）<br>`tests/unit_tests/test_tool_revert_gateway_plugin.py`（files）<br>`docs/zh/项目与会话管理.md`（files）<br>`docs/en/Project-Session-Management.md`（files）<br>`jiuwenswarm/extensions/tool_revert`（历史模块声明） | [B_20261209_0849_revert-gateway-plugin-proxy](bugfix/jiuwenswarm/extensions/tool_revert/B_20261209_0849_revert-gateway-plugin-proxy.md) | B | 撤销的 Gateway 插件改用公共转发、不再改协议枚举、复用开关解析 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| `extension-runtime`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions_v2/webui/constants.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/catalog/slots.ts`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md`（files）<br>`jiuwenswarm/extensions_v2/docs/features/F_07_ui-contributions.md`（files）<br>`jiuwenswarm/extensions_v2/docs/features/F_08_frontend-render.md`（files）<br>`jiuwenswarm/extensions_v2/webui/README.md`（files）<br>`jiuwenswarm/extensions_v2/webui/README_EN.md`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_01_antd-components.md`（files）<br>`tests/unit_tests/extensions_v2/webui/test_application_slots.py`（files）<br>`tests/unit_tests/extensions_v2/webui/test_webui_events.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiContracts.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiComponents.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261126_2208_application-menu-slot-flicker](bugfix/jiuwenswarm/extensions_v2/B_20261126_2208_application-menu-slot-flicker.md) | B | 左侧导航栏 application.menu 槽位切换会话时入口闪烁 | kusanagima | 无独立 D：依据 GitCode issue |
| `extension-runtime`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions_v2/management/adapter.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/UploadFileCreateModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/extensionsV2Api.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/pluginMineActions.test.mjs`（files）<br>`tests/unit_tests/extensions_v2/management/test_management_adapter.py`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261128_1406_system-plugin-zip-confirmation](bugfix/jiuwenswarm/extensions_v2/B_20261128_1406_system-plugin-zip-confirmation.md) | B | 上传系统插件 ZIP 时缺少多插件开启提醒 | lizhiyuan | 无独立 D：沿用插件广场已有的启用状态判断与确认弹窗，在上传入口补齐同一交互。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/extensions_v2`） | `jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/packagePaths.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/webuiEvents.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiExtensionLifecycle.test.mjs`（files）<br>`jiuwenswarm/extensions_v2/management/containers.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_containers.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/extensions_v2`（历史模块声明） | [B_20261211_1800_webui-versions-and-disabled-reload](bugfix/jiuwenswarm/extensions_v2/B_20261211_1800_webui-versions-and-disabled-reload.md) | B | WebUI 插件版本读取与禁用后的重载 | xiaoyao42 | 无独立 D：修复既有 V2 插件发布与重载行为，沿用 S_02 包管理协议，无独立设计。 |
| `extension-runtime`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/extensions_v2/management/adapter.py`（files）<br>`jiuwenswarm/extensions_v2/management/containers.py`（files）<br>`jiuwenswarm/extensions_v2/management/registry.py`（files）<br>`jiuwenswarm/extensions_v2/management/webui_conflicts.py`（files）<br>`jiuwenswarm/extensions_v2/management/dependency_cycles.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/CycleResolution.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/extensionsV2Api.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/systemPluginConflict.test.mjs`（files）<br>`tests/unit_tests/extensions_v2/management/test_containers.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_webui_conflicts.py`（files） | [B_20261225_1727_system-plugin-dependency-cycles](bugfix/jiuwenswarm/extensions_v2/B_20261225_1727_system-plugin-dependency-cycles.md) | B | 系统插件循环依赖重复提示与单独开启时遗漏关联插件 | lizhiyuan | 无独立 D：修复现有系统插件冲突弹窗，处理范围和兼容协议见包管理规约 S_02 及模块冲突检测设计。 |
| `channel-access/web-gateway`（历史登记映射） | `jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py`（files）<br>`tests/unit_tests/gateway/test_rea_setup_handlers_job_dedupe.py`（files）<br>`jiuwenswarm/gateway/channel_manager/web`（历史模块声明） | [B_20261203_2355_rea-install-single-runner](bugfix/jiuwenswarm/gateway/channel_manager/web/B_20261203_2355_rea-install-single-runner.md) | B | 并发 REA 安装请求为同一安装任务启动两个 runner | yuanyujie1993 | 无独立 D：安装任务去重的局部并发缺陷修复，不改变任务协议与前端交互。 |
| <a id="module-jiuwenswarm-instance_manager"></a>不适用（辅助/治理范围） | `jiuwenswarm/instance_manager/lock.py`（files）<br>`tests/unit_tests/test_instance_manager.py`（files）<br>`jiuwenswarm/instance_manager`（历史模块声明） | [B_20261128_1746_pid-file-atomic-write](bugfix/jiuwenswarm/instance_manager/B_20261128_1746_pid-file-atomic-write.md) | B | 实例 PID 文件写入非原子与占用失败 | openjiuwen_ai | 无独立 D：局部修复以仓库既有的唯一临时文件 + os.replace 原子写约定为依据，无独立设计。 |
| 待映射（原声明：`jiuwenswarm/instance_manager`） | `jiuwenswarm/instance_manager/config.py`（files）<br>`jiuwenswarm/instance_manager/status.py`（files）<br>`jiuwenswarm/instance_manager/__init__.py`（files）<br>`jiuwenswarm/start_services.py`（files）<br>`tests/unit_tests/test_instance_manager.py`（files）<br>`jiuwenswarm/instance_manager`（历史模块声明） | [B_20261210_1144_default-instance-persisted-ports](bugfix/jiuwenswarm/instance_manager/B_20261210_1144_default-instance-persisted-ports.md) | B | default 实例状态只探基组端口不读持久化回退端口，回退启动后 --status 误报 stopped、--stop 空转 | gunner_heart | 无独立 D：按后端模块检视第一轮 IM-H1（唯一高危）执行，无新增设计文档。 |
| 待映射（原声明：`jiuwenswarm/instance_manager`） | `jiuwenswarm/instance_manager/status.py`（files）<br>`tests/unit_tests/test_instance_manager.py`（files）<br>`jiuwenswarm/instance_manager`（历史模块声明） | [B_20261225_1514_windows-stop-owned-listener-fallback](bugfix/jiuwenswarm/instance_manager/B_20261225_1514_windows-stop-owned-listener-fallback.md) | B | Windows 下 launcher 已死而子服务存活时 stop 永远失败且不清理孤儿 | gunner_beat | 无独立 D：局部缺陷修复，无独立设计；修复将 Windows 停止分支对齐到 POSIX 已有的 owned-listener 兜底语义，复用既有归属校验机制。 |
| <a id="module-jiuwenswarm-observability"></a><a id="module-jiuwenswarm-agents"></a><a id="module-jiuwenswarm-enterprise"></a>`observability`<br>`agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/runtime`）<br>待映射（原声明：`jiuwenswarm/agents`）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise` | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/enterprise/team/handlers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/projector/trajectory-v2-reducer.ts`（files）<br>`jiuwenswarm/observability/store.py`（files）<br>`jiuwenswarm/observability/retention.py`（files）<br>`jiuwenswarm/server/trajectory/host.py`（files）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/agents`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261214_2030_trajectory_window_integration](bugfix/jiuwenswarm/observability/B_20261214_2030_trajectory_window_integration.md) | B | #2691 JiuwenSwarm 轨迹回收接入与 SQLite 去重 | zhanglongmin | 无独立 D：本文记录 JiuwenSwarm 会话回收接入、SQLite 消息去重和待验证项。 |
| `observability` | `jiuwenswarm/observability/config.py`（files）<br>`jiuwenswarm/observability/sink.py`（files）<br>`jiuwenswarm/observability/session_delete.py`（files）<br>`jiuwenswarm/observability/store.py`（files）<br>`tests/unit_tests/observability/test_session_trajectory_routing.py`（files）<br>`tests/unit_tests/observability/test_trajectory_session_delete.py`（files）<br>`tests/unit_tests/observability/test_trace_store.py`（files） | [B_20261224_1147_trajectory-archive-recycle](bugfix/observability/B_20261224_1147_trajectory-archive-recycle.md) | B | 会话轨迹库 schema 归档目录无删除路径导致磁盘只增不减 | xuxiangdong1 | 无独立 D：修复 observability schema 归档生命周期缺陷，无独立 D 文档。 |
| <a id="module-jiuwenswarm-office-word"></a>`office-integration`（文档级关联） | `jiuwenswarm/office/word/persona/word.md`（files）<br>`jiuwenswarm/office/word/tools.json`（files）<br>`jiuwenswarm/office/word`（历史模块声明） | [B_20261202_0036_rewording-goes-through-cards](bugfix/jiuwenswarm/office/word/B_20261202_0036_rewording-goes-through-cards.md) | B | Word 里要求把一段改得更简洁，直接改了正文而没有先给建议卡片 | zhiwen | 无独立 D：Word 人设"改动含义的修改走建议卡片"的既有规则不变，本次只把改写措辞明确归入该规则。无独立设计文档，取舍记录在本文。 |
| <a id="module-jiuwenswarm-resources-agent-workspace-skills"></a>`agent-server/skill-management`（文档级关联） | `jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/skill-omni-creation/scripts/common.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/skill-omni-creation/scripts/save_images.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/skill-omni-creation/scripts/finalize_scripts.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/skill-omni-creation/SKILL.md`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/skill-omni-creation/agents/code-writer.md`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/ppt-creation/scripts/sync-runtime-skill.js`（files）<br>`tests/unit_tests/resources/test_catalog_script_paths.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills`（历史模块声明） | [B_20261104_1509_catalog-script-paths](bugfix/jiuwenswarm/resources/B_20261104_1509_catalog-script-paths.md) | B | 内置能力搬迁后的生成目录与 PPT 同步路径回归 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| <a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-advanced-daily-report"></a>`builtin-skills/daily-report`（文档级关联） | `jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report/collectors/todo_collector.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report/run_report.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report/SKILL.md`（files）<br>`tests/unit_tests/resources/test_advanced_daily_report_skill.py`（files）<br>`docs/zh/开发实践/JiuwenSwarm日报生成器开发实践.md`（files）<br>`docs/en/development-practices/JiuwenSwarm-Daily-Report-Generator.md`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report`（历史模块声明） | [B_20261119_1547_daily-report-todo-collection](bugfix/jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report/B_20261119_1547_daily-report-todo-collection.md) | B | 日报技能的待办采集始终为空 | liujiayu75 | 无独立 D：采集路径与现行存储契约不一致导致的实现缺陷；按 workspace todo.json 契约修复，无独立设计。 |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联） | `jiuwenswarm/runtime/interaction.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`tests/unit_tests/runtime/test_answer_source_validation.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明） | [B_20261120_0927_unknown-answer-source-hang](bugfix/jiuwenswarm/runtime/B_20261120_0927_unknown-answer-source-hang.md) | B | 未知 source 的 answers 请求在团队会话中排队死锁、无终止帧 | openjiuwen_ai | 无独立 D：仅收紧既有 chat.send answers 校验的适用条件，不改变交互恢复协议、source 白名单与会话 lane 语义；无独立设计。 |
| 待映射（文档已变更，需复核；原声明：`jiuwenswarm/common`） | `jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/version_source.py`（files）<br>`jiuwenswarm/common/legacy_graph_migration.py`（files）<br>`tests/unit_tests/symphony/test_runtime_contract_integration.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261128_1100_legacy-skill-graph-migration](bugfix/jiuwenswarm/runtime/B_20261128_1100_legacy-skill-graph-migration.md) | B | 升级后导入旧版技能图谱 | lin-xiaoyu | 无独立 D：恢复技能图谱的升级兼容，由现有 Core 发布流程维护新版图谱。 |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联） | `jiuwenswarm/runtime/service.py`（files）<br>`tests/unit_tests/runtime/test_runtime_service.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明） | [B_20261128_1105_npc-team-attachment-mode](bugfix/jiuwenswarm/runtime/B_20261128_1105_npc-team-attachment-mode.md) | B | 原生 NPC Team 只读订阅模式错配 | kdgmpw | 无独立 D：修复现有原生 NPC Team 的只读观察契约。 |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/teamArea/shared.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/ProcessListCard.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/MemberTaskList.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/memberTaskInterruptionExports.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/memberTaskInterruption.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/runtime/request.py`（files）<br>`jiuwenswarm/server/handlers/team.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamRuntimeInterruption.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamHistoryPanelRestore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ToolPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/teamTaskNormalize.ts`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webSocketStreamBoundary.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamHistoryPanelRestore.test.mjs`（files）<br>`tests/unit_tests/agentserver/test_team_helpers.py`（files）<br>`tests/unit_tests/agentserver/test_team_snapshot.py`（files）<br>`tests/unit_tests/runtime/test_runtime_service.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamConnectionPresentation.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamConnectionPresentation.test.mjs`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261130_1225_team-worker-interruption](bugfix/jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| <a id="module-jiuwenswarm-runtime-symphony"></a>`agent-runtime/symphony-integration`（文档级关联） | `jiuwenswarm/runtime/symphony/service.py`（files）<br>`jiuwenswarm/runtime/symphony/skillpack_candidates.py`（files）<br>`tests/unit_tests/symphony/test_skillpack_tool.py`（files）<br>`tests/unit_tests/symphony/test_skillpack_created_dedup.py`（files）<br>`jiuwenswarm/runtime/symphony`（历史模块声明） | [B_20261202_1147_skillpack-candidate-storage](bugfix/jiuwenswarm/runtime/B_20261202_1147_skillpack-candidate-storage.md) | B | 修复个人版 SkillPack 候选重复落盘 | lin-xiaoyu | 无独立 D：本次根据已确认的 SkillPack 修复计划调整宿主侧候选存储与确认回放。 |
| `agent-runtime/symphony-integration`（文档级关联） | `jiuwenswarm/runtime/symphony/service.py`（files）<br>`tests/unit_tests/symphony/test_skillpack_tool.py`（files）<br>`jiuwenswarm/runtime/symphony`（历史模块声明） | [B_20261203_2355_symphony-snapshot-off-loop](bugfix/jiuwenswarm/runtime/B_20261203_2355_symphony-snapshot-off-loop.md) | B | 修复 SkillPack 证据快照在事件循环上哈希成员技能 | yuanyujie1993 | 无独立 D：对既有 SkillPack 经验沉淀流程的小范围修复，仅把只读的成员哈希移出事件循环，不改变契约。 |
| 待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-server`（历史登记映射） | `jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/tool_revert_runtime.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/cron/cron_tools.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/tool_revert_adapter.py`（files）<br>`tests/unit_tests/runtime/test_runtime_session_provisioner.py`（files）<br>`tests/unit_tests/test_tool_revert_runtime.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261208_1745_revert-delete-abort](bugfix/jiuwenswarm/runtime/B_20261208_1745_revert-delete-abort.md) | B | 放弃删除后恢复聊天接纳，向页面说明撤销依赖缺失 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| `agent-runtime/symphony-integration` | `jiuwenswarm/runtime/symphony/service.py`（files）<br>`tests/unit_tests/symphony/test_experience_flow.py`（files）<br>`tests/unit_tests/symphony/test_skillpack_created_dedup.py`（files）<br>`tests/unit_tests/symphony/test_skillpack_tool.py`（files） | [B_20261222_1038_symphony-missing-graph-snapshot](bugfix/jiuwenswarm/runtime/B_20261222_1038_symphony-missing-graph-snapshot.md) | B | 无图快照时跳过无效的 Symphony 演化提交 | lin-xiaoyu | D-20261221-1454-compose-experience（非本仓或待定位） |
| <a id="module-jiuwenswarm-runtime-session"></a>`agent-runtime/session-management`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/runtime/session/coordinator.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/session_input.py`（files）<br>`tests/unit_tests/agentserver/test_session_input_adapter.py`（files）<br>`tests/integration/test_issue6328_merge_acceptance.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261201_1009_approval-resume-session-input](bugfix/jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/app_agentserver.py`（files）<br>`jiuwenswarm/server`（历史模块声明） | [B_20261029_0927_missing-supervisor-entry](bugfix/jiuwenswarm/server/B_20261029_0927_missing-supervisor-entry.md) | B | 重启 AgentServer 时缺少 supervisor 启动函数 | xinyang_bali | 无独立 D：用户请求重启时发现当前工作区入口不完整，恢复既有 Front/Worker 启动契约。 |
| `agent-server`（历史登记映射）<br>`agent-runtime/agent-harness/agent-plugin-runtime`（文档级关联） | `jiuwenswarm/server/app_agentserver.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`tests/unit_tests/test_app_agentserver.py`（files）<br>`tests/unit_tests/agentserver/test_ttse_plugin_runtime.py`（files）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261031_1042_pr9317-review](bugfix/jiuwenswarm/server/B_20261031_1042_pr9317-review.md) | B | PR 9317 插件模式校验与 Front 遗留启动链清理 | xinyang_bali | 无独立 D：根据 openJiuwen-bot 检视意见清理现有实现，不引入新接口或架构方案，无独立 D。 |
| `agent-runtime/agent-harness/agent-plugin-runtime`（文档级关联）<br>`agent-runtime`（文档级关联） | `jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/openjiuwen_fs_rwlock_patch.py`（files）<br>`tests/unit_tests/agentserver/test_ttse_plugin_runtime.py`（files）<br>`tests/unit_tests/agentserver/test_ttse_background_drain.py`（files）<br>`tests/unit_tests/test_openjiuwen_fs_rwlock_patch.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm`（历史模块声明） | [B_20261031_1053_atomgit-review](bugfix/jiuwenswarm/server/B_20261031_1053_atomgit-review.md) | B | PR 9317 AtomGit 取消、补丁兼容与注销恢复修复 | xinyang_bali | 无独立 D：根据机器人检视修复现有资源生命周期和可选补丁边界，不引入独立方案。 |
| `agent-runtime/agent-harness`（文档级关联）<br>`agent-server`（历史登记映射） | `jiuwenswarm/common/permission_mode.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/server/control/config_service.py`（files）<br>`tests/unit_tests/agentserver/test_front_permission_profile.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/control`（历史模块声明） | [B_20261112_2025_permission-profile-refresh](bugfix/jiuwenswarm/server/B_20261112_2025_permission-profile-refresh.md) | B | 刷新后智能审批档位错误回显为默认权限 | nypdmax | 无独立 D：补齐既有 config.get/config.set 权限档位回显契约，无独立设计；审批决策与持久化格式不变。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/interrupt_intent.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/server/handlers/chat.py`（files）<br>`tests/unit_tests/server/test_interrupt_intent_contract.py`（files）<br>`jiuwenswarm/server`（历史模块声明） | [B_20261116_1540_interrupt-intent-contract](bugfix/jiuwenswarm/server/B_20261116_1540_interrupt-intent-contract.md) | B | chat.interrupt 未知 intent 静默假成功：WS/HTTP 双入口统一契约校验 | ZHANGPP_ | 无独立 D：依据联调现场与 PR 检视意见定位，无独立设计文档；修复限定 intent 契约校验范围，并补回归测试。 |
| `agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联） | `jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`tests/unit_tests/agentserver/test_team_helpers.py`（files）<br>`tests/unit_tests/runtime/test_session_mode_switch.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明） | [B_20261117_0452_team-attach-subscription-inflight](bugfix/jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| <a id="module-jiuwenswarm-server-personal_context"></a>`agent-server`（历史登记映射）<br>`channel-access/web-channel`（历史登记映射） | `jiuwenswarm/server/personal_context/error_messages.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/PersonalContext/ServicesPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/PersonalContext/ServicesPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/personalContextApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/personalContextRunState.test.mjs`（files）<br>`tests/unit_tests/personal_context/test_error_messages.py`（files）<br>`jiuwenswarm/server/personal_context`（历史模块声明）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261124_1943_personal-context-failure-detail](bugfix/jiuwenswarm/server/B_20261124_1943_personal-context-failure-detail.md) | B | 个人知识空间采集失败只显示「采集失败」，无法定位失败阶段与失败文件 | openjiuwen_ai | 无独立 D：只修采集失败诊断信息的透出与展示，不改变采集调度、存储契约和授权流程；无独立设计。 |
| `agent-server`（历史登记映射）<br>`agent-server/enterprise/enterprise-team`（文档级补充关联） | `jiuwenswarm/server/edition_gate.py`（files）<br>`jiuwenswarm/server/front/protocol.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`tests/unit_tests/agentserver/test_front_method_validation.py`（files）<br>`tests/unit_tests/common/test_local_req_method.py`（files）<br>`jiuwenswarm/server`（历史模块声明） | [B_20261125_1412_personal-edition-enterprise-team-methods](bugfix/jiuwenswarm/server/B_20261125_1412_personal-edition-enterprise-team-methods.md) | B | 个人版收到企业 team 控制面方法时落入聊天分支：服务端入口补 edition 闸门 | mingo007 | 无独立 D：依据代码逐跳核实定位，无独立设计文档；修复只在服务端入口补一次 edition 判定，不改企业 handler 与协议枚举。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/method_guard.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`tests/unit_tests/agentserver/test_chat_turn_method_guard.py`（files）<br>`jiuwenswarm/server`（历史模块声明） | [B_20261125_1658_unhandled-known-method-no-chat-fallback](bugfix/jiuwenswarm/server/B_20261125_1658_unhandled-known-method-no-chat-fallback.md) | B | 枚举内未接 handler 的方法落入聊天分支：runtime 两个入口补通用兜底 | mingo007 | 无独立 D：静态审计全部枚举成员的认领层，确认只有 4 个聊天入口方法允许落入 chat 执行器；兜底不维护 175 方法白名单，而是挂在两个入口的收口点上。 |
| `agent-server`（历史登记映射）<br>`agent-server/enterprise/quota-management`（文档级关联） | `jiuwenswarm/server/handlers/team.py`（files）<br>`jiuwenswarm/enterprise/team/session_cleanup.py`（files）<br>`jiuwenswarm/enterprise/team/quota.py`（files）<br>`tests/unit_tests/server/test_server_regressions.py`（files）<br>`tests/unit_tests/agentserver/test_team_quota.py`（files）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/enterprise/team`（历史模块声明） | [B_20261126_0212_team-delete-partial-quota-release](bugfix/jiuwenswarm/server/B_20261126_0212_team-delete-partial-quota-release.md) | B | 团队部分删除后配额占用残留：按会话清理与实体保留 | hanxinyang | 无独立 D：针对 Issue |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/agent_http_routes.py`（files）<br>`tests/unit_tests/server/test_http_server.py`（files）<br>`jiuwenswarm/server`（历史模块声明） | [B_20261126_1621_health-native-telemetry-exclusion](bugfix/jiuwenswarm/server/B_20261126_1621_health-native-telemetry-exclusion.md) | B | 健康探测排除 FastAPI 原生遥测 | jrr | 无独立 D：对既有健康接口的小范围修复，无独立设计文档；依据 Issue 7091 及已确认的精确路径排除方案。 |
| `agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/agents/harness/code/rails/code_agent_mode_rail.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261127_1143_chat-reply-loss](bugfix/jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`extension-runtime`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/context_usage.py`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_07_session-usage-ops.md`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/session/session_statistics.py`（files）<br>`jiuwenswarm/server/utils/stream_utils.py`（files）<br>`tests/unit_tests/agentserver/test_team_helpers.py`（files）<br>`tests/unit_tests/extensions_v2/test_context_usage.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_usage_ops.py`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| <a id="module-jiuwenswarm-server-runtime-commands"></a>`agent-server`（历史登记映射）<br>`extension-runtime`（文档级关联） | `jiuwenswarm/server/runtime/commands/adapter_commands.py`（files）<br>`tests/unit_tests/extensions_v2/test_server_run_command_adapter.py`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md`（files）<br>`jiuwenswarm/extensions_v2/docs/features/F_30_server-run-command.md`（files）<br>`jiuwenswarm/server/runtime/commands`（历史模块声明）<br>`jiuwenswarm/extensions_v2`（历史模块声明） | [B_20261130_1035_command-session-context](bugfix/jiuwenswarm/server/B_20261130_1035_command-session-context.md) | B | server.run_command 未传递会话目录和模型快照 | 刘瑜 | 无独立 D：按现有会话查询和命令事件契约修复入口资料采集，无独立设计变更。 |
| `agent-server`（历史登记映射）<br>`extension-runtime`（文档级关联） | `jiuwenswarm/server/runtime/commands/adapter_commands.py`（files）<br>`tests/unit_tests/extensions_v2/test_server_run_command_adapter.py`（files）<br>`tests/unit_tests/extensions_v2/test_server_run_command.py`（files）<br>`tests/unit_tests/extensions_v2/test_slash_command_chat_compat.py`（files）<br>`docs/zh/Slash命令表.md`（files）<br>`docs/en/SlashCommands.md`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md`（files）<br>`jiuwenswarm/extensions_v2/docs/features/F_30_server-run-command.md`（files）<br>`jiuwenswarm/server/runtime/commands`（历史模块声明）<br>`jiuwenswarm/extensions_v2`（历史模块声明） | [B_20261130_1423_web-composer-command-text](bugfix/jiuwenswarm/server/B_20261130_1423_web-composer-command-text.md) | B | Web 带正文的 plan 与 fork 被误判为未知命令 | 刘瑜 | 无独立 D：修复 Web 普通消息与 Worker 命令入口冲突；2026-12-02 按明确需求扩展为恢复 0.2.8 的原文与未命中回退语义，无独立设计文档。 |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/server/handlers/commands.py`（files）<br>`jiuwenswarm/server/management/commands.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/utils/stream_utils.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/registry.ts`（files）<br>`jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/compact.ts`（files）<br>`jiuwenswarm/channels/tui/frontend/tests/compact-command.test.mjs`（files）<br>`tests/unit_tests/agentserver/test_input_guard.py`（files）<br>`tests/unit_tests/agentserver/test_context_usage.py`（files）<br>`tests/unit_tests/agentserver/test_agentserver_cli_commands.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261130_1527_manual-compact-tool-schema](bugfix/jiuwenswarm/server/B_20261130_1527_manual-compact-tool-schema.md) | B | 手动压缩兼容无参数定义的智能体卡片 | l_x_d | 无独立 D：延续现有的手动压缩与用量查询契约，修正工具定义的统计转换。 |
| `agent-server/skill-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/server/runtime/skill/metadata_index.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`tests/unit_tests/agentserver/test_skill_md_scalar_coercion.py`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel`（历史模块声明） | [B_20261201_1627_skill-description-scalar-coercion](bugfix/jiuwenswarm/server/B_20261201_1627_skill-description-scalar-coercion.md) | B | 技能 description 为 YAML 对象时前端渲染崩溃 | gunner_beat | 无独立 D：对 SKILL.md frontmatter 解析契约的坏数据防御补齐，无跨模块契约变化，无独立设计。 |
| `agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/history_committer.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/stream_projection.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/sessionInput.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamLeaderMessages.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/message.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/utils/wsEventDedup.ts`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261203_0854_team-reply-history](bugfix/jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/stream_projection.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`tests/unit_tests/agentserver/test_request_stream_components.py`（files）<br>`tests/unit_tests/runtime/test_runtime_service.py`（files）<br>`docs/zh/E2A-protocol.md`（files）<br>`docs/en/E2A-protocol.md`（files）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261208_0913_7871-team-stream-cleanup](bugfix/jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/management/mcp.py`（files）<br>`tests/unit_tests/gateway/test_mcp_remote.py`（files）<br>`jiuwenswarm/server`（历史模块声明） | [B_20261216_1750_oauth-callback-gate-personal-default](bugfix/jiuwenswarm/server/B_20261216_1750_oauth-callback-gate-personal-default.md) | B | 个人版未配共享密钥时 OAuth 回调被内部 token 门控恒拒，授权闭环卡在 wait_auth 超时 | dufengyang | [D-20261215-1106-qcc-mcp-oauth](designs/proposals/D-20261215-1106-qcc-mcp-oauth/design.md) |
| <a id="module-jiuwenswarm-server-front"></a>`agent-server`（历史登记映射） | `jiuwenswarm/server/front/router.py`（files）<br>`tests/unit_tests/agentserver/test_front_state_replay.py`（files）<br>`jiuwenswarm/server/front`（历史模块声明） | [B_20261217_1226_internal-metadata-read-replay](bugfix/jiuwenswarm/server/B_20261217_1226_internal-metadata-read-replay.md) | B | 内部例行读取会话元数据时重复回放状态帧，追加型 IM 渠道出重复气泡 | liangfuqi | 无独立 D：本修复收窄既有「恢复查询统一回放」契约的触发条件，不引入新协议；回放窗口与版本化状态帧语义见 S_01_session-execution-state-contract，无独立设计。 |
| 待映射（原声明：`jiuwenswarm/extensions/runtime_management_extension`）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/extensions/runtime_management_extension/runtime_routed_client.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/extensions/runtime_management_extension`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明） | [B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim](bugfix/jiuwenswarm/server/B_20261219_1800_swarmflow-human-approval-run-killed-by-idle-reclaim.md) | B | 企业版 swarmflow 人工审批挂起期 run 因租约缺失失联：Pod 回收（形态 1）/ route 漂移回复投错 Pod（形态 2），回复投递 not_active | taoliankuan123 | 无独立 D：根因来自 2026-12-19 tlk 集群日志实锤（审批回复 not_active）+ 代码全链路静态分析；2026-12-21 补充形态 2（route 漂移投错 Pod）实证——同一会话完整时间线取证（gateway route/reply/target-gone + agent-runtime reconcile stale→idle + agent-core 600s 超时）。2026-12-21 按方案 1（worker 侧 run 存活期主动续租）+ 方案 2（adapter 淘汰豁免接通 team_manager 注册表）实施修复：jiuwenswarm 分支 fix/agentserver-run-keepalive-release（run_keepalive 扫描循环 + team_manager.active_runtime_session_ids 聚合查询 + cleanup_session_adapter 豁免 + team_helpers 接入），agent-runtime 分支 fix/session-touch-agentserver-release（mTLS enforce 放行 agentserver 角色调 /api/session/touch）；未实施 pod_id 自钉与 route 亲和钉回（最小化取舍，若 touch 循环回归断链则形态 2 可能重现，依赖回归测试守住）。 |
| <a id="module-gateway-e2a"></a>待映射（原声明：`gateway/channel_manager/web`）<br>待映射（原声明：`gateway/e2a`）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `gateway/channel_manager/web/web_connect.py`（files）<br>`gateway/channel_manager/web/outbound_resolution.py`（files）<br>`gateway/e2a/wire_codec.py`（files）<br>`gateway/southbound/orchestration/delegated/router.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`gateway/channel_manager/web`（历史模块声明）<br>`gateway/e2a`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed](bugfix/jiuwenswarm/server/B_20261221_2120_swarmflow-approval-frames-lost-reply-swallowed.md) | B | 企业版 swarmflow 审批回复送达后 UI 无反馈：后台 run 事件帧在 gateway WebChannel 全断 request-target-gone（缺陷 A）+ swarmflow_reply 被 worker 分发层吞掉未达适配器（缺陷 B） | taoliankuan123 | 无独立 D：2026-12-21 tlk 实测两笔 swarmflow 会话取证（B_20261219_1800 修复上线后的验证轮）。租约/保活层已被证实修复生效，本单记录其下游暴露出的两个独立缺陷：缺陷 A/B 均已定案并修复（2026-12-21）：缺陷 A 落在 agent-gateway release 分支 `fix/web-outbound-session-fallback-release`（3a9eb70c0，请求级目标失效后回退会话桶，develop 与 release 该策略一致、非 cherry-pick 缺失而是设计适配缺失）；缺陷 B 根因为多租户 AgentManager 池 TTL/LRU 淘汰 dispose 了宿主等待中 run 的 Manager（回复到达秒级触发 cleanup 的实测实锤），落在 jiuwenswarm `fix/agentserver-run-keepalive-release`（e62143a573，run 存活期续约池槽位，与租约续期同构）。 |
| <a id="module-jiuwenswarm-channels-web-frontend-src-features-settings"></a>`agent-server`（历史登记映射）<br>`agent-server/model-management`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/control/config_service.py`（files）<br>`jiuwenswarm/common/kv_cache_affinity_config.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/services/useSettingsConfig.ts`（files）<br>`jiuwenswarm/server/control`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/settings`（历史模块声明） | [B_20261112_1716_affinity-status-read](bugfix/jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| <a id="module-tests-unit_tests-agentserver"></a><a id="module-tests-unit_tests-gateway"></a>`channel-access/tui`（文档级关联）<br>`agent-server`（文档级关联）<br>`agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/common/config_panel/tui_models_handlers.py`（files）<br>`jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/server/front/router.py`（files）<br>`tests/unit_tests/agentserver/test_agent_ws_connection_close.py`（files）<br>`tests/unit_tests/agentserver/test_front_phase1.py`（files）<br>`tests/unit_tests/gateway/test_cli_channel_handlers.py`（files）<br>`jiuwenswarm`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/front`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`tests/unit_tests/agentserver`（历史模块声明）<br>`tests/unit_tests/gateway`（历史模块声明） | [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| <a id="module-jiuwenswarm-server-ipc"></a>`agent-server`（历史登记映射） | `jiuwenswarm/server/ipc/stream.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`tests/unit_tests/agentserver/test_ipc_receive_recovery.py`（files）<br>`jiuwenswarm/server/ipc`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明） | [B_20261110_1042_issue6191-ipc-recovery](bugfix/jiuwenswarm/server/ipc/B_20261110_1042_issue6191-ipc-recovery.md) | B | IPC 突发积压与降级就绪重连导致 Runtime 失败 | 刘瑜 | 无独立 D：对现有有界 IPC 和 Runtime 恢复状态机的小范围修复，无独立设计。 |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/ipc/flow_control.py`（files）<br>`jiuwenswarm/server/ipc/send_budget.py`（files）<br>`jiuwenswarm/server/ipc/stream.py`（files）<br>`jiuwenswarm/server/ipc/loopback.py`（files）<br>`jiuwenswarm/server/worker/gateway_bridge.py`（files）<br>`jiuwenswarm/server/worker/service.py`（files）<br>`jiuwenswarm/server/worker/stub.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/supervisor/resident_lifecycle.py`（files）<br>`jiuwenswarm/server/ipc/protocol.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/server/worker/event_store.py`（files）<br>`tests/unit_tests/agentserver/test_worker_completion_replies.py`（files）<br>`tests/unit_tests/agentserver/test_worker_identity_replacement.py`（files）<br>`tests/unit_tests/agentserver/test_inflight_stream_recovery.py`（files）<br>`tests/unit_tests/agentserver/test_worker_process_identity.py`（files）<br>`tests/unit_tests/agentserver/test_ipc_control_isolation.py`（files）<br>`tests/unit_tests/agentserver/test_ipc_send_admission.py`（files）<br>`tests/unit_tests/agentserver/test_exception_logging_worker.py`（files）<br>`tests/unit_tests/agentserver/test_debug_worker_shutdown_budget.py`（files）<br>`tests/unit_tests/test_agentos_file_api_iam.py`（files）<br>`tests/unit_tests/agentserver/fixtures/diagnostic_worker.py`（files）<br>`tests/unit_tests/agentserver/fixtures/ipc_thread_probe.py`（files）<br>`jiuwenswarm/server/ipc`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明） | [B_20261204_1057_control-thread-isolation](bugfix/jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| `agent-runtime/session-management`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/server/runtime/session/recovery_budget.py`（files）<br>`jiuwenswarm/server/ipc/stream.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`tests/unit_tests/test_context_recovery_queue.py`（files）<br>`tests/unit_tests/test_session_history_prefetch.py`（files）<br>`tests/unit_tests/agentserver/test_inflight_stream_recovery.py`（files）<br>`tests/unit_tests/agentserver/test_ipc_control_isolation.py`（files）<br>`tests/unit_tests/agentserver/test_supervisor_forwarding.py`（files）<br>`tests/unit_tests/agentserver/test_runtime_worker_phase2.py`（files）<br>`tests/unit_tests/agentserver/test_worker_loop_liveness.py`（files）<br>`tests/unit_tests/agentserver/test_worker_recovery.py`（files）<br>`tests/unit_tests/agentserver/test_worker_residency.py`（files）<br>`tests/unit_tests/agentserver/test_worker_process_identity.py`（files）<br>`tests/unit_tests/agentserver/test_worker_shutdown_deadline.py`（files）<br>`tests/unit_tests/agentserver/test_worker_start_identity.py`（files）<br>`tests/unit_tests/observability/runtime_trace/test_runtime_supervisor_events.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/server/ipc`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261214_1425_session-burst-backpressure](bugfix/jiuwenswarm/server/ipc/B_20261214_1425_session-burst-backpressure.md) | B | 多会话冷恢复与响应转发突发拥塞 | douran | 无独立 D：复用现有 Worker 准入和 IPC 接收窗口，删除启动、冷恢复与转发阶段的重复限制，未单独立项设计。 |
| <a id="module-tests-unit_tests-server"></a>`agent-server`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/server/runtime/group_service.py`（files）<br>`tests/unit_tests/server/test_group_lock.py`（files）<br>`tests/conftest.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`tests/unit_tests/server`（历史模块声明） | [B_20261110_1849_group-lock-cancellation](bugfix/jiuwenswarm/server/runtime/B_20261110_1849_group-lock-cancellation.md) | B | 群任务取消期间等待文件锁清理完成 | ShowHsiang | 无独立 D：修复现有群锁的取消清理契约，不新增管理器或调整任务并发策略。 |
| `agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/MarketplacePage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/MyMarketCard.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/MarketCard.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/PluginDetailPage.tsx`（files）<br>`tests/unit_tests/server/extensions/test_extension_package_hub.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/pluginMineActions.test.mjs`（files）<br>`tests/unit_tests/agentserver/test_paid_search_configuration.py`（files）<br>`tests/unit_tests/agentserver/test_deep_adapter_empty_run_guard.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`tests/unit_tests/agentserver`（历史模块声明） | [B_20261116_1701_my-plugin-installed-only](bugfix/jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/marketplace/hub_asset_installer.py`（files）<br>`tests/unit_tests/server/marketplace/test_hub_asset_installer.py`（files）<br>`jiuwenswarm/server/runtime/marketplace`（历史模块声明） | [B_20261116_2059_hub-package-root](bugfix/jiuwenswarm/server/runtime/B_20261116_2059_hub-package-root.md) | B | Hub 安装把包内子资产 manifest 误判为多个包根 | openjiuwen_ai | 无独立 D：仅修正包根识别的深度判定，不改变 Hub 包格式、安装状态机与 marketplace 契约；无独立设计。 |
| <a id="module-jiuwenswarm-server-runtime-designer"></a>`agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/designer/user_references.py`（files）<br>`jiuwenswarm/server/runtime/designer/script_analysis.py`（files）<br>`jiuwenswarm/server/runtime/designer/pipeline/reference_led.py`（files）<br>`jiuwenswarm/server/runtime/designer/smart_graph.py`（files）<br>`jiuwenswarm/server/runtime/designer/orchestration.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/clip.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/image_nodes.py`（files）<br>`tests/unit_tests/design/test_user_references.py`（files）<br>`tests/unit_tests/design/test_reference_led_scenarios.py`（files）<br>`tests/unit_tests/design/test_clip_reference_binding.py`（files）<br>`jiuwenswarm/server/runtime/designer`（历史模块声明） | [B_20261130_1156_design-mode-user-reference](bugfix/jiuwenswarm/server/runtime/B_20261130_1156_design-mode-user-reference.md) | B | 设计模式下的用户参考图问题记录 | Huang, Zeyu | 无独立 D：按接手讨论沿用统一工作流，修复新建项目的参考图绑定、无人镜头、首帧及拒图错误处理。 |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/organization_packages.py`（files）<br>`jiuwenswarm/server/worker/event_store.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/sessionOutput.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/agentManagement/agentGroupAvailability.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`tests/unit_tests/server/extensions/test_organization_package_uninstall.py`（files）<br>`tests/unit_tests/agentserver/test_worker_residency.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/agentGroupReinstall.test.mjs`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261130_1426_agent-group-uninstall-session-recovery](bugfix/jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`tests/unit_tests/server/extensions/test_extension_package_manager.py`（files）<br>`tests/unit_tests/server/assets/test_adapters.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261202_2318_agent-template-import-package-id](bugfix/jiuwenswarm/server/runtime/B_20261202_2318_agent-template-import-package-id.md) | B | 专家导出后导入把显示名当包 ID 导致非法名导入失败且标识漂移 | CharlesWang2030 | 无独立 D：本次为专家包身份解析缺陷修复，沿用既有 agent_template 包规范，无独立设计文档 |
| `agent-server`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/server/runtime/expert_team_batch.py`（files）<br>`tests/unit_tests/agentserver/test_expert_team_batch.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`tests/unit_tests/agentserver`（历史模块声明） | [B_20261203_2358_expert-batch-metadata-off-loop](bugfix/jiuwenswarm/server/runtime/B_20261203_2358_expert-batch-metadata-off-loop.md) | B | 批量邀请专家团的会话元数据读写移出事件循环 | yuanyujie1993 | 无独立 D：只把 expert_team_batch.py 中已有的同步会话元数据读写移到工作线程（读用 asyncio.to_thread，写在取消时等待完成），不改 team_helpers、锁、协议与读写顺序。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/runtime_guard.py`（files）<br>`tests/unit_tests/agentserver/test_dll_guard_runtime.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261207_1159_dll-guard-stream-context](bugfix/jiuwenswarm/server/runtime/B_20261207_1159_dll-guard-stream-context.md) | B | DLL Guard 流式上下文关闭 | NickFuryXXX | 无独立 D：修复现有 DLL Guard 包装器的流式清理行为。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/tool_revert_runtime.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/tool_revert_adapter.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`tests/unit_tests/test_tool_revert_runtime.py`（files）<br>`tests/unit_tests/test_tool_revert_session_rounds.py`（files）<br>`docs/zh/项目与会话管理.md`（files）<br>`docs/en/Project-Session-Management.md`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261209_0831_revert-lock-cron-code-mode](bugfix/jiuwenswarm/server/runtime/B_20261209_0831_revert-lock-cron-code-mode.md) | B | 工具撤销的工作区锁随轮次释放，定时任务不记录，code 模式接入 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/tool_revert_runtime.py`（files）<br>`tests/unit_tests/test_tool_revert_web_requests.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261209_0947_revert-action-text-in-page-language](bugfix/jiuwenswarm/server/runtime/B_20261209_0947_revert-action-text-in-page-language.md) | B | 中文页面的撤销单和结果里动作说明、结果消息仍是英文 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/tool_revert_runtime.py`（files）<br>`tests/unit_tests/test_tool_revert_web_requests.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261209_1031_revert-reason-list](bugfix/jiuwenswarm/server/runtime/B_20261209_1031_revert-reason-list.md) | B | 中文页面里含分号的撤销原因仍显示英文 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/memory_portal.py`（files）<br>`jiuwenswarm/common/memory_portal_endpoint.py`（files）<br>`jiuwenswarm/channels/web/memory_portal_proxy.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261210_2036_portal-local-operator-session](bugfix/jiuwenswarm/server/runtime/B_20261210_2036_portal-local-operator-session.md) | B | 个人版 Local Portal 未签发本机 Operator 会话 | xwh | 无独立 D：无独立 D；修复个人版 Local 连接未按现有 Portal 契约签发本机 Operator 会话的局部缺陷。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`tests/unit_tests/agentserver/test_agent_manager_session_cleanup.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261211_1117_acp-cross-process-resume](bugfix/jiuwenswarm/server/runtime/B_20261211_1117_acp-cross-process-resume.md) | B | 修复 ACP 跨进程恢复时关闭会话装配器 | alan_cheng | 无独立 D：修复原生 ACP 已声明的持久会话恢复能力，沿用既有会话协议。 |
| `agent-server`（历史登记映射）<br>`channel-access/web-channel`（历史登记映射） | `jiuwenswarm/server/runtime/assets/staging.py`（files）<br>`jiuwenswarm/server/runtime/assets/service.py`（files）<br>`jiuwenswarm/server/runtime/assets/upload_http.py`（files）<br>`jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/assetTransfer.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentGroupUploadDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/assetTransfer.test.mjs`（files）<br>`tests/unit_tests/server/assets/test_upload_http.py`（files）<br>`tests/unit_tests/server/assets/test_service.py`（files）<br>`jiuwenswarm/server/runtime/assets`（历史模块声明）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261214_2224_asset-import-staging-discard](bugfix/jiuwenswarm/server/runtime/B_20261214_2224_asset-import-staging-discard.md) | B | 资产两阶段导入失败后暂存包残留到 TTL 才回收 | mengliang0116 | 无独立 D：修复方案由 issue 8399 给出并选定 discard 端点方向（方案 2），与技能上传既有回收链路（#6707 / f61f5ee23）同构，无独立设计文档。 |
| `agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/assets/adapters/agent.py`（files）<br>`jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_requests.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`tests/unit_tests/server/assets/test_adapters.py`（files）<br>`tests/unit_tests/server/extensions/test_chat_send_extension_mount.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/agentGroupReinstall.test.mjs`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261215_1436_agent-group-connector-install](bugfix/jiuwenswarm/server/runtime/B_20261215_1436_agent-group-connector-install.md) | B | 专家团成员缺少连接器时导入仍显示已安装 | weichenhao | 无独立 D：依据 GitCode 8164 号工单修复既有导入与安装流程。 |
| <a id="module-session-management"></a>`agent-server`<br>`agent-runtime/session-management` | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/permission_continuation.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/session_assembler.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_permission_cold_fresh_input.py`（files） | [B_20261218_1013_web-unanswered-clarification-admission](bugfix/jiuwenswarm/server/runtime/B_20261218_1013_web-unanswered-clarification-admission.md) | B | Unanswered clarification blocks fresh Web chat input | Chu Phan Hien | 无独立 D：Restores existing fresh-input and explicit-answer semantics using the existing continuation recovery path. No independent design or wire contract change. |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`tests/unit_tests/server/extensions/test_extension_package_hub.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261224_1938_expert-avatar-downloads](bugfix/jiuwenswarm/server/runtime/B_20261224_1938_expert-avatar-downloads.md) | B | 专家目录头像通过签名下载降低响应体积 | zhangyaomaggie | 无独立 D：用户已批准工作区 expert-catalog-avatars 修订 2，复用专家团现有的签名下载契约。 |
| `agent-runtime`（文档级关联）<br>`agent-runtime/agent-harness/code-agent`（文档级关联） | —（未声明） | [B_20261026_1602_code-multimodal-loading](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261026_1602_code-multimodal-loading.md) | B | 配置多模态模型后，Code 未按 Work 规则加载工具 | 待确认 | 待核实 |
| `agent-runtime`（文档级关联）<br>`channel-access/web-channel/web-ui`（文档级关联） | `jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm`（历史模块声明） | [B_20261030_2020_pause-refires-consumed-popups](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261030_2020_pause-refires-consumed-popups.md) | B | 暂停/取消后已消费的 human 弹窗被重放层重投 | xiajing | 无独立 D：重放层过滤由主干既有机制承载，本修复补触发层清场与消费层去重两段。 |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/supervisor/diagnostics.py`（files）<br>`tests/unit_tests/agentserver/test_deep_adapter_rail_build_timing.py`（files）<br>`tests/unit_tests/agentserver/test_ipc_backpressure.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_permission_cold_build.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_permission_output_process_cli.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261119_2249_deep-adapter-sync-build](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261119_2249_deep-adapter-sync-build.md) | B | DeepAdapter 冷启动同步构建阻塞事件循环 | yangzequ | 无独立 D：本次是对现有 DeepAdapter 创建链路的局部阻塞修复，无独立设计文档。 |
| <a id="module-jiuwenswarm-agents-harness"></a>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-server/enterprise/enterprise-policy`（文档级补充关联） | `jiuwenswarm/agents/harness/agent_observability.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agentserver/test_main_agent_template_trace.py`（files）<br>`jiuwenswarm/agents/harness`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261124_1717_main-agent-template-trace](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261124_1717_main-agent-template-trace.md) | B | 企业版 Work、Code 的主 Agent Trace 显示默认名 | 垚垚 | 无独立 D：本次修复企业版 Work、Code 主 Agent 的 Trace 展示名，沿用现有会话配置与观测接口，无独立设计文档。 |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agentserver/memory/test_jiuwen_coding_integration.py`（files）<br>`tests/unit_tests/agentserver/memory/test_jiuwen_rail_builder.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261126_1052_team-memory-rail-race](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261126_1052_team-memory-rail-race.md) | B | Team 订阅与用户请求并发卸载记忆 Rail | Wang Tao | 无独立 D：按已确认的最小修复方案恢复被动订阅和记忆生命周期契约，无独立新设计。 |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`jiuwenswarm/server/runtime/managed_memory_http.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/team_memory_members.py`（files）<br>`tests/unit_tests/server/extensions/test_extension_package_manager.py`（files）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [B_20261128_1329_group-reinstall-team-memory](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261128_1329_group-reinstall-team-memory.md) | B | 专家团重装后恢复团队记忆访问 | zhengpeng | 无独立 D：沿用稳定团队身份和显式成员管理契约。 |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-server/model-management`（文档级关联）<br>`agent-server`（历史登记映射）<br>不适用（辅助/治理范围）<br>`agent-server/enterprise/enterprise-policy`（文档级补充关联） | `jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/multimodal_image_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py`（files）<br>`tests/integration/test_native_image_input_sdk.py`（files）<br>`tests/unit_tests/agents/harness/test_native_image_run_context.py`（files）<br>`tests/unit_tests/agentserver/test_image_input_status.py`（files）<br>`tests/unit_tests/agentserver/test_evolve_command_edges.py`（files）<br>`tests/unit_tests/agentserver/test_control_input_execution.py`（files）<br>`tests/unit_tests/agentserver/test_runtime_prompt_model_identity.py`（files）<br>`jiuwenswarm/common/config_panel/model_resource_handlers.py`（files）<br>`jiuwenswarm/common/config_panel/models_handlers.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/config_adapter.py`（files）<br>`scripts/check_layering.py`（files）<br>`tests/unit_tests/test_model_resource_fixes.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server/runtime/gateway_adapter`（历史模块声明）<br>`scripts`（历史模块声明） | [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/session_assembler.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`tests/unit_tests/agentserver/test_moa_session_lifecycle.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261201_1432_existing-session-login-model-switch](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261201_1432_existing-session-login-model-switch.md) | B | 已有单 Agent 会话切换登录模型时清除旧模型选择 | XinchenZzz | 无独立 D：恢复单 Agent 会话已有选模契约，沿用请求级鉴权和会话元数据写入机制。 |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/agents/harness/code/spec.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/skill_retrieval_prompt_rail.py`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agentserver/test_code_spec_reload.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261201_2001_code-capability-search](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261201_2001_code-capability-search.md) | B | Code 会话能力检索的恢复与热重载 | lin-xiaoyu | 无独立 D：依据对话中确认的修复方案与现有 Symphony 会话冻结约定，无独立设计文档。 |
| `agent-runtime`（历史登记映射）<br>`agent-server/enterprise/enterprise-policy`（文档级补充关联） | `jiuwenswarm/server/runtime/agent_adapter/model_factory.py`（files）<br>`tests/unit_tests/test_model_resource_fixes.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261203_2259_resolve-selection-live-config](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261203_2259_resolve-selection-live-config.md) | B | 个人版 resolve_selection 恢复按实时配置解析模型 | yuanyujie1993 | 无独立 D：恢复 `_resolve_stable_model` 已有的“编辑无需重启即生效”契约，企业版模板 catalog 行为不变，无独立设计。 |
| `agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-server/enterprise/enterprise-policy`（文档级补充关联）<br>`agent-server/enterprise/enterprise-team`（文档级补充关联） | `jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`tests/unit_tests/agentserver/test_team_model_selection.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明） | [B_20261208_2127_enterprise-team-model-selection](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261208_2127_enterprise-team-model-selection.md) | B | 企业版 Team 模型选择被本地目录 restore 成幽灵模型 | zmingh | 无独立 D：无独立 D；修复分两半：网关侧见 agent-gateway 仓 B_20261208_2134（企业模型目录，前端拿到正确模板 UUID）；本仓承担服务端选择透传主体修复。 |
| <a id="module-jiuwenswarm-server-utils"></a>`agent-runtime`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py`（files）<br>`jiuwenswarm/server/utils/stream_utils.py`（files）<br>`jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/utils`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261209_1046_background-output-phase](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261209_1046_background-output-phase.md) | B | 后台结果实时回复被阶段过滤丢弃 | dingchi | 无独立 D：恢复工单 06 原有的 Web 输出协议，不新增设计。 |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/stream_projection.py`（files）<br>`tests/unit_tests/runtime/test_client_execution.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261210_1554_ag-ui-synthetic-final](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261210_1554_ag-ui-synthetic-final.md) | B | AG-UI 客户端工具等待时的文本收尾冲突 | yukuanj | 无独立 D：局部修复，沿用宿主通过 execution.status 确认执行结果的契约。 |
| <a id="module-agent-runtime"></a>`agent-runtime` | `jiuwenswarm/server/runtime/agent_adapter/execution_driver.py`（files）<br>`tests/unit_tests/agentserver/test_adapter_execution_services.py`（files） | [B_20261214_1650_stream-cancel-late-output](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261214_1650_stream-cancel-late-output.md) | B | 单 Agent 停止后迟到的输出阻塞生产者退出 | zhongxiaotian | 无独立 D：修复已有的流式执行清理逻辑，沿用 ExecutionDriver 的取消和输出所有权约定。 |
| `agent-runtime` | `jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agentserver/test_system_prompt_restructure.py`（files）<br>`docs/zh/A4P预授权.md`（files）<br>`docs/en/A4P-Preauthorization.md`（files） | [B_20261216_1529_a4p-hot-reload](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261216_1529_a4p-hot-reload.md) | B | 个人版 A4P 开关保存后会话仍沿用旧值 | yukuanj | 无独立 D：修复既有 Web 配置保存与下一轮请求的行为不一致，无独立设计。 |
| 待映射（原声明：`jiuwenswarm/common`）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/common/mcp_config.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agentserver/test_mcp_startup_prewarm.py`（files）<br>`tests/unit_tests/agentserver/mcp/test_warm_session_registration.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261224_1419_mcp-prewarm-registration](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261224_1419_mcp-prewarm-registration.md) | B | Web 首轮重复启动已预热的 MCP，多服务串行等待 | zhongxiaotian | 无独立 D：直接修复已有启动预热复用契约，并让独立注册并发执行，未设独立设计。 |
| `agent-runtime`（文档级关联）<br>`agent-runtime/agent-harness/code-agent`（文档级关联） | —（未声明） | [B_20261026_1602_code-multimodal-loading](bugfix/jiuwenswarm/server/runtime/agent_adapter/code-multimodal-loading.md) | B | 配置多模态模型后，Code 未按 Work 规则加载工具 | 待确认 | 待核实 |
| <a id="module-jiuwenswarm-server-runtime-design"></a>`agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/design/team_bridge.py`（files）<br>`tests/unit_tests/design/test_event_bridge.py`（files）<br>`jiuwenswarm/server/runtime/design`（历史模块声明） | [B_20261202_1755_canvas-runtime-push](bugfix/jiuwenswarm/server/runtime/design/B_20261202_1755_canvas-runtime-push.md) | B | 建图成功后画布没有收到图和执行进度 | Huang, Zeyu | 无独立 D：沿用 Worker 已安装的运行时推送接口和既有画布事件协议。 |
| <a id="module-jiuwenswarm-server-runtime-designer-handlers"></a>`agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/server/runtime/designer/handlers`）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/features/designer`） | `jiuwenswarm/server/runtime/designer/music_generation.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/designer_adapter.py`（files）<br>`tests/unit_tests/design/test_music_generation.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/types.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/audio_nodes.py`（files）<br>`jiuwenswarm/server/runtime/design/media_guarantee.py`（files）<br>`jiuwenswarm/server/runtime/design/event_bridge.py`（files）<br>`jiuwenswarm/server/runtime/design/run_coordinator.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerRunView.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerRunStore.ts`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/design`（历史模块声明）<br>`jiuwenswarm/server/runtime/designer/handlers`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/designer`（历史模块声明） | [B_20261214_1545_bgm-fallback-warning](bugfix/jiuwenswarm/server/runtime/design/B_20261214_1545_bgm-fallback-warning.md) | B | BGM 生成失败后画布静默无提示，run 仍报 completed | BarakeelFanseuKamhoua | .agents/agent-docs/specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md（非本仓或待定位） |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/designer/model_tools.py`（files）<br>`jiuwenswarm/server/runtime/designer/orchestration.py`（files）<br>`tests/unit_tests/design/test_model_tools_core_wire.py`（files）<br>`jiuwenswarm/server/runtime/designer`（历史模块声明） | [B_20261202_1753_plan-validation-retry](bugfix/jiuwenswarm/server/runtime/designer/B_20261202_1753_plan-validation-retry.md) | B | 建图最终校验遇到残缺 JSON 后直接结束 | Huang, Zeyu | 无独立 D：沿用建图校验与模型调用的既有契约。 |
| 待映射（原声明：`jiuwenswarm/common/schema`）<br>`agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/features/designer`） | `jiuwenswarm/common/schema/designer_graph.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/compose.py`（files）<br>`jiuwenswarm/server/runtime/designer/node_agent.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerCanvasNodes.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerStore.ts`（files）<br>`jiuwenswarm/common/schema`（历史模块声明）<br>`jiuwenswarm/server/runtime/designer`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/designer`（历史模块声明） | [B_20261210_1507_compose-audio-edges](bugfix/jiuwenswarm/server/runtime/designer/B_20261210_1507_compose-audio-edges.md) | B | 修复断开音乐连线后成片仍混入 BGM | 一个不留意 | 无独立 D：用户明确要求以当前连边作为所有音乐来源参与成片的唯一拓扑依据，直接修复 Issue 8081，无独立设计。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/designer/handlers/audio_nodes.py`（files）<br>`jiuwenswarm/server/runtime/designer/node_agent.py`（files）<br>`tests/unit_tests/design/test_music_generation.py`（files）<br>`tests/unit_tests/design/test_compose_supplied_music.py`（files）<br>`tests/unit_tests/design/test_user_references.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerMentions.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerMaterials.test.mjs`（files）<br>`jiuwenswarm/server/runtime/designer`（历史模块声明） | [B_20261215_1150_audio-output-label-node-name](bugfix/jiuwenswarm/server/runtime/designer/B_20261215_1150_audio-output-label-node-name.md) | B | 设计模式 BGM 节点在画布与素材库中的名称不一致 | BarakeelFanseuKamhoua | 无独立 D：只把音频产出的 output_ref.label 对齐为画布节点名，并保持按 uri 文件名识别占位/用户参考的既有语义，无独立设计文档。 |
| `agent-server`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/features/designer`） | `jiuwenswarm/server/runtime/designer/user_references.py`（files）<br>`jiuwenswarm/server/runtime/designer/graph_store.py`（files）<br>`jiuwenswarm/server/runtime/designer/pipeline/reference_led.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/audio_nodes.py`（files）<br>`jiuwenswarm/server/runtime/design/context.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/designer_adapter.py`（files）<br>`jiuwenswarm/agents/swarm/assembly.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/designerStoreSave.test.mjs`（files）<br>`tests/unit_tests/design/test_user_references.py`（files）<br>`tests/unit_tests/design/test_music_generation.py`（files）<br>`jiuwenswarm/server/runtime/designer`（历史模块声明）<br>`jiuwenswarm/server/runtime/design`（历史模块声明）<br>`jiuwenswarm/server/runtime/gateway_adapter`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/designer`（历史模块声明） | [B_20261215_1630_user-audio-reference-removal](bugfix/jiuwenswarm/server/runtime/designer/B_20261215_1630_user-audio-reference-removal.md) | B | 设计模式上传参考音频后无法删除且 BGM 节点无法生成新音乐 | BarakeelFanseuKamhoua | 无独立 D：让用户参考音频与普通画布节点一样可删除，并在 BGM 节点有提示词时忽略全局上传音频捷径，沿用现有 user_references 元数据与参考节点重建契约，无独立设计文档。 |
| <a id="module-team-agent"></a>`agent-runtime/agent-harness/team-agent`<br>`agent-server` | `jiuwenswarm/common/schema/designer_graph.py`（files）<br>`jiuwenswarm/agents/swarm/assembly.py`（files）<br>`jiuwenswarm/server/runtime/design/context.py`（files）<br>`jiuwenswarm/server/runtime/designer/node_agent.py`（files）<br>`jiuwenswarm/server/runtime/designer/orchestration.py`（files） | [B_20261216_1641_clip-order-video-references](bugfix/jiuwenswarm/server/runtime/designer/B_20261216_1641_clip-order-video-references.md) | B | 修复重跑背景音乐后镜头被串联为视频参考 | Huang, Zeyu | 无独立 D：修复现有分镜排序与画布素材输入的语义冲突，沿用镜头独立生成的约定，无独立设计。 |
| `agent-runtime/agent-harness/team-agent`<br>`agent-server` | `jiuwenswarm/server/runtime/design/team_worker.py`（files）<br>`jiuwenswarm/server/runtime/designer/media_generation.py`（files）<br>`jiuwenswarm/server/runtime/designer/node_agent.py`（files） | [B_20261217_1611_design-media-worker-timeouts](bugfix/jiuwenswarm/server/runtime/designer/B_20261217_1611_design-media-worker-timeouts.md) | B | 修复 Design 长程任务 Agent 遗漏超时覆写 | Huang, Zeyu | 无独立 D：修复已有媒体生成流程的超时配置，沿用各模型的执行时限，无独立设计。 |
| `agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/enterprise/team`）<br>待映射（原声明：`tests/unit_tests/agentserver`）<br>待映射（原声明：`tests/unit_tests/server`） | `jiuwenswarm/server/runtime/gateway_adapter/config_adapter.py`（files）<br>`jiuwenswarm/server/control/config_service.py`（files）<br>`jiuwenswarm/enterprise/team/swarmflow_policy.py`（files）<br>`tests/unit_tests/agentserver/test_config_panel_reads.py`（files）<br>`tests/unit_tests/agentserver/test_session_swarmflow_config.py`（files）<br>`tests/unit_tests/server/test_gateway_adapter.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter`（历史模块声明）<br>`jiuwenswarm/enterprise/team`（历史模块声明）<br>`tests/unit_tests/agentserver`（历史模块声明）<br>`tests/unit_tests/server`（历史模块声明） | [B_20261224_1111_swarmflow-gate-config-get-empty-identity](bugfix/jiuwenswarm/server/runtime/gateway_adapter/B_20261224_1111_swarmflow-gate-config-get-empty-identity.md) | B | 管理面 swarmflow 条件策略（user_id in ('test')）下 web 欢迎页工作流开关不显示：config.get 门禁信号以空身份解析策略 | taoliankuan123 | 无独立 D：修复现有门禁信号的身份透传缺口，不新增配置项或解析路径；策略存储、匹配器（e2a.match_expressions）与管理面下发链路均不动。front/TUI 面板路径（config_service）同单修复：get_panel 共享读维持空身份基线（_PANEL_READS 合并缓存要求身份无关），per-user 叠加移至 _handle_config_request 请求级（2026-12-24 检视意见采纳）。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/marketplace/hub_install_state.py`（files）<br>`tests/unit_tests/server/marketplace/test_hub_install_state.py`（files）<br>`jiuwenswarm/server/runtime/marketplace`（历史模块声明） | [B_20261201_1050_hub-install-state-lock](bugfix/jiuwenswarm/server/runtime/marketplace/B_20261201_1050_hub-install-state-lock.md) | B | Hub 安装账本读-改-写缺乏跨进程锁导致安装记录丢失 | openjiuwen_ai | 无独立 D：复用同目录 extension_install_state 已有的事务与 portalocker 锁实现，属缺陷修复，无独立设计文档。 |
| `agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/marketplace/hub_publish_client.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_publish_errors.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_service.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_store.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/assetPublishErrors.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/assetPublish.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`tests/unit_tests/server/marketplace/test_hub_publish_client.py`（files）<br>`tests/unit_tests/server/marketplace/test_asset_publish_keycloak.py`（files）<br>`tests/unit_tests/server/marketplace/test_asset_publish_store.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/assetPublishDrawer.test.mjs`（files）<br>`jiuwenswarm/server/runtime/marketplace`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261216_1506_skill-detail-limit](bugfix/jiuwenswarm/server/runtime/marketplace/B_20261216_1506_skill-detail-limit.md) | B | Skill 发布时缺少 SkillHub 具体上传错误的中英文提示 | waunlee | 无独立 D：发布记录新增可选的错误原因和参数，复用现有发布流程与网页语言包。 |
| `agent-runtime/session-management`（文档级关联） | —（未声明） | [B_20261026_1606_issue-5753-session-project-binding](bugfix/jiuwenswarm/server/runtime/session/B_20261026_1606_issue-5753-session-project-binding.md) | B | Issue #5753：普通会话发送消息后混入全局项目目录 | 待确认 | 待核实 |
| <a id="module-jiuwenswarm-server-control-store"></a>`agent-runtime/session-management`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/cron_session.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/control/store/project_queries.py`（files）<br>`jiuwenswarm/server/control/repositories/session_repository.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/session_adapter.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useSidebarMenu.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`tests/unit_tests/common/test_cron_session.py`（files）<br>`tests/unit_tests/server/test_session_metadata.py`（files）<br>`tests/unit_tests/server/test_project_handlers.py`（files）<br>`tests/unit_tests/server/test_gateway_adapter.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/control/store`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261125_0115_cron-pin-sidebar-blackhole](bugfix/jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |
| `agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/server/runtime/session/execution_settings.py`（files）<br>`tests/unit_tests/server/test_execution_settings.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [B_20261126_0954_native-npc-team-first-turn](bugfix/jiuwenswarm/server/runtime/session/B_20261126_0954_native-npc-team-first-turn.md) | B | 原生 NPC 队伍首轮发言失败 | kdgmpw | 无独立 D：修复现有原生 NPC Team 装配契约。 |
| `agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session/session_info.py`（files）<br>`tests/unit_tests/agentserver/test_session_metadata_corrupted.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [B_20261126_1308_session-metadata-corrupted-marker](bugfix/jiuwenswarm/server/runtime/session/B_20261126_1308_session-metadata-corrupted-marker.md) | B | 损坏 metadata.json 的会话在列表中伪装成合法旧会话，团队身份字段静默丢失 | zhangpu | 无独立 D：防御性呈现契约修复，复用 _read_metadata 既有读路径补显式失败状态并在合成层打标、投影层透传，无独立设计文档。 |
| `agent-runtime/session-management`（历史登记映射） | `tests/unit_tests/test_project_store.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [B_20261130_1415_windows-project-dir-alias](bugfix/jiuwenswarm/server/runtime/session/B_20261130_1415_windows-project-dir-alias.md) | B | Windows 项目目录尾点/尾空格别名绕过创建查重 | taozhenyu | 无独立 D：对现有项目目录唯一性契约的小范围实现修复，无独立设计文档。 |
| `agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/server/runtime/session/context_snapshot.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history_ops.py`（files）<br>`tests/unit_tests/test_context_snapshots.py`（files）<br>`tests/unit_tests/test_session_history_diagnostics.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [B_20261130_1510_context-snapshot-lock](bugfix/jiuwenswarm/server/runtime/session/B_20261130_1510_context-snapshot-lock.md) | B | 上下文快照慢刷盘占用会话锁，导致原生消息落盘超时 | 刘瑜 | 无独立 D：修正现有持久化锁的范围，保留快照格式、原生 checkpoint 提交权威及生命周期围栏，无独立设计文档。 |
| `agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/server/runtime/session/session_message_service.py`（files）<br>`jiuwenswarm/server/runtime/session/session_message_store.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/session_messaging_toolkit.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/user_turn.py`（files）<br>`jiuwenswarm/office/documents.py`（files）<br>`jiuwenswarm/office/excel/persona/excel.md`（files）<br>`jiuwenswarm/office/powerpoint/persona/powerpoint.md`（files）<br>`jiuwenswarm/office/word/persona/word.md`（files）<br>`tests/unit_tests/agentserver/test_session_message_reply.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [B_20261201_1550_cross-session-reply](bugfix/jiuwenswarm/server/runtime/session/B_20261201_1550_cross-session-reply.md) | B | 跨会话消息的结果只靠目标模型自觉回传，发送方等不到下文 | zhiwen | 无独立 D：在跨会话消息既有设计（单向投递、目标需要回信时自行调用发送工具）之上，新增由平台保证的可选回传；无独立设计文档，取舍记录在本文。 |
| `agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/server/runtime/session/session_message_service.py`（files）<br>`tests/unit_tests/agentserver/test_session_message_document.py`（files）<br>`tests/unit_tests/agentserver/test_session_client_app.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [B_20261202_0036_closed-document-rejects-messages](bugfix/jiuwenswarm/server/runtime/session/B_20261202_0036_closed-document-rejects-messages.md) | B | 文档关闭后，另一个文档仍能给它的对话发任务 | zhiwen | 无独立 D：会话间消息的既有校验链不变，在发送入口和执行前各加一项文档是否打开的检查。无独立设计文档，取舍记录在本文。 |
| `agent-runtime/session-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/session/project_git.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`tests/unit_tests/server/test_project_git_availability.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261202_1702_macos-git-availability](bugfix/jiuwenswarm/server/runtime/session/B_20261202_1702_macos-git-availability.md) | B | 修复 macOS 项目 Git 不可用时的分支名误报 | kdgmpw | 无独立 D：修复现有项目 Git 接口的错误归类，沿用项目与会话管理文档定义的 Git 状态。 |
| <a id="module-jiuwenswarm-agents-harness-common-rails-eternal_conversation"></a>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-server`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/eternal_conversation/coordinator.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/eternal_conversation/rail.py`（files）<br>`jiuwenswarm/runtime/checkpoint_budget.py`（files）<br>`jiuwenswarm/runtime/context_checkpointer.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_warm_pool.py`（files）<br>`jiuwenswarm/server/runtime/managed_memory_http.py`（files）<br>`jiuwenswarm/server/runtime/session/context_snapshot.py`（files）<br>`jiuwenswarm/server/worker/capabilities.py`（files）<br>`jiuwenswarm/server/worker/execution_host.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails/eternal_conversation`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| `agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`tests/unit_tests/server/test_session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [B_20261208_1431_session-list-prewarm](bugfix/jiuwenswarm/server/runtime/session/B_20261208_1431_session-list-prewarm.md) | B | 预热标记目录进入会话列表 | kdgmpw | 无独立 D：恢复现有会话 ID 契约的小范围修复。 |
| `agent-runtime/session-management`<br>`agent-server` | `jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/runtime/session/coordinator.py`（files）<br>`jiuwenswarm/runtime/session/execution_registry.py`（files）<br>`tests/unit_tests/agentserver/test_team_helpers.py`（files）<br>`tests/unit_tests/runtime/test_runtime_session_coordinator.py`（files） | [B_20261215_1039_team-observer-round-state](bugfix/jiuwenswarm/server/runtime/session/B_20261215_1039_team-observer-round-state.md) | B | 集群首轮挂流提前置闲与后续轮次恢复漏提交 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| 待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/runtime/session/coordinator.py`（files）<br>`jiuwenswarm/runtime/team_session_lifecycle.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/runtime/test_runtime_service.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261216_1159_team-request-stream-outcome](bugfix/jiuwenswarm/server/runtime/session/B_20261216_1159_team-request-stream-outcome.md) | B | 团队业务请求交付终止性错误后误记成功 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| 待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-server`（历史登记映射） | `jiuwenswarm/runtime/events.py`（files）<br>`jiuwenswarm/runtime/session/coordinator.py`（files）<br>`jiuwenswarm/runtime/session/execution_registry.py`（files）<br>`jiuwenswarm/runtime/session/model.py`（files）<br>`jiuwenswarm/server/execution_state.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`tests/unit_tests/agentserver/test_execution_state_store.py`（files）<br>`tests/unit_tests/agentserver/test_team_completion_runtime_snapshot.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明） | [B_20261216_1459_plan-approval-wait](bugfix/jiuwenswarm/server/runtime/session/B_20261216_1459_plan-approval-wait.md) | B | 单 Agent 计划审批等待时持续显示处理中 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| `agent-runtime/session-management`<br>`agent-runtime/agent-harness` | `jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/session_ops_service.py`（files）<br>`jiuwenswarm/runtime/context_checkpointer.py`（files）<br>`jiuwenswarm/server/runtime/session/context_snapshot.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_permission_recovery.py`（files）<br>`tests/unit_tests/test_context_checkpointer.py`（files）<br>`tests/unit_tests/test_checkpoint_memory_budget.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_permission_cold_snapshot.py`（files） | [B_20261218_1454_native-context-checkpoint](bugfix/jiuwenswarm/server/runtime/session/B_20261218_1454_native-context-checkpoint.md) | B | 移除与 Core 步骤检查点重复的 Swarm 上下文快照写入 | 刘瑜 | 无独立 D：沿用 Core 的 S_02_session-step-checkpoints 和 Swarm 的历史回放、审批恢复契约，无独立设计。 |
| `agent-runtime/session-management` | `jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_history_messages.py`（files） | [B_20261222_1545_cron-failure-duplicate-history](bugfix/jiuwenswarm/server/runtime/session/B_20261222_1545_cron-failure-duplicate-history.md) | B | 定时任务失败补写重复写入 chat.error 与 chat.request_completed | liangfuqi | 无独立 D：修复现有错误历史去重契约在 EventBus 平台写入路径的缺口，并补充失败类 completion 的请求级去重，无独立设计文档。 |
| `agent-runtime/session-management`（文档级关联） | —（未声明） | [B_20261026_1606_issue-5753-session-project-binding](bugfix/jiuwenswarm/server/runtime/session/issue-5753-session-project-binding.md) | B | Issue #5753：普通会话发送消息后混入全局项目目录 | 待确认 | 待核实 |
| `agent-server/skill-management`（历史登记映射）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`tests/unit_tests/agentserver/test_skill_manager_enterprise_state.py`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明） | [B_20261103_0936_skill-action-param-type-validation](bugfix/jiuwenswarm/server/runtime/skill/B_20261103_0936_skill-action-param-type-validation.md) | B | 技能安装/更新/卸载入口参数类型校验缺失修复 | openjiuwen_ai | 无独立 D：三个入口的参数契约（string 标识、boolean force）已由前端 webHttpClient 与 EnterpriseSkillSourcePanel 既有调用形态声明，本次为入口 类型校验层缺失的补接，无独立设计。 |
| `agent-server/skill-management`（历史登记映射） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`tests/unit_tests/agentserver/test_skills_import_upload_and_knowledge.py`（files）<br>`tests/unit_tests/agentserver/test_skill_manager_path_safety.py`（files）<br>`tests/unit_tests/agentserver/test_skill_manager_clawhub_owner_handle.py`（files）<br>`tests/unit_tests/test_app_web_skill_upload.py`（files）<br>`docs/zh/技能.md`（files）<br>`docs/en/Skills.md`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明） | [B_20261116_1412_skill-import-validation-and-list](bugfix/jiuwenswarm/server/runtime/skill/B_20261116_1412_skill-import-validation-and-list.md) | B | 技能导入元数据与 ZIP 路径安全校验修复 | zhangzhongteng | 无独立 D：用户确认统一个人版技能导入和市场安装的元数据校验，并修复 ZIP 原始文件名及路径检查；无独立设计。 |
| `agent-server/skill-management`（历史登记映射）<br>`channel-access/web-channel`（历史登记映射） | `jiuwenswarm/server/runtime/skill/skills_multipart_http.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_requests.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillHubEndpointContract.test.mjs`（files）<br>`tests/unit_tests/test_app_web_skill_upload.py`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/channels/web`（历史模块声明） | [B_20261117_1019_skill-upload-temp-leak](bugfix/jiuwenswarm/server/runtime/skill/B_20261117_1019_skill-upload-temp-leak.md) | B | 技能导入的两阶段上传临时目录永久残留 | mengliang0116 | 无独立 D：两阶段上传缺少文件生命周期归属，属实现缺陷的小范围修复，不引入新的架构设计；接口与生命周期契约记录在本文。 |
| `agent-server/skill-management`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/server/runtime/skill/skillpack_install.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`tests/unit_tests/agentserver/test_skill_index_refresh_nonblocking.py`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [B_20261124_1214_skill-index-refresh-event-loop-block](bugfix/jiuwenswarm/server/runtime/skill/B_20261124_1214_skill-index-refresh-event-loop-block.md) | B | Skill 安装与索引刷新同步 rglob 扫描阻塞 Worker 事件循环 | Xiangju Zhu | 无独立 D：针对异步事件循环被同步磁盘扫描阻塞的运行时缺陷修复，不改变外部 RPC 协议与 agent-data.json 产物格式，无独立前置设计文档。 |
| `agent-server/skill-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillDetailView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/EnterpriseSkillSourcePanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/EnterpriseSkillSourcePanel/installMetadata.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/skillPanelUtils.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/types.ts`（files）<br>`tests/unit_tests/agentserver/test_skill_manager_enterprise_state.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/enterpriseSkillSourceInstallMetadata.test.mjs`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261126_1750_source-skill-display-name-ledger](bugfix/jiuwenswarm/server/runtime/skill/B_20261126_1750_source-skill-display-name-ledger.md) | B | 企业源技能广场改名后账本 display_name 冻结及前后端展示优先级不一致 | meizi6 | 无独立 D：线上缺陷（Issue |
| `agent-server/skill-management`（文档级关联） | `jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/SKILL.md`（files）<br>`tests/unit_tests/test_builtin_catalog.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills`（历史模块声明） | [B_20261127_1452_builtin-catalog-direct-naming](bugfix/jiuwenswarm/server/runtime/skill/B_20261127_1452_builtin-catalog-direct-naming.md) | B | 内置能力总目录未列出子技能名称导致点名失效 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| `agent-server/skill-management`（文档级关联）<br>`agent-server/skill-management`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/common/builtin_skills.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_sync_http.py`（files）<br>`jiuwenswarm/server/runtime/skill/skillpack_install.py`（files）<br>`jiuwenswarm/server/runtime/assets/adapters/skill.py`（files）<br>`tests/unit_tests/test_builtin_catalog.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/server/runtime/assets`（历史模块声明） | [B_20261129_1726_builtin-skill-duplicate-install](bugfix/jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| `agent-server/skill-management`（历史登记映射）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`tests/unit_tests/agentserver/test_skill_uninstall_remove_failure.py`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明） | [B_20261201_1448_skill-uninstall-remove-failure](bugfix/jiuwenswarm/server/runtime/skill/B_20261201_1448_skill-uninstall-remove-failure.md) | B | 技能卸载删除目录失败仍返回成功 | liujiayu75 | 无独立 D：无独立 D；在既有 skills.uninstall 返回契约内补齐删除失败语义，不改变成功路径。 |
| `agent-server/skill-management`（历史登记映射） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`tests/unit_tests/agentserver/test_skill_uninstall_batch.py`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明） | [B_20261207_1111_batch-shared-origin](bugfix/jiuwenswarm/server/runtime/skill/B_20261207_1111_batch-shared-origin.md) | B | 批量卸载把共享 local 来源当成唯一身份 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) |
| `agent-server/skill-management`（历史登记映射） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`tests/unit_tests/agentserver/test_skill_manager_team_skills_hub.py`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明） | [B_20261207_1715_teamskills-force-remove-failure](bugfix/jiuwenswarm/server/runtime/skill/B_20261207_1715_teamskills-force-remove-failure.md) | B | Team Skills Hub force 初始化删除失败仍返回成功 | liujiayu75 | 无独立 D：无独立 D；在既有 Team Skills Hub init 返回契约内补齐删除失败语义，不改变成功路径。 |
| <a id="module-skill-management"></a>`agent-runtime/symphony-integration`<br>`agent-server/skill-management` | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/skill_retrieval_toolkits.py`（files）<br>`jiuwenswarm/runtime/symphony/skill_retrieval/runtime.py`（files）<br>`tests/unit_tests/symphony/test_skill_retrieval_runtime.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/skillGraphPanel.test.mjs`（files） | [B_20261214_1104_taxonomy-build-budget](bugfix/jiuwenswarm/server/runtime/skill/B_20261214_1104_taxonomy-build-budget.md) | B | 配置专家目录导致小规模分类索引构建 | lin-xiaoyu | 无独立 D：按 Issue 8177 确认技能与专家合计的构建预算，沿用既有 RPC，无独立设计文档。 |
| <a id="module-builtin-skills"></a>`builtin-skills` | `jiuwenswarm/common/builtin_skills.py`（files）<br>`tests/unit_tests/test_builtin_catalog.py`（files）<br>`docs/zh/智能体.md`（files）<br>`docs/en/Agent.md`（files） | [B_20261226_1606_app-builder-builtin-sync](bugfix/jiuwenswarm/server/runtime/skill/B_20261226_1606_app-builder-builtin-sync.md) | B | 修复 App Builder 因缺少历史指纹而无法更新 | kdgmpw | 无独立 D：用户明确要求内置 App Builder 始终跟随随包版本，无独立设计文档。 |
| `agent-server/skill-management`（文档级关联）<br>`agent-server/skill-management`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/common/builtin_skills.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/legacy_versions.json`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/SKILL.md`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/skill_display.md`（files）<br>`tests/unit_tests/test_builtin_catalog.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills`（历史模块声明） | [B_20261103_1636_builtin-catalog-upgrade](bugfix/jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| `agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`tests/unit_tests/agentserver/test_supervisor_forwarding.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/sessionInput.test.mjs`（files）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261107_1505_6226-forwarding-replay](bugfix/jiuwenswarm/server/supervisor/B_20261107_1505_6226-forwarding-replay.md) | B | 历史回放触发转发队列溢出及前端计时不收尾 | kdgmpw | 无独立 D：对现有有界转发及前端终态处理的小范围修复，无独立设计。 |
| 不适用（辅助/治理范围）<br>`agent-server`（历史登记映射） | `jiuwenswarm/common/process_identity.py`（files）<br>`jiuwenswarm/server/ipc/stream.py`（files）<br>`jiuwenswarm/server/supervisor/resident_lifecycle.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`tests/unit_tests/agentserver/test_worker_process_identity.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/ipc`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明） | [B_20261127_1636_macos-resident-worker-clock-drift](bugfix/jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/quota-management`（文档级补充关联） | `jiuwenswarm/server/supervisor/failure_history_io.py`（files）<br>`jiuwenswarm/agents/harness/common/session_ops_service.py`（files）<br>`docs/zh/runtime-worker-lifecycle.md`（files）<br>`docs/en/runtime-worker-lifecycle.md`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/front/router.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session/session_info.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/sidebarModel.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/index.ts`（files）<br>`tests/unit_tests/agentserver/test_worker_failure_history.py`（files）<br>`tests/unit_tests/agentserver/test_worker_failure_fork_history.py`（files）<br>`tests/unit_tests/server/jiuwenmate/test_session_scheduler.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/historyRestorePagination.test.mjs`（files）<br>`jiuwenswarm/agents/harness/common`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/server/front`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/supervisor/resident_lifecycle.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`tests/unit_tests/agentserver/test_worker_identity_replacement.py`（files）<br>`jiuwenswarm/server/supervisor`（历史模块声明） | [B_20261204_1054_worker-fingerprint-retirement-restart](bugfix/jiuwenswarm/server/supervisor/B_20261204_1054_worker-fingerprint-retirement-restart.md) | B | Worker 指纹变化后退役完成仍阻断重启 | 刘瑜 | 无独立 D：修复现有常驻 Worker 替换路径，不改变进程归属验证、IPC 协议或最终关闭的成功标准，无独立设计。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/supervisor/resident_lifecycle.py`（files）<br>`tests/unit_tests/agentserver/test_worker_identity_replacement.py`（files）<br>`jiuwenswarm/server/supervisor`（历史模块声明） | [B_20261204_2243_worker-lease-release-race](bugfix/jiuwenswarm/server/supervisor/B_20261204_2243_worker-lease-release-race.md) | B | 强制结束 Worker 后立即检查生命周期租约导致替换偶发失败 | zzhang-fr | 无独立 D：只把退役后的租约检查从单次尝试改为在原有截止时间内轮询，不改变进程归属验证、IPC 协议或关闭成功标准，无独立设计。 |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/utils/diff_service.py`（files）<br>`tests/unit_tests/server/test_diff_service.py`（files）<br>`jiuwenswarm/server/utils`（历史模块声明） | [B_20261204_1840_diff-git-output-utf8-decoding](bugfix/jiuwenswarm/server/utils/B_20261204_1840_diff-git-output-utf8-decoding.md) | B | DiffService 的 git 输出严格 UTF-8 解码导致变更信息丢失 | openjiuwen_ai | 无独立 D：局部修复对齐同文件与 project_git.py 既有的 errors="replace" 约定，无独立设计。 |
| `agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/worker/event_store.py`（files）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261105_1518_worker-dispatch-slot-accounting](bugfix/jiuwenswarm/server/worker/B_20261105_1518_worker-dispatch-slot-accounting.md) | B | Worker 派发容量排除已返回的 handler | kdgmpw | 无独立 D：按会话中确认的最小修复方案调整 Worker 内部计数。 |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/ipc/protocol.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/server/worker/event_store.py`（files）<br>`jiuwenswarm/server/worker/service.py`（files）<br>`tests/unit_tests/agentserver/test_worker_completion_replies.py`（files）<br>`tests/unit_tests/agentserver/test_inflight_stream_recovery.py`（files）<br>`tests/unit_tests/agentserver/fixtures/inflight_stream_runtime.py`（files）<br>`jiuwenswarm/server/ipc`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261204_1102_stream-completion-retention](bugfix/jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| `agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/worker/gateway_bridge.py`（files）<br>`tests/unit_tests/agentserver/test_inflight_stream_recovery.py`（files）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261208_1200_cron-command-replayed-on-chat-reopen](bugfix/jiuwenswarm/server/worker/B_20261208_1200_cron-command-replayed-on-chat-reopen.md) | B | 重开聊天使已撤销的定时提醒重新出现 | Song Haoran | 无独立 D：修复会话恢复时重复投递定时命令的实际故障。 |
| `agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/worker/execution_requests.py`（files）<br>`tests/unit_tests/agentserver/test_team_control_handlers.py`（files）<br>`tests/unit_tests/agentserver/test_front_method_validation.py`（files）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261218_0958_team-quota-dispatch](bugfix/jiuwenswarm/server/worker/B_20261218_0958_team-quota-dispatch.md) | B | 企业版团队配额查询未到达配额处理器 | xiaoxd16 | 无独立 D：恢复已有团队配额查询的请求分发，沿用现有协议和配额规则。 |
| `agent-server` | `jiuwenswarm/server/worker/diagnostics.py`（files）<br>`jiuwenswarm/server/worker/output_logs.py`（files）<br>`jiuwenswarm/server/worker/service.py`（files）<br>`jiuwenswarm/server/worker/stub.py`（files） | [B_20261225_1155_worker-stall-dumps](bugfix/jiuwenswarm/server/worker/B_20261225_1155_worker-stall-dumps.md) | B | 移除 Worker 卡顿时的定时全线程抓栈 | 刘瑜 | 无独立 D：沿用现有心跳和 Supervisor 恢复协议，仅调整卡顿取证方式。 |
| `observability`（文档级关联）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`observability` | `jiuwenswarm/common/observability_config.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/agents/harness/observability_runtime.py`（files）<br>`jiuwenswarm/agents/harness/agent_observability.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/observability/runtime.py`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`tests/unit_tests/common/test_observability_config.py`（files）<br>`tests/unit_tests/agentserver/test_observability_hot_reload.py`（files）<br>`tests/unit_tests/agentserver/test_trajectory_runtime_wiring.py`（files）<br>`tests/unit_tests/agentserver/test_debug_trace.py`（files）<br>`tests/unit_tests/agentserver/test_ttse_plugin_runtime.py`（files）<br>`docs/en/DebugTrace.md`（files）<br>`docs/zh/调试追踪.md`（files）<br>`pyproject.toml`（files）<br>`uv.lock`（files）<br>`docker/Dockerfile.claw`（files）<br>`docker/openshift/Dockerfile.claw`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/agents/harness`（历史模块声明）<br>`jiuwenswarm/resources`（历史模块声明） | [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| 待映射（未声明） | —（未声明） | [B_20261209_team-idle-marker-lost-finalize-race](bugfix/openjiuwen-core/B_20261209_team-idle-marker-lost-finalize-race.md) | 说明 | — | 待确认 | 待核实 |
| <a id="module-packages-jiuwenswarm-office-addin"></a>`office-integration`（文档级关联） | `packages/jiuwenswarm-office-addin/src/conversationModel.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/copy.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/conversationModel.test.ts`（files）<br>`packages/jiuwenswarm-office-addin`（历史模块声明） | [B_20261202_0036_slash-command-plain-notice](bugfix/packages/jiuwenswarm-office-addin/B_20261202_0036_slash-command-plain-notice.md) | B | 侧边栏输入 /plan、/fork 显示红色 COMMAND_UNKNOWN 错误 | zhiwen | 无独立 D：侧边栏把一轮失败映射为提示的既有方式不变，只新增一种普通提示。无独立设计文档，取舍记录在本文。 |
| `office-integration`（文档级关联） | `packages/jiuwenswarm-office-addin/src/wpsDocument.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/wpsPane.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/wpsDocument.test.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/taskpane.wps-presentation.test.ts`（files）<br>`packages/jiuwenswarm-office-addin`（历史模块声明） | [B_20261202_1120_wps-closed-document-leaves](bugfix/packages/jiuwenswarm-office-addin/B_20261202_1120_wps-closed-document-leaves.md) | B | WPS 关闭的文档仍挂在打开的文件列表里，名称显示为 null | zhiwen | 无独立 D：文档登记靠侧边栏续租、租约到期即撤销的既有约定不变；WPS 侧边栏在文档关闭后自己停止续租，文档再打开时重新登记。无独立设计文档，取舍记录在本文。 |
| `office-integration`（文档级关联） | `packages/jiuwenswarm-office-addin/src/wordPassage.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/fakeWord.ts`（files）<br>`packages/jiuwenswarm-office-addin/src/docEditReview.test.ts`（files）<br>`packages/jiuwenswarm-office-addin`（历史模块声明） | [B_20261204_1500_word-edit-card-undo](bugfix/packages/jiuwenswarm-office-addin/B_20261204_1500_word-edit-card-undo.md) | B | Office Word 中"直接修改"的建议卡片点撤销报"edited since"，撤不回 | zhiwen | 无独立 D：建议卡片用书签记下改动范围、撤销时按书签恢复的既有方式不变，只修正书签覆盖的范围。无独立设计文档，取舍记录在本文。 |
| 待映射（原声明：`jiuwenswarm/runtime`） | `jiuwenswarm/runtime/service.py`（files）<br>`tests/unit_tests/server/extensions/test_chat_send_extension_mount.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明） | [B_20261214_1931_session-equipment-stateless](bugfix/runtime/B_20261214_1931_session-equipment-stateless.md) | B | 默认 MCP 配置查询产生未命名会话 | kdgmpw | 无独立 D：恢复默认配置接口已有的无状态语义。 |
| <a id="module-quota-management"></a>`agent-runtime/session-management`<br>`agent-server`<br>`agent-server/enterprise/quota-management`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/server/runtime/session/session_archive.py`（files）<br>`jiuwenswarm/server/handlers/session.py`（files）<br>`jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useSidebarMenu.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/teamApi.ts`（files）<br>`tests/unit_tests/server/test_archive_lifecycle.py`（files）<br>`tests/unit_tests/server/test_cron_sessions_delete_team_purge.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appMount.test.mjs`（files） | [B_20261226_1448_cluster-session-quota](bugfix/runtime/B_20261226_1448_cluster-session-quota.md) | B | 企业版从侧栏删除集群会话后释放配额并刷新新建任务页 | 垚垚 | 无独立 D：根据问题 9065 复现并沿用现有会话删除和配额契约，无独立设计文档。 |
| 不适用（辅助/治理范围） | `scripts/jiuwenswarm.spec`（files）<br>`scripts/memory_bundle.py`（files）<br>`scripts/verify_memory_bundle.py`（files）<br>`scripts/build-exe.ps1`（files）<br>`scripts/build-exe.bat`（files）<br>`scripts/build-electron-exe.ps1`（files）<br>`scripts/build-macos.sh`（files）<br>`scripts/build-electron-exe.sh`（files）<br>`tests/unit_tests/scripts/test_memory_bundle.py`（files）<br>`pyproject.toml`（files）<br>`uv.lock`（files）<br>`scripts`（历史模块声明） | [B_20261118_1150_memory-frozen-registration](bugfix/scripts/B_20261118_1150_memory-frozen-registration.md) | B | 修复冻结后端中 JiuwenMemory 动态实现漏包 | ToNy_St4rk | 无独立 D：按已确认的发布包故障进行局部打包修复，不改变 Memory 的公共接口或运行时配置契约。 |
| 不适用（辅助/治理范围） | `scripts/jiuwenswarm_exe_entry.py`（files）<br>`scripts/windows-cli-preservation.iss`（files）<br>`jiuwenswarm/common/windows_upgrade_config.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_local_cli.py`（files）<br>`tests/unit_tests/common/test_windows_cli_paths.py`（files）<br>`scripts`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明） | [B_20261125_2150_windows-installer-restore-bootstrap](bugfix/scripts/B_20261125_2150_windows-installer-restore-bootstrap.md) | B | Windows 安装器恢复进程隔离初始化与分派测试修正 | XinchenZzz | 无独立 D：对 Issue 7056 已有恢复事务的局部故障修复及测试适配，没有新增独立设计。 |
| 不适用（辅助/治理范围）<br>`agent-server/worker-dispatch`（历史登记映射） | `scripts/jiuwenswarm.spec`（files）<br>`tests/unit_tests/scripts/test_frozen_management_adapters.py`（files）<br>`scripts`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明） | [B_20261202_1713_frozen-management-adapter-imports](bugfix/scripts/B_20261202_1713_frozen-management-adapter-imports.md) | B | 修复冻结包缺失按模块名加载的管理适配器 | jackma547 | 无独立 D：打包配置遗漏动态导入模块的缺陷修复，沿用既有 hidden imports 契约，无独立设计文档。 |
| `channel-access/desktop` | `scripts/build-electron-exe.ps1`（files）<br>`scripts/build-electron-exe.sh`（files）<br>`scripts/build-exe.bat`（files）<br>`scripts/build-exe.ps1`（files）<br>`scripts/build-macos.sh`（files）<br>`scripts/build.ps1`（files）<br>`scripts/build.sh`（files）<br>`tests/unit_tests/test_build_config.py`（files） | [B_20261215_1230_electron-locked-dependencies](bugfix/scripts/B_20261215_1230_electron-locked-dependencies.md) | B | 修复 Windows Electron 打包重复刷新 JiuwenMemory 导致的依赖校验失败 | XinchenZzz | 无独立 D：恢复既有锁文件约束，沿用外层依赖准备和冻结产物校验流程。 |
| 待映射（原声明：`scripts`） | `scripts/jiuwenswarm.spec`（files）<br>`scripts/memory_bundle.py`（files）<br>`scripts/verify_memory_bundle.py`（files）<br>`tests/unit_tests/scripts/test_memory_bundle.py`（files）<br>`docs/zh/记忆Portal.md`（files）<br>`docs/en/Memory-Portal.md`（files）<br>`scripts`（历史模块声明） | [B_20261216_1327_memory-client-mcp-bundle](bugfix/scripts/B_20261216_1327_memory-client-mcp-bundle.md) | B | 修复桌面包遗漏第三方 Agent 记忆 MCP 桥接模块 | y00841611 | 无独立 D：修复既有 Local MCP 接入及发布验证，不改变公共接口或自动接管已有记忆服务。 |
| <a id="module-tests-unit_tests-personal_context"></a>不适用（辅助/治理范围） | `tests/unit_tests/gateway/test_cron_live_bus.py`（files）<br>`tests/unit_tests/personal_context/test_closed_class_inventory.py`（files）<br>`tests/unit_tests/gateway`（历史模块声明）<br>`tests/unit_tests/personal_context`（历史模块声明） | [B_20261031_1038_cron-migration-ut](bugfix/tests/unit_tests/B_20261031_1038_cron-migration-ut.md) | B | cron 会话迁移的实时流测试与类清点兼容修复 | kdgmpw | 无独立 D：对现有测试契约和解释器兼容性的小范围修复，无独立设计。 |
| <a id="module-tests-unit_tests-server-extensions"></a><a id="module-tests-fixtures-ttse_plugin"></a>不适用（辅助/治理范围） | `tests/unit_tests/agentserver/test_ttse_plugin_runtime.py`（files）<br>`tests/unit_tests/server/extensions/test_ttse_plugin_package.py`（files）<br>`tests/unit_tests/conftest.py`（files）<br>`tests/fixtures/ttse_plugin/manifest.json`（files）<br>`tests/fixtures/ttse_plugin/config.yaml`（files）<br>`tests/fixtures/ttse_plugin/rails/ttse_plugin_rail.py`（files）<br>`scripts/package_ttse_plugin.py`（files）<br>`tests/unit_tests/agentserver`（历史模块声明）<br>`tests/unit_tests/server/extensions`（历史模块声明）<br>`tests/fixtures/ttse_plugin`（历史模块声明）<br>`scripts`（历史模块声明） | [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |
| 不适用（辅助/治理范围） | `tests/unit_tests/agentserver/test_ttse_plugin_runtime.py`（files）<br>`tests/unit_tests/agentserver`（历史模块声明） | [B_20261031_1048_ttse-core-dependent-ut](bugfix/tests/unit_tests/agentserver/B_20261031_1048_ttse-core-dependent-ut.md) | B | 暂时移除依赖未合入 core 工厂能力的插件 UT | xinyang_bali | 无独立 D：用户明确要求暂时删除依赖 core 的相关 UT，不调整依赖或运行实现，无独立 D。 |
| 不适用（辅助/治理范围） | `tests/unit_tests/agentserver/test_image_fallback_notice_nonstreaming.py`（files）<br>`tests/unit_tests/agentserver/test_paid_search_configuration.py`（files）<br>`tests/unit_tests/agentserver`（历史模块声明） | [B_20261117_1050_adapter-ut-fixtures](bugfix/tests/unit_tests/agentserver/B_20261117_1050_adapter-ut-fixtures.md) | B | 图片降级提示与付费搜索 UT 的测试替身和断言漂移 | TwZhang | 无独立 D：根据用户提供的 UT 报告修正测试替身及副作用断言，无独立设计。 |
| 不适用（辅助/治理范围） | —（未声明） | [B_20261026_2035_gateway-contract-collection](bugfix/tests/unit_tests/common/B_20261026_2035_gateway-contract-collection.md) | B | Gateway 拆包后协议契约测试无法收集 | 待确认 | 待核实 |
| 不适用（辅助/治理范围） | —（未声明） | [B_20261026_2035_gateway-contract-collection](bugfix/tests/unit_tests/common/gateway-contract-collection.md) | B | Gateway 拆包后协议契约测试无法收集 | 待确认 | 待核实 |
| 不适用（辅助/治理范围）<br>`agent-server/skill-management`（文档级关联）<br>`agent-runtime/agent-harness`（文档级关联）<br>`agent-server/skill-management`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射） | `jiuwenswarm/resources/agent/workspace/skills`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/agents/harness/common`（历史模块声明） | [D-20261103-1123-builtin-skill-catalog](designs/active/D_20261103_1123_builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`app-market`（文档级关联）<br>不适用（辅助/治理范围） | `jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin`（历史模块声明） | [D-20261103-1444-app-role-session](designs/active/D_20261103_1444_app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| <a id="module-docs"></a>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/agents/harness/common`（历史模块声明）<br>`docs`（历史模块声明） | [D-20261104-1141-npc-team-member-sessions](designs/active/D_20261104_1141_npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| <a id="module-openjiuwen-agent_teams"></a>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-core/agent-teams`（历史登记映射） | `jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server/control`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/settings`（历史模块声明）<br>`openjiuwen/agent_teams`（历史模块声明） | [D-20261111-1722-team-goal-config](designs/active/D_20261111_1722_team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| <a id="module-packages-ptc-v8-native"></a><a id="module-agent-gateway-agent_gateway-common"></a><a id="module-agent-gateway-agent_gateway-channel_manager-web"></a><a id="module-agent-gateway-agent_gateway-message_handler"></a><a id="module-agent-core-openjiuwen-core-events"></a>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`observability`<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-runtime/agent-harness/ptc-runtime`（文档级关联）<br>不适用（辅助/治理范围）<br>外仓引用（`agent-gateway`；范围：`agent_gateway/common 的模式与协议契约`）<br>`channel-access/web-gateway`（历史登记映射）<br>`channel-access/gateway-messaging`（历史登记映射）<br>`agent-core/events`（文档级关联） | `jiuwenswarm/agents/harness/ptc`（历史模块声明）<br>`jiuwenswarm/agents/harness/common`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`packages/ptc-v8-native`（历史模块声明）<br>`scripts`（历史模块声明）<br>`agent-gateway/agent_gateway/common`（历史模块声明）<br>`agent-gateway/agent_gateway/channel_manager/web`（历史模块声明）<br>`agent-gateway/agent_gateway/message_handler`（历史模块声明）<br>`agent-core/openjiuwen/core/events`（历史模块声明） | [D-20261202-1105-ptc-mode](designs/active/D_20261202_1105_ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-server/skill-management`（历史登记映射）<br>`agent-server/skill-management`（文档级关联）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/extensions/runtime_management_extension`（历史模块声明） | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| `agent-server/skill-management`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-server/skill-management`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/extensions/runtime_management_extension`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [D-20261204-1537-skills-list-page](designs/active/D_20261204_1537_skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| `agent-runtime/session-management`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel`（历史登记映射） | `jiuwenswarm/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/front`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/channels/web`（历史模块声明） | [D-20261207-1057-session-execution-state-boundaries](designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) | D | 会话执行状态、事件缓冲与故障恢复分层设计 | douran | — |
| `agent-runtime/session-management`<br>`agent-server`<br>`channel-access/web-channel/web-ui` | —（未声明） | [D-20261217-1148-project-session-index](designs/active/D_20261217_1148_project-session-index/design.md) | D | 项目展示查询的会话投影索引 | kdgmpw | — |
| <a id="module-agent_teams-workflow"></a>`agent-core/swarmflow`（历史登记映射）<br>`channel-access/tui`（文档级关联） | `agent_teams/workflow`（历史模块声明）<br>`jiuwenswarm`（历史模块声明） | [SDD-0009](designs/archive/D_20260717_jiuwen-tui-swarmflow-human-session-adaptation/design.md) | D | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | @chenchunzhou | — |
| `agent-core/swarmflow`（历史登记映射）<br>`channel-access/tui`（文档级关联） | `agent_teams/workflow`（历史模块声明）<br>`jiuwenswarm`（历史模块声明） | [SDD-0010](designs/archive/D_20260730_jiuwen-tui-nested-workflow-and-budget-observability/design.md) | D | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | @chenchunzhou | — |
| `agent-core/swarmflow`（历史登记映射）<br>`channel-access/tui`（文档级关联） | `agent_teams/workflow`（历史模块声明）<br>`jiuwenswarm`（历史模块声明） | [SDD-0028](designs/archive/D_20260922_swarmflow-verify-fork-observability/design.md) | D | swarmflow verify / fork 可观测与前端呈现 | @xiajing | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明） | [D-20261106-1641-jiuwenmate-persistent-agent-host-integration](designs/archive/D_20261106_1641_jiuwenmate-persistent-agent-host/design.md) | D | JiuwenMate Core 宿主契约适配 | henry hu | — |
| <a id="module-jiuwenswarm-channels-web-frontend-src-features-jiuwenmate"></a>`jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-agent-mail-runtime](designs/archive/D_20261106_1713_jiuwenmate-agent-mail/design.md) | D | JiuwenMate 员工 Agent Mail 授权与邮件工具 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-dingtalk-cli-and-user-identity](designs/archive/D_20261106_1713_jiuwenmate-dingtalk-cli-access/design.md) | D | JiuwenMate 钉钉 CLI、用户身份与群文档能力 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-colleague-configuration-and-connections](designs/archive/D_20261106_1713_jiuwenmate-employee-config-and-connections/design.md) | D | JiuwenMate 员工配置发布与连接身份 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-group-records-search-and-sharing](designs/archive/D_20261106_1713_jiuwenmate-group-collaboration/design.md) | D | JiuwenMate 群协作、历史检索与来源分享 | henry hu | — |
| `jiuwenmate`<br>`agent-server` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-im-ingress-and-result-delivery](designs/archive/D_20261106_1713_jiuwenmate-im-ingress-delivery/design.md) | D | JiuwenMate IM 接入与候选结果投递 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-personal-data-cli-access](designs/archive/D_20261106_1713_jiuwenmate-lark-personal-data/design.md) | D | JiuwenMate 个人资料与 Lark CLI 用户身份 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-management-observability](designs/archive/D_20261106_1713_jiuwenmate-management-queries-and-stats/design.md) | D | JiuwenMate 管理查询与执行统计 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-employee-permissions-and-approvals](designs/archive/D_20261106_1713_jiuwenmate-permissions-and-approvals/design.md) | D | JiuwenMate 员工权限模式与工具审批 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-request-dispatch-and-control](designs/archive/D_20261106_1713_jiuwenmate-request-dispatch-and-control/design.md) | D | JiuwenMate 请求产生、执行与恢复运行时 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-request-recovery](designs/archive/D_20261106_1713_jiuwenmate-request-recovery/design.md) | D | JiuwenMate 遗留请求结清与恢复调度 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-scheduled-requests](designs/archive/D_20261106_1713_jiuwenmate-scheduled-requests/design.md) | D | JiuwenMate 定时任务与到期请求派发 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-web-private-conversations](designs/archive/D_20261106_1713_jiuwenmate-web-workbench/design.md) | D | JiuwenMate Web 会话工作台与管理观测 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate`（历史模块声明） | [D-20261106-1713-jiuwenmate-workspace-resources-and-knowledge](designs/archive/D_20261106_1713_jiuwenmate-workspace-and-knowledge/design.md) | D | JiuwenMate 资源、知识与 Lark 用户环境装配 | henry hu | — |
| `channel-access/web-channel/web-ui`<br>`agent-runtime` | `jiuwenswarm/channels/web/frontend/src/features/mcpApps/mcpAppContext.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/McpAppView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/user_turn.py`（files） | [D-20261123-1040-mcp-app-messaging-and-context](designs/archive/D_20261123_1040_mcp-app-messaging-and-context/design.md) | D | MCP App 消息与上下文投递 | henry hu | — |
| `agent-runtime/agent-harness/team-agent`<br>`agent-runtime`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/agents/harness/team/handlers/workflow_state.py`（files）<br>`jiuwenswarm/agents/harness/team/handlers/workflow_monitor_handler.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/RunGroupHeader.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/runGrouping.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/teamSliceApply.ts`（files） | [D-20261123-1040-swarmflow-host-recovery](designs/archive/D_20261123_1040_swarmflow-host-recovery/design.md) | D | Team SwarmFlow 宿主归因与恢复协作 | henry hu | — |
| `jiuwenmate` | `jiuwenswarm/server/jiuwenmate/welink_office_tool.py`（files）<br>`jiuwenswarm/server/jiuwenmate/welink_office_settings.py`（files）<br>`jiuwenswarm/server/jiuwenmate/welink_inbound.py`（files）<br>`jiuwenswarm/server/jiuwenmate/execution_driver.py`（files）<br>`jiuwenswarm/server/jiuwenmate/web_adapter.py`（files）<br>`jiuwenswarm/server/jiuwenmate/permission_runtime.py`（files） | [D-20261123-1247-jiuwenmate-welink-office](designs/archive/D_20261123_1247_jiuwenmate-welink-office/design.md) | D | JiuwenMate WeLink 邮件、日历与会议 | henry hu | — |
| <a id="module-tool-discovery"></a>`agent-runtime/agent-harness/tool-discovery`<br>`agent-runtime` | `jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/tool_retrieval_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/code/rails/heartbeat_rail.py`（files）<br>`jiuwenswarm/agents/harness/team/rails/team_member_skill_toolkit_rail.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`tests/unit_tests/agentserver/test_tool_discovery_language.py`（files） | [D-20261123-1625-bilingual-progressive-tool-discovery](designs/archive/D_20261123_1625_bilingual-progressive-tool-discovery/design.md) | D | 渐进式工具发现与双语目录 | henry hu | — |
| <a id="module-web-gateway"></a><a id="module-channel-access"></a>`channel-access/web-gateway`<br>`channel-access`<br>`agent-runtime/session-management` | `agent-gateway/agent_gateway/channel_manager/web/app_web_handlers.py`（files）<br>`agent-gateway/agent_gateway/routing/e2a_proxy.py`（files）<br>`agent-gateway/agent_gateway/routing/agent_request_timeout.py`（files）<br>`tests/unit_tests/gateway/test_app_web_handlers.py`（files）<br>`pyproject.toml`（files）<br>`uv.lock`（files）<br>`jiuwenswarm/server/front/router.py`（files）<br>`jiuwenswarm/server/control/methods.py`（files）<br>`jiuwenswarm/server/control/session_service.py`（files）<br>`jiuwenswarm/server/control/repositories/session_repository.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/session_adapter.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/server/handlers/session.py`（files）<br>`jiuwenswarm/server/runtime/session/session_rename.py`（files）<br>`jiuwenswarm/server/runtime/session/lifecycle.py`（files）<br>`tests/unit_tests/server/test_session_repository.py`（files） | [D-20261123-1638-gateway-session-e2a](designs/archive/D_20261123_1638_gateway-session-e2a/design.md) | D | Web 会话管理与 E2A 转发 | henry hu | — |
| `agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-runtime/agent-harness`（文档级关联） | —（未声明） | [team_expert_group_manifest_design](designs/archive/team_expert_group_manifest_design.md) | D | Team 模式接入专家团 Manifest 加载设计 | 待确认 | — |
| `agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-runtime/agent-harness`（文档级关联） | —（未声明） | [team_permission_design](designs/archive/team_permission_design.md) | D | Team 模式 Permissions 设计方案 | 待确认 | — |
| `agent-runtime/agent-harness/team-agent`（文档级关联） | —（未声明） | [team_plan_design](designs/archive/team_plan_design.md) | D | Team Plan 模式设计文档 | 待确认 | — |
| `agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-core/agent-teams`（文档级关联）<br>`agent-core/harness`（文档级关联） | —（未声明） | [team_worktree_isolation_agenttool_cn](designs/archive/team_worktree_isolation_agenttool_cn.md) | D | Team Teammate Worktree Isolation 设计文档 | 待确认 | — |
| <a id="module-connectors"></a><a id="module-jiuwenswarm-server-runtime-mcp"></a>待映射（原声明：`connectors`）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/server/runtime/mcp`） | `connectors`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/server/runtime/mcp`（历史模块声明） | [D-20261215-1106-qcc-mcp-oauth](designs/proposals/D-20261215-1106-qcc-mcp-oauth/design.md) | D | 企查查 MCP 连接器 OAuth 2.0 授权接入设计方案 | dufengyang | — |
| 待映射（未声明） | —（未声明） | [企查查-MCP-OAuth-联调反馈与修复建议](designs/proposals/D-20261215-1106-qcc-mcp-oauth/企查查-MCP-OAuth-联调反馈与修复建议.md) | D | 企查查 MCP OAuth 联调反馈与修复建议 | dufengyang | — |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend`（历史模块声明） | [SDD-0026](designs/proposals/D_20260915_trajectory-observability-web-ui/design.md) | D | 轨迹观测前端：单 Agent、Subagent 与 Team 多 Agent 轨迹 UI | @alan_cheng | — |
| `observability`<br>`channel-access/web-gateway`（历史登记映射） | `jiuwenswarm/gateway/channel_manager/web`（历史模块声明） | [SDD-0025](designs/proposals/D_20260915_trajectory-session-store-and-serving/design.md) | D | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | @alan_cheng | — |
| <a id="module-agent_teams"></a>`agent-core/agent-teams`（历史登记映射） | `agent_teams`（历史模块声明） | [SDD-0029](designs/proposals/D_20260917_team-session-runtime-integration/design.md) | D | Team 模式接入统一 Session Runtime | @zhanglongmin | — |
| <a id="module-agent-core-openjiuwen-agent_teams"></a>`agent-server`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`jiuwenmate`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-core/agent-teams`（历史登记映射） | `jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`agent-core/openjiuwen/agent_teams`（历史模块声明） | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D_20261120_1701_swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| <a id="module-server-runtime-agent_adapter"></a><a id="module-server-runtime-session"></a><a id="module-server-runtime-mcp"></a><a id="module-gateway"></a><a id="module-channels-web-frontend"></a>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-server/mcp-management`（文档级关联）<br>外仓引用（`agent-gateway`；范围：`协议模式契约及方法转发`）<br>`channel-access/web-channel/web-ui`（文档级关联）<br>`agent-server/enterprise/enterprise-policy`（文档级补充关联） | `jiuwenswarm/server/runtime/mcp/state_store.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/server/dispatch.py`（files）<br>`jiuwenswarm/server/handlers/session.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/equipmentDefaultsApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ExtensionPickerPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/McpDetailPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`tests/unit_tests/agentserver/mcp/test_mcp_state_store.py`（files）<br>`tests/unit_tests/server/extensions/test_session_equipment_defaults.py`（files）<br>`server/runtime/agent_adapter`（历史模块声明）<br>`server/runtime/session`（历史模块声明）<br>`server/runtime/mcp`（历史模块声明）<br>`gateway`（历史模块声明）<br>`channels/web/frontend`（历史模块声明） | [SDD-0030](designs/proposals/D_20261120_session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |
| <a id="module-agent-plugin-runtime"></a>`agent-runtime`<br>`agent-runtime/agent-harness`<br>`agent-runtime/agent-harness/agent-plugin-runtime` | `jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`jiuwenswarm/extensions/sdk/plugin_runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/agents/harness/agent_observability.py`（files） | [D-20261123-1040-plugin-runtime-lifecycle](designs/proposals/D_20261123_1040_plugin-runtime-lifecycle/design.md) | D | 原生插件服务注入与装备生命周期 | henry hu | — |
| <a id="module-jiuwenswarm-extensions-video_duplex"></a>`agent-runtime/multimodal-duplex`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联） | `jiuwenswarm/extensions/video_duplex`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/settings`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明） | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) | D | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | chickeyton | — |
| `agent-server`（历史登记映射）<br>`agent-server`（文档级关联） | `jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明） | [D-20261208-1641-server-memory-optimization](designs/proposals/D_20261208_1641_server-memory-optimization/design.md) | D | Server 内存优化设计 | kdgmpw | — |
| <a id="module-jiuwenswarm-acp"></a><a id="module-multica-server-pkg-agent"></a><a id="module-multica-server-internal-daemon"></a>待映射（原声明：`jiuwenswarm/acp`）<br>`agent-server`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>待映射（原声明：`multica/server/pkg/agent`）<br>待映射（原声明：`multica/server/internal/daemon`） | `jiuwenswarm/acp`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/agents/harness`（历史模块声明）<br>`multica/server/pkg/agent`（历史模块声明）<br>`multica/server/internal/daemon`（历史模块声明） | [D-20261211-1305-multica-acp-code](designs/proposals/D_20261211_1305_multica-acp-code/design.md) | D | Multica 原生 ACP 单 Agent Code 会话与工作区简报 | alan_cheng | — |
| <a id="module-jiuwenswarm-extensions-sdk"></a><a id="module-jiuwenswarm-resources-plugins-ttse"></a>`agent-runtime/agent-harness/agent-plugin-runtime`（文档级关联）<br>`agent-runtime/agent-harness`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/extensions/sdk/plugin_runtime.py`（files）<br>`jiuwenswarm/agents/harness/agent_observability.py`（files）<br>`jiuwenswarm/resources/plugins/ttse/manifest.json`（files）<br>`scripts/package_ttse_plugin.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness`（历史模块声明）<br>`jiuwenswarm/extensions/sdk`（历史模块声明）<br>`jiuwenswarm/resources/plugins/ttse`（历史模块声明） | [F_20261027_1843_ttse-plugin-rail](feature-impl/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/tool_retrieval_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/code/rails/heartbeat_rail.py`（files）<br>`jiuwenswarm/agents/harness/team/rails/team_member_skill_toolkit_rail.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`tests/unit_tests/agentserver/test_tool_discovery_language.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261027_2015_bilingual-progressive-tool-discovery](feature-impl/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/mcpApps/mcpAppContext.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/McpAppView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/user_turn.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261029_1757_mcp-app-agent-stack-refresh](feature-impl/F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| `agent-runtime/agent-harness/team-agent`（文档级关联） | `jiuwenswarm/agents/harness/team/handlers/workflow_state.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm`（历史模块声明） | [F_20261030_2018_teammate-swarmflow-adaptation](feature-impl/F_20261030_2018_teammate-swarmflow-adaptation.md) | F | 集群模式teammate支持swarmflow工具（jiuwenswarm 侧适配） | @xiajing | 无独立 D：本仓侧为 teammate 接入 swarmflow 的适配与硬化，无独立设计文档。 |
| `channel-access/web-gateway`（文档级关联） | `gateway/channel_manager/web/app_web_handlers.py`（files）<br>`tests/unit_tests/gateway/test_app_web_handlers.py`（files）<br>`gateway/channel_manager/web`（历史模块声明） | [F_20261031_1139_gateway-session-e2a](feature-impl/F_20261031_1139_gateway-session-e2a.md) | F | Web 会话管理统一经 E2A 交由 Server 执行 | ruiqiang2 | 无独立 D：用户确认的 Gateway 解耦任务 4.1，沿用 develop 个人版现有链路，无独立设计编号。 |
| `channel-access/desktop`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`app-market`（文档级关联） | `jiuwenswarm/channels/desktop/electron/app_market_windows.cjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketAiRoles.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPanel.css`（files）<br>`jiuwenswarm/channels/desktop/electron`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/extensions/app_market`（历史模块声明） | [F_20261103_1106_app-market-containers-and-editing](feature-impl/F_20261103_1106_app-market-containers-and-editing.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| `agent-runtime`（历史登记映射）<br>不适用（辅助/治理范围）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/agent-harness`（文档级关联）<br>`agent-server`（历史登记映射）<br>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/trusted_web_search.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/resources/.env.template`（files）<br>`tests/unit_tests/agentserver/permissions/test_trusted_web_search.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_deep_required_composition.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_permission_cold_build.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/server/control/config_service.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/search_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/mcp_toolkits.py`（files）<br>`jiuwenswarm/agents/harness/common/recommendation/topic_search.py`（files）<br>`jiuwenswarm/agents/harness/common/recommendation/topic_model.py`（files）<br>`jiuwenswarm/agents/harness/common/recommendation/topic_starter.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsContract.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/definition.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/settingsRefactor.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/free-search-settings/index.html`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/free-search-settings/main.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/free-search-settings/vite.config.ts`（files）<br>`tests/unit_tests/common/test_free_search_settings.py`（files）<br>`tests/unit_tests/gateway/test_app_web_handlers.py`（files）<br>`docs/en/Configuration.md`（files）<br>`docs/zh/配置信息.md`（files）<br>`jiuwenswarm/agents/harness/common/rails/browser_task_prompt_rail.py`（files）<br>`scripts/release_dependencies.py`（files）<br>`scripts/build.sh`（files）<br>`scripts/build.ps1`（files）<br>`tests/unit_tests/agentserver/test_browser_search_fallback_prompt.py`（files）<br>`tests/unit_tests/test_release_dependencies.py`（files）<br>`pyproject.toml`（files）<br>`uv.lock`（files）<br>`MANIFEST.in`（files）<br>`Makefile`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/resources`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server/control`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/recommendation`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`scripts`（历史模块声明） | [F_20261103_1124_sdk-web-retrieval](feature-impl/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| 不适用（辅助/治理范围）<br>`agent-server/skill-management`（文档级关联）<br>`agent-server/skill-management`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/builtin_skills.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/user_turn.py`（files）<br>`tests/unit_tests/test_builtin_catalog.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261103_1149_builtin-skill-catalog](feature-impl/F_20261103_1149_builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D_20261103_1123_builtin-skill-catalog/design.md) |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`app-market`（文档级关联）<br>不适用（辅助/治理范围） | `jiuwenswarm/runtime/app_role.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_app_role.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/agents/harness/common/session_ops_service.py`（files）<br>`tests/unit_tests/agentserver/test_app_role_adapter.py`（files）<br>`tests/unit_tests/agentserver/test_session_create_runtime_boundary.py`（files）<br>`tests/unit_tests/runtime/test_session_create_provisioner.py`（files）<br>`tests/unit_tests/agentserver/test_agent_warm_pool.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin`（历史模块声明） | [F_20261103_1501_app-role-session](feature-impl/F_20261103_1501_app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D_20261103_1444_app-role-session/design.md) |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>不适用（辅助/治理范围） | `gateway/channel_manager/web/web_connect.py`（files）<br>`tests/unit_tests/channel/test_web_channel_personal_context_payload.py`（files）<br>`jiuwenswarm/runtime/app_role.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_app_role.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/agents/harness/common/session_ops_service.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/agents/swarm/assembly.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`tests/unit_tests/agentserver/test_app_role_npc_team.py`（files）<br>`tests/unit_tests/agentserver/test_app_role_adapter.py`（files）<br>`tests/unit_tests/agentserver/test_team_helpers.py`（files）<br>`tests/unit_tests/runtime/test_session_create_provisioner.py`（files）<br>`tests/unit_tests/test_session_ops_fork.py`（files）<br>`docs/zh/AppRoleSessions.md`（files）<br>`docs/en/AppRoleSessions.md`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/agents/harness/common`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`docs`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin`（历史模块声明） | [F_20261104_1225_npc-team-member-sessions](feature-impl/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D_20261104_1141_npc-team-member-sessions/design.md) |
| `agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/memory_forbidden_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/auto_memory/extraction_runner.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明） | [F-20261107-1700-coding-document-memory](feature-impl/F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| <a id="module-jiuwenswarm-agents-harness-team-rails"></a><a id="module-jiuwenswarm-channels-tui-frontend"></a>`agent-server/model-management`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`channel-access/tui`（历史登记映射） | `jiuwenswarm/common/opencode_go.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/config_panel/models_handlers.py`（files）<br>`jiuwenswarm/common/config_panel/tui_models_handlers.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/moa_runtime.py`（files）<br>`jiuwenswarm/agents/harness/team/rails/opencode_session_rail.py`（files）<br>`jiuwenswarm/agents/swarm/config_specs.py`（files）<br>`jiuwenswarm/agents/swarm/providers/member_rails.py`（files）<br>`jiuwenswarm/agents/swarm/registry.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelAdapters.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelGroupAdapters.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/modelVendorLabels.ts`（files）<br>`jiuwenswarm/channels/tui/frontend/src/ui/app-screen.ts`（files）<br>`jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/model.ts`（files）<br>`jiuwenswarm/resources/.env.template`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`docs/zh/配置信息.md`（files）<br>`docs/en/Configuration.md`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/agents/harness/team/rails`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/channels/tui/frontend`（历史模块声明） | [F_20261110_1438_opencode-go-provider](feature-impl/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| `agent-server/model-management`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/kv_cache_affinity_config.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/common/config_panel/model_resource_handlers.py`（files）<br>`jiuwenswarm/common/config_panel/models_handlers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/experimental/definition.ts`（files）<br>`jiuwenswarm/agents/swarm/config_specs.py`（files）<br>`jiuwenswarm/server/runtime/session/kv_cache/kv_cache_model_provider.py`（files）<br>`jiuwenswarm/server/runtime/session/kv_cache/kv_cache_application_runtime.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/settings`（历史模块声明） | [F_20261110_2026_affinity-settings](feature-impl/F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| <a id="module-deploy-yuanrong"></a>`observability`（文档级关联）<br>`agent-runtime/agent-harness`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/common/observability_config.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/agents/harness/agent_observability.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`deploy/yuanrong/conf/gateway-config-yuanrong.template.yaml`（files）<br>`scripts/reset_trajectory_data.py`（files）<br>`tests/unit_tests/common/test_observability_config.py`（files）<br>`tests/unit_tests/agentserver/test_trajectory_runtime_wiring.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/agents/harness`（历史模块声明）<br>`jiuwenswarm/resources`（历史模块声明）<br>`deploy/yuanrong`（历史模块声明）<br>`scripts`（历史模块声明） | [F_20261111_1528_unified-observability-config](feature-impl/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/team_goal_config.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/server/control/config_service.py`（files）<br>`jiuwenswarm/agents/harness/team/config_loader.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/experimental/definition.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsContract.ts`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`pyproject.toml`（files）<br>`uv.lock`（files）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server/control`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/settings`（历史模块声明） | [F_20261111_1755_team-leader-goal](feature-impl/F_20261111_1755_team-goal-config_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D_20261111_1722_team-goal-config/design.md) |
| <a id="module-jiuwenswarm-channels-web-frontend-src-features-trajectory"></a>`observability`<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/observability/retention.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/GoalAssessments.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/projector/otel-trajectory-projector.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/projector/attribute-resolver.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/trajectory/model.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/client/TrajectoryExplorer.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory`（历史模块声明） | [F_20261112_1120_goal-assessment-view](feature-impl/F_20261112_1120_goal-assessment-view.md) | F | Goal 评估轨迹独立展示与回放隔离 | alan_cheng | agent-core:D-20261112-1120-goal-assessment-isolation（非本仓或待定位） |
| <a id="module-tests"></a>不适用（辅助/治理范围） | `TESTING.md`（files）<br>`tests/unit_tests/channels/cli/test_chat.py`（files）<br>`tests/unit_tests/test_config.py`（files）<br>`tests/unit_tests/runtime/test_runtime_service.py`（files）<br>`tests/unit_tests/common/test_mcp_dynamic_token_patch.py`（files）<br>`tests/unit_tests/gateway/test_cli_channel_handlers.py`（files）<br>`tests/unit_tests/server/test_session_metadata.py`（files）<br>`tests/unit_tests/agentserver/test_team_model_selection.py`（files）<br>`tests/unit_tests/agentserver/test_skill_sync.py`（files）<br>`tests/unit_tests/agentserver/test_runtime_worker_phase2.py`（files）<br>`tests/unit_tests/agentserver/test_team_helpers.py`（files）<br>`tests/system_tests/test_project_memory.py`（files）<br>`tests/auth/（整目录删除，4 个上游镜像测试）`（files）<br>`tests/unit_tests/agentserver/memory/（删除 4 个镜像/占位测试）`（files）<br>`tests/unit_tests/agentserver/test_skill_manager_rebuild_followup.py（删除）`（files）<br>`tests/unit_tests/agentserver/test_envelope_placeholder.py（删除）`（files）<br>`tests/integration/test_acp_cli_stdio_integration.py（删除）`（files）<br>`tests/unit_tests/gateway/ 与 tests/unit_tests/channel/ 等（删除 65 个上游逐字节镜像测试，完整清单见本特性提交 diff）`（files）<br>`tests/unit_tests/gateway/ 与 tests/unit_tests/channel/（第二批删除 21 个镜像/分叉测试，完整清单见第二批提交 diff）`（files）<br>`tests/unit_tests/gateway/test_cron_scheduler_web_session.py（新增：提取 cron web session 回归）`（files）<br>`tests/unit_tests/runtime/test_cron_job_mutations.py（新增：迁入 jw cron 单模型守卫）`（files）<br>`tests/unit_tests/resources/test_advanced_daily_report_skill.py（新增：迁入 jw 技能脚本资源守护）`（files）<br>`tests/system_tests/proc_harness.py（新增：system_tests 进程/WS helper 共享）`（files）<br>`tests/unit_tests/agentserver/ 等 26 个涉改测试文件（参数化合并、helper 上提，清单见第二批提交 diff）`（files）<br>`docs/zh/HarmonyOS_Dev_Workflow_Test_Guide.md、docs/en/HarmonyOS_Dev_Workflow_Test_Guide.md（同步移除已删测试引用）`（files）<br>`tests`（历史模块声明） | [F_20261113_1040_del-ut-slim](feature-impl/F_20261113_1040_del-ut-slim.md) | F | develop 测试库瘦身第一批：删除 agent-gateway 镜像测试层与死代码副本 | kdgmpw | 无独立 D：基于会话内对 develop 测试库的两轮静态扫描（10 个分组深扫 + 17,316 个用例级 AST 指纹比对）与上游 agent-gateway 仓的逐字节校验，用户在会话中直接确认执行，无独立设计编号。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/docx_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/spreadsheet_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/__init__.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/tool_capabilities.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/toolCategory.ts`（files）<br>`tests/unit_tests/agents/test_docx_tools.py`（files）<br>`tests/unit_tests/agents/test_spreadsheet_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明） | [F_20261116_0500_office-document-reader-tools](feature-impl/F_20261116_0500_office-document-reader-tools.md) | F | 补齐结构化办公文档只读工具 (read_docx 与 read_spreadsheet) | zhuxiangju | 无独立 D：补齐办公文档 Word 与 Excel/CSV 结构化只读能力的工程落地。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`tests/unit_tests/runtime/test_session_mode_switch.py`（files）<br>`tests/unit_tests/server/test_archive_lifecycle.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/sessionMode/commitSessionMode.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/sessionMode/inPlaceModeSwitch.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/sessionMode/modeSwitchGate.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts`（files）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261116_1710_web-session-mode-switch](feature-impl/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| <a id="module-jiuwenswarm-common-e2a"></a>`channel-access/protocol-contracts`（文档级关联）<br>`app-market`（文档级关联）<br>`agent-runtime/multimodal-duplex`（文档级关联） | `jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/common/schema/agent.py`（files）<br>`jiuwenswarm/common/e2a/gateway_normalize.py`（files）<br>`jiuwenswarm/server/dispatch.py`（files）<br>`jiuwenswarm/extensions/app_market/extension.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/task_adapter.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/video_live.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/video_search.py`（files）<br>`jiuwenswarm/extensions/video_duplex/extension.py`（files）<br>`tests/unit_tests/common/test_local_req_method.py`（files）<br>`tests/unit_tests/common/test_req_method_contract.py`（files）<br>`tests/unit_tests/agentserver/fixtures/front_process.py`（files）<br>`tests/unit_tests/agentserver/test_agentserver_regressions.py`（files）<br>`tests/unit_tests/agentserver/test_front_process_fixture.py`（files）<br>`tests/unit_tests/test_app_market_gateway_config.py`（files）<br>`tests/unit_tests/extensions_v2/webui/test_resources.py`（files）<br>`tests/unit_tests/extensions_v2/webui/test_settings_location.py`（files）<br>`tests/integration/test_webui_resource_browser.py`（files）<br>`jiuwenswarm/common/schema`（历史模块声明）<br>`jiuwenswarm/common/e2a`（历史模块声明）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/extensions/video_duplex`（历史模块声明） | [F_20261116_2021_local-req-method](feature-impl/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/archive_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/__init__.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/tool_capabilities.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/toolCategory.ts`（files）<br>`tests/unit_tests/agents/test_archive_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明） | [F_20261116_2130_safe-archive-tools](feature-impl/F_20261116_2130_safe-archive-tools.md) | F | 补齐安全归档与压缩包工具集 (inspect_archive 与 extract_archive) | zhuxiangju | 无独立 D：安全高效的压缩包预览与解压工具落地，严密防范路径穿越。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/pptx_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/__init__.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/tool_capabilities.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/toolCategory.ts`（files）<br>`tests/unit_tests/agents/test_pptx_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明） | [F_20261116_2200_pptx-reading-tool](feature-impl/F_20261116_2200_pptx-reading-tool.md) | F | read_pptx PowerPoint Presentation Reading Tool | zhuxiangju | 无独立 D：Atomic tool addition for PowerPoint presentation ingestion |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/agents/harness/common/tools/diff_tools.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/toolCategory.ts`（files）<br>`tests/unit_tests/agents/test_diff_tools.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_tool_capabilities.py`（files）<br>`tests/unit_tests/agentserver/test_tool_retrieval_toolkits.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261117_1730_diff-files-tool](feature-impl/F_20261117_1730_diff-files-tool.md) | F | 新增跨平台文件与文本结构化差异对比工具 (diff_files) | zhuxiangju | 无独立 D：新增基于标准库 difflib 的跨平台文件与文本差异比对工具 diff_files，无独立前置设计文档。 |
| `agent-server/enterprise/enterprise-team`（文档级关联）<br>`agent-server/enterprise/quota-management`（文档级关联）<br>`agent-server`（历史登记映射）<br>`jiuwenmate`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/jiuwenmate/swarmchat/bridge.py`（files）<br>`jiuwenswarm/server/jiuwenmate/swarmchat/port.py`（files）<br>`jiuwenswarm/server/jiuwenmate/swarmchat/delivery.py`（files）<br>`jiuwenswarm/server/jiuwenmate/swarmchat/roster_tool.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/groupChat/MemberPicker.tsx`（files）<br>`jiuwenswarm/enterprise/team`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261117_1752_colleague-swarmchat](feature-impl/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| `agent-runtime/agent-harness`（历史登记映射） | `.gitattributes`（files）<br>`jiuwenswarm/agents/harness/common/tools/builtin_tool_registry.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/__init__.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/tool_capabilities.py`（files）<br>`tests/unit_tests/agents/test_builtin_tool_registry.py`（files）<br>`jiuwenswarm/agents/harness`（历史模块声明） | [F_20261117_2300_conflict-free-tool-registry](feature-impl/F_20261117_2300_conflict-free-tool-registry.md) | F | 内置工具声明式自发现注册表与文档索引无冲突合并机制 | zhuxiangju | 无独立 D：架构级消除多分支并行开发工具与文档时的中心注册表及索引冲突热点。 |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F-20261118-1150-team-document-memory](feature-impl/F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| `app-market`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-access`（文档级补充关联） | `jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/extensions/app_market/extension.py`（files）<br>`jiuwenswarm/extensions/app_market/editor_sessions.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/models.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/market_service.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/storage.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/run_consent.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_asset_port.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_asset_type_adapter.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_models.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_client.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_package_downloader.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_asset_installer.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_api.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_models.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_package_builder.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_publish_client.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx`（files）<br>`tests/unit_tests/test_app_market_hub_install.py`（files）<br>`tests/unit_tests/server/marketplace/test_hub_app_contract.py`（files）<br>`tests/unit_tests/server/marketplace/test_asset_publish_api.py`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/server/runtime/marketplace`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261119_1039_app-hub](feature-impl/F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| `extension-runtime`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel`（历史登记映射）<br>`channel-access/desktop`（文档级关联） | `jiuwenswarm/extensions_v2/assembly.py`（files）<br>`jiuwenswarm/channels/cli/extension.py`（files）<br>`jiuwenswarm/channels/cli/presentation.py`（files）<br>`jiuwenswarm/server/worker/lifecycle.py`（files）<br>`jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/common/builtin_skills.py`（files）<br>`jiuwenswarm/common/system_plugin_recovery.py`（files）<br>`jiuwenswarm/common/system_plugin_recovery_sidecar.py`（files）<br>`jiuwenswarm/common/process_supervision.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIAppRoot.tsx`（files）<br>`jiuwenswarm/channels/desktop/electron/main.cjs`（files）<br>`pyproject.toml`（files）<br>`uv.lock`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/channels/desktop`（历史模块声明） | [F_20261119_1624_beta3-extensions-develop-port](feature-impl/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联） | `jiuwenswarm/server/runtime/mcp/state_store.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/server/dispatch.py`（files）<br>`jiuwenswarm/server/handlers/session.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/agents/swarm/config.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/equipmentDefaultsApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ExtensionPickerPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/McpDetailPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`tests/unit_tests/agentserver/mcp/test_mcp_state_store.py`（files）<br>`tests/unit_tests/server/extensions/test_session_equipment_defaults.py`（files）<br>`docs/zh/MCP配置.md`（files）<br>`docs/en/MCPConfiguration.md`（files）<br>`jiuwenswarm`（历史模块声明） | [F_20261120_1534_session-default-equipment](feature-impl/F_20261120_1534_session-default-equipment.md) | F | 全局默认装备（SDD-0030）：新会话自动挂载默认 MCP | @StoneChan_ | [SDD-0030](designs/proposals/D_20261120_session-default-equipment/design.md) |
| `channel-access/acp-channel`（文档级关联） | `scripts/run_multica_acp.sh`（files）<br>`docs/en/ACP_Client_Config.md`（files）<br>`docs/zh/ACP插件使用.md`（files）<br>`scripts`（历史模块声明）<br>`docs`（历史模块声明） | [F_20261120_1707_multica_acp](feature-impl/F_20261120_1707_multica-acp-code_multica-acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | [D-20261211-1305-multica-acp-code](designs/proposals/D_20261211_1305_multica-acp-code/design.md) |
| `agent-server`（历史登记映射）<br>`jiuwenmate`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/group_auto_reply.py`（files）<br>`jiuwenswarm/server/runtime/group_service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/jiuwenmate/swarmchat/bridge.py`（files）<br>`jiuwenswarm/agents/swarm/group_turn.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/groupChat/AutoReplySettings.tsx`（files）<br>`jiuwenswarm/agents/swarm/group_execution.py`（files）<br>`jiuwenswarm/agents/swarm/group_chat.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/groupChat/state.ts`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261121_0906_swarmchat-auto-reply](feature-impl/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D_20261120_1701_swarmchat-auto-reply/design.md) |
| `agent-runtime/agent-harness/agent-plugin-runtime`（文档级关联）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime/agent-harness/work-agent`（文档级补充关联）<br>`agent-runtime/agent-harness/code-agent`（文档级补充关联） | `jiuwenswarm/agents/harness/common/memory/plugin.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`tests/unit_tests/agentserver/memory/test_bundled_memory_plugin.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明） | [F_20261123_1526_bundled-agent-memory](feature-impl/F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/server/runtime/team_recovery.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/worker/execution_host.py`（files）<br>`jiuwenswarm/server/management/teams.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/supervisor/diagnostics.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/worker/diagnostics.py`（files）<br>`jiuwenswarm/server/worker/main.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/management`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明） | [F_20261123_1801_team-worker-automatic-recovery](feature-impl/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness`（文档级关联）<br>`agent-runtime/agent-harness/code-agent`（文档级关联） | `jiuwenswarm/agents/harness/code/prompt`（files）<br>`jiuwenswarm/agents/harness/common`（files）<br>`jiuwenswarm/common/tool_display.py`（files）<br>`jiuwenswarm/agents/harness`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明） | [F_20261124_1130_prompt-source-consolidation](feature-impl/F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| `agent-server/skill-management`（文档级关联）<br>`app-market`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/common/builtin_skills.py`（files）<br>`jiuwenswarm/extensions/app_market/app_ai_roles.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/extensions/app_market/extension.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketAiRoles.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/SKILL.md`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/legacy_versions.json`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/server/runtime/marketplace`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills`（历史模块声明） | [F_20261124_1556_app-market-ai-roles](feature-impl/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-server/memory-portal`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`channel-access/web-channel`（历史登记映射）<br>`channel-access/web-gateway`（历史登记映射） | `jiuwenswarm/channels/web/memory_portal_proxy.py`（files）<br>`jiuwenswarm/common/memory_portal_endpoint.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/portal_registry.py`（files）<br>`jiuwenswarm/server/runtime/memory_portal.py`（files）<br>`jiuwenswarm/common/config_panel/memory_config.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/memory/MemoryPage.tsx`（files）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`agent-gateway/agent_gateway/channel_manager/web`（历史模块声明） | [F_20261125_1245_memory-portal-team-migration](feature-impl/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| `agent-server/enterprise/enterprise-policy`（文档级关联） | `jiuwenswarm/enterprise/config/config_provider.py`（files）<br>`jiuwenswarm/enterprise/config/effective/apply_execution_guard.py`（files）<br>`jiuwenswarm/enterprise/config/effective/apply_models.py`（files）<br>`jiuwenswarm/enterprise/config/effective/db_queries.py`（files）<br>`jiuwenswarm/enterprise/config/effective/execution_guard_body.py`（files）<br>`jiuwenswarm/enterprise/config/effective/loader.py`（files）<br>`jiuwenswarm/enterprise/config/effective/schemas.py`（files）<br>`tests/unit_tests/enterprise/config/test_apply_execution_guard.py`（files）<br>`tests/unit_tests/enterprise/config/test_apply_models.py`（files）<br>`tests/unit_tests/enterprise/config/test_effective_loader_slots.py`（files）<br>`jiuwenswarm/enterprise`（历史模块声明） | [F_20261126_0957_enterprise-execution-guard](feature-impl/F_20261126_0957_enterprise-execution-guard.md) | F | 企业级执行护栏改为独立模板槽位 | hanjiahui | 无独立 D：2026-11-25 已确认的企业执行护栏配置方案。本仓没有对应 D 编号。 |
| `channel-access/desktop`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/desktop/electron/application_presentation.cjs`（files）<br>`jiuwenswarm/channels/desktop/electron/application_presentation_children.cjs`（files）<br>`jiuwenswarm/channels/desktop/electron/preload.cjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/presentation/ApplicationPresentationHost.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/presentation/PresentationFrame.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/presentation/conversations.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/presentation/protocol.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/presentation/reply.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/applicationPresentation.test.mjs`（files）<br>`scripts/build-electron-exe.ps1`（files）<br>`scripts/build-electron-exe.sh`（files）<br>`tests/electron/application_presentation.test.cjs`（files）<br>`jiuwenswarm/channels/desktop/electron`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261126_1110_presentation-team-companion](feature-impl/F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |
| `agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-server/enterprise/enterprise-policy`（文档级补充关联）<br>`agent-server/enterprise/enterprise-team`（文档级补充关联）<br>`agent-server/enterprise/quota-management`（文档级补充关联） | `jiuwenswarm/enterprise/config/effective/db_queries.py`（files）<br>`jiuwenswarm/enterprise/config/effective/loader.py`（files）<br>`jiuwenswarm/enterprise/config/effective/schemas.py`（files）<br>`jiuwenswarm/enterprise/config/config_provider.py`（files）<br>`jiuwenswarm/enterprise/team/swarmflow_policy.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/expert_team_batch.py`（files）<br>`jiuwenswarm`（历史模块声明） | [F_20261127_1419_enterprise-swarmflow-policy](feature-impl/F_20261127_1419_enterprise-swarmflow-policy.md) | F | 企业Swarmflow策略接入（expert_package_template.swarmflow） | @taoliankuan123 | 无独立 D：企业最小接入设计方案（外部文档 §4.2），仓内无独立设计文档；本文档为仓内行为契约的唯一维护位置。 |
| `extension-runtime/extension-webui`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions_v2/webui/models.py`（files）<br>`jiuwenswarm/extensions_v2/webui/schema.py`（files）<br>`jiuwenswarm/extensions_v2/webui/registry.py`（files）<br>`jiuwenswarm/extensions_v2/webui/runtime.py`（files）<br>`jiuwenswarm/extensions_v2/webui/core_handlers/render_core.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/contracts/wire.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/contracts/normalized.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/protocol/process.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/runtime/types.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/runtime/createWebUIRuntime.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/client/hostPanelSignals.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/client/panelNavigation.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/client/index.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/useWebUIPanels.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/useWebUIPluginPanelTabs.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/index.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/groupChat/GroupChatWorkspace.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/pluginPanelTabs.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/pluginPanelTabsStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/transport/webClientTransport.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_03_plugin-panel-launcher.md`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ToolPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/ExpandedPanelTabs.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/singleAgentPanelState.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamPanelState.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useResponsive.ts`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md`（files）<br>`tests/unit_tests/extensions_v2/webui/test_open_when.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiProtocol.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiRuntime.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiPluginPanels.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/panelPagesReact.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiTransport.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/webuiComponents.ts`（files）<br>`jiuwenswarm/extensions_v2/webui`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261129_2306_host-plugin-panel-auto-open](feature-impl/F_20261129_2306_host-plugin-panel-auto-open.md) | F | 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起 | kusanagima | 无独立 D：对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。 |
| `agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-runtime/agent-harness/tool-discovery`（历史登记映射） | `jiuwenswarm/runtime/app_role.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py`（files）<br>`jiuwenswarm/runtime/client_tools.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/request_completion.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py`（files）<br>`tests/unit_tests/runtime/test_client_execution.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明） | [F_20261130_1419_ag-ui-host-execution](feature-impl/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| `channel-access/web-channel`（历史登记映射）<br>`agent-server`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/toolRevert/OperationRow.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/toolRevert/toolRevertApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertDrawer.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolRevertOperationRow.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolRevertDrawer.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/toolRevert/RevertPlanView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolRevertResult.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/server/runtime/tool_revert_runtime.py`（files）<br>`jiuwenswarm/server/runtime/gateway_adapter/tool_revert_adapter.py`（files）<br>`tests/unit_tests/test_tool_revert_runtime.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/InteractionSlot/AuthorizationPrompt.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/InteractionSlot/InteractionSlot.css`（files）<br>`jiuwenswarm/channels/web/frontend/tests/toolRevertPanel.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/permissionAnswerTransport.test.mjs`（files）<br>`jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/extensions/tool_revert/extension.py`（files）<br>`jiuwenswarm/extensions/tool_revert/extension.yaml`（files）<br>`jiuwenswarm/server/worker/management_adapters.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`tests/unit_tests/test_tool_revert_session_rounds.py`（files）<br>`tests/unit_tests/test_tool_revert_web_requests.py`（files）<br>`tests/unit_tests/test_tool_revert_gateway_plugin.py`（files）<br>`docs/zh/项目与会话管理.md`（files）<br>`docs/en/Project-Session-Management.md`（files）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [F_20261130_1549_tool-undo-drawer](feature-impl/F_20261130_1549_tool-undo-drawer.md) | F | 工具撤销清单的摘要与命令详情 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| `agent-server/enterprise/enterprise-policy`（文档级关联） | `jiuwenswarm/enterprise/config/config_provider.py`（files）<br>`jiuwenswarm/enterprise/config/effective/apply_advanced_config.py`（files）<br>`jiuwenswarm/enterprise/config/effective/db_queries.py`（files）<br>`jiuwenswarm/enterprise/config/effective/loader.py`（files）<br>`jiuwenswarm/enterprise/config/effective/schemas.py`（files）<br>`tests/unit_tests/enterprise/config/test_apply_advanced_config.py`（files）<br>`tests/unit_tests/enterprise/config/test_effective_loader_slots.py`（files）<br>`jiuwenswarm/enterprise`（历史模块声明） | [F_20261130_enterprise-advanced-config](feature-impl/F_20261130_enterprise-advanced-config.md) | F | 企业级高级配置改为独立模板槽位（四开关） | hanjiahui | 无独立 D：2026-11 企业高级配置模板方案（Manager/Gateway/本仓三仓）；本仓无对应 D 编号。工作区设计说明见仓库外「高级配置企业配置设计」。 |
| <a id="module-deploy-adx-conf"></a>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>不适用（辅助/治理范围） | `deploy/adx/conf/gateway-config.template.yaml`（files）<br>`jiuwenswarm/agents/harness/code/prompt/code_prompt_builder.py`（files）<br>`jiuwenswarm/agents/harness/code/prompt/code_todo_tool_prompts.py`（files）<br>`jiuwenswarm/agents/harness/code/rails/code_task_planning_rail.py`（files）<br>`jiuwenswarm/agents/harness/code/tools/__init__.py`（files）<br>`jiuwenswarm/agents/harness/code/tools/code_todo_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/avatar_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/tool_capabilities.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/todo_compat.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/user_todo_tool.py`（files）<br>`jiuwenswarm/channels/browser/frontend/src/webview/chat.html`（files）<br>`jiuwenswarm/channels/ide/packages/shared-webview/chat.html`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/toolCategory.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/subagent/subagentNormalizer.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/subagent/subagentActivityPresentation.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/subagent.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/subagentActivityPresentation.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/subagentStore.test.mjs`（files）<br>`jiuwenswarm/resources/config.team.distributed.leader.yaml`（files）<br>`jiuwenswarm/resources/config.team.distributed.teammate.yaml`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/code_agent_rail.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`pyproject.toml`（files）<br>`tests/unit_tests/agents/harness/code/test_code_task_planning_rail.py`（files）<br>`tests/unit_tests/agents/harness/code/test_code_todo_tool_prompts.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_auto_decision.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_tool_capabilities.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_tool_decision_facts.py`（files）<br>`tests/unit_tests/agentserver/test_deep_adapter_interrupt.py`（files）<br>`tests/unit_tests/office/test_conversation_capabilities.py`（files）<br>`uv.lock`（files）<br>`jiuwenswarm/agents/harness`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`deploy/adx/conf`（历史模块声明） | [F_20261201_1200_todo-write-consumer-migration](feature-impl/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| <a id="module-docker-jiuwenswarm-ee"></a>`channel-access/web-channel`（历史登记映射）<br>`agent-server`（历史登记映射）<br>不适用（辅助/治理范围）<br>`agent-server/enterprise/enterprise-transport`（文档级补充关联） | `jiuwenswarm/channels/web/enterprise_backend.py`（files）<br>`jiuwenswarm/server/startup_switches.py`（files）<br>`jiuwenswarm/server/agent_http_server.py`（files）<br>`jiuwenswarm/server/agent_http_routes.py`（files）<br>`jiuwenswarm/server/worker/lifecycle.py`（files）<br>`docker/jiuwenswarm-ee/Dockerfile.web-server`（files）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`docker/jiuwenswarm-ee`（历史模块声明） | [F_20261201_1515_enterprise-link-mtls](feature-impl/F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |
| `jiuwenmate`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageList.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/components/PrivateChatReasoning.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/jiuwenmate.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/jiuwenmateApi.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/jiuwenmate/pages/ColleagueWorkspacePage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/jiuwenmateApi.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/jiuwenmateWorkspacePage.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/turnElapsedAvatar.test.mjs`（files）<br>`jiuwenswarm/server/jiuwenmate/agent_manager.py`（files）<br>`jiuwenswarm/server/jiuwenmate/execution_driver.py`（files）<br>`jiuwenswarm/server/jiuwenmate/execution_repository.py`（files）<br>`jiuwenswarm/server/jiuwenmate/private_reasoning.py`（files）<br>`jiuwenswarm/server/jiuwenmate/web_adapter.py`（files）<br>`tests/integration_tests/jiuwenmate/test_web_real_core.py`（files）<br>`tests/unit_tests/server/jiuwenmate/test_chat_read_transactions.py`（files）<br>`tests/unit_tests/server/jiuwenmate/test_private_reasoning.py`（files）<br>`tests/unit_tests/server/jiuwenmate/test_web_private_chat.py`（files）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261202_1429_private-web-reasoning-and-tool-activity](feature-impl/F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/agents/harness/common/session_browser.py`（files）<br>`jiuwenswarm/common/playwright_mcp_runtime.py`（files）<br>`jiuwenswarm/resources/runtime/playwright-mcp/session-cwd.cjs`（files）<br>`jiuwenswarm/server/handlers/ops.py`（files）<br>`tests/integration/test_managed_chat_chrome.py`（files）<br>`tests/unit_tests/agents/harness/test_managed_session_browser.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261202_1533_managed-chat-chrome](feature-impl/F_20261202_1533_managed-chat-chrome.md) | F | 外部 Chrome 按单 Agent 会话并行 | ShowHsiang | 无独立 D：用户明确选择每个会话独立进程和登录态，复用已有 SDK 实例机制，无独立设计文档。 |
| <a id="module-agent_gateway-common"></a><a id="module-agent_gateway-channel_manager-web"></a>外仓引用（`agent-gateway`；范围：`agent_gateway/common 的模式与协议契约`）<br>`channel-access/gateway-messaging`（文档级关联）<br>`channel-access/web-gateway`（文档级关联）<br>`agent-runtime/agent-harness/ptc-runtime`（文档级关联）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射） | `packages/ptc-v8-native/Cargo.toml`（files）<br>`packages/ptc-v8-native/pyproject.toml`（files）<br>`packages/ptc-v8-native/.gitignore`（files）<br>`packages/ptc-v8-native/AGENTS.md`（files）<br>`packages/ptc-v8-native/src/lib.rs`（files）<br>`packages/ptc-v8-native/src/allocator.rs`（files）<br>`packages/ptc-v8-native/src/bridge.rs`（files）<br>`packages/ptc-v8-native/src/v8_engine.rs`（files）<br>`packages/ptc-v8-native/src/session.rs`（files）<br>`jiuwenswarm/agents/harness/ptc/__init__.py`（files）<br>`jiuwenswarm/agents/harness/ptc/AGENTS.md`（files）<br>`jiuwenswarm/agents/harness/ptc/config.py`（files）<br>`jiuwenswarm/agents/harness/ptc/declarations.py`（files）<br>`jiuwenswarm/agents/harness/ptc/prompts.py`（files）<br>`jiuwenswarm/agents/harness/ptc/transformer.py`（files）<br>`jiuwenswarm/agents/harness/ptc/bridge.py`（files）<br>`jiuwenswarm/agents/harness/ptc/manager.py`（files）<br>`jiuwenswarm/agents/harness/ptc/tools.py`（files）<br>`jiuwenswarm/agents/harness/ptc/rail.py`（files）<br>`jiuwenswarm/agents/harness/ptc/runtime/__init__.py`（files）<br>`jiuwenswarm/agents/harness/ptc/runtime/base.py`（files）<br>`jiuwenswarm/agents/harness/ptc/runtime/inprocess_v8_runtime.py`（files）<br>`jiuwenswarm/agents/harness/ptc/store/__init__.py`（files）<br>`jiuwenswarm/agents/harness/ptc/store/file_backend.py`（files）<br>`jiuwenswarm/agents/harness/ptc/store/manager.py`（files）<br>`jiuwenswarm/agents/harness/ptc/store/program_store.py`（files）<br>`jiuwenswarm/agents/harness/ptc/store/records.py`（files）<br>`jiuwenswarm/agents/harness/ptc/store/session_store.py`（files）<br>`jiuwenswarm/agents/harness/common/session_ops_service.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt/priority_registry.py`（files）<br>`jiuwenswarm/common/ptc_config.py`（files）<br>`jiuwenswarm/runtime/request.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/agent_adapters.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/server/runtime/session/query_messages.py`（files）<br>`jiuwenswarm/server/wire_truncate.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`tests/unit_tests/agents/harness/ptc/test_ptc_config_and_gates.py`（files）<br>`tests/unit_tests/agents/harness/ptc/test_ptc_rail_and_history.py`（files）<br>`tests/unit_tests/agents/harness/ptc/test_ptc_runtime_v8.py`（files）<br>`tests/unit_tests/agents/harness/ptc/test_ptc_store.py`（files）<br>`tests/unit_tests/agents/harness/ptc/test_ptc_store_v8.py`（files）<br>`tests/unit_tests/test_session_ops_fork.py`（files）<br>`.agents/agent-docs/specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md`（files）<br>`agent_gateway/common`（历史模块声明）<br>`agent_gateway/message_handler`（历史模块声明）<br>`agent_gateway/channel_manager/web`（历史模块声明）<br>`packages/ptc-v8-native`（历史模块声明）<br>`jiuwenswarm/agents/harness/ptc`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明） | [F_20261202_1605_ptc-mode-p0](feature-impl/F_20261202_1605_ptc-mode_ptc-mode-p0.md) | F | PTC 模式 P0 与跨脚本状态、输出治理特性实施 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D_20261202_1105_ptc-mode/design.md) |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/worker/event_store.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/server/front/router.py`（files）<br>`jiuwenswarm/server/front/connection.py`（files）<br>`jiuwenswarm/server/front/admission.py`（files）<br>`jiuwenswarm/server/front/event_forwarder.py`（files）<br>`jiuwenswarm/server/worker/gateway_bridge.py`（files）<br>`tests/unit_tests/agentserver/test_request_delivery_diagnostics.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/server/front`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261202_1750_session-state-diagnostics](feature-impl/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| <a id="module-jiuwenswarm-runtime-tool_calls"></a>`agent-runtime/multimodal-duplex`（文档级关联）<br>`agent-runtime`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/vllmOmniDuplexProtocol.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/duplex_session_bridge.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/duplex_task_executor.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/tool_adapters/vllm_omni.py`（files）<br>`jiuwenswarm/runtime/tool_calls/coordinator.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/tool_adapters/qwen_rpc.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/experimental/VideoDuplexModelSettings.tsx`（files）<br>`jiuwenswarm/extensions/video_duplex/tests/backend/test_vllm_omni_live.py`（files）<br>`jiuwenswarm/extensions/video_duplex/tests/backend/test_vllm_omni_tool_adapter.py`（files）<br>`jiuwenswarm/extensions/video_duplex/tests/backend/test_task_diagnostics.py`（files）<br>`jiuwenswarm/common/multimodal_models.py`（files）<br>`jiuwenswarm/common/multimodal_store.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/RealtimeModelDialog.tsx`（files）<br>`jiuwenswarm/extensions/video_duplex/extension.py`（files）<br>`jiuwenswarm/extensions/video_duplex`（历史模块声明）<br>`jiuwenswarm/runtime/tool_calls`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/settings`（历史模块声明） | [F_20261202_2305_vllm-omni-duplex-protocol](feature-impl/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md) |
| <a id="module-agent-runtime-applications-manager-identity_center"></a>`channel-access/web-channel/web-ui`（历史登记映射）<br>外仓引用（`agent-runtime`；范围：`applications/manager/identity_center（按原文保留）`）<br>`agent-server/enterprise/enterprise-access`（文档级补充关联） | `jiuwenswarm/channels/web/frontend/src/services/runtimeScope.ts`（files）<br>`tests/system_tests/test_federated_chat_tabs_live.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/EnterpriseEntry.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/auth/manager/authSession.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/auth/manager/federation.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/auth/manager/federationExpiry.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/auth/manager/userLogin.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/auth/manager/UserLoginPage.tsx`（files）<br>`agent-runtime/applications/manager/identity_center/src/identity_center/core/federation/oidc/config.py`（files）<br>`agent-runtime/applications/manager/identity_center/src/identity_center/core/federation/login_service.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`agent-runtime/applications/manager/identity_center`（历史模块声明） | [F_20261203_1441_federation-session-expiry](feature-impl/F_20261203_1441_federation-session-expiry.md) | F | 企业用户登录授权到期与静默续期 | u010240195 | 无独立 D：需求方直接确认了续期默认值、退出条件和登录页提示的交互。 |
| `rea-integration`（文档级关联）<br>不适用（辅助/治理范围） | `jiuwenswarm/common/rea_capability.py`（files）<br>`jiuwenswarm/common/rea_setup.py`（files）<br>`jiuwenswarm/resources/rea/component-manifest.json`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`docs/zh/rea-setup-session-constraints.md`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/resources/rea`（历史模块声明） | [F_20261203_1735_macos-hopper-manual-configuration](feature-impl/F_20261203_1735_macos-hopper-manual-configuration.md) | F | macOS Hopper 改为手动下载与配置 | xiaotian077 | 无独立 D：这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。 |
| <a id="module-jiuwenswarm-agents-harness-common-rails-permissions"></a><a id="module-jiuwenswarm-agents-harness-common-rails-interrupt"></a><a id="module-jiuwenswarm-channels-process_cli"></a>待映射（原声明：`jiuwenswarm/agents/harness/common/rails/permissions`）<br>待映射（原声明：`jiuwenswarm/agents/harness/common/rails/interrupt`）<br>`agent-runtime`（历史登记映射）<br>`jiuwenmate`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/channels/process_cli`）<br>待映射（原声明：`jiuwenswarm/runtime`） | `pyproject.toml`（files）<br>`uv.lock`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/permission_compose.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/permissions_persist.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/permission_interrupt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/permission_runtime.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/permission_key.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/send_file_path_guard.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/path_guard_exemptions.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/policy_eval.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/owner_scopes.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/shell_path_context.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/tool_decision_facts.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/auto_reviewer.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/`（files）<br>`jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py`（files）<br>`jiuwenswarm/agents/swarm/providers/member_rails.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/jiuwenmate/permission_runtime.py`（files）<br>`jiuwenswarm/channels/process_cli/permissions.py`（files）<br>`jiuwenswarm/runtime/client_tools.py`（files）<br>`tests/unit_tests/agentserver/permissions/`（files）<br>`tests/unit_tests/process_cli/test_permission_boundary.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails/interrupt`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/channels/process_cli`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明） | [F_20261204_0808_swarm-shield-cutover](feature-impl/F_20261204_0808_swarm-shield-cutover.md) | F | JiuwenSwarm develop 切换 agent_shield 判定（P3 接入与收尾） | GYHHelloworld | 无独立 D：方案与取舍见桌面任务规划《shield整合-任务规划.md》v2 及 P1-shield整合设计.md（跨仓设计， 本仓未建 D 记录）；本 F 记录 swarm 侧实际实施、决策与验证。 |
| `agent-runtime`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-team`（文档级补充关联） | `jiuwenswarm/common/schema/chat_send.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/expert_team_batch.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamDispatch/featureConfig.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/expertTeamBatchStore.ts`（files）<br>`tests/unit_tests/agentserver/test_team_dispatch_mode.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamDispatchFeatureConfig.test.mjs`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261204_1022_session-hitt-toggle](feature-impl/F_20261204_1022_session-hitt-toggle.md) | F | 会话级人类成员（HITT）开关 | alan_cheng | 无独立 D：照搬会话级调度模式 / 启动即建队开关的既有链路，只多一个布尔字段，无独立设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-server/skill-management`（历史登记映射）<br>`agent-server/skill-management`（文档级关联）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/server/dispatch.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_routes.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_requests.py`（files）<br>`jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/skillBatchUninstall.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`docs/zh/技能.md`（files）<br>`docs/en/Skills.md`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/extensions/runtime_management_extension`（历史模块声明） | [F_20261204_1044_my-skills-batch-uninstall](feature-impl/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D_20261204_1016_my-skills-batch-uninstall/design.md) |
| <a id="module-jiuwenswarm-extensions-video_duplex-frontend"></a><a id="module-jiuwenswarm-channels-web-frontend-src-applicationPlugins"></a>待映射（原声明：`jiuwenswarm/extensions/video_duplex/frontend`）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/applicationPlugins`） | `jiuwenswarm/extensions/video_duplex/frontend/duplexFailure.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/applicationPlugins/applicationFailure.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/applicationPlugins/ApplicationFailureNotice.tsx`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/duplexErrorDetail.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/duplexNoticePolicy.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/screenCaptureFailure.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/duplexReceiptLease.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/taskFullDuplexRuntimeStore.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/TaskFullDuplexRuntime.tsx`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/index.tsx`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/realtimeDuplexSession.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/applicationPlugins/ApplicationTaskControls.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/applicationPlugins/taskProgressStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/CompactTaskList.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/teamArea/TaskPlanningPanel.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/applicationPlugins`（历史模块声明） | [F_20261204_1130_duplex-error-coverage](feature-impl/F_20261204_1130_duplex-error-coverage.md) | F | 补齐全双工错误展示入口与诊断详情 | yzdnh123 | 无独立 D：根据本次会话确认的分域状态诊断、普通用户原因说明和默认展开技术详情要求完善。 |
| <a id="module-jiuwenswarm-resources-agent-workspace-plugins-agent_groups-designer"></a>`agent-runtime/agent-harness`（文档级关联）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-server`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/common/tool_timeouts.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/agents/harness/code/spec.py`（files）<br>`jiuwenswarm/server/runtime/designer/node_agent.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/agents/harness`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/plugins/agent_groups/designer`（历史模块声明） | [F_20261204_1150_tool-call-timeout](feature-impl/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| `agent-server/skill-management`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-server/skill-management`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/server/dispatch.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_routes.py`（files）<br>`jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`docs/zh/技能.md`（files）<br>`docs/en/Skills.md`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/extensions/runtime_management_extension`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261204_1551_skills-list-page](feature-impl/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D_20261204_1537_skills-list-page/design.md) |
| `agent-runtime`（文档级关联）<br>`agent-runtime/agent-harness`（文档级关联）<br>`agent-server/enterprise/enterprise-policy`（文档级补充关联） | `jiuwenswarm/common/mcp_config.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [F_20261204_1654_mcp-server-tls](feature-impl/F_20261204_1654_mcp-server-tls.md) | F | AgentServer 的 MCP 服务端证书配置 | hemxzp | 无独立 D：按公仓 issue 7795 确认的范围直接实施。 |
| `agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/common/model_selection_store.py`（files）<br>`jiuwenswarm/common/config_panel/model_resource_handlers.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/handlers/bootstrap.py`（files）<br>`jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session/session_info.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [F_20261205_0004_session-model-mode](feature-impl/F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| <a id="module-jiuwenswarm-server-sandbox"></a>待映射（原声明：`jiuwenswarm/server/sandbox`）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `pyproject.toml`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/server/handlers/sandbox.py`（files）<br>`jiuwenswarm/server/management/sandbox.py`（files）<br>`jiuwenswarm/server/sandbox/jiuwenbox_runner.py`（files）<br>`jiuwenswarm/server/sandbox/jiuwenbox_server.py`（files）<br>`jiuwenswarm/server/worker/execution_host.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/sandbox`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261205_1142_openjiuwen-security-jiuwenbox](feature-impl/F_20261205_1142_openjiuwen-security-jiuwenbox.md) | F | Swarm 本机 JiuwenBox 切换至 openjiuwen-security | NickFuryXXX | 无独立 D：本次按已确认的本地启动和调用范围迁移，沿用 sandbox 配置契约。 |
| `agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/team_leader_harness.py`（files）<br>`jiuwenswarm/common/schema/chat_send.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/server/control/config_service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/runtime/expert_team_batch.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamDispatch/leaderHarness.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/LeaderHarnessOption.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/expertTeamBatchStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/services/useSettingsConfig.ts`（files）<br>`tests/unit_tests/agentserver/test_team_leader_harness.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/teamLeaderHarness.test.mjs`（files）<br>`docs/zh/AgentTeam.md`（files）<br>`docs/en/AgentTeam.md`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261205_1755_session-leader-harness](feature-impl/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| `channel-access/web-channel`（历史登记映射）<br>`agent-server/enterprise/enterprise-access`（文档级补充关联） | `jiuwenswarm/channels/web/enterprise_backend.py`（files）<br>`jiuwenswarm/channels/web/enterprise_catalog.py`（files）<br>`tests/unit_tests/channels/web/test_web_enterprise_passthrough.py`（files）<br>`jiuwenswarm/channels/web`（历史模块声明） | [F_20261205_1817_user-backend-passthrough](feature-impl/F_20261205_1817_user-backend-passthrough.md) | F | 企业版 user-backend 的数据路径改为原样转发 | yechenzhen | 无独立 D：依据跨仓设计实施，设计在 agent-gateway 仓库 D-20261205-1646-enterprise-user-plane-auth（.agents/agent-docs/designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md）及其二期实现计划 G2 到 G6、W1，本仓不另建设计。 |
| `agent-runtime/agent-harness`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/common/config_panel/external_cli_read.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ExternalCliAgentsSection.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/ExternalCliAgentsSettings.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/externalCliInstallState.test.mjs`（files）<br>`tests/unit_tests/common/test_external_cli_disabled_modes.py`（files）<br>`tests/unit_tests/common/test_external_cli_path_histories.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261207_0143_external-cli-history-and-hint-fixes](feature-impl/F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| `agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/resources`） | `jiuwenswarm/server/runtime/runtime_guard.py`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`tests/unit_tests/agentserver/test_dll_guard_runtime.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/resources`（历史模块声明） | [F_20261207_1110_windows-dll-soft-delete](feature-impl/F_20261207_1110_windows-dll-soft-delete.md) | F | Windows DLL Guard 软删除接入 | NickFuryXXX | 无独立 D：沿用已核实的 OfficeAce 配置与小艺 Work 的子进程归档传递方式。 |
| <a id="module-E-project-workswarm-agent-security-agent_shield-tool_permission-runtime"></a>`agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/agents/harness/common/rails/permissions`）<br>待映射（原声明：`E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime`） | `jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/permission_compose.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agentserver/test_dll_guard_runtime.py`（files）<br>`E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime/engine.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails/permissions`（历史模块声明）<br>`E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime`（历史模块声明） | [F_20261207_1125_always-on-tool-permissions](feature-impl/F_20261207_1125_always-on-tool-permissions.md) | F | 接入工具权限常驻组件 | NickFuryXXX | 无独立 D：沿用 OfficeAce 的常驻组件配置，并将相同组件选择语义接入本地 DLL 运行时。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/extensions_v2`） | `jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/webuiOps.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/host/browserStorage.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/registry/usePluginSettings.tsx`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_18_settings-location.md`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/extensions_v2`（历史模块声明） | [F_20261207_1220_webui-package-local-storage](feature-impl/F_20261207_1220_webui-package-local-storage.md) | F | 页内插件本地存储与设置项挂载 | xiaoyao42 | 无独立 D：延续 0.2.10 拆分方案 A9 和已有设置槽位规约，按 07 分块评审确认的职责实施。 |
| 待映射（原声明：`jiuwenswarm/extensions_v2`）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/extensions_v2/event_types/session_state.py`（files）<br>`jiuwenswarm/extensions_v2/event_handlers/session_state.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/session_ops.py`（files）<br>`jiuwenswarm/extensions_v2/query_dispatch.py`（files）<br>`jiuwenswarm/extensions_v2/assembly.py`（files）<br>`jiuwenswarm/server/runtime/session/query_state.py`（files）<br>`examples/extensions_v2/session_state/extension.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_state.py`（files）<br>`jiuwenswarm/server/runtime/session/history_context.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/context_usage.py`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261207_1540_session-state](feature-impl/F_20261207_1540_session-state.md) | F | session.state / ops.session.state 会话运行状态只读查询 | 刘瑜 | 无独立 D：用户已确认本地《会话状态查询方案.html》的 01、04、05、06、08 节并要求开发；没有独立 D 标识，不补造历史设计编号。 |
| `agent-server/worker-dispatch`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/execution_state.py`（files）<br>`jiuwenswarm/server/front/admission.py`（files）<br>`jiuwenswarm/server/front/router.py`（files）<br>`jiuwenswarm/runtime/session/execution_registry.py`（files）<br>`jiuwenswarm/server/worker/event_store.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/server/worker/gateway_bridge.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/chatStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/cron/cronProcessingGuard.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamRuntimeInterruption.ts`（files）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/front`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/runtime/session`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261207_1601_session_state_demolition](feature-impl/F_20261207_1601_session-execution-state-boundaries_session-state-demolition.md) | F | 会话执行态旧代偿拆除与权威状态重建 | douran | [D-20261207-1057-session-execution-state-boundaries](designs/active/D_20261207_1057_session-execution-state-boundaries/design.md) |
| `channel-access/tui`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/channels/process_cli`）<br>`agent-runtime/agent-harness`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-server`（历史登记映射） | `jiuwenswarm/agents/harness/common/memory/document_rpc.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/channel_access.py`（files）<br>`jiuwenswarm/channels/tui/frontend/src/core/commands/builtins/session-options.ts`（files）<br>`jiuwenswarm/channels/tui`（历史模块声明）<br>`jiuwenswarm/channels/process_cli`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/gateway_adapter`（历史模块声明） | [F_20261207_1816_im-tui-document-memory](feature-impl/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| <a id="module-observability"></a>`observability` | `jiuwenswarm/app.py`（files）<br>`jiuwenswarm/channels/cli/chat.py`（files）<br>`jiuwenswarm/channels/desktop/desktop_app.py`（files）<br>`jiuwenswarm/channels/desktop/electron/logging_dir.cjs`（files）<br>`jiuwenswarm/channels/desktop/electron/main.cjs`（files）<br>`jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs`（files）<br>`jiuwenswarm/channels/process_cli/diagnostics.py`（files）<br>`jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/LogsPanel/index.tsx`（files）<br>`jiuwenswarm/common/background_logging.py`（files）<br>`jiuwenswarm/common/debug_dump.py`（files）<br>`jiuwenswarm/common/log_context.py`（files）<br>`jiuwenswarm/common/paths.py`（files）<br>`jiuwenswarm/common/process_supervision.py`（files）<br>`jiuwenswarm/common/startup_diagnostics.py`（files）<br>`jiuwenswarm/common/system_plugin_recovery_sidecar.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/external_memory_builder.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/video_live.py`（files）<br>`jiuwenswarm/gateway/channel_manager/web/speech_handlers.py`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/resources/config.team.distributed.leader.yaml`（files）<br>`jiuwenswarm/resources/config.team.distributed.teammate.yaml`（files）<br>`deploy/adx/conf/gateway-config.template.yaml`（files）<br>`scripts/jiuwenswarm_exe_entry.py`（files）<br>`scripts/build-electron-exe.ps1`（files）<br>`scripts/build-electron-exe.sh`（files）<br>`tests/unit_tests/common/test_log_files.py`（files）<br>`tests/unit_tests/common/test_log_levels.py`（files）<br>`tests/unit_tests/common/test_log_directories.py`（files）<br>`tests/unit_tests/common/test_log_request_scope.py`（files）<br>`tests/electron/logging_dir.test.cjs`（files）<br>`tests/unit_tests/common/test_profile_migration_aliases.py`（files）<br>`tests/unit_tests/agentserver/test_worker_logging_cold_load.py`（files）<br>`tests/unit_tests/channels/web/test_web_logs_panel_path.py`（files）<br>`docs/zh/日志.md`（files）<br>`docs/en/Logs.md`（files） | [F_20261208_0202_logs-by-service-and-agentcore-handlers](feature-impl/F_20261208_0202_logs-by-service-and-agentcore-handlers.md) | F | 服务日志与配置 | hh0205 | 无独立 D：服务日志的目录、格式、轮转和配置方法见日志指南。 |
| 待映射（原声明：`jiuwenswarm/extensions_v2`）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/extensions_v2/assembly.py`（files）<br>`jiuwenswarm/extensions_v2/bootstrap.py`（files）<br>`jiuwenswarm/extensions_v2/session_tags/dispatch.py`（files）<br>`jiuwenswarm/server/runtime/session/session_tags.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session/history_context.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/context_usage.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_tags.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_tag_rename.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_tag_review_regressions.py`（files）<br>`examples/extensions_v2/session_tags/extension.py`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [F_20261208_1630_session-tag](feature-impl/F_20261208_1630_session-tag.md) | F | session.tag / ops.session.tag 当前会话标签写入与重命名 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的本地 HTML 方案实施；无独立编号 D 文档。添加、删除及用户后续追加的原子重命名共用一个带 action 的 Ops/Event，列表查询与筛选排除。 |
| 待映射（原声明：`jiuwenswarm/extensions_v2`）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/extensions_v2/event_types/session_tags.py`（files）<br>`jiuwenswarm/extensions_v2/event_handlers/session_tags.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/session_tags.py`（files）<br>`jiuwenswarm/extensions_v2/session_tags/dispatch.py`（files）<br>`jiuwenswarm/server/runtime/session/session_tags.py`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [F_20261208_1630_session-tags](feature-impl/F_20261208_1630_session-tags.md) | F | session.tags / ops.session.tags 当前会话标签查询 | 刘瑜 | 无独立 D：按 2026-12-08 用户确认的会话标签 HTML 方案实施；无独立编号 D 文档。范围为当前会话标签读取、添加、删除及用户追加的原子重命名。 |
| <a id="module-jiuwenswarm-office"></a>`agent-server`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`office-integration`（文档级关联） | `jiuwenswarm/server/startup_switches.py`（files）<br>`jiuwenswarm/server/runtime/session/git_diff_status.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/office/contract.py`（files）<br>`tests/unit_tests/server/test_http_server.py`（files）<br>`tests/unit_tests/server/test_turn_diff_history.py`（files）<br>`tests/unit_tests/test_session_history_jsonl_read.py`（files）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/office`（历史模块声明） | [F_20261208_1650_server-memory-equivalent-changes](feature-impl/F_20261208_1650_server-memory-optimization_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D_20261208_1641_server-memory-optimization/design.md) |
| 待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-server`（历史登记映射） | `jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/tool_revert_runtime.py`（files）<br>`jiuwenswarm/server/runtime/session/session_archive.py`（files）<br>`jiuwenswarm/server/runtime/offline_session_cleanup.py`（files）<br>`tests/unit_tests/server/test_archive_lifecycle.py`（files）<br>`tests/unit_tests/test_tool_revert_session_rounds.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明） | [F_20261208_1655_revert-session-purge](feature-impl/F_20261208_1655_revert-session-purge.md) | F | 永久删除聊天时清理撤销快照 | Song Haoran | D-20261129-1937-tool-undo（非本仓或待定位） |
| `agent-runtime/session-management`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/runtime/background_notifications.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/runtime/session/coordinator.py`（files）<br>`jiuwenswarm/runtime/session/model.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py`（files）<br>`jiuwenswarm/server/worker/execution_host.py`（files）<br>`jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts`（files）<br>`jiuwenswarm/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261208_2115_web-background-notification](feature-impl/F_20261208_2115_web-background-notification.md) | F | Web 后台结果接流 | dingchi | 无独立 D：依据跨仓开发稿《后台工具执行与会话通知详细设计方案》v1.0 与 ADR-0007，未登记正式 D 编号。 |
| `agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/server/runtime/session/session_statistics.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_usage_ops.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [F_20261209_0920_committed-history-memory](feature-impl/F_20261209_0920_server-memory-optimization_committed-history-memory.md) | F | 已提交会话历史的读取峰值优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D_20261208_1641_server-memory-optimization/design.md) |
| `agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/server/runtime/mcp`）<br>待映射（原声明：`jiuwenswarm/common/schema`）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/server/dispatch.py`（files）<br>`jiuwenswarm/server/runtime/mcp/ops_dispatch.py`（files）<br>`jiuwenswarm/server/runtime/mcp/marketplace_ops.py`（files）<br>`jiuwenswarm/server/runtime/mcp/marketplace.py`（files）<br>`jiuwenswarm/server/runtime/mcp/connection_ops.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/connectorApi.ts`（files）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime/mcp`（历史模块声明）<br>`jiuwenswarm/common/schema`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261209_1122_mcp-api-v2](feature-impl/F_20261209_1122_mcp-api-v2.md) | F | 连接器（MCP）接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| `agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/common/schema`）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_requests.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_routes.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/pluginPackagesApi.ts`（files）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/common/schema`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261209_1122_plugin-package-api-v2](feature-impl/F_20261209_1122_plugin-package-api-v2.md) | F | Agent 插件接口 v2 | ray_le | 无独立 D：本文整理现有 v2 接口契约并与实现核对，未单独编写设计文档。 |
| <a id="module-jiuwenswarm-agents-harness-design"></a>`agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/agents/harness/design`）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/features/designer`）<br>待映射（原声明：`jiuwenswarm/common/schema`）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/server/runtime/designer/node_agent.py`（files）<br>`jiuwenswarm/server/runtime/designer/pipeline/director_contract.py`（files）<br>`jiuwenswarm/server/runtime/design/director_chain.py`（files）<br>`jiuwenswarm/server/runtime/design/team_bridge.py`（files）<br>`jiuwenswarm/agents/harness/design/rails/designer_authoring_rail.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerRunStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerEntry.ts`（files）<br>`tests/unit_tests/design/test_design_regressions.py`（files）<br>`jiuwenswarm/server/runtime/design`（历史模块声明）<br>`jiuwenswarm/server/runtime/designer`（历史模块声明）<br>`jiuwenswarm/agents/harness/design`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/designer`（历史模块声明）<br>`jiuwenswarm/common/schema`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261209_1537_design-dead-code-cleanup](feature-impl/F_20261209_1537_design-dead-code-cleanup.md) | F | Design 废弃编排、旧入口与状态通信清理 | 一个不留意 | 无独立 D：用户明确授权分析、迭代清理 Design 死代码并推送分支；沿用现有运行契约，无独立设计。 |
| 待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/resources`） | `jiuwenswarm/common/tool_timeouts.py`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/resources`（历史模块声明） | [F_20261209_1900_browser-query-deadlines](feature-impl/F_20261209_1900_browser-query-deadlines.md) | F | 通过用户配置调整浏览器整任务时限 | ShowHsiang | 无独立 D：两仓按已确认方案直接实施，无独立设计文档。 |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/agents/harness/common/prompt/deferred_tool_catalog.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agents/harness/test_deferred_tool_catalog_prefix.py`（files）<br>`tests/unit_tests/agentserver/test_tool_discovery_language.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261210_1050_deferred_tool_catalog_prefix](feature-impl/F_20261210_1050_deferred-tool-catalog-prefix.md) | F | 默认渐进式工具目录前置与短描述 | yanzhijun | 无独立 D：用户明确指定仅调整默认延迟工具的首份逐项目录，未独立建 D。 |
| 待映射（原声明：`jiuwenswarm/common`）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-runtime/agent-harness/code-agent`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/agents/harness/minimal`） | `jiuwenswarm/common/eval_mode.py`（files）<br>`jiuwenswarm/server/runtime/session/history_io.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py`（files）<br>`jiuwenswarm/agents/harness/code/spec.py`（files）<br>`jiuwenswarm/agents/harness/minimal/spec.py`（files）<br>`tests/unit_tests/agentserver/test_eval_mode_assembly.py`（files）<br>`tests/unit_tests/agents/harness/code/test_code_deep_agent_spec.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/agents/harness/code`（历史模块声明）<br>`jiuwenswarm/agents/harness/minimal`（历史模块声明） | [F_20261210_1135_eval-mode-assembly-trim](feature-impl/F_20261210_1135_eval-mode-assembly-trim.md) | F | 评测模式装配裁剪（复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY） | kdgmpw | 无独立 D：按用户确认的三项决策实施：复用 JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY、激进裁剪、三模式覆盖；无独立设计文档。 |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/runtime`） | `jiuwenswarm/server/runtime/session/project_store.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ProjectDirectoryList.tsx`（files）<br>`tests/unit_tests/runtime/test_session_create_provisioner.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明） | [F_20261210_1701_web-project-workspace-snapshot](feature-impl/F_20261210_1701_web-project-workspace-snapshot.md) | F | Web 项目多目录与聊天目录快照 | zhongxiaotian | D-20261208-1508-multi-root-workspace（非本仓或待定位） |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py`（files）<br>`tests/unit_tests/agents/harness/test_native_image_run_context.py`（files）<br>`tests/unit_tests/agentserver/test_system_prompt_restructure.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261210_1702_request-time-runtime-attachment](feature-impl/F_20261210_1702_request-time-runtime-attachment.md) | F | 用户请求时间移入运行时附件 | yanzhijun | 无独立 D：用户直接指定此次提示词投影调整，未单独建立设计文档。 |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/runtime`） | `jiuwenswarm/server/runtime/agent_warm_pool.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py`（files）<br>`jiuwenswarm/server/worker/capabilities.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明） | [F_20261211_0901_session-runtime-prewarm](feature-impl/F_20261211_0901_session-runtime-prewarm.md) | F | Work、Code、Normal 新会话实例预热 | kdgmpw | 无独立 D：依据用户确认的完整实例预热池方向实施。 |
| <a id="module-mcpApps"></a>待映射（原声明：`mcpApps`） | `jiuwenswarm/server/runtime/mcp/oauth_flow.py`（files）<br>`jiuwenswarm/common/mcp_config.py`（files）<br>`jiuwenswarm/common/mcp_dynamic_token_patch.py`（files）<br>`jiuwenswarm/common/mcp_host_oauth_transport.py`（files）<br>`jiuwenswarm/server/runtime/mcp/credential.py`（files）<br>`jiuwenswarm/server/runtime/mcp/registry.py`（files）<br>`mcpApps`（历史模块声明） | [F_20261211_1650_generic-host-oauth](feature-impl/F_20261211_1650_generic-host-oauth.md) | F | 声明式远程 MCP OAuth 与令牌生命周期 | DuHu | 无独立 D：维护者要求以原生 OAuth 为基础补齐通用能力；契约在 specs/mcpApps/host-oauth-lifecycle.md。 |
| `agent-runtime/agent-harness`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-server`（历史登记映射）<br>待映射（原声明：`scripts`） | `jiuwenswarm/agents/harness/common/session_ops_service.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/projectless_workspace.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_warm_pool.py`（files）<br>`jiuwenswarm/server/runtime/session/context_snapshot.py`（files）<br>`jiuwenswarm/server/runtime/session/history_artifacts.py`（files）<br>`jiuwenswarm/server/runtime/session/history_replay.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/server/runtime/session/session_token_usage.py`（files）<br>`tests/unit_tests/agentserver/test_agent_warm_pool.py`（files）<br>`tests/unit_tests/agentserver/test_deep_adapter_tool_ownership.py`（files）<br>`tests/unit_tests/agentserver/fixtures/session_owner_worker.py`（files）<br>`tests/unit_tests/agentserver/test_eval_mode_assembly.py`（files）<br>`tests/unit_tests/agentserver/test_stable_git_facts_cache.py`（files）<br>`tests/unit_tests/test_history_replay.py`（files）<br>`scripts/run_eval_batch.py`（files）<br>`tests/unit_tests/test_first_turn_performance.py`（files）<br>`jiuwenswarm/agents/harness/common`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`scripts`（历史模块声明） | [F_20261212_1411_first-turn-performance](feature-impl/F_20261212_1411_first-turn-performance.md) | F | Normal、Code、Work 首轮性能优化 | kdgmpw | 无独立 D：按用户确认的十二项实测优化直接实施，沿用现有架构、部署、回执和持久化契约。 |
| 待映射（原声明：`jiuwenswarm/common`） | `jiuwenswarm/common/permission_policy.py`（files）<br>`tests/unit_tests/common/test_permission_policy.py`（files）<br>`jiuwenswarm/common`（历史模块声明） | [F_20261212_1940_permission-policy-core-builtin-data](feature-impl/F_20261212_1940_permission-policy-core-builtin-data.md) | F | 控制面改读 core 新内置数据模块 | GYHHelloworld | 无独立 D：无独立 D：延续 F_20261204_0808_swarm-shield-cutover 的控制面只读保护语义，仅随 core 侧模块迁移改 import 目标。 |
| <a id="module-jiuwenswarm-agents-harness-common-rails-project_memory"></a>`agent-runtime/session-management`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/agents/harness/common/rails/project_memory`）<br>待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/server/runtime/session/lifecycle.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/project_memory/files.py`（files）<br>`tests/unit_tests/server/test_runtime_owner_identity.py`（files）<br>`tests/unit_tests/agentserver/rails/test_project_memory_rail.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/runtime/test_session_create_provisioner.py`（files）<br>`tests/unit_tests/agentserver/test_eval_mode_assembly.py`（files）<br>`tests/unit_tests/agentserver/test_deep_adapter_tool_ownership.py`（files）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails/project_memory`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [F_20261213_1214_first-turn-read-dedup](feature-impl/F_20261213_1214_first-turn-read-dedup.md) | F | 首轮会话读取、共享工具注册与项目记忆 Git 查询去重 | kdgmpw | 无独立 D：沿用现有生命周期、注册互斥与项目记忆契约，合并重复读取和相邻的注册锁申请，无独立设计。 |
| <a id="module-tests-unit_tests"></a><a id="module-docs-en"></a><a id="module-docs-zh"></a>待映射（原声明：`jiuwenswarm/common`）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>待映射（原声明：`scripts`）<br>待映射（原声明：`tests/unit_tests`）<br>待映射（原声明：`docs/en`）<br>待映射（原声明：`docs/zh`） | `docs/en/Configuration.md`（files）<br>`docs/zh/配置信息.md`（files）<br>`jiuwenswarm/agents/harness/common/rails/response_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/recommendation/prompt_suggestion.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/llm_provider_compat_patch.py`（files）<br>`jiuwenswarm/common/projectless_workspace.py`（files）<br>`jiuwenswarm/server/runtime/a2ui/integration.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_warm_pool.py`（files）<br>`jiuwenswarm/server/runtime/session/attach_notifications.py`（files）<br>`jiuwenswarm/server/runtime/session/lifecycle.py`（files）<br>`jiuwenswarm/server/runtime/session/recovery_budget.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session/session_token_usage.py`（files）<br>`jiuwenswarm/server/worker/callback_registry.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/server/worker/main.py`（files）<br>`jiuwenswarm/server/worker/service.py`（files）<br>`scripts/first_turn_profile.py`（files）<br>`tests/unit_tests/a2ui/test_integration_bridge.py`（files）<br>`tests/unit_tests/agentserver/test_eval_mode_assembly.py`（files）<br>`tests/unit_tests/agentserver/test_projectless_agent_workspace.py`（files）<br>`tests/unit_tests/agentserver/test_session_token_usage.py`（files）<br>`tests/unit_tests/agentserver/test_stable_git_facts_cache.py`（files）<br>`tests/unit_tests/agentserver/test_worker_callback_registry.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_attach.py`（files）<br>`tests/unit_tests/test_first_turn_performance.py`（files）<br>`tests/unit_tests/test_llm_provider_compat_patch.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/agents/harness/common`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`scripts`（历史模块声明）<br>`tests/unit_tests`（历史模块声明）<br>`docs/en`（历史模块声明）<br>`docs/zh`（历史模块声明） | [F_20261213_1744_first-turn-attribution](feature-impl/F_20261213_1744_first-turn-attribution.md) | F | 首轮配置复用、无项目目录扫描和性能归因 | kdgmpw | 无独立 D：按用户提供的分段归因方案直接实施，延续 F_20261212_1411_first-turn-performance，保留权限、检查点和框架装配顺序。 |
| `extension-runtime` | `jiuwenswarm/extensions_v2/event_types/request_method.py`（files）<br>`jiuwenswarm/extensions_v2/event_handlers/request_method.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/request.py`（files）<br>`jiuwenswarm/extensions_v2/request_methods/dispatch.py`（files）<br>`jiuwenswarm/extensions_v2/bootstrap.py`（files）<br>`jiuwenswarm/extensions_v2/assembly.py`（files）<br>`tests/unit_tests/extensions_v2/test_request_method.py`（files）<br>`tests/unit_tests/extensions_v2/test_request_method_packages.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_authorize.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_start.py`（files）<br>`examples/extensions_v2/request_method/extension.py`（files）<br>`examples/extensions_v2/request_method/manifest.json`（files） | [F_20261214_1520_request-method](feature-impl/F_20261214_1520_request-method.md) | F | request.method / ops.request.method 自定义方法分发 | 刘瑜 | 无独立 D：用户明确要求在 develop 实现自定义方法命名空间；沿用既有 EventBus 与 Ops Builder，不另设独立架构设计或审批结论。 |
| `extension-runtime` | `jiuwenswarm/extensions_v2/event_types/session_measure.py`（files）<br>`jiuwenswarm/extensions_v2/event_handlers/session_measure.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/session_ops.py`（files）<br>`jiuwenswarm/extensions_v2/session_measure/service.py`（files）<br>`jiuwenswarm/extensions_v2/assembly.py`（files）<br>`jiuwenswarm/extensions_v2/bootstrap.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/context_usage.py`（files）<br>`examples/extensions_v2/session_measure/`（files）<br>`tests/unit_tests/extensions_v2/test_session_measure.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_usage_ops.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_local_cli.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_authorize.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_start.py`（files） | [F_20261214_1720_session-measure](feature-impl/F_20261214_1720_session-measure.md) | F | session.measure / ops.session.measure 会话用量变化通知 | 刘瑜 | 无独立 D：沿用会话用量读取和 EventBus 的现有设计，增加快照变化通知与无参检查，保留旧事件。 |
| 待映射（原声明：`jiuwenswarm/extensions_v2`）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/extensions_v2/assembly.py`（files）<br>`jiuwenswarm/extensions_v2/bootstrap.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/session_ops.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/session_queries.py`（files）<br>`jiuwenswarm/extensions_v2/query_dispatch.py`（files）<br>`jiuwenswarm/server/runtime/session/query_views.py`（files）<br>`jiuwenswarm/server/runtime/session/query_metadata.py`（files）<br>`jiuwenswarm/server/worker/execution_host.py`（files）<br>`examples/extensions_v2/session_metadata/`（files）<br>`tests/unit_tests/extensions_v2/test_session_metadata.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_query_events.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_start.py`（files）<br>`tests/unit_tests/extensions_v2/test_session_authorize.py`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [F_20261214_1744_session-metadata](feature-impl/F_20261214_1744_session-metadata.md) | F | session.metadata 事件与会话属性查询 Ops | 刘瑜 | 无独立 D：沿用会话查询链和已有关联记录，公开当前会话的基础属性与宿主版本。 |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>待映射（原声明：`tests/unit_tests/agentserver`） | `jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/common/eval_mode.py`（files）<br>`jiuwenswarm/common/eval_sessions.py`（files）<br>`jiuwenswarm/common/model_selection_store.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py`（files）<br>`jiuwenswarm/server/runtime/session/history_io.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`tests/unit_tests/agentserver/test_eval_mode_assembly.py`（files）<br>`tests/unit_tests/agentserver/test_minimal_runtime.py`（files）<br>`tests/unit_tests/agentserver/test_session_warmup_boundary.py`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`tests/unit_tests/agentserver`（历史模块声明） | [F_20261214_2023_normal-evaluation](feature-impl/F_20261214_2023_normal-evaluation.md) | F | Normal 一次性评测与并发开销优化 | kdgmpw | 无独立 D：用户明确要求在现有评测开关下实现一次性 Normal 会话，沿用已实测的优化方案。 |
| 待映射（未声明） | `scripts/local_ut/`（files）<br>`tests/unit_tests/scripts/test_local_ut_proof.py`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`tests/unit_tests/deploy/test_refresh_user_config.py`（files）<br>`tests/unit_tests/agentserver/test_worker_completion_replies.py`（files）<br>`tests/unit_tests/conftest.py`（files）<br>`tests/unit_tests/runtime/test_runtime_session_provisioner.py`（files）<br>`tests/unit_tests/server/test_archive_lifecycle.py`（files） | [F_20261214_2142_local-ut-evidence](feature-impl/F_20261214_2142_local-ut-evidence.md) | F | 本地全量 UT 证明与 fork 证据分支门禁 | alan_cheng | 无独立 D：方案在用户会话中确认，直接授权实现；无独立设计文档。 |
| `extension-runtime`<br>`agent-runtime` | `jiuwenswarm/common/schema/chat_params.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/chat_params.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/request.py`（files）<br>`jiuwenswarm/extensions_v2/session_measure/service.py`（files）<br>`jiuwenswarm/runtime/context.py`（files）<br>`jiuwenswarm/server/runtime/chat_params/dispatch.py`（files）<br>`jiuwenswarm/runtime/hooks.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/prompt_context.py`（files）<br>`examples/extensions_v2/chat_params/extension.py`（files） | [F_20261215_1040_chat-params](feature-impl/F_20261215_1040_chat-params.md) | F | chat.params 聊天自定义参数特性与实施 | 刘瑜 | 无独立 D：2026-12-15 确认 chat.params 方案，2026-12-21 确认用 ops.request.params() 读取本次请求的最终扩展参数。 |
| 待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/enterprise/config`）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/types/connector.ts`（files）<br>`jiuwenswarm/common/mcp_config.py`（files）<br>`jiuwenswarm/common/mcp_dynamic_token_patch.py`（files）<br>`jiuwenswarm/common/team_mcp_auth.py`（files）<br>`jiuwenswarm/enterprise/config/config_provider.py`（files）<br>`jiuwenswarm/enterprise/config/effective/agent_credentials.py`（files）<br>`jiuwenswarm/enterprise/config/effective/apply_mcp.py`（files）<br>`jiuwenswarm/enterprise/config/effective/loader.py`（files）<br>`jiuwenswarm/enterprise/config/effective/schemas.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/mcp/marketplace.py`（files）<br>`tests/integration/test_mcp_dynamic_token_enterprise_e2e.py`（files）<br>`tests/unit_tests/agents/swarm/test_team_mcp_round_auth.py`（files）<br>`tests/unit_tests/agentserver/mcp/test_enterprise_preset_mcp_cards.py`（files）<br>`tests/unit_tests/agentserver/test_enterprise_adapter_integration.py`（files）<br>`tests/unit_tests/common/test_mcp_dynamic_token_patch.py`（files）<br>`tests/unit_tests/common/test_mcp_ssl_verify.py`（files）<br>`tests/unit_tests/enterprise/config/test_agent_credentials.py`（files）<br>`tests/unit_tests/enterprise/config/test_apply_execution_guard.py`（files）<br>`tests/unit_tests/enterprise/config/test_apply_react.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/enterprise/config`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [F_20261215_1715_mcp-user-only](feature-impl/F_20261215_1715_mcp-user-only.md) | F | 企业 MCP 保留用户鉴权并移除 Agent 令牌 | u010240195 | 无独立 D：按已确认的分步回退要求执行，保留 MCP 用户令牌，未单独立项设计。 |
| <a id="module-tenant-management"></a>`agent-runtime/agent-harness/agent-plugin-runtime`<br>`agent-runtime/agent-harness`<br>`agent-server/enterprise/tenant-management` | `jiuwenswarm/enterprise/tenant/memory.py`（files）<br>`jiuwenswarm/enterprise/tenant/tenant_agent_pool.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/plugin.py`（files）<br>`jiuwenswarm/common/memory_config.py`（files）<br>`jiuwenswarm/server/runtime/managed_memory_http.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`tests/unit_tests/agentserver/memory/test_bundled_memory_plugin.py`（files） | [F_20261215_2023_enterprise-http-memory](feature-impl/F_20261215_2023_enterprise-http-memory.md) | F | 企业版单人会话接入集群 HTTP 记忆服务 | xy3pe | 无独立 D：按已明确的业务集群单实例和跨会话要求直接适配已有插件，未单独立项设计。 |
| `extension-runtime`<br>`extension-runtime/extension-webui`<br>`channel-access/desktop` | `MANIFEST.in`（files）<br>`docs/en/extension/BuiltInSystemPlugins.md`（files）<br>`docs/zh/extension/内置系统插件.md`（files）<br>`jiuwenswarm/app.py`（files）<br>`jiuwenswarm/channels/desktop/desktop_app.py`（files）<br>`jiuwenswarm/channels/desktop/electron/main.cjs`（files）<br>`jiuwenswarm/channels/desktop/gateway_entry.py`（files）<br>`jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/readInstalledExtensions.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/main.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiDevelopIntegration.test.mjs`（files）<br>`jiuwenswarm/channels/web/webui_startup.py`（files）<br>`jiuwenswarm/common/extension_config.py`（files）<br>`jiuwenswarm/common/paths.py`（files）<br>`jiuwenswarm/common/system_plugin_recovery.py`（files）<br>`jiuwenswarm/common/worker_build_identity.py`（files）<br>`jiuwenswarm/extensions_v2/builtin_packages.py`（files）<br>`jiuwenswarm/extensions_v2/builtin_sources.py`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_01_extension-management-facade.md`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md`（files）<br>`jiuwenswarm/extensions_v2/installation.py`（files）<br>`jiuwenswarm/extensions_v2/management/adapter.py`（files）<br>`jiuwenswarm/extensions_v2/management/catalog.py`（files）<br>`jiuwenswarm/extensions_v2/management/containers.py`（files）<br>`jiuwenswarm/extensions_v2/management/registry.py`（files）<br>`jiuwenswarm/extensions_v2/webui_loading.py`（files）<br>`jiuwenswarm/resources/builtin_extension_pks/README.md`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/server/app_agentserver.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/extension_install_state.py`（files）<br>`jiuwenswarm/start_services.py`（files）<br>`pyproject.toml`（files）<br>`scripts/build-harmony.sh`（files）<br>`scripts/build_config.py`（files）<br>`scripts/harmony_entry.py`（files）<br>`scripts/jiuwenswarm.spec`（files）<br>`scripts/jiuwenswarm_exe_entry.py`（files）<br>`setup.py`（files）<br>`tests/unit_tests/agentserver/permissions/test_auto_reviewer.py`（files）<br>`tests/unit_tests/channels/web/test_web_static_cache_headers.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_builtin_packages.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_containers.py`（files）<br>`tests/unit_tests/test_build_config.py`（files）<br>`uv.lock`（files） | [F_20261215_2310_builtin_system_plugins](feature-impl/F_20261215_2310_builtin-system-plugins.md) | F | 内置系统插件交付与普通插件开关迁移 | lizhiyuan | 无独立 D：沿用现有系统插件管理协议，把文件准备和旧工作区迁移集中到应用启动流程。 |
| <a id="module-worker-dispatch"></a><a id="module-work-agent"></a><a id="module-code-agent"></a><a id="module-enterprise-language-preferences"></a>`agent-server`<br>`agent-server/worker-dispatch`<br>`agent-runtime`<br>`agent-runtime/session-management`<br>`agent-runtime/agent-harness`<br>`agent-runtime/agent-harness/work-agent`<br>`agent-runtime/agent-harness/code-agent`<br>`agent-server/enterprise/enterprise-language-preferences` | `jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/common/background_logging.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/eval_mode.py`（files）<br>`jiuwenswarm/common/eval_sessions.py`（files）<br>`jiuwenswarm/common/runtime_workspace.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/enterprise/config/preferred_language.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/agent_ws_server.py`（files）<br>`jiuwenswarm/server/ipc/io_loop.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py`（files）<br>`jiuwenswarm/server/runtime/session/history_io.py`（files）<br>`jiuwenswarm/server/runtime/session/project_store.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`tests/unit_tests/agentserver/test_eval_mode_assembly.py`（files）<br>`tests/unit_tests/agentserver/test_ipc_control_isolation.py`（files）<br>`tests/unit_tests/agentserver/test_session_warmup_boundary.py`（files）<br>`tests/unit_tests/agentserver/test_sysop_builder_agentos_mounts.py`（files）<br>`tests/unit_tests/test_first_turn_performance.py`（files） | [F_20261216_0853_first-turn-ipc-evaluation](feature-impl/F_20261216_0853_first-turn-ipc-evaluation.md) | F | 三种单智能体模式的首轮开销与一次性评测 | kdgmpw | 无独立 D：按用户确认的实测优化范围扩展现有单次评测契约，保留宿主分层和对外协议，未单独立项设计。 |
| <a id="module-enterprise"></a>`agent-server/enterprise`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/registry.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/semantics.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/message.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/enterpriseUiVisibility.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/slashCommandRegistry.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/slashCommandSemantics.test.mjs`（files）<br>`jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py`（files）<br>`jiuwenswarm/server/dispatch.py`（files）<br>`jiuwenswarm/server/handlers/commands.py`（files）<br>`jiuwenswarm/server/management/commands.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/session/query_messages.py`（files）<br>`jiuwenswarm/server/wire_truncate.py`（files）<br>`jiuwenswarm/server/worker/execution_requests.py`（files）<br>`tests/unit_tests/agentserver/test_agentserver_cli_commands.py`（files）<br>`tests/unit_tests/agentserver/test_enterprise_session_bootstrap.py`（files）<br>`tests/unit_tests/server/test_handler_dispatch_agents.py`（files） | [F_20261216_1258_enterprise-web-compact](feature-impl/F_20261216_1258_enterprise-web-compact.md) | F | 企业版 Web 斜杠命令目录与 /compact（批次一） | hanxinyang | 无独立 D：无独立 D：按需求实施。 |
| `agent-runtime/session-management`<br>`agent-server`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/server/runtime/gateway_adapter/session_adapter.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useSidebarMenu.tsx`（files）<br>`jiuwenswarm/server/control/repositories/session_repository.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx`（files）<br>`jiuwenswarm/server/front/router.py`（files）<br>`jiuwenswarm/server/control/project_service.py`（files）<br>`tests/unit_tests/server/test_project_sessions_stable_sort.py`（files）<br>`jiuwenswarm/common/paths.py`（files）<br>`jiuwenswarm/server/control/store/project_queries.py`（files）<br>`jiuwenswarm/server/runtime/session/project_index.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session/lifecycle.py`（files）<br>`tests/unit_tests/server/test_project_index.py`（files） | [F_20261217_1148_project-session-index](feature-impl/F_20261217_1148_project-session-index.md) | F | 项目会话索引首次构建与查询回退 | kdgmpw | [D-20261217-1148-project-session-index](designs/active/D_20261217_1148_project-session-index/design.md) |
| `agent-runtime/agent-harness`（历史登记映射）<br>待映射（原声明：`packages/ptc-v8-native`） | `packages/ptc-v8-native/src/v8_engine.rs`（files）<br>`jiuwenswarm/agents/harness/ptc/prompts.py`（files）<br>`jiuwenswarm/agents/harness/ptc/tools.py`（files）<br>`tests/unit_tests/agents/harness/ptc/test_ptc_store_v8.py`（files）<br>`tests/unit_tests/agents/harness/ptc/test_ptc_rail_and_history.py`（files）<br>`.agents/agent-docs/specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md`（files）<br>`jiuwenswarm/agents/harness/ptc`（历史模块声明）<br>`packages/ptc-v8-native`（历史模块声明） | [F_20261218_1559_ptc-helper-streaming](feature-impl/F_20261218_1559_ptc-helper-streaming.md) | F | PTC helpers 按完成顺序流式产出 | yangzequ | D-20261217-1531-ptc-mode-design（非本仓或待定位） |
| `extension-runtime`<br>`extension-runtime/extension-webui` | `jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/extension.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginDetailPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/extensionsV2Api.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/extensionCommand.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/pluginMineActions.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/systemPluginConflict.test.mjs`（files）<br>`jiuwenswarm/common/system_plugin_recovery.py`（files）<br>`jiuwenswarm/extensions_v2/docs/designs/system-plugin-conflict-detection.md`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_02_backend-package-management.md`（files）<br>`jiuwenswarm/extensions_v2/docs/specs/S_21_system-plugin-list-api.md`（files）<br>`jiuwenswarm/extensions_v2/installation.py`（files）<br>`jiuwenswarm/extensions_v2/management/adapter.py`（files）<br>`jiuwenswarm/extensions_v2/management/containers.py`（files）<br>`jiuwenswarm/extensions_v2/management/registry.py`（files）<br>`jiuwenswarm/extensions_v2/management/webui_conflicts.py`（files）<br>`jiuwenswarm/extensions_v2/webui/README.md`（files）<br>`jiuwenswarm/extensions_v2/webui/README_EN.md`（files）<br>`jiuwenswarm/extensions_v2/webui_loading.py`（files）<br>`jiuwenswarm/server/app_agentserver.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_containers.py`（files）<br>`tests/unit_tests/extensions_v2/management/test_webui_conflicts.py`（files） | [F_20261219_1650_webui_plugin_conflicts](feature-impl/F_20261219_1650_webui_plugin_conflicts.md) | F | WebUI 系统插件冲突检测与处理 | lizhiyuan | 无独立 D：沿用系统插件冲突检测设计和 S_02 管理接口，补充 WebUI 独立插件的选版、处理及发布规则。 |
| <a id="module-web-channel"></a>`extension-runtime/extension-webui`<br>`channel-access/web-channel`<br>`channel-access/web-channel/web-ui`<br>`channel-access/desktop` | `jiuwenswarm/channels/desktop/electron/`（files）<br>`jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/webui_startup.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/main.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/`（files）<br>`jiuwenswarm/extensions_v2/management/webui_package_manager.py`（files）<br>`scripts/build-electron-exe.sh`（files）<br>`scripts/build-electron-exe.ps1`（files） | [F_20261220_1906_webui-two-stage-startup](feature-impl/F_20261220_1906_webui-two-stage-startup.md) | F | 桌面与 Web 的两阶段启动 | xiaoyao42 | 无独立 D：按本次交付任务的两轮设计检视结论执行，采用独立入口、静态外观和可预置开场，未另立 D。 |
| `extension-runtime/extension-webui`<br>`channel-access/web-channel`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/extensions_v2/management/webui_package_manager.py`（files）<br>`jiuwenswarm/extensions_v2/webui/README.md`（files）<br>`jiuwenswarm/extensions_v2/webui/README_EN.md`（files）<br>`jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/service_requests.py`（files）<br>`jiuwenswarm/channels/web/frontend/vite.config.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/`（files）<br>`jiuwenswarm/channels/web/frontend/tests/fixtures/webuiEvents.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/webuiExtensionLifecycle.test.mjs`（files）<br>`tests/unit_tests/channels/web/test_webui_service_requests.py`（files） | [F_20261220_2330_webui-service-requests](feature-impl/F_20261220_2330_webui-service-requests.md) | F | 页内插件的单次 HTTP 服务请求 | xiaoyao42 | 无独立 D：根据 MindAgent 设备探测和登录流程确定第一阶段范围，复用 0.2.10 服务声明与单次请求，不沿用旧版的入口和工作区身份设计。 |
| `agent-runtime/symphony-integration` | `jiuwenswarm/common/i18n/catalog/zh.yaml`（files）<br>`jiuwenswarm/common/i18n/catalog/en.yaml`（files）<br>`pyproject.toml`（files）<br>`uv.lock`（files）<br>`jiuwenswarm/agents/harness/common/rails/symphony/orchestration_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/symphony/skillpack_route.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/symphony_toolkits.py`（files）<br>`jiuwenswarm/runtime/symphony/service.py`（files）<br>`tests/unit_tests/symphony/test_experience_routing.py`（files）<br>`tests/unit_tests/agentserver/test_agent_reload_scope.py`（files）<br>`tests/unit_tests/agentserver/test_skillpack_direct_route.py`（files）<br>`tests/unit_tests/agentserver/test_skillpack_inventory_guard_concurrency.py`（files）<br>`tests/unit_tests/agentserver/test_skillpack_picker_request_context.py`（files）<br>`tests/unit_tests/agentserver/test_skillpack_route_budget.py`（files）<br>`tests/unit_tests/agentserver/test_skillpack_route_scope.py`（files）<br>`tests/unit_tests/test_config.py`（files）<br>`docs/en/Symphony.md`（files）<br>`docs/zh/Symphony-技能编排与分发.md`（files） | [F_20261221_1527_compose-experience](feature-impl/F_20261221_1527_compose-experience.md) | F | 接入 Symphony 统一路由和编排经验自动执行 | lin-xiaoyu | D-20261221-1454-compose-experience（非本仓或待定位） |
| `agent-server/enterprise`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/common/mcp_config.py`（files）<br>`jiuwenswarm/server/handlers/mcp.py`（files）<br>`jiuwenswarm/server/management/mcp.py`（files）<br>`jiuwenswarm/server/runtime/mcp/state_store.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/commandOutputScroll.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/registry.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/slashCommands/semantics.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/types/message.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/slashCommandRegistry.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/slashCommandSemantics.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/mcpCommandCard.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/chatCommandOutputScroll.test.mjs`（files）<br>`tests/unit_tests/agentserver/mcp/test_enterprise_web_mcp_command.py`（files）<br>`tests/unit_tests/agentserver/mcp/test_mcp_state_store.py`（files） | [F_20261221_1722_enterprise-web-mcp](feature-impl/F_20261221_1722_enterprise-web-mcp.md) | F | 企业版 Web /mcp 命令（批次二） | hanxinyang | 无独立 D：无独立 D：按需求实施。 |
| <a id="module-model-management"></a>`agent-server/model-management`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/common/config_panel/models_handlers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/customModelDiscovery.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/useCustomModelDiscovery.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelNameField.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/GenerationModelConfigDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/MediaModelConfigDialog.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/tests/customModelDiscovery.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/modelSettings.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/package.json`（files）<br>`tests/unit_tests/common/test_config_list_models.py`（files） | [F_20261223_1045_custom-model-discovery](feature-impl/F_20261223_1045_custom-model-discovery.md) | F | 自定义模型自动拉取模型列表并以手输兜底 | huangyuzhe | 无独立 D：在既有 config.validate_model 上增加一种可选操作，并复用既有 ModelNameField 与下拉呈现，属局部增量，无独立设计。落点与覆盖范围两项取舍已由需求方确认，见「实际实现与开发决策」。 |
| `extension-runtime`<br>`agent-runtime`<br>`agent-runtime/agent-harness`<br>`agent-runtime/agent-harness/code-agent` | `jiuwenswarm/agents/harness/common/memory/system_plugin.py`（files）<br>`jiuwenswarm/extensions_v2/assembly.py`（files）<br>`jiuwenswarm/resources/builtin_extension_pks/agent-memory`（files） | [F_20261223_1148_system-memory-events](feature-impl/F_20261223_1148_system-memory-events.md) | F | Work Code 自动记忆迁移到系统插件 | y00841611 | 无独立 D：按用户已确认的仓外 Agent-Memory接入Swarm讨论要点.md 实施，未另建 D。 |
| `extension-runtime`<br>`agent-runtime/agent-harness`<br>`agent-runtime/agent-harness/work-agent`<br>`agent-runtime/agent-harness/code-agent`<br>`agent-runtime/agent-harness/team-agent` | `jiuwenswarm/agents/harness/common/skill_register.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/agents/swarm/assembly.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/agents/swarm/group_chat.py`（files）<br>`jiuwenswarm/agents/harness/team/expert_org/launcher.py`（files）<br>`tests/unit_tests/agentserver/test_skill_register_extension.py`（files）<br>`docs/zh/extension/1.【概览】OpenJiuwen 扩展性概览.md`（files）<br>`docs/zh/extension/3.【事件】使用事件响应宿主流程.md`（files）<br>`docs/zh/extension/7.【API文档完整版】OpenJiuwen 扩展参考.md`（files）<br>`docs/zh/extension/8.【API文档索引快查】OpenJiuwen 扩展 API 索引.md`（files） | [F_20261223_1231_extension-skill-register](feature-impl/F_20261223_1231_extension-skill-register.md) | F | 扩展事件 skill.register 跨仓实现与验证归档 | yangzequ | D-20261223-1055-extension-skill-register（非本仓或待定位） |
| `agent-runtime/agent-harness` | `jiuwenswarm/agents/harness/common/rails/permissions/root_context.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/auto_config.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/root_ask_user.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/reviewer_execution.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/reviewer_override_consume.py`（files） | [F_20261223_2008_trusted-intent-limits](feature-impl/F_20261223_2008_trusted-intent-limits.md) | F | 扩大智能审批单轮可信指令窗口 | nypdmax | 无独立 D：沿用根上下文和已安装的自动审批策略，直接落实已确认的容量调整。 |
| `extension-runtime`<br>`agent-runtime/agent-harness`<br>`agent-runtime/agent-harness/work-agent`<br>`agent-runtime/agent-harness/code-agent`<br>`agent-runtime/agent-harness/team-agent` | `jiuwenswarm/agents/swarm/registry.py`（files）<br>`jiuwenswarm/agents/swarm/config_specs.py`（files）<br>`jiuwenswarm/agents/harness/code/spec.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/rail_registration.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`tests/unit_tests/agents/swarm/test_rail_registration.py`（files）<br>`docs/zh/extension/1.【概览】OpenJiuwen 扩展性概览.md`（files）<br>`docs/zh/extension/3.【事件】使用事件响应宿主流程.md`（files）<br>`docs/zh/extension/7.【API文档完整版】OpenJiuwen 扩展参考.md`（files）<br>`docs/zh/extension/8.【API文档索引快查】OpenJiuwen 扩展 API 索引.md`（files） | [F_20261223_2119_extension-rail-register](feature-impl/F_20261223_2119_extension-rail-register.md) | F | 扩展事件 rail.register 宿主接入与文档同步归档 | yangzequ | D-20261222-1956-extension-rail-register（非本仓或待定位） |
| `app-market` | `jiuwenswarm/channels/web/frontend/src/App.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketEditorAction.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPanel.css`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/tests/appMarketPanel.test.mjs`（files）<br>`jiuwenswarm/extensions/app_market/README.md`（files）<br>`jiuwenswarm/extensions/app_market/app_market/storage.py`（files）<br>`jiuwenswarm/extensions/app_market/extension.py`（files）<br>`jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market/instructions.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`tests/unit_tests/test_app_market_gateway_config.py`（files）<br>`tests/unit_tests/test_app_market_hub_install.py`（files） | [F_20261224_1642_app-market-env-check](feature-impl/F_20261224_1642_app-market-env-check.md) | F | 应用安装与运行前环境检测解耦 | kdgmpw | 无独立 D：根据本次会话中用户指定的整合方案实施，无独立设计文档。 |
| `agent-server`<br>`agent-server/enterprise`<br>`channel-access/web-gateway`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/server/runtime/assets/contract.py`（files）<br>`jiuwenswarm/server/runtime/assets/errors.py`（files）<br>`jiuwenswarm/server/runtime/assets/service.py`（files）<br>`jiuwenswarm/server/handlers/assets.py`（files）<br>`jiuwenswarm/server/dispatch.py`（files）<br>`jiuwenswarm/common/schema/message.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_requests.py`（files）<br>`jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`jiuwenswarm/enterprise/capabilities/experts/request_packages.py`（files）<br>`jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py`（files）<br>`jiuwenswarm/channels/web/enterprise_web_server/enterprise_catalog.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/assetTransfer.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/enterpriseContext.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentEditor.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/CatalogPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/GroupCatalogPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/skillPanelUtils.ts`（files）<br>`tests/unit_tests/server/assets/test_enterprise_import.py`（files）<br>`tests/unit_tests/server/assets/test_errors.py`（files）<br>`tests/unit_tests/gateway/test_pod_rest_map.py`（files）<br>`tests/unit_tests/server/extensions/test_extension_package_hub.py`（files）<br>`tests/unit_tests/server/extensions/test_extension_package_manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/tests/assetTransfer.test.mjs`（files）<br>`jiuwenswarm/channels/web/frontend/tests/expertHttpClientRoutes.test.mjs`（files） | [F_20261224_2158_enterprise-expert-self-create](feature-impl/F_20261224_2158_enterprise-expert-self-create.md) | F | 企业版用户自建与上传专家包 | whds5279 | 无独立 D：无独立 D：在既有 assets.import / 专家包白名单契约上开放企业版用户自建入口；Gateway 侧路径与上传门禁契约见 agent-gateway S_02_user_plane_expert_http，管理面开关见 agent-runtime 专家包设计。 |
| `agent-server`<br>`agent-server/enterprise` | `jiuwenswarm/server/app_agentserver.py`（files）<br>`jiuwenswarm/server/management/assets.py`（files）<br>`jiuwenswarm/enterprise/capabilities/workspace/zones.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_api.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_context.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_service.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_store.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_artifacts.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_mariadb_store.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_tables.py`（files）<br>`tests/unit_tests/server/marketplace/test_asset_publish_enterprise.py`（files）<br>`tests/unit_tests/enterprise/workspace/test_workspace_path_delete.py`（files）<br>`tests/integration/agentserver/test_skill_publish_mariadb.py`（files）<br>`docs/zh/skill-publish-mariadb.md`（files）<br>`docs/en/skill-publish-mariadb.md`（files） | [F_20261225_1156_skill-publish-mariadb](feature-impl/F_20261225_1156_skill-publish-mariadb.md) | F | 企业版普通 Skill 发布迁移至 MariaDB | waunlee | 无独立 D：依据仓外《企业版 Skill 发布存储改造设计（MariaDB）》V1.1 实施，无仓内 D 编号。 |
| 待映射（未声明） | —（未声明） | [D_gateway-tenant-scoped-push-routing](specs/gateway/D_gateway-tenant-scoped-push-routing.md) | 说明 | — | 待确认 | — |
| `agent-runtime/agent-harness` | `jiuwenswarm/agents/harness/common/rails/permissions/root_context.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/root_ask_user.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/auto_config.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/reviewer_execution.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/reviewer_override_consume.py`（files） | [S_01_trusted-intent-limits](specs/jiuwenswarm/agents/harness/common/rails/permissions/S_01_trusted-intent-limits.md) | S | 智能审批可信指令上限 | nypdmax | — |
| `agent-runtime/symphony-integration` | `jiuwenswarm/common/i18n/catalog/zh.yaml`（files）<br>`jiuwenswarm/common/i18n/catalog/en.yaml`（files）<br>`jiuwenswarm/agents/harness/common/rails/symphony/orchestration_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/symphony/skillpack_route.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/symphony_toolkits.py`（files）<br>`jiuwenswarm/runtime/symphony/service.py`（files） | [S_01_compose-experience](specs/jiuwenswarm/agents/harness/common/rails/symphony/S_01_compose-experience.md) | S | 单智能体编排经验发现与执行保护 | lin-xiaoyu | — |
| `agent-runtime/agent-harness`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/agents/harness/common/rsi/artifact_adapter.py`（files）<br>`jiuwenswarm/agents/harness/common/rsi/paper_workspace_provider.py`（files）<br>`jiuwenswarm/agents/harness/common/rsi/services.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/rsi/rsiStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/rsi/components/RsiResultSummary.tsx`（files）<br>`jiuwenswarm/agents/harness/common/rsi`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/rsi`（历史模块声明） | [S_01_observation-projection](specs/jiuwenswarm/agents/harness/common/rsi/S_01_observation-projection.md) | S | RSI 进度、报告与前端终态投影 | l_x_d | — |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`language-context`（文档级补充关联）<br>`agent-server/enterprise/enterprise-language-preferences`（文档级补充关联） | `jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/tool_retrieval_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt/deferred_tool_catalog.py`（files）<br>`jiuwenswarm/agents/harness/code/rails/heartbeat_rail.py`（files）<br>`jiuwenswarm/agents/harness/team/rails/team_member_skill_toolkit_rail.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [S_01_tool-discovery-language](specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md) | S | 渐进式工具发现语言与原始执行契约 | MengHan18 | — |
| `agent-runtime/agent-harness`（历史登记映射）<br>待映射（文档已变更，需复核；原声明：`packages/ptc-v8-native`）<br>待映射（文档已变更，需复核；原声明：`jiuwenswarm/runtime`）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/agents/harness/ptc/__init__.py`（files）<br>`jiuwenswarm/agents/harness/ptc/config.py`（files）<br>`jiuwenswarm/agents/harness/ptc/declarations.py`（files）<br>`jiuwenswarm/agents/harness/ptc/prompts.py`（files）<br>`jiuwenswarm/agents/harness/ptc/transformer.py`（files）<br>`jiuwenswarm/agents/harness/ptc/bridge.py`（files）<br>`jiuwenswarm/agents/harness/ptc/manager.py`（files）<br>`jiuwenswarm/agents/harness/ptc/tools.py`（files）<br>`jiuwenswarm/agents/harness/ptc/rail.py`（files）<br>`jiuwenswarm/agents/harness/ptc/runtime/base.py`（files）<br>`jiuwenswarm/agents/harness/ptc/runtime/inprocess_v8_runtime.py`（files）<br>`packages/ptc-v8-native/src/lib.rs`（files）<br>`packages/ptc-v8-native/src/v8_engine.rs`（files）<br>`packages/ptc-v8-native/src/allocator.rs`（files）<br>`packages/ptc-v8-native/src/bridge.rs`（files）<br>`packages/ptc-v8-native/src/session.rs`（files）<br>`jiuwenswarm/agents/harness/common/prompt/priority_registry.py`（files）<br>`jiuwenswarm/runtime/request.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/agent_adapters.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/server/runtime/session/query_messages.py`（files）<br>`jiuwenswarm/server/wire_truncate.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/agents/harness/ptc`（历史模块声明）<br>`packages/ptc-v8-native`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| `agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（文档级关联）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/team_goal_config.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/agents/harness/team/config_loader.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server/control`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/settings`（历史模块声明） | [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| `channel-access/desktop`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/desktop/electron/app_market_windows.cjs`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketAiRoles.tsx`（files）<br>`jiuwenswarm/channels/desktop/electron`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel`（历史模块声明） | [S_01_app-market-browser-containers](specs/jiuwenswarm/channels/desktop/app-market-browser-containers.md) | S | 应用市场分端展示契约 | default | — |
| `extension-runtime/extension-webui`<br>`channel-access/web-channel`<br>`channel-access/web-channel/web-ui` | `jiuwenswarm/channels/web/app_web.py`（files）<br>`jiuwenswarm/channels/web/webui_startup.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/`（files）<br>`jiuwenswarm/channels/web/service_requests.py`（files）<br>`jiuwenswarm/channels/web/frontend/vite.config.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/`（files）<br>`jiuwenswarm/extensions_v2/management/webui_package_manager.py`（files）<br>`jiuwenswarm/extensions_v2/webui/`（files） | [S_01_webui_plugin_host](specs/jiuwenswarm/channels/web/S_01_webui_plugin_host.md) | S | WebUI 插件宿主契约 | xiaoyao42 | — |
| `channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/webui/iframeMessageBridge.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIInstanceView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiIframe/Iframe.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/usePluginTrajectorySelection.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/TrajectoryAnalysisPage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_01_iframe-message-bridge](specs/jiuwenswarm/channels/web/frontend/webui/S_01_iframe-message-bridge.md) | S | 插件 Iframe 消息桥与轨迹选区归属规约 | wangcan103 | — |
| 不适用（辅助/治理范围）<br>`agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`jiuwenmate`（历史登记映射） | `jiuwenswarm/common/process_identity.py`（files）<br>`jiuwenswarm/server/supervisor/identity.py`（files）<br>`jiuwenswarm/server/supervisor/resident_lifecycle.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/worker/service.py`（files）<br>`jiuwenswarm/server/worker/stub.py`（files）<br>`jiuwenswarm/debug_launcher.py`（files）<br>`jiuwenswarm/server/jiuwenmate/dingtalk_cli_local_provider.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/instance_manager`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明） | [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| `rea-integration`（文档级关联）<br>不适用（辅助/治理范围） | `jiuwenswarm/common/rea_capability.py`（files）<br>`jiuwenswarm/common/rea_setup.py`（files）<br>`jiuwenswarm/resources/rea/component-manifest.json`（files）<br>`tests/unit_tests/common/test_rea_setup.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/resources/rea`（历史模块声明） | [S_01_rea-macos-hopper-configuration](specs/jiuwenswarm/common/S_01_rea-macos-hopper-configuration.md) | S | macOS Hopper 手动配置规约 | xiaotian077 | — |
| `agent-server/model-management`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/common/kv_cache_affinity_config.py`（files）<br>`jiuwenswarm/common/config.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/settings`（历史模块声明） | [S_01_affinity-settings](specs/jiuwenswarm/common/kv_cache_affinity_config/S_01_affinity-settings.md) | S | 算力亲和设置与模型能力契约 | MengHan18 | — |
| `agent-server`（文档级关联） | `jiuwenswarm/debug_launcher.py`（files）<br>`Makefile`（files）<br>`jiuwenswarm/debug_launcher.py`（历史模块声明） | [S_01_debug-shutdown](specs/jiuwenswarm/debug_launcher/S_01_debug-shutdown.md) | S | Debug 服务最终停止的预算与旧 Worker 选择 | alan_cheng | — |
| 待映射（文档已变更，需复核；原声明：`jiuwenswarm/extensions/app_market`）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>待映射（文档已变更，补充关联需复核） | `jiuwenswarm/extensions/app_market/app_icon.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_asset_port.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_asset_type_adapter.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_models.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_client.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_package_downloader.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_asset_installer.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_api.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_models.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_package_builder.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/hub_publish_client.py`（files）<br>`jiuwenswarm/extensions/app_market/hub_install.py`（files）<br>`jiuwenswarm/extensions/app_market/app_ai_roles.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/extensions/app_market/extension.py`（files）<br>`jiuwenswarm/extensions/app_market/editor_sessions.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/models.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/market_service.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/storage.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/run_consent.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketAiRoles.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/server/runtime/marketplace`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_03_app-hub-distribution](specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) | S | Hub 应用分发与本地安装契约 | kdgmpw | — |
| `app-market`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/extensions/app_market/app_market/static_server.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/status_manager.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/market_service.py`（files）<br>`jiuwenswarm/extensions/app_market/app_market/process_supervisor.py`（files）<br>`jiuwenswarm/extensions/app_market/manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/appMarketViews.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_02_app-market-stop-and-page-lifecycle](specs/jiuwenswarm/extensions/app_market/app-market-lifecycle.md) | S | 应用停止协议与页面联动 | kdgmpw | — |
| 待映射（文档已变更，需复核；原声明：`jiuwenswarm/extensions/app_market`）<br>待映射（文档已变更，需复核；原声明：`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin`） | `jiuwenswarm/extensions/app_market/app_market/market_service.py`（files）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md`（files）<br>`jiuwenswarm/extensions/app_market`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin`（历史模块声明） | [S_01_app-session-project](specs/jiuwenswarm/extensions/app_market/app-session-project.md) | S | 应用角色会话的项目归属 | kdgmpw | — |
| `agent-runtime/multimodal-duplex`（文档级关联）<br>`agent-runtime`（文档级关联） | `jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/vllmOmniDuplexProtocol.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/duplex_session_bridge.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/tool_adapters/vllm_omni.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/duplex_task_executor.py`（files）<br>`jiuwenswarm/runtime/tool_calls/coordinator.py`（files）<br>`jiuwenswarm/extensions/video_duplex/backend/settings.py`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/realtimeDuplexSession.ts`（files）<br>`jiuwenswarm/common/multimodal_models.py`（files）<br>`jiuwenswarm/common/multimodal_store.py`（files）<br>`jiuwenswarm/extensions/video_duplex/extension.py`（files）<br>`jiuwenswarm/extensions/video_duplex`（历史模块声明）<br>`jiuwenswarm/runtime/tool_calls`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明） | [S_01_vllm-omni-duplex](specs/jiuwenswarm/extensions/video_duplex/S_01_vllm-omni-duplex.md) | S | vLLM-Omni 受管双工会话与工具调用契约 | chickeyton | — |
| 待映射（原声明：`jiuwenswarm/extensions_v2`）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/extensions_v2/event_types/session_state.py`（files）<br>`jiuwenswarm/extensions_v2/event_handlers/session_state.py`（files）<br>`jiuwenswarm/server/runtime/session/query_state.py`（files）<br>`jiuwenswarm/server/runtime/session/history_context.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/context_usage.py`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [S_22_session-state](specs/jiuwenswarm/extensions_v2/S_22_session-state.md) | S | session.state / ops.session.state 会话运行状态查询契约 | 刘瑜 | — |
| 待映射（原声明：`jiuwenswarm/extensions_v2`）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/extensions_v2/event_types/session_tags.py`（files）<br>`jiuwenswarm/extensions_v2/session_tags/dispatch.py`（files）<br>`jiuwenswarm/server/runtime/session/session_tags.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [S_23_session-tags](specs/jiuwenswarm/extensions_v2/S_23_session-tags.md) | S | 当前会话标签 Ops 与事件规约 | 刘瑜 | — |
| `extension-runtime`<br>`agent-runtime` | `jiuwenswarm/common/schema/chat_params.py`（files）<br>`jiuwenswarm/common/schema/chat_send.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/chat_params.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/request.py`（files）<br>`jiuwenswarm/extensions_v2/session_measure/service.py`（files）<br>`jiuwenswarm/runtime/context.py`（files）<br>`jiuwenswarm/server/runtime/chat_params/dispatch.py`（files）<br>`jiuwenswarm/runtime/hooks.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/prompt_context.py`（files） | [S_24_chat-params](specs/jiuwenswarm/extensions_v2/S_24_chat-params.md) | S | chat.params 聊天自定义参数契约 | 刘瑜 | — |
| `extension-runtime` | `jiuwenswarm/extensions_v2/event_types/request_method.py`（files）<br>`jiuwenswarm/extensions_v2/event_handlers/request_method.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/request.py`（files）<br>`jiuwenswarm/extensions_v2/request_methods/dispatch.py`（files）<br>`jiuwenswarm/extensions_v2/bootstrap.py`（files）<br>`jiuwenswarm/extensions_v2/assembly.py`（files） | [S_25_request-method](specs/jiuwenswarm/extensions_v2/S_25_request-method.md) | S | 自定义方法命名空间与 request.method 分发规约 | 刘瑜 | — |
| `extension-runtime` | `jiuwenswarm/extensions_v2/event_types/session_measure.py`（files）<br>`jiuwenswarm/extensions_v2/event_handlers/session_measure.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/session_ops.py`（files）<br>`jiuwenswarm/extensions_v2/session_measure/service.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/context_usage.py`（files）<br>`jiuwenswarm/extensions_v2/assembly.py`（files）<br>`jiuwenswarm/extensions_v2/bootstrap.py`（files） | [S_26_session-measure](specs/jiuwenswarm/extensions_v2/S_26_session-measure.md) | S | session.measure / ops.session.measure 会话用量变化通知契约 | 刘瑜 | — |
| 待映射（原声明：`jiuwenswarm/extensions_v2`）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/extensions_v2/assembly.py`（files）<br>`jiuwenswarm/extensions_v2/bootstrap.py`（files）<br>`jiuwenswarm/extensions_v2/handler_ops/session_ops.py`（files）<br>`jiuwenswarm/extensions_v2/event_types/session_queries.py`（files）<br>`jiuwenswarm/extensions_v2/query_dispatch.py`（files）<br>`jiuwenswarm/server/runtime/session/query_views.py`（files）<br>`jiuwenswarm/server/runtime/session/query_metadata.py`（files）<br>`jiuwenswarm/server/worker/execution_host.py`（files）<br>`jiuwenswarm/extensions_v2`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [S_27_session-metadata](specs/jiuwenswarm/extensions_v2/S_27_session-metadata.md) | S | 会话属性查询契约（session.metadata、id、surfaces、version） | 刘瑜 | — |
| `observability`<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/observability/retention.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/GoalAssessments.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory/projector/otel-trajectory-projector.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/trajectory`（历史模块声明） | [S_01_goal-assessment-trajectory](specs/jiuwenswarm/observability/S_01_goal-assessment-trajectory.md) | S | Goal 评估轨迹的宿主投影契约 | alan_cheng | — |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/ipc/flow_control.py`（files）<br>`jiuwenswarm/server/ipc/send_budget.py`（files）<br>`jiuwenswarm/server/ipc/stream.py`（files）<br>`jiuwenswarm/server/ipc/loopback.py`（files）<br>`jiuwenswarm/server/worker/gateway_bridge.py`（files）<br>`jiuwenswarm/server/worker/stub.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/ipc`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明） | [S_01_control-thread-isolation](specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md) | S | IPC 控制流线程隔离与业务接收容量 | 刘瑜 | — |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射） | `jiuwenswarm/server/ipc/protocol.py`（files）<br>`jiuwenswarm/server/ipc/stream.py`（files）<br>`jiuwenswarm/server/supervisor/runtime_supervisor.py`（files）<br>`jiuwenswarm/server/worker/dispatcher.py`（files）<br>`jiuwenswarm/server/worker/event_store.py`（files）<br>`jiuwenswarm/server/worker/service.py`（files）<br>`jiuwenswarm/server/ipc`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明） | [S_02_stream-completion-retention](specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md) | S | 驻留 Worker 流完成确认与恢复记录回收 | 刘瑜 | — |
| `jiuwenmate`（历史登记映射） | `jiuwenswarm/server/jiuwenmate/media/execution_media.py`（files）<br>`jiuwenswarm/server/jiuwenmate/media/feishu_inbound_media.py`（files）<br>`jiuwenswarm/server/jiuwenmate/media/vision_runtime.py`（files）<br>`jiuwenswarm/server/jiuwenmate/execution_driver.py`（files）<br>`jiuwenswarm/server/jiuwenmate/bash_runtime.py`（files）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明） | [S_01_feishu-trigger-images](specs/jiuwenswarm/server/jiuwenmate/S_01_feishu-trigger-images.md) | S | HyperAgent 飞书触发图片输入 | huanghongyun | — |
| `agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/MarketplacePage.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/MyMarketCard.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/MarketCard.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/PluginDetailPage.tsx`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_01_plugin-marketplace](specs/jiuwenswarm/server/runtime/S_01_plugin-marketplace.md) | S | 插件市场列表归属与操作契约 | lizhiyuan | — |
| `agent-server`（历史登记映射）<br>`jiuwenmate`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-team`（文档级补充关联）<br>`agent-server/enterprise/quota-management`（文档级补充关联） | `jiuwenswarm/server/jiuwenmate/swarmchat/bridge.py`（files）<br>`jiuwenswarm/server/jiuwenmate/swarmchat/port.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/jiuwenmate`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |
| `agent-server`（历史登记映射） | `jiuwenswarm/server/runtime/designer/user_references.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/image_nodes.py`（files）<br>`jiuwenswarm/server/runtime/designer/pipeline/reference_led.py`（files）<br>`jiuwenswarm/server/runtime/designer/smart_graph.py`（files）<br>`jiuwenswarm/server/runtime/designer/orchestration.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/clip.py`（files）<br>`jiuwenswarm/server/runtime/designer`（历史模块声明） | [S_03_design-mode-reference-binding](specs/jiuwenswarm/server/runtime/S_03_design-mode-reference-binding.md) | S | 设计模式下的参考图绑定 | Huang, Zeyu | — |
| `agent-server`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>待映射（文档已变更，需复核；原声明：`jiuwenswarm/common/config_panel`）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`channel-access/web-channel`（历史登记映射）<br>`channel-access/web-gateway`（历史登记映射） | `jiuwenswarm/channels/web/memory_portal_proxy.py`（files）<br>`jiuwenswarm/common/memory_portal_endpoint.py`（files）<br>`jiuwenswarm/server/runtime/memory_portal.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/portal_registry.py`（files）<br>`jiuwenswarm/common/config_panel/memory_config.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/channels/web`（历史模块声明）<br>`agent-gateway/agent_gateway/channel_manager/web`（历史模块声明） | [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |
| `agent-server`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/session-management`（文档级关联）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射） | `jiuwenswarm/server/runtime/team_recovery.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/server/worker/execution_host.py`（files）<br>`jiuwenswarm/server/management/teams.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/server/management`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明） | [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |
| `agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/runtime/assets/adapters/agent.py`（files）<br>`jiuwenswarm/server/runtime/extension_package_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/management_requests.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_05_agent-group-connector-install](specs/jiuwenswarm/server/runtime/S_05_agent-group-connector-install.md) | S | 专家团导入与连接器安装校验规约 | weichenhao | — |
| `agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/resources`） | `jiuwenswarm/server/runtime/runtime_guard.py`（files）<br>`jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/resources`（历史模块声明） | [S_05_windows-dll-recovery](specs/jiuwenswarm/server/runtime/S_05_windows-dll-recovery.md) | S | Windows DLL Guard 软删除规约 | NickFuryXXX | — |
| `agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/agents/harness/common/rails/permissions`）<br>待映射（原声明：`E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime`） | `jiuwenswarm/resources/config.yaml`（files）<br>`jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime/engine.py`（files）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails/permissions`（历史模块声明）<br>`E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime`（历史模块声明） | [S_06_always-on-tool-permissions](specs/jiuwenswarm/server/runtime/S_06_always-on-tool-permissions.md) | S | 工具权限常驻组件规约 | NickFuryXXX | — |
| `agent-server`<br>`agent-server/enterprise` | `jiuwenswarm/server/app_agentserver.py`（files）<br>`jiuwenswarm/server/management/assets.py`（files）<br>`jiuwenswarm/enterprise/capabilities/workspace/zones.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_api.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_context.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_service.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_store.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_artifacts.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_mariadb_store.py`（files）<br>`jiuwenswarm/server/runtime/marketplace/asset_publish_tables.py`（files） | [S_07_skill-publish-mariadb](specs/jiuwenswarm/server/runtime/S_07_skill-publish-mariadb.md) | S | 企业版普通 Skill 发布存储契约 | waunlee | — |
| `agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-runtime/agent-harness/code-agent`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>待映射（文档已变更，补充关联需复核） | `jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明）<br>`jiuwenswarm/agents/harness/code`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
| 待映射（文档已变更，需复核；原声明：`jiuwenswarm/runtime`）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-server`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>`agent-runtime/agent-harness/team-agent`（历史登记映射）<br>待映射（文档已变更，需复核；原声明：`gateway/channel_manager/web`） | `gateway/channel_manager/web/web_connect.py`（files）<br>`jiuwenswarm/runtime/app_role.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_app_role.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/server/runtime/session/execution_settings.py`（files）<br>`jiuwenswarm/agents/harness/common/session_ops_service.py`（files）<br>`jiuwenswarm/server/runtime/agent_manager.py`（files）<br>`jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/agents/swarm/assembly.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/runtime`（历史模块声明）<br>`jiuwenswarm/agents/harness/common`（历史模块声明）<br>`jiuwenswarm/agents/harness/team`（历史模块声明）<br>`jiuwenswarm/agents/swarm`（历史模块声明）<br>`gateway/channel_manager/web`（历史模块声明） | [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| 不适用（辅助/治理范围） | `jiuwenswarm/resources/plugins/ttse/rails/ttse_plugin_rail.py`（files）<br>`jiuwenswarm/resources/plugins/ttse/manifest.json`（files）<br>`jiuwenswarm/resources/plugins/ttse`（历史模块声明） | [S_02_ttse-plugin-runtime](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_ttse-plugin-runtime.md) | S | TTSE Coding 插件运行契约 | xinyang_bali | — |
| `agent-runtime`（历史登记映射）<br>`agent-runtime`（文档级关联）<br>`agent-runtime/agent-harness`（文档级关联）<br>`agent-server`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>`agent-runtime/agent-harness`（历史登记映射）<br>不适用（辅助/治理范围） | `jiuwenswarm/server/runtime/agent_adapter/trusted_web_search.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/common/config_panel/config_set_handlers.py`（files）<br>`jiuwenswarm/server/control/config_service.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsContract.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/definition.ts`（files）<br>`jiuwenswarm/agents/harness/common/tools/search_tools.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/mcp_toolkits.py`（files）<br>`jiuwenswarm/agents/harness/common/prompt/browser_task_prompt.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/browser_task_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/recommendation/topic_search.py`（files）<br>`jiuwenswarm/agents/harness/common/recommendation/topic_model.py`（files）<br>`jiuwenswarm/agents/harness/common/recommendation/topic_starter.py`（files）<br>`scripts/release_dependencies.py`（files）<br>`scripts/build.sh`（files）<br>`scripts/build.ps1`（files）<br>`setup.py`（files）<br>`pyproject.toml`（files）<br>`uv.lock`（files）<br>`MANIFEST.in`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/common/config_panel`（历史模块声明）<br>`jiuwenswarm/server/control`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/tools`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/prompt`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/recommendation`（历史模块声明）<br>`scripts`（历史模块声明） | [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |
| `agent-runtime/agent-harness/agent-plugin-runtime`（文档级关联） | `jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`jiuwenswarm/extensions/sdk/plugin_runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/extensions/sdk`（历史模块声明） | [S_03_native-plugin-runtime](specs/jiuwenswarm/server/runtime/agent_adapter/S_03_native-plugin-runtime.md) | S | 原生插件通用运行服务与生命周期 | xinyang_bali | — |
| 待映射（文档已变更，需复核；原声明：`jiuwenswarm/server/runtime/agent_adapter`）<br>`agent-runtime/agent-harness`（历史登记映射）<br>待映射（文档已变更，补充关联需复核） | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/agents/harness/common/memory/plugin.py`（files）<br>`jiuwenswarm/common/memory_config.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py`（files）<br>`jiuwenswarm/enterprise/tenant/memory.py`（files）<br>`jiuwenswarm/enterprise/tenant/tenant_agent_pool.py`（files）<br>`jiuwenswarm/server/runtime/managed_memory_http.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/common/memory`（历史模块声明） | [S_04_coding-document-memory](specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md) | S | Coding 文档记忆接入契约 | Wang Tao | — |
| `agent-runtime`（历史登记映射） | `jiuwenswarm/agents/harness/common/session_browser.py`（files）<br>`jiuwenswarm/common/playwright_mcp_runtime.py`（files）<br>`jiuwenswarm/server/handlers/ops.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [S_05_managed-chat-browser](specs/jiuwenswarm/server/runtime/agent_adapter/S_05_managed-chat-browser.md) | S | 单 Agent 会话的托管 Chrome | ShowHsiang | — |
| `agent-runtime/agent-harness/tool-discovery`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/common`）<br>待映射（原声明：`jiuwenswarm/runtime`）<br>`agent-server`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射） | `jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/stream_event_rail.py`（files）<br>`jiuwenswarm/common/eval_mode.py`（files）<br>`jiuwenswarm/common/eval_sessions.py`（files）<br>`jiuwenswarm/common/model_selection_store.py`（files）<br>`jiuwenswarm/runtime/service.py`（files）<br>`jiuwenswarm/runtime/session_provisioner.py`（files）<br>`jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/session_assembler.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/stream_execution.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/stream_projection.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/request_completion.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sysop_builder.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py`（files）<br>`jiuwenswarm/server/runtime/session/history_io.py`（files）<br>`jiuwenswarm/server/runtime/session/session_metadata.py`（files）<br>`jiuwenswarm/agents/harness/common/rails`（历史模块声明）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/runtime`（历史模块声明）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明） | [S_06_normal-evaluation](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_normal-evaluation.md) | S | 单智能体 Normal、Work 和 Code 评测会话的生命周期 | kdgmpw | — |
| `agent-runtime/agent-harness`（文档级关联）<br>`agent-runtime`（历史登记映射）<br>`agent-runtime/agent-harness/code-agent`（历史登记映射） | `jiuwenswarm/common/tool_timeouts.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/agents/harness/code/spec.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/agents/harness/code`（历史模块声明） | [S_06_tool-call-timeouts](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md) | S | 单工具与子任务超时配置 | lizhiyuan | — |
| `agent-runtime/session-management`（历史登记映射）<br>`agent-runtime`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/runtime/session/coordinator.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/sdk_execution.py`（files）<br>`jiuwenswarm/server/worker/execution_requests.py`（files）<br>`jiuwenswarm/server/utils/stream_utils.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/historyRestore.ts`（files）<br>`jiuwenswarm/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_06_web-background-notification](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_web-background-notification.md) | S | Web 空闲后台结果接流规约 | dingchi | — |
| <a id="module-jiuwenswarm-agents-harness-team-handlers"></a>待映射（原声明：`jiuwenswarm/agents/harness/team/handlers`）<br>`agent-runtime`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/agents/harness/team/handlers/team_monitor_handler.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/team_helpers.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/teamAgentActivity.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json`（files）<br>`jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json`（files）<br>`jiuwenswarm/agents/harness/team/handlers`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_07_team-session-model-switch](specs/jiuwenswarm/server/runtime/agent_adapter/S_07_team-session-model-switch.md) | S | 集群模式切换会话模型 | hh | — |
| `agent-runtime`（文档级关联）<br>`agent-runtime/agent-harness/code-agent`（文档级关联）<br>`agent-runtime/agent-harness/work-agent`（文档级补充关联） | —（未声明） | [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
| 待映射（原声明：`jiuwenswarm/common/schema`）<br>`agent-server`（历史登记映射）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/features/designer`） | `jiuwenswarm/common/schema/designer_graph.py`（files）<br>`jiuwenswarm/server/runtime/designer/handlers/compose.py`（files）<br>`jiuwenswarm/server/runtime/designer/node_agent.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/features/designer/designerStore.ts`（files）<br>`jiuwenswarm/common/schema`（历史模块声明）<br>`jiuwenswarm/server/runtime/designer`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/features/designer`（历史模块声明） | [S_01_compose-audio-edges](specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md) | S | 成片音频输入的连边契约 | 一个不留意 | — |
| `agent-runtime/agent-harness/team-agent`<br>`agent-server` | `jiuwenswarm/common/schema/designer_graph.py`（files）<br>`jiuwenswarm/agents/swarm/assembly.py`（files）<br>`jiuwenswarm/server/runtime/design/context.py`（files）<br>`jiuwenswarm/server/runtime/designer/node_agent.py`（files）<br>`jiuwenswarm/server/runtime/designer/orchestration.py`（files） | [S_02_clip-order-video-references](specs/jiuwenswarm/server/runtime/designer/S_02_clip-order-video-references.md) | S | 镜头顺序与视频参考的边界 | Huang, Zeyu | — |
| `agent-runtime/agent-harness/team-agent`<br>`agent-server` | `jiuwenswarm/server/runtime/design/team_worker.py`（files）<br>`jiuwenswarm/server/runtime/designer/media_generation.py`（files）<br>`jiuwenswarm/server/runtime/designer/node_agent.py`（files） | [S_03_media-worker-timeouts](specs/jiuwenswarm/server/runtime/designer/S_03_media-worker-timeouts.md) | S | Design 媒体节点的单轮执行时限 | Huang, Zeyu | — |
| `agent-server`（历史登记映射）<br>`agent-runtime/session-management`（历史登记映射）<br>`agent-server/worker-dispatch`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射） | `jiuwenswarm/server/execution_state.py`（files）<br>`jiuwenswarm/server/runtime/session/lifecycle.py`（files）<br>`jiuwenswarm/server/runtime/session/session_history.py`（files）<br>`jiuwenswarm/server/worker/gateway_bridge.py`（files）<br>`jiuwenswarm/server/front/router.py`（files）<br>`jiuwenswarm/server`（历史模块声明）<br>`jiuwenswarm/server/runtime/session`（历史模块声明）<br>`jiuwenswarm/server/worker`（历史模块声明）<br>`jiuwenswarm/server/supervisor`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_01_session-execution-state-contract](specs/jiuwenswarm/server/runtime/session/S_01_session-execution-state-contract.md) | S | 会话执行状态权威契约 | douran | — |
| `agent-server/skill-management`（历史登记映射）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/skill-management`（文档级关联）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/extensions/runtime_management_extension`（历史模块声明） | [S_02_skill-batch-uninstall](specs/jiuwenswarm/server/runtime/skill/S_02_skill-batch-uninstall.md) | S | 技能批量卸载规约 | william9200000 | — |
| `agent-server/skill-management`（历史登记映射）<br>`agent-server/skill-management`（文档级关联）<br>`channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-server/enterprise/enterprise-skills`（文档级补充关联） | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py`（files）<br>`jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts`（files）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/extensions/runtime_management_extension`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明） | [S_03_skill-list-page](specs/jiuwenswarm/server/runtime/skill/S_03_skill-list-page.md) | S | 技能列表分页查询规约 | william9200000 | — |
| `agent-runtime/symphony-integration` | `jiuwenswarm/agents/harness/team/team_manager.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/session_assembler.py`（files）<br>`jiuwenswarm/agents/harness/common/rails/skill_retrieval_prompt_rail.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/skill_retrieval_toolkits.py`（files）<br>`jiuwenswarm/agents/swarm/context.py`（files）<br>`jiuwenswarm/agents/swarm/providers/tools.py`（files）<br>`jiuwenswarm/runtime/symphony/skill_retrieval/runtime.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_code.py`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_manager.py`（files） | [S_04_skill-retrieval-initialization](specs/jiuwenswarm/server/runtime/skill/S_04_skill-retrieval-initialization.md) | S | Skill 检索初始化与索引任务 | lin-xiaoyu | — |
| `agent-runtime/symphony-integration`<br>`agent-server/skill-management` | `jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/agents/harness/common/tools/skill_retrieval_toolkits.py`（files）<br>`jiuwenswarm/runtime/symphony/skill_retrieval/runtime.py`（files） | [S_05_taxonomy-build-budget](specs/jiuwenswarm/server/runtime/skill/S_05_taxonomy-build-budget.md) | S | 共享分类索引构建条件 | lin-xiaoyu | — |
| 待映射（文档已变更，需复核；原声明：`jiuwenswarm/common`）<br>`agent-server/skill-management`（历史登记映射）<br>待映射（文档已变更，需复核；原声明：`jiuwenswarm/resources/agent/workspace/skills`） | `jiuwenswarm/common/builtin_skills.py`（files）<br>`jiuwenswarm/common/utils.py`（files）<br>`jiuwenswarm/server/runtime/skill/skill_manager.py`（files）<br>`jiuwenswarm/common`（历史模块声明）<br>`jiuwenswarm/server/runtime/skill`（历史模块声明）<br>`jiuwenswarm/resources/agent/workspace/skills`（历史模块声明） | [S_01_builtin-catalog](specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md) | S | 内置能力目录规约 | kdgmpw | — |
| 待映射（原声明：`jiuwenswarm/extensions/video_duplex/frontend`）<br>待映射（原声明：`jiuwenswarm/channels/web/frontend/src/applicationPlugins`） | `jiuwenswarm/extensions/video_duplex/frontend/duplexFailure.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend/duplexReceiptLease.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/applicationPlugins/applicationFailure.ts`（files）<br>`jiuwenswarm/extensions/video_duplex/frontend`（历史模块声明）<br>`jiuwenswarm/channels/web/frontend/src/applicationPlugins`（历史模块声明） | [S_01_failure_states](specs/jiuwenswarm/video_duplex/S_01_failure_states.md) | S | 全双工状态与结构化错误契约 | yzdnh123 | — |
| `channel-access/web-channel/web-ui`（历史登记映射）<br>`agent-runtime`（历史登记映射） | `jiuwenswarm/channels/web/frontend/src/features/mcpApps/mcpAppContext.ts`（files）<br>`jiuwenswarm/channels/web/frontend/src/components/ChatPanel/McpAppView.tsx`（files）<br>`jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts`（files）<br>`jiuwenswarm/server/runtime/agent_adapter/user_turn.py`（files）<br>`jiuwenswarm/channels/web/frontend`（历史模块声明）<br>`jiuwenswarm/server/runtime/agent_adapter`（历史模块声明） | [S_01_app-agent-interaction](specs/mcpApps/S_01_app-agent-interaction.md) | S | MCP App 到 Agent 交互规约 | LI Jinyang | — |
| 待映射（未声明） | —（未声明） | [host-oauth-lifecycle](specs/mcpApps/host-oauth-lifecycle.md) | 说明 | — | 待确认 | — |

[模块概览与架构](architecture/INDEX.md)
# D/F/B/S 文档总索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [agent-core/openjiuwen/agent_teams](#module-agent-core-openjiuwen-agent_teams) |
| [agent-core/openjiuwen/core/events](#module-agent-core-openjiuwen-core-events) |
| [agent-gateway/agent_gateway/channel_manager/web](#module-agent-gateway-agent_gateway-channel_manager-web) |
| [agent-gateway/agent_gateway/common](#module-agent-gateway-agent_gateway-common) |
| [agent-gateway/agent_gateway/message_handler](#module-agent-gateway-agent_gateway-message_handler) |
| [agent-gateway/channel_manager/web](#module-agent-gateway-channel_manager-web) |
| [agent-gateway/extensions/runtime_management_extension](#module-agent-gateway-extensions-runtime_management_extension) |
| [agent-runtime/applications/manager/identity_center](#module-agent-runtime-applications-manager-identity_center) |
| [agent_gateway/channel_manager/im_platforms/xiaoyi](#module-agent_gateway-channel_manager-im_platforms-xiaoyi) |
| [agent_gateway/channel_manager/web](#module-agent_gateway-channel_manager-web) |
| [agent_gateway/common](#module-agent_gateway-common) |
| [agent_gateway/message_handler](#module-agent_gateway-message_handler) |
| [agent_teams](#module-agent_teams) |
| [agent_teams/workflow](#module-agent_teams-workflow) |
| [channels/web/frontend](#module-channels-web-frontend) |
| [deploy/adx/conf](#module-deploy-adx-conf) |
| [deploy/yuanrong](#module-deploy-yuanrong) |
| [docker/jiuwenswarm-ee](#module-docker-jiuwenswarm-ee) |
| [docs](#module-docs) |
| [gateway](#module-gateway) |
| [gateway/channel_manager/web](#module-gateway-channel_manager-web) |
| [jiuwenbox](#module-jiuwenbox) |
| [jiuwenbox/src/jiuwenbox/proxy](#module-jiuwenbox-src-jiuwenbox-proxy) |
| [jiuwenbox/src/jiuwenbox/server](#module-jiuwenbox-src-jiuwenbox-server) |
| [jiuwenswarm](#module-jiuwenswarm) |
| [jiuwenswarm/agents/harness](#module-jiuwenswarm-agents-harness) |
| [jiuwenswarm/agents/harness/code](#module-jiuwenswarm-agents-harness-code) |
| [jiuwenswarm/agents/harness/code/rails/heartbeat](#module-jiuwenswarm-agents-harness-code-rails-heartbeat) |
| [jiuwenswarm/agents/harness/common](#module-jiuwenswarm-agents-harness-common) |
| [jiuwenswarm/agents/harness/common/memory](#module-jiuwenswarm-agents-harness-common-memory) |
| [jiuwenswarm/agents/harness/common/plugins](#module-jiuwenswarm-agents-harness-common-plugins) |
| [jiuwenswarm/agents/harness/common/prompt](#module-jiuwenswarm-agents-harness-common-prompt) |
| [jiuwenswarm/agents/harness/common/rails](#module-jiuwenswarm-agents-harness-common-rails) |
| [jiuwenswarm/agents/harness/common/rails/eternal_conversation](#module-jiuwenswarm-agents-harness-common-rails-eternal_conversation) |
| [jiuwenswarm/agents/harness/common/recommendation](#module-jiuwenswarm-agents-harness-common-recommendation) |
| [jiuwenswarm/agents/harness/common/rsi](#module-jiuwenswarm-agents-harness-common-rsi) |
| [jiuwenswarm/agents/harness/common/tools](#module-jiuwenswarm-agents-harness-common-tools) |
| [jiuwenswarm/agents/harness/common/tools/cron](#module-jiuwenswarm-agents-harness-common-tools-cron) |
| [jiuwenswarm/agents/harness/ptc](#module-jiuwenswarm-agents-harness-ptc) |
| [jiuwenswarm/agents/harness/team](#module-jiuwenswarm-agents-harness-team) |
| [jiuwenswarm/agents/harness/team/rails](#module-jiuwenswarm-agents-harness-team-rails) |
| [jiuwenswarm/agents/swarm](#module-jiuwenswarm-agents-swarm) |
| [jiuwenswarm/channels/desktop](#module-jiuwenswarm-channels-desktop) |
| [jiuwenswarm/channels/desktop/electron](#module-jiuwenswarm-channels-desktop-electron) |
| [jiuwenswarm/channels/desktop/office_addins](#module-jiuwenswarm-channels-desktop-office_addins) |
| [jiuwenswarm/channels/process_cli](#module-jiuwenswarm-channels-process_cli) |
| [jiuwenswarm/channels/tui](#module-jiuwenswarm-channels-tui) |
| [jiuwenswarm/channels/tui/frontend](#module-jiuwenswarm-channels-tui-frontend) |
| [jiuwenswarm/channels/web](#module-jiuwenswarm-channels-web) |
| [jiuwenswarm/channels/web/frontend](#module-jiuwenswarm-channels-web-frontend) |
| [jiuwenswarm/channels/web/frontend/src/applicationPlugins](#module-jiuwenswarm-channels-web-frontend-src-applicationPlugins) |
| [jiuwenswarm/channels/web/frontend/src/components](#module-jiuwenswarm-channels-web-frontend-src-components) |
| [jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel](#module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel-index-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel](#module-jiuwenswarm-channels-web-frontend-src-components-AppMarketPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel](#module-jiuwenswarm-channels-web-frontend-src-components-ArtifactsPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/ChatPanel](#module-jiuwenswarm-channels-web-frontend-src-components-ChatPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket](#module-jiuwenswarm-channels-web-frontend-src-components-ConnectorMarket) |
| [jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane](#module-jiuwenswarm-channels-web-frontend-src-components-DesktopBrowserPane) |
| [jiuwenswarm/channels/web/frontend/src/components/InteractionSlot](#module-jiuwenswarm-channels-web-frontend-src-components-InteractionSlot) |
| [jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-PersonalContext-AddContentDrawer-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-SkillGraphPanel-index-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/CronPanel](#module-jiuwenswarm-channels-web-frontend-src-components-CronPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/SkillPanel](#module-jiuwenswarm-channels-web-frontend-src-components-SkillPanel) |
| [jiuwenswarm/channels/web/frontend/src/components/UpdatePanel](#module-jiuwenswarm-channels-web-frontend-src-components-UpdatePanel) |
| [jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowGraphView-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx](#module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowTreeView-tsx) |
| [jiuwenswarm/channels/web/frontend/src/components/ui/EntityHeader](#module-jiuwenswarm-channels-web-frontend-src-components-ui-EntityHeader) |
| [jiuwenswarm/channels/web/frontend/src/features/designer/components](#module-jiuwenswarm-channels-web-frontend-src-features-designer-components) |
| [jiuwenswarm/channels/web/frontend/src/features/groupChat](#module-jiuwenswarm-channels-web-frontend-src-features-groupChat) |
| [jiuwenswarm/channels/web/frontend/src/features/reaSetup](#module-jiuwenswarm-channels-web-frontend-src-features-reaSetup) |
| [jiuwenswarm/channels/web/frontend/src/features/rsi](#module-jiuwenswarm-channels-web-frontend-src-features-rsi) |
| [jiuwenswarm/channels/web/frontend/src/features/sessionAssets](#module-jiuwenswarm-channels-web-frontend-src-features-sessionAssets) |
| [jiuwenswarm/channels/web/frontend/src/features/settings](#module-jiuwenswarm-channels-web-frontend-src-features-settings) |
| [jiuwenswarm/channels/web/frontend/src/features/settings/modules/models](#module-jiuwenswarm-channels-web-frontend-src-features-settings-modules-models) |
| [jiuwenswarm/channels/web/frontend/src/features/trajectory](#module-jiuwenswarm-channels-web-frontend-src-features-trajectory) |
| [jiuwenswarm/channels/web/frontend/src/features/workspace](#module-jiuwenswarm-channels-web-frontend-src-features-workspace) |
| [jiuwenswarm/channels/web/frontend/src/i18n/locales](#module-jiuwenswarm-channels-web-frontend-src-i18n-locales) |
| [jiuwenswarm/common](#module-jiuwenswarm-common) |
| [jiuwenswarm/common/config_panel](#module-jiuwenswarm-common-config_panel) |
| [jiuwenswarm/common/credentials](#module-jiuwenswarm-common-credentials) |
| [jiuwenswarm/common/e2a](#module-jiuwenswarm-common-e2a) |
| [jiuwenswarm/common/i18n](#module-jiuwenswarm-common-i18n) |
| [jiuwenswarm/common/schema](#module-jiuwenswarm-common-schema) |
| [jiuwenswarm/debug_launcher.py](#module-jiuwenswarm-debug_launcher-py) |
| [jiuwenswarm/enterprise](#module-jiuwenswarm-enterprise) |
| [jiuwenswarm/enterprise/capabilities/workspace](#module-jiuwenswarm-enterprise-capabilities-workspace) |
| [jiuwenswarm/enterprise/config](#module-jiuwenswarm-enterprise-config) |
| [jiuwenswarm/enterprise/team](#module-jiuwenswarm-enterprise-team) |
| [jiuwenswarm/enterprise/tenant](#module-jiuwenswarm-enterprise-tenant) |
| [jiuwenswarm/extensions/app_market](#module-jiuwenswarm-extensions-app_market) |
| [jiuwenswarm/extensions/runtime_management_extension](#module-jiuwenswarm-extensions-runtime_management_extension) |
| [jiuwenswarm/extensions/sdk](#module-jiuwenswarm-extensions-sdk) |
| [jiuwenswarm/extensions/video_duplex](#module-jiuwenswarm-extensions-video_duplex) |
| [jiuwenswarm/extensions/video_duplex/frontend](#module-jiuwenswarm-extensions-video_duplex-frontend) |
| [jiuwenswarm/extensions_v2](#module-jiuwenswarm-extensions_v2) |
| [jiuwenswarm/extensions_v2/webui](#module-jiuwenswarm-extensions_v2-webui) |
| [jiuwenswarm/gateway/channel_manager/web](#module-jiuwenswarm-gateway-channel_manager-web) |
| [jiuwenswarm/instance_manager](#module-jiuwenswarm-instance_manager) |
| [jiuwenswarm/observability](#module-jiuwenswarm-observability) |
| [jiuwenswarm/office](#module-jiuwenswarm-office) |
| [jiuwenswarm/office/word](#module-jiuwenswarm-office-word) |
| [jiuwenswarm/resources](#module-jiuwenswarm-resources) |
| [jiuwenswarm/resources/agent/workspace/plugins/agent_groups/designer](#module-jiuwenswarm-resources-agent-workspace-plugins-agent_groups-designer) |
| [jiuwenswarm/resources/agent/workspace/skills](#module-jiuwenswarm-resources-agent-workspace-skills) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-advanced-daily-report) |
| [jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder](#module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-workswarm-app-builder) |
| [jiuwenswarm/resources/plugins/ttse](#module-jiuwenswarm-resources-plugins-ttse) |
| [jiuwenswarm/resources/rea](#module-jiuwenswarm-resources-rea) |
| [jiuwenswarm/runtime](#module-jiuwenswarm-runtime) |
| [jiuwenswarm/runtime/session](#module-jiuwenswarm-runtime-session) |
| [jiuwenswarm/runtime/symphony](#module-jiuwenswarm-runtime-symphony) |
| [jiuwenswarm/runtime/tool_calls](#module-jiuwenswarm-runtime-tool_calls) |
| [jiuwenswarm/server](#module-jiuwenswarm-server) |
| [jiuwenswarm/server/control](#module-jiuwenswarm-server-control) |
| [jiuwenswarm/server/control/store](#module-jiuwenswarm-server-control-store) |
| [jiuwenswarm/server/front](#module-jiuwenswarm-server-front) |
| [jiuwenswarm/server/handlers](#module-jiuwenswarm-server-handlers) |
| [jiuwenswarm/server/ipc](#module-jiuwenswarm-server-ipc) |
| [jiuwenswarm/server/jiuwenmate](#module-jiuwenswarm-server-jiuwenmate) |
| [jiuwenswarm/server/management](#module-jiuwenswarm-server-management) |
| [jiuwenswarm/server/personal_context](#module-jiuwenswarm-server-personal_context) |
| [jiuwenswarm/server/runtime](#module-jiuwenswarm-server-runtime) |
| [jiuwenswarm/server/runtime/agent_adapter](#module-jiuwenswarm-server-runtime-agent_adapter) |
| [jiuwenswarm/server/runtime/assets](#module-jiuwenswarm-server-runtime-assets) |
| [jiuwenswarm/server/runtime/commands](#module-jiuwenswarm-server-runtime-commands) |
| [jiuwenswarm/server/runtime/design](#module-jiuwenswarm-server-runtime-design) |
| [jiuwenswarm/server/runtime/designer](#module-jiuwenswarm-server-runtime-designer) |
| [jiuwenswarm/server/runtime/gateway_adapter](#module-jiuwenswarm-server-runtime-gateway_adapter) |
| [jiuwenswarm/server/runtime/marketplace](#module-jiuwenswarm-server-runtime-marketplace) |
| [jiuwenswarm/server/runtime/session](#module-jiuwenswarm-server-runtime-session) |
| [jiuwenswarm/server/runtime/skill](#module-jiuwenswarm-server-runtime-skill) |
| [jiuwenswarm/server/supervisor](#module-jiuwenswarm-server-supervisor) |
| [jiuwenswarm/server/utils](#module-jiuwenswarm-server-utils) |
| [jiuwenswarm/server/worker](#module-jiuwenswarm-server-worker) |
| [openjiuwen/agent_teams](#module-openjiuwen-agent_teams) |
| [packages/jiuwenswarm-office-addin](#module-packages-jiuwenswarm-office-addin) |
| [packages/ptc-v8-native](#module-packages-ptc-v8-native) |
| [scripts](#module-scripts) |
| [server/runtime/agent_adapter](#module-server-runtime-agent_adapter) |
| [server/runtime/mcp](#module-server-runtime-mcp) |
| [server/runtime/session](#module-server-runtime-session) |
| [tests](#module-tests) |
| [tests/fixtures/ttse_plugin](#module-tests-fixtures-ttse_plugin) |
| [tests/unit_tests/agentserver](#module-tests-unit_tests-agentserver) |
| [tests/unit_tests/common](#module-tests-unit_tests-common) |
| [tests/unit_tests/gateway](#module-tests-unit_tests-gateway) |
| [tests/unit_tests/personal_context](#module-tests-unit_tests-personal_context) |
| [tests/unit_tests/server](#module-tests-unit_tests-server) |
| [tests/unit_tests/server/extensions](#module-tests-unit_tests-server-extensions) |
| [未分类](#module-unclassified) |

<a id="module-agent-core-openjiuwen-agent_teams"></a>

## agent-core/openjiuwen/agent_teams

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |

<a id="module-agent-core-openjiuwen-core-events"></a>

## agent-core/openjiuwen/core/events

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |

<a id="module-agent-gateway-agent_gateway-channel_manager-web"></a>

## agent-gateway/agent_gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |

<a id="module-agent-gateway-agent_gateway-common"></a>

## agent-gateway/agent_gateway/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |

<a id="module-agent-gateway-agent_gateway-message_handler"></a>

## agent-gateway/agent_gateway/message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |

<a id="module-agent-gateway-channel_manager-web"></a>

## agent-gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1704_skills-uninstall-missing-name-400](bugfix/extensions/B_20261124_1704_skills-uninstall-missing-name-400.md) | B | 企业版 Skill 卸载缺 name/null 返回 HTTP 500 改为 400 | meizi6 | 无独立 D：无独立 D；依据现有北向 POST /skills/actions/uninstall 与南向 DELETE /skills/{name} 契约，将路径占位符缺失归类为客户端入参错误。 |

<a id="module-agent-gateway-extensions-runtime_management_extension"></a>

## agent-gateway/extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1704_skills-uninstall-missing-name-400](bugfix/extensions/B_20261124_1704_skills-uninstall-missing-name-400.md) | B | 企业版 Skill 卸载缺 name/null 返回 HTTP 500 改为 400 | meizi6 | 无独立 D：无独立 D；依据现有北向 POST /skills/actions/uninstall 与南向 DELETE /skills/{name} 契约，将路径占位符缺失归类为客户端入参错误。 |

<a id="module-agent-runtime-applications-manager-identity_center"></a>

## agent-runtime/applications/manager/identity_center

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261203_1441_federation-session-expiry](features/F_20261203_1441_federation-session-expiry.md) | F | 企业用户登录授权到期与静默续期 | u010240195 | 无独立 D：需求方直接确认了续期默认值、退出条件和登录页提示的交互。 |

<a id="module-agent_gateway-channel_manager-im_platforms-xiaoyi"></a>

## agent_gateway/channel_manager/im_platforms/xiaoyi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261028_1445_xiaoyi-team-join-delivery](bugfix/gateway/channel_manager/im_platforms/xiaoyi/B_20261028_1445_xiaoyi-team-join-delivery.md) | B | 小艺成员加入团队后仅在通知栏收到 Team Leader 消息 | zhongxiaotian | 无独立 D：当前团队席位和 fan-out 契约未变化，本次仅修复小艺平台任务生命周期。 |

<a id="module-agent_gateway-channel_manager-web"></a>

## agent_gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |

<a id="module-agent_gateway-common"></a>

## agent_gateway/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |

<a id="module-agent_gateway-message_handler"></a>

## agent_gateway/message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261028_1445_xiaoyi-team-join-delivery](bugfix/gateway/channel_manager/im_platforms/xiaoyi/B_20261028_1445_xiaoyi-team-join-delivery.md) | B | 小艺成员加入团队后仅在通知栏收到 Team Leader 消息 | zhongxiaotian | 无独立 D：当前团队席位和 fan-out 契约未变化，本次仅修复小艺平台任务生命周期。 |

<a id="module-agent_teams"></a>

## agent_teams

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0029](designs/proposals/SDD-0029-team-session-runtime-integration/design.md) | D | Team 模式接入统一 Session Runtime | @zhanglongmin | — |

<a id="module-agent_teams-workflow"></a>

## agent_teams/workflow

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0009](designs/archive/SDD-0009-jiuwen-tui-swarmflow-human-session-adaptation/design.md) | D | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | @chenchunzhou | — |
| [SDD-0010](designs/archive/SDD-0010-jiuwen-tui-nested-workflow-and-budget-observability/design.md) | D | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | @chenchunzhou | — |
| [SDD-0028](designs/archive/SDD-0028-swarmflow-verify-fork-observability/design.md) | D | swarmflow verify / fork 可观测与前端呈现 | @xiajing | — |

<a id="module-channels-web-frontend"></a>

## channels/web/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-deploy-adx-conf"></a>

## deploy/adx/conf

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261201_1200_todo-write-consumer-migration](features/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |

<a id="module-deploy-yuanrong"></a>

## deploy/yuanrong

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |

<a id="module-docker-jiuwenswarm-ee"></a>

## docker/jiuwenswarm-ee

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261201_1515_enterprise-link-mtls](features/F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |

<a id="module-docs"></a>

## docs

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261120_1707_multica_acp](features/F_20261120_1707_multica_acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | 无独立 D：DEV-3 的首版接入方案记录在事项讨论中。 |

<a id="module-gateway"></a>

## gateway

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-gateway-channel_manager-web"></a>

## gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261031_1139_gateway-session-e2a](features/F_20261031_1139_gateway-session-e2a.md) | F | Web 会话管理统一经 E2A 交由 Server 执行 | ruiqiang2 | 无独立 D：用户确认的 Gateway 解耦任务 4.1，沿用 develop 个人版现有链路，无独立设计编号。 |
| [B_20261102_1644_cron-web-default-project-id](bugfix/gateway/channel_manager/B_20261102_1644_cron-web-default-project-id.md) | B | 前端未选项目创建定时任务落库 project_id 回退为空串 | kdgmpw | 无独立 D：恢复 4b00671f6（#5713）已实现的行为，属于对该修复在企业版合入后被回退的局部回归修复，无独立设计。 |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |

<a id="module-jiuwenbox"></a>

## jiuwenbox

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261207_1815_file-project-rail-boundaries](bugfix/jiuwenswarm/B_20261207_1815_file-project-rail-boundaries.md) | B | URL 导入、项目授权根与 Rail 扩展执行边界修复 | wudawei | 无独立 D：本次依据外部 POC F-002、F-003、F-006、F-015、F-016 对现有文件与扩展入口作安全修复，无独立设计文档。 |

<a id="module-jiuwenbox-src-jiuwenbox-proxy"></a>

## jiuwenbox/src/jiuwenbox/proxy

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_0538_proxy-route-lifecycle](bugfix/jiuwenbox/proxy/B_20261204_0538_proxy-route-lifecycle.md) | B | 修复推理隐私代理路由生命周期（删除、删除最后路由、更新、停止与监听关停） | yuanyujie1993 | 无独立 D：针对 InferencePrivacyProxyManager 路由增删改停与 InferencePrivacyProxy 监听关停的一组缺陷修复，不修改 REST 接口与路由状态语义，未配置代理时仍返回 503。 |

<a id="module-jiuwenbox-src-jiuwenbox-server"></a>

## jiuwenbox/src/jiuwenbox/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_2040_sandbox-idle-reaper-busy-guard](bugfix/jiuwenbox/server/B_20261124_2040_sandbox-idle-reaper-busy-guard.md) | B | 沙箱空闲回收补齐忙状态判定与在途操作保护 | Xiangju Zhu | 无独立 D：针对 jiuwenbox SandboxManager 空闲回收判定与活跃时间戳更新的最小修复，不修改对外 HTTP 协议与默认 TTL 配置，无独立设计文档。 |

<a id="module-jiuwenswarm"></a>

## jiuwenswarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0009](designs/archive/SDD-0009-jiuwen-tui-swarmflow-human-session-adaptation/design.md) | D | jiuwen TUI 适配 SwarmFlow 三算子（human / human_session / agent_session） | @chenchunzhou | — |
| [SDD-0010](designs/archive/SDD-0010-jiuwen-tui-nested-workflow-and-budget-observability/design.md) | D | jiuwen TUI 嵌套 Workflow 与 Budget 可观测性 | @chenchunzhou | — |
| [SDD-0028](designs/archive/SDD-0028-swarmflow-verify-fork-observability/design.md) | D | swarmflow verify / fork 可观测与前端呈现 | @xiajing | — |
| [F_20261030_2018_teammate-swarmflow-adaptation](features/F_20261030_2018_teammate-swarmflow-adaptation.md) | F | 集群模式teammate支持swarmflow工具（jiuwenswarm 侧适配） | @xiajing | 无独立 D：本仓侧为 teammate 接入 swarmflow 的适配与硬化，无独立设计文档。 |
| [F_20261120_1534_session-default-equipment](features/F_20261120_1534_session-default-equipment.md) | F | 全局默认装备（SDD-0030）：新会话自动挂载默认 MCP | @StoneChan_ | [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) |
| [F_20261127_1419_enterprise-swarmflow-policy](features/F_20261127_1419_enterprise-swarmflow-policy.md) | F | 企业Swarmflow策略接入（expert_package_template.swarmflow） | @taoliankuan123 | 无独立 D：企业最小接入设计方案（外部文档 §4.2），仓内无独立设计文档；本文档为仓内行为契约的唯一维护位置。 |
| [B_20261030_2020_pause-refires-consumed-popups](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261030_2020_pause-refires-consumed-popups.md) | B | 暂停/取消后已消费的 human 弹窗被重放层重投 | xiajing | 无独立 D：重放层过滤由主干既有机制承载，本修复补触发层清场与消费层去重两段。 |
| [B_20261031_0946_ttse-codecheck-boundaries](bugfix/jiuwenswarm/B_20261031_0946_ttse-codecheck-boundaries.md) | B | TTSE 相关 CodeCheck 受保护访问与关闭条件复杂度修复 | xinyang_bali | 无独立 D：按用户提供的 20 项 CodeCheck 清单修复实现边界，沿用当前 TTSE 通用运行契约，无独立 D。 |
| [B_20261031_1053_atomgit-review](bugfix/jiuwenswarm/server/B_20261031_1053_atomgit-review.md) | B | PR 9317 AtomGit 取消、补丁兼容与注销恢复修复 | xinyang_bali | 无独立 D：根据机器人检视修复现有资源生命周期和可选补丁边界，不引入独立方案。 |
| [B_20261118_1127_tui-env-atomic-write](bugfix/jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261201_1112_debug-state-atomic-write](bugfix/jiuwenswarm/B_20261201_1112_debug-state-atomic-write.md) | B | 调试服务状态文件采用先删除后重命名导致状态丢失 | openjiuwen_ai | 无独立 D：与 instance_manager.lock 的 PID 文件修复同构的局部缺陷修复，无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness"></a>

## jiuwenswarm/agents/harness

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](features/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261117_2300_conflict-free-tool-registry](features/F_20261117_2300_conflict-free-tool-registry.md) | F | 内置工具声明式自发现注册表与文档索引无冲突合并机制 | zhuxiangju | 无独立 D：架构级消除多分支并行开发工具与文档时的中心注册表及索引冲突热点。 |
| [F_20261124_1130_prompt-source-consolidation](features/F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| [F_20261201_1200_todo-write-consumer-migration](features/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261204_1150_tool-call-timeout](features/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261124_1717_main-agent-template-trace](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261124_1717_main-agent-template-trace.md) | B | 企业版 Work、Code 的主 Agent Trace 显示默认名 | 垚垚 | 无独立 D：本次修复企业版 Work、Code 主 Agent 的 Trace 展示名，沿用现有会话配置与观测接口，无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-code"></a>

## jiuwenswarm/agents/harness/code

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_06_tool-call-timeouts](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md) | S | 单工具与子任务超时配置 | lizhiyuan | — |

<a id="module-jiuwenswarm-agents-harness-code-rails-heartbeat"></a>

## jiuwenswarm/agents/harness/code/rails/heartbeat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261027_1553_reminder-tool-routing](bugfix/jiuwenswarm/agents/harness/common/tools/cron/B_20261027_1553_reminder-tool-routing.md) | B | Code 模式中文提醒错误路由到 heartbeat | MengHan18 | 无独立 D：针对 Issue 5615 的局部工具选路缺陷修复，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-common"></a>

## jiuwenswarm/agents/harness/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |

<a id="module-jiuwenswarm-agents-harness-common-memory"></a>

## jiuwenswarm/agents/harness/common/memory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](features/F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F-20261118-1150-team-document-memory](features/F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261123_1526_bundled-agent-memory](features/F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [B_20261128_1329_group-reinstall-team-memory](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261128_1329_group-reinstall-team-memory.md) | B | 专家团重装后恢复团队记忆访问 | zhengpeng | 无独立 D：沿用稳定团队身份和显式成员管理契约。 |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](bugfix/jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |
| [S_04_coding-document-memory](specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md) | S | Coding 文档记忆接入契约 | Wang Tao | — |

<a id="module-jiuwenswarm-agents-harness-common-plugins"></a>

## jiuwenswarm/agents/harness/common/plugins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_1820_rail-extensions-config-atomic-write](bugfix/jiuwenswarm/agents/harness/common/plugins/B_20261204_1820_rail-extensions-config-atomic-write.md) | B | Rail 扩展配置单条损坏清空整表且写入非原子 | openjiuwen_ai | 无独立 D：局部修复沿用仓库既有的唯一临时文件 + os.replace 原子写约定，并把加载改为逐条容错，无独立设计。 |
| [B_20261207_1815_file-project-rail-boundaries](bugfix/jiuwenswarm/B_20261207_1815_file-project-rail-boundaries.md) | B | URL 导入、项目授权根与 Rail 扩展执行边界修复 | wudawei | 无独立 D：本次依据外部 POC F-002、F-003、F-006、F-015、F-016 对现有文件与扩展入口作安全修复，无独立设计文档。 |

<a id="module-jiuwenswarm-agents-harness-common-prompt"></a>

## jiuwenswarm/agents/harness/common/prompt

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261128_1501_thinking-language-match-content](bugfix/jiuwenswarm/agents/harness/common/prompt/B_20261128_1501_thinking-language-match-content.md) | B | 思考过程语言不跟随 match / 输出语言规则 | whds5279 | 无独立 D：无独立 D；对既有 preferred_response_language（en/zh/match）输出语言契约的小范围补强，使可见思考叙述与最终回复同语。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-agents-harness-common-rails"></a>

## jiuwenswarm/agents/harness/common/rails

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F-20261107-1700-coding-document-memory](features/F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F_20261027_2015_bilingual-progressive-tool-discovery](features/jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261130_1419_ag-ui-host-execution](features/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [B_20261117_2001_deferred-memory-failure](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261117_2001_deferred-memory-failure.md) | B | 延迟调用记忆工具时传播失败状态 | ToNy_St4rk | 无独立 D：修复 Issue 6151 和 7320 中已有工具结果契约的状态传播，无独立设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1414_call-goal-ui-language](bugfix/jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261128_1816_ask-user-disposition-sentinel](bugfix/jiuwenswarm/agents/harness/common/B_20261128_1816_ask-user-disposition-sentinel.md) | B | ask_user Skip/Cancel 改为语言无关 disposition 哨兵 | whds5279 | 无独立 D：无独立 D；对既有 ask_user 答案协议做语言解耦：Skip/Cancel 从写入中英固定文案改为 disposition 字段 + 裸哨兵，legacy 短语仅识别兼容。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261201_1127_subagent-dispatch-registration-order](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261201_1127_subagent-dispatch-registration-order.md) | B | 恢复晚注册浏览器的同步派发 | ShowHsiang | 无独立 D：恢复已约定的同步子代理与专家计划共用 task_tool 的行为，不增加工具或模型协议。 |
| [B_20261202_1418_cron-local-tool-calls](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261202_1418_cron-local-tool-calls.md) | B | 恢复 LOCAL 定时任务会话的工具调用 | XinchenZzz | 无独立 D：恢复 LOCAL 会话已有的工具调用语义，延续原有沙箱保护。 |
| [B_20261203_1126_symphony-beam-history](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261203_1126_symphony-beam-history.md) | B | 恢复 Symphony Beam 编排卡片的历史回放 | lin-xiaoyu | 无独立 D：恢复现有工具结果和历史回放契约，修复方案在 Issue 排查中确认。 |
| [S_01_tool-discovery-language](specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md) | S | 渐进式工具发现语言与原始执行契约 | MengHan18 | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-agents-harness-common-rails-eternal_conversation"></a>

## jiuwenswarm/agents/harness/common/rails/eternal_conversation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |

<a id="module-jiuwenswarm-agents-harness-common-recommendation"></a>

## jiuwenswarm/agents/harness/common/recommendation

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-agents-harness-common-rsi"></a>

## jiuwenswarm/agents/harness/common/rsi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261114_1302_terminal-metrics-and-model-errors](bugfix/jiuwenswarm/agents/harness/common/rsi/B_20261114_1302_terminal-metrics-and-model-errors.md) | B | RSI 终态统计、侧栏运行态和论文模型错误修复 | l_x_d | 无独立 D：按用户确认修复现有行为及 Issue 6558、6539、6532，无独立设计。 |
| [B_20261119_1104_paper-snapshot-restart](bugfix/jiuwenswarm/agents/harness/common/rsi/B_20261119_1104_paper-snapshot-restart.md) | B | 论文优化历史快照的重启恢复 | l_x_d | 无独立 D：按确认的重启恢复用例修复既有行为，无独立设计。 |
| [S_01_observation-projection](specs/jiuwenswarm/agents/harness/common/rsi/S_01_observation-projection.md) | S | RSI 进度、报告与前端终态投影 | l_x_d | — |

<a id="module-jiuwenswarm-agents-harness-common-tools"></a>

## jiuwenswarm/agents/harness/common/tools

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_2015_bilingual-progressive-tool-discovery](features/jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261116_0500_office-document-reader-tools](features/F_20261116_0500_office-document-reader-tools.md) | F | 补齐结构化办公文档只读工具 (read_docx 与 read_spreadsheet) | zhuxiangju | 无独立 D：补齐办公文档 Word 与 Excel/CSV 结构化只读能力的工程落地。 |
| [F_20261116_2130_safe-archive-tools](features/F_20261116_2130_safe-archive-tools.md) | F | 补齐安全归档与压缩包工具集 (inspect_archive 与 extract_archive) | zhuxiangju | 无独立 D：安全高效的压缩包预览与解压工具落地，严密防范路径穿越。 |
| [F_20261116_2200_pptx-reading-tool](features/F_20261116_2200_pptx-reading-tool.md) | F | read_pptx PowerPoint Presentation Reading Tool | zhuxiangju | 无独立 D：Atomic tool addition for PowerPoint presentation ingestion |
| [B_20261126_0210_enterprise-team-file-live-delivery](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261126_0210_enterprise-team-file-live-delivery.md) | B | 企业版团队会话文件卡片丢失：投递优先级反转与网关补发 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_0956_spreadsheet-out-of-range-paging](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261126_0956_spreadsheet-out-of-range-paging.md) | B | read_spreadsheet 越界分页与仅表头文件的矛盾提示 | openjiuwen_ai | 无独立 D：内置工具只读分页提示的缺陷修复，无独立设计方案，按 Issue |
| [B_20261201_1112_user-todos-atomic-write](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261201_1112_user-todos-atomic-write.md) | B | 用户待办文件直接截断写导致写入失败时整份清单丢失 | openjiuwen_ai | 无独立 D：单函数原子写改造，无契约变化，无独立设计文档。 |
| [B_20261203_2354_diff-ignore-blank-line-numbers](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261203_2354_diff-ignore-blank-line-numbers.md) | B | diff_files 在 ignore_blank_lines=true 时输出的行号不是文件真实行号 | yuanyujie1993 | 无独立 D：内置工具输出行号的缺陷修复，不改变工具参数、描述与提示词，无独立设计方案。 |
| [B_20261203_2355_user-todos-separator-data-loss](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261203_2355_user-todos-separator-data-loss.md) | B | 用户待办描述含 '---' 行或标题含换行时被截断并在下次写入时永久丢失 | yuanyujie1993 | 无独立 D：待办文件格式的向后兼容转义，旧文件读法不变，无契约变化。 |
| [S_01_tool-discovery-language](specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md) | S | 渐进式工具发现语言与原始执行契约 | MengHan18 | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-agents-harness-common-tools-cron"></a>

## jiuwenswarm/agents/harness/common/tools/cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261027_1553_reminder-tool-routing](bugfix/jiuwenswarm/agents/harness/common/tools/cron/B_20261027_1553_reminder-tool-routing.md) | B | Code 模式中文提醒错误路由到 heartbeat | MengHan18 | 无独立 D：针对 Issue 5615 的局部工具选路缺陷修复，无独立设计。 |

<a id="module-jiuwenswarm-agents-harness-ptc"></a>

## jiuwenswarm/agents/harness/ptc

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |

<a id="module-jiuwenswarm-agents-harness-team"></a>

## jiuwenswarm/agents/harness/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261205_1755_session-leader-harness](features/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [B_20261112_1405_stop-btn-stuck-after-skip](bugfix/jiuwenswarm/B_20261112_1405_stop-btn-stuck-after-skip.md) | B | 集群模式跳过后停止按钮永久卡死：interrupt 收尾窗口护栏 | xiajing | 无独立 D：依据现场日志与轨迹定位，无独立设计文档；修复范围限定前端状态机护栏，并补后端判据不变量测试。 |
| [B_20261117_0452_team-attach-subscription-inflight](bugfix/jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261121_1545_team-pause-teardown-admission-race](bugfix/jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261121_1817_parked-team-busy-snapshot-reseed](bugfix/jiuwenswarm/B_20261121_1817_parked-team-busy-snapshot-reseed.md) | B | 暂停后页面持续转圈：挂起团队忙闲快照读到内存名册残留 | zhanglongmin | 无独立 D：依据运行日志与逐跳代码核实定位，无独立设计文档；修复走 Core 既有公开契约，不修改 agent-core。 |
| [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261130_1450_design-paused-follow-up](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1450_design-paused-follow-up.md) | B | Design 暂停后追加消息，完成后画布仍只读 | Huang, Zeyu | 无独立 D：修复已有 Design 回合与画布编辑锁的状态衔接。 |
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261208_0913_7871-team-stream-cleanup](bugfix/jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_1446_team-pause-mailbox-round-fence](bugfix/jiuwenswarm/B_20261208_1446_team-pause-mailbox-round-fence.md) | B | 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内 | zhanglongmin | 无独立 D：无独立设计文档；依据运行日志时间线与代码逐跳核实定位。围栏机制来源于 B_20261121_1545_team-pause-teardown-admission-race（e4ce18dedd），本次不改变其防误杀语义，仅补全围栏快照对"回合世界"的采集口径。 |
| [B_20261208_2127_enterprise-team-model-selection](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261208_2127_enterprise-team-model-selection.md) | B | 企业版 Team 模型选择被本地目录 restore 成幽灵模型 | zmingh | 无独立 D：无独立 D；修复分两半：网关侧见 agent-gateway 仓 B_20261208_2134（企业模型目录，前端拿到正确模板 UUID）；本仓承担服务端选择透传主体修复。 |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |

<a id="module-jiuwenswarm-agents-harness-team-rails"></a>

## jiuwenswarm/agents/harness/team/rails

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |

<a id="module-jiuwenswarm-agents-swarm"></a>

## jiuwenswarm/agents/swarm

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| [F-20261118-1150-team-document-memory](features/F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](features/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [B_20261106_1132_organization-round-cleanup](bugfix/jiuwenswarm/agents/swarm/B_20261106_1132_organization-round-cleanup.md) | B | 组织回合澄清等待、失败尝试与初次建卡取消的收尾修复 | “ZhangRan-Zora | 无独立 D：按 PR 9636 三条检视意见修复既有组织生命周期边界，无独立设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261130_1717_group-turn-member-mentions](bugfix/jiuwenswarm/agents/swarm/B_20261130_1717_group-turn-member-mentions.md) | B | 群聊轮次校验放行合法群成员显式 @ 走 direct 路由 | weichenhao | 无独立 D：无独立 D：日常明确缺陷修复，对齐 S_02_colleague-swarmchat.md 与 group_role.md 允许群成员通过结构化 mentions 互相唤醒协作的既有契约，同时保持“仅用户消息可触发 Team Organization”的不变量。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261203_2247_policy-flags-per-message](bugfix/jiuwenswarm/agents/swarm/B_20261203_2247_policy-flags-per-message.md) | B | 群聊策略 Rail 的委派与组织决策标志按群消息重置 | yuanyujie1993 | 无独立 D：局部缺陷修复。_deliver_pending_owner_answer 的 docstring 与委派拒绝语义本就按“当前消息”定义，修复只让标志的作用域与之一致，不改变契约。 |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |

<a id="module-jiuwenswarm-channels-desktop"></a>

## jiuwenswarm/channels/desktop

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [B_20261119_1416_builtin-extension-discovery](bugfix/jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |

<a id="module-jiuwenswarm-channels-desktop-electron"></a>

## jiuwenswarm/channels/desktop/electron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1106_app-market-containers-and-editing](features/app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261126_1110_presentation-team-companion](features/F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |
| [B_20261126_1634_desktop-app-permissions](bugfix/jiuwenswarm/channels/desktop/electron/B_20261126_1634_desktop-app-permissions.md) | B | 桌面应用鼠标锁定与全屏权限 | kdgmpw | 无独立 D：局部修复以应用市场分端展示契约和网页版已有权限为依据。 |
| [B_20261201_1615_browser-download-filename](bugfix/jiuwenswarm/channels/desktop/B_20261201_1615_browser-download-filename.md) | B | 内置浏览器下载记录显示实际保存名 | taozhenyu | 无独立 D：修正现有下载记录的名称展示，沿用 Electron 保存路径和下载记录 IPC 契约。 |
| [B_20261208_1357_browser-member-busy](bugfix/jiuwenswarm/channels/desktop/B_20261208_1357_browser-member-busy.md) | B | 集群浏览器任务结束后成员页签持续忙碌 | ShowHsiang | 无独立 D：用户确认 issue 14233 现场分析后要求同步分支并修复，沿用现有生命周期及面板状态契约，无独立设计。 |
| [S_01_app-market-browser-containers](specs/jiuwenswarm/channels/desktop/app-market-browser-containers.md) | S | 应用市场分端展示契约 | default | — |

<a id="module-jiuwenswarm-channels-desktop-office_addins"></a>

## jiuwenswarm/channels/desktop/office_addins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261128_1728_addin-atomic-write](bugfix/jiuwenswarm/channels/desktop/office_addins/B_20261128_1728_addin-atomic-write.md) | B | Office 加载项文件写入并发与占用失败 | openjiuwen_ai | 无独立 D：局部修复以仓库既有的唯一临时文件 + os.replace 原子写约定为依据，无独立设计。 |
| [B_20261201_1720_pane-borrows-desktop-login](bugfix/jiuwenswarm/channels/web/B_20261201_1720_pane-borrows-desktop-login.md) | B | Office 侧边栏连接不带登录身份，登录送的免费模型不可选 | zhiwen | 无独立 D：网关按握手读取登录身份的既有约定不变；桌面本地服务在转发侧边栏握手时补上桌面窗口的登录。无独立设计文档，取舍记录在本文。 |

<a id="module-jiuwenswarm-channels-process_cli"></a>

## jiuwenswarm/channels/process_cli

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |

<a id="module-jiuwenswarm-channels-tui"></a>

## jiuwenswarm/channels/tui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [B_20261103_1451_hub-default-url-consistency](bugfix/jiuwenswarm/channels/web/B_20261103_1451_hub-default-url-consistency.md) | B | Swarm Skills Hub 默认地址前后端/文档不一致导致回退域名不可达 | openjiuwen_ai | 无独立 D：纯默认值与文档文案对齐修复，无独立设计；后端默认值（hub_client.DEFAULT_HUB_BASE_URL）与 README 已是正确口径。 |

<a id="module-jiuwenswarm-channels-tui-frontend"></a>

## jiuwenswarm/channels/tui/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |

<a id="module-jiuwenswarm-channels-web"></a>

## jiuwenswarm/channels/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261201_1515_enterprise-link-mtls](features/F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |
| [F_20261205_1817_user-backend-passthrough](features/F_20261205_1817_user-backend-passthrough.md) | F | 企业版 user-backend 的数据路径改为原样转发 | yechenzhen | 无独立 D：依据跨仓设计实施，设计在 agent-gateway 仓库 D-20261205-1646-enterprise-user-plane-auth（.agents/agent-docs/designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md）及其二期实现计划 G2 到 G6、W1，本仓不另建设计。 |
| [B_20261031_1146_chat-cold-load](bugfix/jiuwenswarm/channels/web/B_20261031_1146_chat-cold-load.md) | B | 会话嵌套路由冷加载白屏修复 | kdgmpw | 无独立 D：对已有静态服务契约的局部修复，与 nginx 的资源别名保持兼容，无独立设计。 |
| [B_20261102_1104_cron-stable-model-selection](bugfix/jiuwenswarm/channels/web/B_20261102_1104_cron-stable-model-selection.md) | B | 定时任务模型选择丢失稳定 ID 与执行失败报错不可见修复 | kdgmpw | 无独立 D：稳定选择契约（ModelPicker selection/onSelectionChange、CronJob.model_selection、 chat.error 去重窗口）均为既有实现，本次是 cron 抽屉这一旧契约调用方的迁移补接与 去重键缺维修复，无独立设计。 |
| [B_20261103_1112_raw-file-range-seek](bugfix/jiuwenswarm/channels/web/B_20261103_1112_raw-file-range-seek.md) | B | /file-api/raw-file 不支持 Range 请求导致 design 模式视频预览进度条不可快进 | openjiuwen_ai | 无独立 D：根因与修法均为标准 HTTP 单区间 Range 语义（对齐 gateway 既有 serve_file_chunks 实现），无独立设计。 |
| [B_20261103_1451_hub-default-url-consistency](bugfix/jiuwenswarm/channels/web/B_20261103_1451_hub-default-url-consistency.md) | B | Swarm Skills Hub 默认地址前后端/文档不一致导致回退域名不可达 | openjiuwen_ai | 无独立 D：纯默认值与文档文案对齐修复，无独立设计；后端默认值（hub_client.DEFAULT_HUB_BASE_URL）与 README 已是正确口径。 |
| [B_20261117_1019_skill-upload-temp-leak](bugfix/jiuwenswarm/server/runtime/skill/B_20261117_1019_skill-upload-temp-leak.md) | B | 技能导入的两阶段上传临时目录永久残留 | mengliang0116 | 无独立 D：两阶段上传缺少文件生命周期归属，属实现缺陷的小范围修复，不引入新的架构设计；接口与生命周期契约记录在本文。 |
| [B_20261124_1943_personal-context-failure-detail](bugfix/jiuwenswarm/server/B_20261124_1943_personal-context-failure-detail.md) | B | 个人知识空间采集失败只显示「采集失败」，无法定位失败阶段与失败文件 | openjiuwen_ai | 无独立 D：只修采集失败诊断信息的透出与展示，不改变采集调度、存储契约和授权流程；无独立设计。 |
| [B_20261126_2042_skill-panel-race-family](bugfix/jiuwenswarm/channels/web/B_20261126_2042_skill-panel-race-family.md) | B | 技能面板过期回写与专家编辑入口断链修复 | gunner_beat | 无独立 D：对技能/专家面板既有交互契约的局部修复（请求-回写时序与 props 传递），无跨模块契约变化，无独立设计。 |
| [B_20261126_2214_skill-search-race-family](bugfix/jiuwenswarm/channels/web/B_20261126_2214_skill-search-race-family.md) | B | 在线技能搜索竞态与预览反馈定时器修复 | gunner_beat | 无独立 D：对搜索/预览既有交互契约的局部修复（晚到响应丢弃与定时器互斥），无跨模块契约变化，无独立设计。 |
| [B_20261126_2347_proxy-download-partial-response](bugfix/jiuwenswarm/channels/web/B_20261126_2347_proxy-download-partial-response.md) | B | 代理下载残响应粘包与 AgentOS 下载整包缓存修复 | gunner_beat | 无独立 D：对 /file-api 代理既有行为的局部修复（响应头写出后的失败处理与响应体转发方式），无跨模块契约变化，无独立设计。 |
| [B_20261201_1720_pane-borrows-desktop-login](bugfix/jiuwenswarm/channels/web/B_20261201_1720_pane-borrows-desktop-login.md) | B | Office 侧边栏连接不带登录身份，登录送的免费模型不可选 | zhiwen | 无独立 D：网关按握手读取登录身份的既有约定不变；桌面本地服务在转发侧边栏握手时补上桌面窗口的登录。无独立设计文档，取舍记录在本文。 |
| [B_20261201_1756_startup-spinner-reduced-motion](bugfix/jiuwenswarm/channels/web/B_20261201_1756_startup-spinner-reduced-motion.md) | B | 关闭 Windows 动画效果后启动加载圆圈停转 | Song Haoran | 无独立 D：沿用现有启动流程，修复首屏交接时的加载反馈。 |
| [B_20261201_2140_agent-id-quota-policy-match](bugfix/jiuwenswarm/enterprise/B_20261201_2140_agent-id-quota-policy-match.md) | B | 企业版 agent_id 配额策略匹配失效（issue #7427 / PR #11164） | DaiYuxin511 | 无独立 D：本次修复企业版 agent_id 维度的配额策略匹配（issue #7427），针对 PR #11164。根因包含 e2a 锁定版本缺 agent_id 允许名、DB match_expr JSON 字符串形式被 e2a 拒绝、agent_id 传递链路缺失与 agent_identity 优先选择；属于既有行为小范围修复，未另建设计文档。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261202_1118_system-plugin-version-confirm-contrast](bugfix/jiuwenswarm/channels/web/B_20261202_1118_system-plugin-version-confirm-contrast.md) | B | 系统插件版本切换确认框在壁纸上难以辨认 | Song Haoran | 无独立 D：确认框沿用主题卡片色，只调整面板底色的透明度。 |
| [B_20261202_1458_plugin-settings-menu-cache](bugfix/jiuwenswarm/channels/web/B_20261202_1458_plugin-settings-menu-cache.md) | B | 返回设置时插件菜单延迟出现 | Song Haoran | 无独立 D：沿用 S_18 设置目录契约，调整宿主前端持有目录的生命周期。 |
| [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| [B_20261207_1815_file-project-rail-boundaries](bugfix/jiuwenswarm/B_20261207_1815_file-project-rail-boundaries.md) | B | URL 导入、项目授权根与 Rail 扩展执行边界修复 | wudawei | 无独立 D：本次依据外部 POC F-002、F-003、F-006、F-015、F-016 对现有文件与扩展入口作安全修复，无独立设计文档。 |
| [B_20261208_1105_mcp-unbind-confirm-wording](bugfix/jiuwenswarm/channels/web/B_20261208_1105_mcp-unbind-confirm-wording.md) | B | 自定义连接器解绑确认弹窗飞行中翻成卸载文案修复 | yuhaiquan | 无独立 D：沿用 2026-08-19 按钮矩阵既定语义（解绑=disconnect 可重连、断联态卸载=delete_custom 不可逆），仅修弹窗语义来源，无独立 D。 |
| [B_20261208_2038_user-backend-proxy-link-binding](bugfix/jiuwenswarm/B_20261208_2038_user-backend-proxy-link-binding.md) | B | 企业版 user-backend 合入原样转发后转发请求报 NameError | yechenzhen | 无独立 D：两个已合入的改动在同一个函数上的合并缺陷，没有独立设计；原样转发的设计见 F_20261205_1817_user-backend-passthrough。 |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |

<a id="module-jiuwenswarm-channels-web-frontend"></a>

## jiuwenswarm/channels/web/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [SDD-0026](designs/proposals/SDD-0026-trajectory-observability-web-ui/design.md) | D | 轨迹观测前端：单 Agent、Subagent 与 Team 多 Agent 轨迹 UI | @alan_cheng | — |
| [F_20261029_1757_mcp-app-agent-stack-refresh](features/F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| [F_20261103_1106_app-market-containers-and-editing](features/app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261117_1730_diff-files-tool](features/F_20261117_1730_diff-files-tool.md) | F | 新增跨平台文件与文本结构化差异对比工具 (diff_files) | zhuxiangju | 无独立 D：新增基于标准库 difflib 的跨平台文件与文本差异比对工具 diff_files，无独立前置设计文档。 |
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261119_1039_app-hub](features/F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261121_0906_swarmchat-auto-reply](features/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261126_1110_presentation-team-companion](features/F_20261126_1110_presentation-team-companion.md) | F | 应用形态支持 Team 会话与成员窗口 | zhanglongmin | 无独立 D：为应用形态增加 Team 会话创建、成员子窗口与队长公开回复；在既有 in-app overlay 双源架构上设计 Host/Frame 管线与成员子窗口协议，无独立设计。 |
| [F_20261129_2306_host-plugin-panel-auto-open](features/F_20261129_2306_host-plugin-panel-auto-open.md) | F | 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起 | kusanagima | 无独立 D：对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。 |
| [F_20261201_1200_todo-write-consumer-migration](features/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261202_1429_private-web-reasoning-and-tool-activity](features/F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261203_1441_federation-session-expiry](features/F_20261203_1441_federation-session-expiry.md) | F | 企业用户登录授权到期与静默续期 | u010240195 | 无独立 D：需求方直接确认了续期默认值、退出条件和登录页提示的交互。 |
| [F_20261204_1022_session-hitt-toggle](features/F_20261204_1022_session-hitt-toggle.md) | F | 会话级人类成员（HITT）开关 | alan_cheng | 无独立 D：照搬会话级调度模式 / 启动即建队开关的既有链路，只多一个布尔字段，无独立设计文档。 |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [F_20261205_1755_session-leader-harness](features/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [F_20261207_0143_external-cli-history-and-hint-fixes](features/F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| [B_20261030_1250_org-snapshot-removes-mirrored-workers](bugfix/jiuwenswarm/channels/web/frontend/B_20261030_1250_org-snapshot-removes-mirrored-workers.md) | B | 组织 UI 快照投影整表覆盖导致镜像 workflow worker 从成员面板消失 | xiajing | 无独立 D：对既有"快照完整替换"契约（跨 Team 切换不串数据）的成员级例外修复，属 F_20261027_1026 特性线的验证期 bugfix，无独立设计文档。 |
| [B_20261103_1112_raw-file-range-seek](bugfix/jiuwenswarm/channels/web/B_20261103_1112_raw-file-range-seek.md) | B | /file-api/raw-file 不支持 Range 请求导致 design 模式视频预览进度条不可快进 | openjiuwen_ai | 无独立 D：根因与修法均为标准 HTTP 单区间 Range 语义（对齐 gateway 既有 serve_file_chunks 实现），无独立设计。 |
| [B_20261105_0941_app-stop-graceful-and-page-close](bugfix/jiuwenswarm/extensions/app_market/app-stop-graceful-and-page-close.md) | B | 应用市场停止强杀跳过应用清理与页面关闭无感知 | kdgmpw | 无独立 D：修复依据既有契约（app-builder SKILL.md 的"应用负责优雅退出和会话清理、市场只终止进程"与扩展 README 的运行描述），无独立 D；新增契约已固化为 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md。 |
| [B_20261105_1500_start-completion-steals-view](bugfix/jiuwenswarm/extensions/app_market/start-completion-steals-view.md) | B | 应用启动完成抢走用户后来切换的页面 | kdgmpw | 无独立 D：依据 S_01_app-market-browser-containers 与 S_02_app-market-stop-and-page-lifecycle 的“按稳定 app_id 复用页面、失败/停止不误关其他页面”契约；本次修复补充用户意图排序，无独立 D。 |
| [B_20261107_1505_6226-forwarding-replay](bugfix/jiuwenswarm/server/supervisor/B_20261107_1505_6226-forwarding-replay.md) | B | 历史回放触发转发队列溢出及前端计时不收尾 | kdgmpw | 无独立 D：对现有有界转发及前端终态处理的小范围修复，无独立设计。 |
| [B_20261112_1405_stop-btn-stuck-after-skip](bugfix/jiuwenswarm/B_20261112_1405_stop-btn-stuck-after-skip.md) | B | 集群模式跳过后停止按钮永久卡死：interrupt 收尾窗口护栏 | xiajing | 无独立 D：依据现场日志与轨迹定位，无独立设计文档；修复范围限定前端状态机护栏，并补后端判据不变量测试。 |
| [B_20261113_1416_cron-drawer-double-submit](bugfix/jiuwenswarm/channels/web/frontend/B_20261113_1416_cron-drawer-double-submit.md) | B | 定时任务抽屉确认按钮无提交中防护，慢响应窗口内双击创建重复任务 | gunner_beat | 无独立 D：交互层缺陷修复，复用同仓库 HeartbeatPanel 既有 submitting 机制，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261116_1652_cli-auth-effect-loop](bugfix/jiuwenswarm/channels/web/B_20261116_1652_cli-auth-effect-loop.md) | B | CLI MCP 授权因父级重渲染重复开窗和请求 | TwZhang | 无独立 D：用户明确授权修复现有 CLI 授权生命周期缺陷，无独立设计。 |
| [B_20261116_1701_my-plugin-installed-only](bugfix/jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261117_1522_team-plan-toggle-lock](bugfix/jiuwenswarm/B_20261117_1522_team-plan-toggle-lock.md) | B | 集群会话计划模式开关是假开关：建队后冻结并让位动态工作流 | chenchunzhou | 无独立 D：由 issue 6361 现象逆向定位，无独立设计文档；方案与取舍记录在 OpenSpec 变更 issue-6361-team-plan-toggle-lock 的 proposal/design/specs，修复范围限定 Web 前端开关闸门与提示文案。 |
| [B_20261117_2001_deferred-memory-failure](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261117_2001_deferred-memory-failure.md) | B | 延迟调用记忆工具时传播失败状态 | ToNy_St4rk | 无独立 D：修复 Issue 6151 和 7320 中已有工具结果契约的状态传播，无独立设计。 |
| [B_20261118_0611_session-mode-switch-retry-and-draft](bugfix/jiuwenswarm/channels/web/B_20261118_0611_session-mode-switch-retry-and-draft.md) | B | Web 会话内模式切换：重试遇忙核对模式，失败不清空已选技能 | Yanqing-Shi | 无独立 D：共享会话检视（2026-11-17）的两个 P2 问题；实现见 F_20261116_1710_web-session-mode-switch，无独立 D。 |
| [B_20261118_1055_worker-close-after-final-error](bugfix/jiuwenswarm/channels/web/frontend/B_20261118_1055_worker-close-after-final-error.md) | B | 任务正常收尾后 worker 关闭被渲染为对话错误 | openjiuwen_ai | 无独立 D：只在 Web 前端区分「本轮已收尾」与「处理中失败」，不改 supervisor/gateway 的错误码与生命周期协议；无独立设计。 |
| [B_20261118_1527_session-delete-plan-runtime](bugfix/jiuwenswarm/channels/web/frontend/B_20261118_1527_session-delete-plan-runtime.md) | B | 侧边栏删除会话漏清 planStore runtime，Plan 模式状态在内存永久残留 | gunner_beat | 无独立 D：会话生命周期清理的一致性补齐，复用 usePlanStore 既有 removeRuntime，无独立设计文档。缺陷检视清单 |
| [B_20261119_1039_video-memory-submit-pending](bugfix/jiuwenswarm/channels/web/frontend/B_20261119_1039_video-memory-submit-pending.md) | B | 视频记忆任务 pending 导致提交工具持续执行中 | ToNy_St4rk | 无独立 D：现有工具结果状态的局部修复，无独立设计。 |
| [B_20261119_1150_chat-terminal-reasoning-close](bugfix/jiuwenswarm/channels/web/frontend/B_20261119_1150_chat-terminal-reasoning-close.md) | B | 消息出错后思考段不收口，「思考中…」永久转圈直到下次发消息 | gunner_beat | 无独立 D：交互层缺陷修复，复用同文件 chat.processing_status(false) 分支已有的「终态兜底收口」口径（幂等空操作），无独立设计文档。 |
| [B_20261121_1529_skill-install-toast-display-name-width](bugfix/jiuwenswarm/channels/web/frontend/B_20261121_1529_skill-install-toast-display-name-width.md) | B | 技能安装成功提示显示英文 slug 与提示条固定过宽修复 | yuhaiquan | 无独立 D：由 issue |
| [B_20261125_0115_cron-pin-sidebar-blackhole](bugfix/jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |
| [B_20261125_1146_design-shared-path-regressions](bugfix/jiuwenswarm/channels/web/B_20261125_1146_design-shared-path-regressions.md) | B | Design 公共路径历史回归防护 | Huang, Zeyu | 无独立 D：依据历史 issue 和当前公共路径契约补回归测试，无独立设计方案；不重构产品代码。 |
| [B_20261125_1157_chat-session-viewport-restore](bugfix/jiuwenswarm/channels/web/frontend/B_20261125_1157_chat-session-viewport-restore.md) | B | 跨主导航返回会话时恢复阅读位置 | taozhenyu | 无独立 D：局部体验缺陷修复，沿用现有虚拟时间线和会话滚动恢复契约，无独立设计文档。 |
| [B_20261126_1221_team-file-card-duplicate](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_1221_team-file-card-duplicate.md) | B | 团队模式 chat.file 二次投递使文件卡片重复渲染为两张 | chen hui | 无独立 D：事件时序契约缺陷修复，无独立 D；依据前端 team-leader 消息按 teamStream.requestId 关联的既有契约与各事件处理器的去重守卫约定。 |
| [B_20261126_1420_channel-settings-failure-feedback](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_1420_channel-settings-failure-feedback.md) | B | 渠道设置页保存/加载失败反馈缺失——保存失败零提示、单渠道加载失败整列表永久骨架 | gunner_beat | 无独立 D：交互反馈层缺陷修复，复用 FormDialog 既有 status 插槽与骨架/横幅/toast 三层反馈位，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261126_1628_upload-doc-block-auto-title](bugfix/jiuwenswarm/B_20261126_1628_upload-doc-block-auto-title.md) | B | 会话自动标题被【上传文档】协议块污染 | whds5279 | 无独立 D：修复既有标题生成与上传协议块注入的跨层契约冲突，不引入新方案。 |
| [B_20261126_1750_source-skill-display-name-ledger](bugfix/jiuwenswarm/server/runtime/skill/B_20261126_1750_source-skill-display-name-ledger.md) | B | 企业源技能广场改名后账本 display_name 冻结及前后端展示优先级不一致 | meizi6 | 无独立 D：线上缺陷（Issue |
| [B_20261126_1940_enterprise-agent-switch-route](bugfix/jiuwenswarm/channels/web/B_20261126_1940_enterprise-agent-switch-route.md) | B | Open a new conversation after an enterprise Agent switch | linda | 无独立 D：Minimal fix explicitly approved in the task; no separate design document. |
| [B_20261126_2000_agent-mgmt-confirm-dialog-i18n](bugfix/jiuwenswarm/channels/web/frontend/B_20261126_2000_agent-mgmt-confirm-dialog-i18n.md) | B | 专家团卸载与专家删除确认框原生 window.confirm 按钮文案无法随应用 i18n 切换 | whds5279 | 无独立 D：交互层缺陷修复，复用既有 ConfirmDialog 组件与 agentManagement.confirm / common.cancel\|confirm\|loading 文案契约，无独立设计文档。社区 issue 与修复 PR 为事实源：GitCode issue |
| [B_20261126_2208_application-menu-slot-flicker](bugfix/jiuwenswarm/extensions_v2/B_20261126_2208_application-menu-slot-flicker.md) | B | 左侧导航栏 application.menu 槽位切换会话时入口闪烁 | kusanagima | 无独立 D：依据 GitCode issue |
| [B_20261127_1143_chat-reply-loss](bugfix/jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1515_restore-chat-error-indicator](bugfix/jiuwenswarm/channels/web/frontend/B_20261127_1515_restore-chat-error-indicator.md) | B | 恢复失败轮次的会话侧栏错误标记 | lizhiyuan | 无独立 D：复用现有 chat.error 事件和侧栏失败状态，修复历史恢复遗漏。 |
| [B_20261127_1547_webui-slot-capacity](bugfix/extensions/B_20261127_1547_webui-slot-capacity.md) | B | WebUI 槽位容量与投递回滚修复 | kusanagima | 无独立 D：基于现有 WebUI 槽位和投递契约的缺陷修复，无独立设计文档。 |
| [B_20261128_0922_external-cli-switch-save-loading](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_0922_external-cli-switch-save-loading.md) | B | 三方 CLI agent 开关保存往返期间仅置灰无处理中反馈，被读成状态延迟 | yuhaiquan | 无独立 D：由 GitCode issue |
| [B_20261128_0955_local-app-delete-safeguards](bugfix/jiuwenswarm/extensions/app_market/B_20261128_0955_local-app-delete-safeguards.md) | B | 本地应用删除确认、目录保护与清理反馈 | kdgmpw | 无独立 D：在允许删除本地应用目录之后收紧同一删除路径的确认与保护条件，沿用 S_03 契约，无独立设计。 |
| [B_20261128_1027_skill-graph-disabled-state](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_1027_skill-graph-disabled-state.md) | B | 技能图谱开关关闭时的页面误报 | lin-xiaoyu | 无独立 D：按现有编排开关和技能检索状态契约修复 Web 消费方。 |
| [B_20261128_1406_system-plugin-zip-confirmation](bugfix/jiuwenswarm/extensions_v2/B_20261128_1406_system-plugin-zip-confirmation.md) | B | 上传系统插件 ZIP 时缺少多插件开启提醒 | lizhiyuan | 无独立 D：沿用插件广场已有的启用状态判断与确认弹窗，在上传入口补齐同一交互。 |
| [B_20261128_1430_webui-filetree-stale-receipt](bugfix/extensions/B_20261128_1430_webui-filetree-stale-receipt.md) | B | WebUI FileTree 帧先于回执到达导致 stale 误报与状态机加固 | kusanagima | 无独立 D：基于现有 WebUI 组件交互与渲染帧契约的缺陷修复，无独立设计文档。 |
| [B_20261128_1659_team-sidebar-spin-idle-sync](bugfix/jiuwenswarm/channels/web/frontend/B_20261128_1659_team-sidebar-spin-idle-sync.md) | B | 专家团结束后侧栏空转——metadata idle 强制灭本地处理中灯 | zhangxiangyu52 | 无独立 D：事件丢帧 / 守卫过严导致的运行态校正缺口修复，无独立 D；依据既有 session.get_metadata 运行态校正与 chat.processing_status 终态契约。 |
| [B_20261130_0936_free-model-campaign-error-display](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_0936_free-model-campaign-error-display.md) | B | 免费模型配置获取失败被误报为“活动已结束”——四态横幅与错误分类修复 | weixin_44262710 | 无独立 D：前端展示层缺陷修复，复用现有免费模型横幅、authStore 与模型选择器；无独立设计文档。社区 issue |
| [B_20261130_1225_team-worker-interruption](bugfix/jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](bugfix/jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261130_1450_design-paused-follow-up](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1450_design-paused-follow-up.md) | B | Design 暂停后追加消息，完成后画布仍只读 | Huang, Zeyu | 无独立 D：修复已有 Design 回合与画布编辑锁的状态衔接。 |
| [B_20261130_1519_app-publish-version-authority](bugfix/jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261130_2154_goal-stream-terminal-busy](bugfix/jiuwenswarm/B_20261130_2154_goal-stream-terminal-busy.md) | B | Web 单 Agent Goal 已完成但输入区仍显示执行中 | lizhiyuan | 无独立 D：本次为既有 Web Goal 流状态机的竞态修复，沿用 goal.updated、chat.processing_status、request_id 与 metadata settle barrier 的现有契约，无独立设计文档。 |
| [B_20261201_1009_approval-resume-session-input](bugfix/jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |
| [B_20261201_1423_launcher-composer-overlap](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1423_launcher-composer-overlap.md) | B | 应用形态悬浮启动器遮挡会话输入框的发送按钮与模型选择器 | weixin_44262710 | 无独立 D：复用悬浮启动器既有的视口约束与拖动持久化契约，新增基于控件自标记的角位避让，不改拖动位置语义。 |
| [B_20261201_1918_iframe-bridge-session-isolation](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1918_iframe-bridge-session-isolation.md) | B | 插件桥接来源校验及轨迹选择会话隔离修复 | wangcan103 | 无独立 D：根据用户确认的四条检视意见修复现有宿主集成，无独立设计文档。 |
| [B_20261201_2140_agent-id-quota-policy-match](bugfix/jiuwenswarm/enterprise/B_20261201_2140_agent-id-quota-policy-match.md) | B | 企业版 agent_id 配额策略匹配失效（issue #7427 / PR #11164） | DaiYuxin511 | 无独立 D：本次修复企业版 agent_id 维度的配额策略匹配（issue #7427），针对 PR #11164。根因包含 e2a 锁定版本缺 agent_id 允许名、DB match_expr JSON 字符串形式被 e2a 拒绝、agent_id 传递链路缺失与 agent_identity 优先选择；属于既有行为小范围修复，未另建设计文档。 |
| [B_20261202_1139_composer-model-name-overflow](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1139_composer-model-name-overflow.md) | B | 过长模型名称撑破输入框操作行并挤压发送按钮 | weixin_44262710 | 无独立 D：纯前端弹性布局缺陷修复，约束模型选择器宽度并固定图标按钮尺寸，不新增组件或状态。 |
| [B_20261202_1208_todo-progress-stuck](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1208_todo-progress-stuck.md) | B | 对话结束后右侧「最近任务」进度条永久旋转：todo 终态无收敛写入点 | ZHANgPP_ | 无独立 D：依据会话轨迹（history.jsonl）、gateway 日志与前端源码定位；修复范围限定前端 todo 终态收敛与渲染门控。 |
| [B_20261202_1530_session-error-lifecycle](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1530_session-error-lifecycle.md) | B | 会话条目红叹号在任务成功收尾后不消失——会话级错误的四处收尾清理修复 | gunner_beat | 无独立 D：前端展示层缺陷修复，复用现有 setSessionError / sidebar indicator 数据链；无独立设计文档。 |
| [B_20261202_1702_macos-git-availability](bugfix/jiuwenswarm/server/runtime/session/B_20261202_1702_macos-git-availability.md) | B | 修复 macOS 项目 Git 不可用时的分支名误报 | kdgmpw | 无独立 D：修复现有项目 Git 接口的错误归类，沿用项目与会话管理文档定义的 Git 状态。 |
| [B_20261202_1811_team-turn-end-history-replay-timeline](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1811_team-turn-end-history-replay-timeline.md) | B | 集群轮末历史回放抹掉实时 team 成员消息时间线 | weixin_44262710 | 无独立 D：前端历史回放合并策略修复，复用现有 team 消息形态与 history 恢复路径，无独立设计文档。 |
| [B_20261203_0854_team-reply-history](bugfix/jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](bugfix/jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261203_1615_team-round-status-owner](bugfix/jiuwenswarm/channels/web/frontend/B_20261203_1615_team-round-status-owner.md) | B | Team 终态恢复与下一轮状态归属修复 | 刘瑜 | 无独立 D：修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。 |
| [B_20261208_0917_design-landing-model-validation-draft](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_0917_design-landing-model-validation-draft.md) | B | 设计欢迎页在模型校验期间丢失编辑 | xiaoxd16 | 无独立 D：修复沿用设计欢迎页首条提示一次提交的既有交互约定。 |
| [B_20261208_1109_skill-card-export-entry](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1109_skill-card-export-entry.md) | B | 「我的技能」卡片缺少导出入口（仅详情页可导出） | zhuxiangju | 无独立 D：常规前端缺陷修复，复用既有统一资产导出（assets.export）与详情页菜单约定，无独立 D 文档。 |
| [B_20261210_0905_spreadsheet-scatter-x-axis](bugfix/jiuwenswarm/channels/web/frontend/B_20261210_0905_spreadsheet-scatter-x-axis.md) | B | 工作簿预览把散点图的 X 值画成等距分类 | xiaoxd16 | 无独立 D：沿用工作簿预览对已有散点图的支持，按文件记录的坐标和绘图样式还原数据。 |
| [S_01_app-agent-interaction](specs/mcpApps/S_01_app-agent-interaction.md) | S | MCP App 到 Agent 交互规约 | LI Jinyang | — |
| [S_01_iframe-message-bridge](specs/jiuwenswarm/channels/web/frontend/webui/S_01_iframe-message-bridge.md) | S | 插件 Iframe 消息桥与轨迹选区归属规约 | wangcan103 | — |
| [S_01_plugin-marketplace](specs/jiuwenswarm/server/runtime/S_01_plugin-marketplace.md) | S | 插件市场列表归属与操作契约 | lizhiyuan | — |
| [S_02_app-market-stop-and-page-lifecycle](specs/jiuwenswarm/extensions/app_market/app-market-lifecycle.md) | S | 应用停止协议与页面联动 | kdgmpw | — |
| [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |
| [S_02_skill-batch-uninstall](specs/jiuwenswarm/server/runtime/skill/S_02_skill-batch-uninstall.md) | S | 技能批量卸载规约 | william9200000 | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |
| [S_03_app-hub-distribution](specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) | S | Hub 应用分发与本地安装契约 | kdgmpw | — |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |
| [S_03_skill-list-page](specs/jiuwenswarm/server/runtime/skill/S_03_skill-list-page.md) | S | 技能列表分页查询规约 | william9200000 | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-applicationPlugins"></a>

## jiuwenswarm/channels/web/frontend/src/applicationPlugins

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1130_duplex-error-coverage](features/F_20261204_1130_duplex-error-coverage.md) | F | 补齐全双工错误展示入口与诊断详情 | yzdnh123 | 无独立 D：根据本次会话确认的分域状态诊断、普通用户原因说明和默认展开技术详情要求完善。 |
| [S_01_failure_states](specs/jiuwenswarm/video_duplex/S_01_failure_states.md) | S | 全双工状态与结构化错误契约 | yzdnh123 | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-components"></a>

## jiuwenswarm/channels/web/frontend/src/components

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](bugfix/jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |
| [B_20261130_1120_agent-uninstall-confirm](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1120_agent-uninstall-confirm.md) | B | 专家详情页卸载缺二次确认 | gunner_beat | 无独立 D：对既有确认弹窗契约的局部补齐（卸载入口对齐既有确认模式），无跨模块契约变化，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AgentManagementPanel-index-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-AppMarketPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |
| [S_01_app-market-browser-containers](specs/jiuwenswarm/channels/desktop/app-market-browser-containers.md) | S | 应用市场分端展示契约 | default | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ArtifactsPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0806_xlsx-preview-timezone](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_0806_xlsx-preview-timezone.md) | B | XLSX 产物预览保留工作簿中的日期时间 | taozhenyu | 无独立 D：XLSX 预览中日期序列的局部格式化修复，沿用现有预览入口和工作簿格式。 |
| [B_20261213_0921_json-preview-number-literals](bugfix/jiuwenswarm/channels/web/frontend/B_20261213_0921_json-preview-number-literals.md) | B | 成果和文件预览保留 JSON 中的原始数字 | xiaoxd16 | 无独立 D：沿用已有 JSON 缩进、JSON Lines 数组预览和复制行为，保留源文件中的数字。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ChatPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/ChatPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1120_rea-assigned-issue-closure](bugfix/jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261201_1627_skill-description-scalar-coercion](bugfix/jiuwenswarm/server/B_20261201_1627_skill-description-scalar-coercion.md) | B | 技能 description 为 YAML 对象时前端渲染崩溃 | gunner_beat | 无独立 D：对 SKILL.md frontmatter 解析契约的坏数据防御补齐，无跨模块契约变化，无独立设计。 |
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ConnectorMarket"></a>

## jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](bugfix/jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |
| [B_20261130_1129_plugin-uninstall-confirm-busy](bugfix/jiuwenswarm/channels/web/frontend/B_20261130_1129_plugin-uninstall-confirm-busy.md) | B | 插件卸载确认弹窗飞行中可重复提交 | gunner_beat | 无独立 D：对既有确认弹窗契约的局部补齐（busy 透传对齐 MCP 详情页同款），无跨模块契约变化，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-DesktopBrowserPane"></a>

## jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |
| [B_20261208_1357_browser-member-busy](bugfix/jiuwenswarm/channels/desktop/B_20261208_1357_browser-member-busy.md) | B | 集群浏览器任务结束后成员页签持续忙碌 | ShowHsiang | 无独立 D：用户确认 issue 14233 现场分析后要求同步分支并修复，沿用现有生命周期及面板状态契约，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-InteractionSlot"></a>

## jiuwenswarm/channels/web/frontend/src/components/InteractionSlot

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-PersonalContext-AddContentDrawer-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-SkillGraphPanel-index-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/index.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |
<a id="module-jiuwenswarm-channels-web-frontend-src-components-CronPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/CronPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1753_cron-expression-tab-draft](bugfix/jiuwenswarm/channels/web/frontend/B_20261201_1753_cron-expression-tab-draft.md) | B | 定时任务切换执行计划标签时恢复手写 Cron 表达式 | taozhenyu | 无独立 D：补齐执行计划编辑器的标签页草稿行为，沿用已有表单和调度协议。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-SkillPanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/SkillPanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261121_1529_skill-install-toast-display-name-width](bugfix/jiuwenswarm/channels/web/frontend/B_20261121_1529_skill-install-toast-display-name-width.md) | B | 技能安装成功提示显示英文 slug 与提示条固定过宽修复 | yuhaiquan | 无独立 D：由 issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-UpdatePanel"></a>

## jiuwenswarm/channels/web/frontend/src/components/UpdatePanel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowGraphView-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowGraphView.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-teamArea-SwarmflowTreeView-tsx"></a>

## jiuwenswarm/channels/web/frontend/src/components/teamArea/SwarmflowTreeView.tsx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_1104_panel-misc-batch6](bugfix/jiuwenswarm/channels/web/frontend/B_20261208_1104_panel-misc-batch6.md) | B | 批6 面板杂项四缺陷（日期 RangeError、图视图懒拉正文、页签丢草稿、rAF 空转） | gunner_heart | 无独立 D：按既定缺陷修复队列（第二轮盲区检视批6）执行，无新增设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-components-ui-EntityHeader"></a>

## jiuwenswarm/channels/web/frontend/src/components/ui/EntityHeader

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261120_1024_entity-header-tag-overflow](bugfix/jiuwenswarm/channels/web/frontend/B_20261120_1024_entity-header-tag-overflow.md) | B | 实体头部标签溢出处理 | 待确认 | 无独立 D：按用户确认的 jiuwenclaw 修复方案迁入同源缺陷修复，无独立设计文档。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-designer-components"></a>

## jiuwenswarm/channels/web/frontend/src/features/designer/components

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-groupChat"></a>

## jiuwenswarm/channels/web/frontend/src/features/groupChat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1055_file-size-unit-rounding](bugfix/jiuwenswarm/channels/web/B_20261126_1055_file-size-unit-rounding.md) | B | 文件大小在单位边界显示为 1024K/1024M | openjiuwen_ai | 无独立 D：前端展示层单位进位缺陷，无独立设计方案，按 Issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-reaSetup"></a>

## jiuwenswarm/channels/web/frontend/src/features/reaSetup

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261127_1021_rea-offline-cancel-recovery](bugfix/jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1120_rea-assigned-issue-closure](bugfix/jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-rsi"></a>

## jiuwenswarm/channels/web/frontend/src/features/rsi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261114_1302_terminal-metrics-and-model-errors](bugfix/jiuwenswarm/agents/harness/common/rsi/B_20261114_1302_terminal-metrics-and-model-errors.md) | B | RSI 终态统计、侧栏运行态和论文模型错误修复 | l_x_d | 无独立 D：按用户确认修复现有行为及 Issue 6558、6539、6532，无独立设计。 |
| [S_01_observation-projection](specs/jiuwenswarm/agents/harness/common/rsi/S_01_observation-projection.md) | S | RSI 进度、报告与前端终态投影 | l_x_d | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-sessionAssets"></a>

## jiuwenswarm/channels/web/frontend/src/features/sessionAssets

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1036_asset-mention-email-boundary](bugfix/jiuwenswarm/channels/web/B_20261126_1036_asset-mention-email-boundary.md) | B | 素材 @ 引用在邮箱地址中误匹配 | openjiuwen_ai | 无独立 D：前端文本解析边界缺陷，无独立设计方案，按 Issue |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | D | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | chickeyton | — |
| [F_20261110_2026_affinity-settings](features/F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261202_2305_vllm-omni-duplex-protocol](features/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) |
| [B_20261112_1716_affinity-status-read](bugfix/jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| [S_01_affinity-settings](specs/jiuwenswarm/common/kv_cache_affinity_config/S_01_affinity-settings.md) | S | 算力亲和设置与模型能力契约 | MengHan18 | — |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-settings-modules-models"></a>

## jiuwenswarm/channels/web/frontend/src/features/settings/modules/models

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261116_1636_custom-model-reasoning-policy](bugfix/jiuwenswarm/channels/web/frontend/B_20261116_1636_custom-model-reasoning-policy.md) | B | 自定义模型误展示推理配置修复 | lizhiyuan | 无独立 D：用户已确认的既有设置页能力边界收敛；不新增模型发现或跨仓接口，属于局部回归修复。 |
| [B_20261117_1727_model-output-token-limit](bugfix/jiuwenswarm/channels/web/frontend/B_20261117_1727_model-output-token-limit.md) | B | 模型单次最大输出配置修复 | lizhiyuan | 无独立 D：用户在本轮会话确认的模型设置范围调整，未形成独立设计文档。 |
| [B_20261201_1510_free-model-quota-label](bugfix/jiuwenswarm/channels/web/B_20261201_1510_free-model-quota-label.md) | B | 免费模型额度标签写明为剩余额度 | weixin_44262710 | 无独立 D：仅修正现有免费模型卡片的额度文案歧义，不涉及新契约，无独立设计。 |
| [B_20261201_1617_free-model-quota-refresh-text](bugfix/jiuwenswarm/B_20261201_1617_free-model-quota-refresh-text.md) | B | 免费模型卡片写死“每周一8点刷新”，与后端每日刷新策略不符 | weixin_44262710 | 无独立 D：恢复已约定的“按额度接口 reset_period/reset_at 展示刷新节奏”契约，仅改前端展示，不调整后端额度策略。 |
| [B_20261207_1055_models-group-default-feedback](bugfix/jiuwenswarm/channels/web/frontend/B_20261207_1055_models-group-default-feedback.md) | B | 模型组设为默认保存失败静默吞与保存后目录刷新竞态 | gunner_beat | 无独立 D：对既有模型设置保存链路的局部缺陷修复（失败反馈就近可见 + 刷新守卫对齐 loadModels 既有模式），无跨模块契约变化，无独立设计。 |
| [B_20261209_1758_realtime-config-validation](bugfix/jiuwenswarm/channels/web/frontend/B_20261209_1758_realtime-config-validation.md) | B | 实时全双工配置在保存前显示重名和必填校验 | yzdnh123 | 无独立 D：按用户要求沿用配置界面的 Form 字段错误，不另建报错系统。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-trajectory"></a>

## jiuwenswarm/channels/web/frontend/src/features/trajectory

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261112_1120_goal-assessment-view](features/F_20261112_1120_goal-assessment-view.md) | F | Goal 评估轨迹独立展示与回放隔离 | alan_cheng | agent-core:D-20261112-1120-goal-assessment-isolation（非本仓或待定位） |
| [S_01_goal-assessment-trajectory](specs/jiuwenswarm/observability/S_01_goal-assessment-trajectory.md) | S | Goal 评估轨迹的宿主投影契约 | alan_cheng | — |

<a id="module-jiuwenswarm-channels-web-frontend-src-features-workspace"></a>

## jiuwenswarm/channels/web/frontend/src/features/workspace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1126_file-size-unit-carry-residual](bugfix/jiuwenswarm/channels/web/frontend/B_20261202_1126_file-size-unit-carry-residual.md) | B | 文件大小单位进位残留：7 处 formatBytes 仍显示 1024KB/1024MB | CharlesWang2030 | 无独立 D：前端展示层单位进位缺陷的收尾补丁，沿用既有 B_20261126_1055_file-size-unit-rounding 的修复约定，无独立设计。 |

<a id="module-jiuwenswarm-channels-web-frontend-src-i18n-locales"></a>

## jiuwenswarm/channels/web/frontend/src/i18n/locales

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1510_free-model-quota-label](bugfix/jiuwenswarm/channels/web/B_20261201_1510_free-model-quota-label.md) | B | 免费模型额度标签写明为剩余额度 | weixin_44262710 | 无独立 D：仅修正现有免费模型卡片的额度文案歧义，不涉及新契约，无独立设计。 |
| [B_20261201_1617_free-model-quota-refresh-text](bugfix/jiuwenswarm/B_20261201_1617_free-model-quota-refresh-text.md) | B | 免费模型卡片写死“每周一8点刷新”，与后端每日刷新策略不符 | weixin_44262710 | 无独立 D：恢复已约定的“按额度接口 reset_period/reset_at 展示刷新节奏”契约，仅改前端展示，不调整后端额度策略。 |

<a id="module-jiuwenswarm-common"></a>

## jiuwenswarm/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) | D | Server 内存优化设计 | kdgmpw | — |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261110_2026_affinity-settings](features/F_20261110_2026_affinity-settings.md) | F | 实验功能算力亲和开关与自定义模型能力接入 | MengHan18 | 无独立 D：外部初始方案为 docs_HM_kvc/E前端开关打开/01 和 02；全局准入和交互按用户确认的 04 小白版文档替代，无仓库内 D 标识。 |
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261124_1130_prompt-source-consolidation](features/F_20261124_1130_prompt-source-consolidation.md) | F | 普通 Code 与共享英文提示词原地精简 | MengHan18 | 无独立 D：依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。 |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [F_20261202_2305_vllm-omni-duplex-protocol](features/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) |
| [F_20261203_1735_macos-hopper-manual-configuration](features/F_20261203_1735_macos-hopper-manual-configuration.md) | F | macOS Hopper 改为手动下载与配置 | xiaotian077 | 无独立 D：这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。 |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1150_tool-call-timeout](features/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [F_20261204_1654_mcp-server-tls](features/F_20261204_1654_mcp-server-tls.md) | F | AgentServer 的 MCP 服务端证书配置 | hemxzp | 无独立 D：按公仓 issue 7795 确认的范围直接实施。 |
| [F_20261205_0004_session-model-mode](features/F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261205_1755_session-leader-harness](features/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [F_20261207_0143_external-cli-history-and-hint-fixes](features/F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| [B_20261103_1636_builtin-catalog-upgrade](bugfix/jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261112_1716_affinity-status-read](bugfix/jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| [B_20261112_2025_permission-profile-refresh](bugfix/jiuwenswarm/server/B_20261112_2025_permission-profile-refresh.md) | B | 刷新后智能审批档位错误回显为默认权限 | nypdmax | 无独立 D：补齐既有 config.get/config.set 权限档位回显契约，无独立设计；审批决策与持久化格式不变。 |
| [B_20261119_1416_builtin-extension-discovery](bugfix/jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261120_1735_upsert-empty-temperature](bugfix/jiuwenswarm/common/B_20261120_1735_upsert-empty-temperature.md) | B | models.upsert 将空串 temperature 原样落库，与文档约定的空串转 null 不符 | openjiuwen_ai | 无独立 D：仅统一 upsert 与 replace_all 对空串 temperature 的归一化口径，不改模型配置结构与合并语义；无独立设计。 |
| [B_20261120_2339_singleton-model-is-default](bugfix/jiuwenswarm/common/B_20261120_2339_singleton-model-is-default.md) | B | models.upsert 对单条 model_name 强制 is_default=true，请求 false 被静默改写 | openjiuwen_ai | 无独立 D：仅调整 is_default 的读取推断规则，不改变写入契约、模型分组结构与选择兜底；无独立设计。 |
| [B_20261121_0108_pypi-update-version-baseline](bugfix/jiuwenswarm/common/B_20261121_0108_pypi-update-version-baseline.md) | B | 更新检查用打包源版本比较、并展示非最新版本的 whl，导致每日构建显示可升级到更旧的版本 | openjiuwen_ai | 无独立 D：仅修正更新检查的版本基线取值与 PyPI 源对最新版本文件的归属判定，不改变更新源配置、安装方式与前端展示契约；无独立设计。 |
| [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [B_20261124_2201_rea-npx-readiness](bugfix/jiuwenswarm/common/B_20261124_2201_rea-npx-readiness.md) | B | 系统 Node 安装后 REA 被误判未就绪并反复回到一键安装 | xiaotian077 | 无独立 D：对既有 REA 安装就绪判定的局部缺陷修复，不新增架构方案。 |
| [B_20261125_1146_design-shared-path-regressions](bugfix/jiuwenswarm/channels/web/B_20261125_1146_design-shared-path-regressions.md) | B | Design 公共路径历史回归防护 | Huang, Zeyu | 无独立 D：依据历史 issue 和当前公共路径契约补回归测试，无独立设计方案；不重构产品代码。 |
| [B_20261125_2150_windows-installer-restore-bootstrap](bugfix/scripts/B_20261125_2150_windows-installer-restore-bootstrap.md) | B | Windows 安装器恢复进程隔离初始化与分派测试修正 | XinchenZzz | 无独立 D：对 Issue 7056 已有恢复事务的局部故障修复及测试适配，没有新增独立设计。 |
| [B_20261126_1631_shared-workspace-dir-metadata](bugfix/jiuwenswarm/common/B_20261126_1631_shared-workspace-dir-metadata.md) | B | 共享卷上工作区准备因已存在目录元数据 EPERM 导致 AgentServer 启动失败 | wangmingqi | 无独立 D：对既有工作区模板播种行为的局部缺陷修复与语义收紧，不新增架构方案。 |
| [B_20261127_1021_rea-offline-cancel-recovery](bugfix/jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](bugfix/jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261128_0953_symphony-init-logs](bugfix/jiuwenswarm/common/B_20261128_0953_symphony-init-logs.md) | B | 全新初始化在 wheel 所在目录生成 logs | lin-xiaoyu | 无独立 D：修复配置迁移的导入时机，沿用现有的迁移和校验契约。 |
| [B_20261128_1100_legacy-skill-graph-migration](bugfix/jiuwenswarm/runtime/B_20261128_1100_legacy-skill-graph-migration.md) | B | 升级后导入旧版技能图谱 | lin-xiaoyu | 无独立 D：恢复技能图谱的升级兼容，由现有 Core 发布流程维护新版图谱。 |
| [B_20261128_1414_call-goal-ui-language](bugfix/jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261129_1726_builtin-skill-duplicate-install](bugfix/jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261130_1120_rea-assigned-issue-closure](bugfix/jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [B_20261130_1533_team-migration-links](bugfix/jiuwenswarm/common/B_20261130_1533_team-migration-links.md) | B | 团队 Skill 视图迁移兼容根内成员工作区链接 | 刘瑜 | 无独立 D：修正迁移校验与既有 Core 成员工作区链接布局的兼容性，无独立设计。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](bugfix/jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261207_1815_file-project-rail-boundaries](bugfix/jiuwenswarm/B_20261207_1815_file-project-rail-boundaries.md) | B | URL 导入、项目授权根与 Rail 扩展执行边界修复 | wudawei | 无独立 D：本次依据外部 POC F-002、F-003、F-006、F-015、F-016 对现有文件与扩展入口作安全修复，无独立设计文档。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261209_1453_enterprise_export_download_routing_triple](bugfix/jiuwenswarm/common/B_20261209_1453_enterprise_export_download_routing_triple.md) | B | 企业版资产导出签发 verified 下载并补齐路由三元组 | whds5279 | 无独立 D：与 agent-gateway B_20261209_1436_enterprise_export_download 配套。企业导出避开 AgentOS 路径根，并把 group/bot/user 写入短效 URL。 |
| [B_20261128_1100_legacy-skill-graph-migration](bugfix/jiuwenswarm/runtime/B_20261128_1100_legacy-skill-graph-migration.md) | B | 升级后导入旧版技能图谱 | lin-xiaoyu | 无独立 D：恢复技能图谱的升级兼容，由现有 Core 发布流程维护新版图谱。 |
| [B_20261129_1726_builtin-skill-duplicate-install](bugfix/jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261130_1120_rea-assigned-issue-closure](bugfix/jiuwenswarm/channels/web/B_20261130_1120_rea-assigned-issue-closure.md) | B | 负责人名下 REA issue 批次核验与残留修复 | zhongxiaotian | 无独立 D：批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [B_20261208_1704_login-model-same-name](bugfix/jiuwenswarm/common/B_20261208_1704_login-model-same-name.md) | B | 登录免费模型与自配模型同名时并存 | zhangfuzhi | 无独立 D：局部修复登录模型与自配模型的合并规则，沿用按名字选登录模型、请求级凭据的既有契约，没有独立设计。 |
| [S_01_affinity-settings](specs/jiuwenswarm/common/kv_cache_affinity_config/S_01_affinity-settings.md) | S | 算力亲和设置与模型能力契约 | MengHan18 | — |
| [S_01_builtin-catalog](specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md) | S | 内置能力目录规约 | kdgmpw | — |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_01_rea-macos-hopper-configuration](specs/jiuwenswarm/common/S_01_rea-macos-hopper-configuration.md) | S | macOS Hopper 手动配置规约 | xiaotian077 | — |
| [S_01_vllm-omni-duplex](specs/jiuwenswarm/extensions/video_duplex/S_01_vllm-omni-duplex.md) | S | vLLM-Omni 受管双工会话与工具调用契约 | chickeyton | — |
| [S_06_tool-call-timeouts](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md) | S | 单工具与子任务超时配置 | lizhiyuan | — |

<a id="module-jiuwenswarm-common-config_panel"></a>

## jiuwenswarm/common/config_panel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261207_0143_external-cli-history-and-hint-fixes](features/F_20261207_0143_external-cli-history-and-hint-fixes.md) | F | 三方 CLI 路径历史与落闸提示修复（#6753 六笔） | yuhaiquan | 无独立 D：#6753 的系列缺陷修复（需求来自用户实测反馈），无独立设计文档；行为目标以既有 spec 槽位（external_cli 扁平投影/保存管线/前端设置组件）与用户确认为准。 |
| [B_20261117_1727_model-output-token-limit](bugfix/jiuwenswarm/channels/web/frontend/B_20261117_1727_model-output-token-limit.md) | B | 模型单次最大输出配置修复 | lizhiyuan | 无独立 D：用户在本轮会话确认的模型设置范围调整，未形成独立设计文档。 |
| [B_20261118_1127_tui-env-atomic-write](bugfix/jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |

<a id="module-jiuwenswarm-common-credentials"></a>

## jiuwenswarm/common/credentials

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1422_exec-windows-argv](bugfix/jiuwenswarm/common/credentials/B_20261201_1422_exec-windows-argv.md) | B | exec 凭据命令在 Windows 上被 POSIX 规则拆分导致反斜杠路径失效 | openjiuwen_ai | 无独立 D：平台相关的命令拆分缺陷修复，接口与配置形态不变，无独立设计文档。 |
| [B_20261201_1438_exec-stdout-decoding](bugfix/jiuwenswarm/common/credentials/B_20261201_1438_exec-stdout-decoding.md) | B | exec 凭据命令的 stdout 使用文本模式解码导致非 UTF-8 密钥静默为空 | openjiuwen_ai | 无独立 D：与 exec 命令拆分修复同模块的第二个缺陷，聚焦解码路径，无独立设计文档。 |

<a id="module-jiuwenswarm-common-e2a"></a>

## jiuwenswarm/common/e2a

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261116_2021_local-req-method](features/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |

<a id="module-jiuwenswarm-common-i18n"></a>

## jiuwenswarm/common/i18n

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |

<a id="module-jiuwenswarm-common-schema"></a>

## jiuwenswarm/common/schema

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261116_2021_local-req-method](features/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |

<a id="module-jiuwenswarm-debug_launcher-py"></a>

## jiuwenswarm/debug_launcher.py

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261120_1958_debug-worker-shutdown-budget](bugfix/jiuwenswarm/B_20261120_1958_debug-worker-shutdown-budget.md) | B | Debug 重启提前终止正常清理中的 Worker | alan_cheng | 无独立 D：用户确认经真实子进程对照验证的局部修复；保留已有生命周期和身份保护，无独立设计文档。 |
| [S_01_debug-shutdown](specs/jiuwenswarm/debug_launcher/S_01_debug-shutdown.md) | S | Debug 服务最终停止的预算与旧 Worker 选择 | alan_cheng | — |

<a id="module-jiuwenswarm-enterprise"></a>

## jiuwenswarm/enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261126_0957_enterprise-execution-guard](features/F_20261126_0957_enterprise-execution-guard.md) | F | 企业级执行护栏改为独立模板槽位 | hanjiahui | 无独立 D：2026-11-25 已确认的企业执行护栏配置方案。本仓没有对应 D 编号。 |
| [F_20261130_enterprise-advanced-config](features/F_20261130_enterprise-advanced-config.md) | F | 企业级高级配置改为独立模板槽位（四开关） | hanjiahui | 无独立 D：2026-11 企业高级配置模板方案（Manager/Gateway/本仓三仓）；本仓无对应 D 编号。工作区设计说明见仓库外「高级配置企业配置设计」。 |

<a id="module-jiuwenswarm-enterprise-capabilities-workspace"></a>

## jiuwenswarm/enterprise/capabilities/workspace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_2140_agent-id-quota-policy-match](bugfix/jiuwenswarm/enterprise/B_20261201_2140_agent-id-quota-policy-match.md) | B | 企业版 agent_id 配额策略匹配失效（issue #7427 / PR #11164） | DaiYuxin511 | 无独立 D：本次修复企业版 agent_id 维度的配额策略匹配（issue #7427），针对 PR #11164。根因包含 e2a 锁定版本缺 agent_id 允许名、DB match_expr JSON 字符串形式被 e2a 拒绝、agent_id 传递链路缺失与 agent_identity 优先选择；属于既有行为小范围修复，未另建设计文档。 |

<a id="module-jiuwenswarm-enterprise-config"></a>

## jiuwenswarm/enterprise/config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261128_1414_call-goal-ui-language](bugfix/jiuwenswarm/common/B_20261128_1414_call-goal-ui-language.md) | B | call_goal 副标题语言与 UI preferred_language 不一致 | wangxin | 无独立 D：在既有 call_goal schema 注入与 preferred_language 请求契约上的局部缺陷修复，不新增架构方案。 |
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |

<a id="module-jiuwenswarm-enterprise-team"></a>

## jiuwenswarm/enterprise/team

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [B_20261126_0210_enterprise-team-file-live-delivery](bugfix/jiuwenswarm/agents/harness/common/tools/B_20261126_0210_enterprise-team-file-live-delivery.md) | B | 企业版团队会话文件卡片丢失：投递优先级反转与网关补发 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_0212_team-delete-partial-quota-release](bugfix/jiuwenswarm/server/B_20261126_0212_team-delete-partial-quota-release.md) | B | 团队部分删除后配额占用残留：按会话清理与实体保留 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261201_2140_agent-id-quota-policy-match](bugfix/jiuwenswarm/enterprise/B_20261201_2140_agent-id-quota-policy-match.md) | B | 企业版 agent_id 配额策略匹配失效（issue #7427 / PR #11164） | DaiYuxin511 | 无独立 D：本次修复企业版 agent_id 维度的配额策略匹配（issue #7427），针对 PR #11164。根因包含 e2a 锁定版本缺 agent_id 允许名、DB match_expr JSON 字符串形式被 e2a 拒绝、agent_id 传递链路缺失与 agent_identity 优先选择；属于既有行为小范围修复，未另建设计文档。 |

<a id="module-jiuwenswarm-enterprise-tenant"></a>

## jiuwenswarm/enterprise/tenant

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_2207_agent-pool-aging-limits](bugfix/jiuwenswarm/enterprise/tenant/B_20261130_2207_agent-pool-aging-limits.md) | B | 企业版 AgentManager 池不会老化：补容量/TTL 可配与默认槽 pin | hjh0606 | 无独立 D：对齐 issue |
| [B_20261201_2140_agent-id-quota-policy-match](bugfix/jiuwenswarm/enterprise/B_20261201_2140_agent-id-quota-policy-match.md) | B | 企业版 agent_id 配额策略匹配失效（issue #7427 / PR #11164） | DaiYuxin511 | 无独立 D：本次修复企业版 agent_id 维度的配额策略匹配（issue #7427），针对 PR #11164。根因包含 e2a 锁定版本缺 agent_id 允许名、DB match_expr JSON 字符串形式被 e2a 拒绝、agent_id 传递链路缺失与 agent_identity 优先选择；属于既有行为小范围修复，未另建设计文档。 |

<a id="module-jiuwenswarm-extensions-app_market"></a>

## jiuwenswarm/extensions/app_market

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| [F_20261103_1106_app-market-containers-and-editing](features/app-market-implementation.md) | F | 应用市场浏览器容器与编辑会话 | default | 无独立 D：用户明确授权初步本地实现，无独立设计文档。 |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261116_2021_local-req-method](features/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |
| [F_20261119_1039_app-hub](features/F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [B_20261103_1433_npc-session-project](bugfix/jiuwenswarm/extensions/app_market/npc-session-project.md) | B | 微缩生活岛 NPC 会话归属错误 | kdgmpw | 无独立 D：根据明确的故障修复要求落实既有项目绑定接口，无独立设计。 |
| [B_20261105_0941_app-stop-graceful-and-page-close](bugfix/jiuwenswarm/extensions/app_market/app-stop-graceful-and-page-close.md) | B | 应用市场停止强杀跳过应用清理与页面关闭无感知 | kdgmpw | 无独立 D：修复依据既有契约（app-builder SKILL.md 的"应用负责优雅退出和会话清理、市场只终止进程"与扩展 README 的运行描述），无独立 D；新增契约已固化为 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md。 |
| [B_20261105_1130_stale-page-cache-port-reuse](bugfix/jiuwenswarm/extensions/app_market/stale-page-cache-port-reuse.md) | B | 端口复用后启动新应用显示上一个应用的缓存页面 | kdgmpw | 无独立 D：依据页面容器契约（specs/jiuwenswarm/channels/desktop/S_01_app-market-browser-containers.md 与 specs/jiuwenswarm/extensions/app_market/S_02_app-market-stop-and-page-lifecycle.md）；缓存约束已补入 S_02 不变量与应用开发技能，无独立 D。 |
| [B_20261105_1459_web-url-host-403](bugfix/jiuwenswarm/extensions/app_market/web-url-host-403.md) | B | Web 应用入口 403：静态服务未放行应用专属 localhost 主机 | kdgmpw | 无独立 D：依据 S_02_app-market-stop-and-page-lifecycle 的 Web 入口与来源隔离契约；本次修复使实现重新满足既有契约，无独立 D。 |
| [B_20261119_1416_builtin-extension-discovery](bugfix/jiuwenswarm/extensions/app_market/B_20261119_1416_builtin-extension-discovery.md) | B | 本地默认启动未加载 Swarm 内置扩展导致 app_market RPC 不可用 | kdgmpw | 无独立 D：本次为本地启动装配缺陷修复，依据现有应用市场扩展契约与 Gateway 扩展加载实现，无独立设计。 |
| [B_20261124_1429_local-app-removal-and-conversion](bugfix/jiuwenswarm/extensions/app_market/B_20261124_1429_local-app-removal-and-conversion.md) | B | 应用市场本地清理和 Hub 转换的一致性 | kdgmpw | 无独立 D：本次修正应用市场登记、目录归属与转换行为，沿用 S_03 契约和现有项目接口，无独立设计。 |
| [B_20261126_2025_installed-app-icon-expiry](bugfix/jiuwenswarm/extensions/app_market/B_20261126_2025_installed-app-icon-expiry.md) | B | Hub 应用安装后的图标链接过期 | kdgmpw | 无独立 D：修复本地展示依赖临时链接的问题，沿用 S_03 的 Hub 应用包装和登记契约。 |
| [B_20261128_0955_local-app-delete-safeguards](bugfix/jiuwenswarm/extensions/app_market/B_20261128_0955_local-app-delete-safeguards.md) | B | 本地应用删除确认、目录保护与清理反馈 | kdgmpw | 无独立 D：在允许删除本地应用目录之后收紧同一删除路径的确认与保护条件，沿用 S_03 契约，无独立设计。 |
| [B_20261130_0958_app-reinstall-isolation](bugfix/jiuwenswarm/extensions/app_market/B_20261130_0958_app-reinstall-isolation.md) | B | 应用重新下载时的任务互斥和目录归属 | kdgmpw | 无独立 D：沿用 S_03 的本地转换和安装事务契约，补充 #7346 的重新下载规则。 |
| [B_20261130_1519_app-publish-version-authority](bugfix/jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| [S_01_app-session-project](specs/jiuwenswarm/extensions/app_market/app-session-project.md) | S | 应用角色会话的项目归属 | kdgmpw | — |
| [S_02_app-market-stop-and-page-lifecycle](specs/jiuwenswarm/extensions/app_market/app-market-lifecycle.md) | S | 应用停止协议与页面联动 | kdgmpw | — |
| [S_03_app-hub-distribution](specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) | S | Hub 应用分发与本地安装契约 | kdgmpw | — |

<a id="module-jiuwenswarm-extensions-runtime_management_extension"></a>

## jiuwenswarm/extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [B_20261124_1704_skills-uninstall-missing-name-400](bugfix/extensions/B_20261124_1704_skills-uninstall-missing-name-400.md) | B | 企业版 Skill 卸载缺 name/null 返回 HTTP 500 改为 400 | meizi6 | 无独立 D：无独立 D；依据现有北向 POST /skills/actions/uninstall 与南向 DELETE /skills/{name} 契约，将路径占位符缺失归类为客户端入参错误。 |
| [S_02_skill-batch-uninstall](specs/jiuwenswarm/server/runtime/skill/S_02_skill-batch-uninstall.md) | S | 技能批量卸载规约 | william9200000 | — |
| [S_03_skill-list-page](specs/jiuwenswarm/server/runtime/skill/S_03_skill-list-page.md) | S | 技能列表分页查询规约 | william9200000 | — |

<a id="module-jiuwenswarm-extensions-sdk"></a>

## jiuwenswarm/extensions/sdk

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](features/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [S_03_native-plugin-runtime](specs/jiuwenswarm/server/runtime/agent_adapter/S_03_native-plugin-runtime.md) | S | 原生插件通用运行服务与生命周期 | xinyang_bali | — |

<a id="module-jiuwenswarm-extensions-video_duplex"></a>

## jiuwenswarm/extensions/video_duplex

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | D | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | chickeyton | — |
| [F_20261116_2021_local-req-method](features/F_20261116_2021_local-req-method.md) | F | ReqMethod 本地维护与 E2A 字符串边界 | mingo007 | 无独立 D：按用户明确要求迁移现有枚举并独立提交 PR，保持线协议兼容，未单独建立设计文档。 |
| [F_20261202_2305_vllm-omni-duplex-protocol](features/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) |
| [S_01_vllm-omni-duplex](specs/jiuwenswarm/extensions/video_duplex/S_01_vllm-omni-duplex.md) | S | vLLM-Omni 受管双工会话与工具调用契约 | chickeyton | — |

<a id="module-jiuwenswarm-extensions-video_duplex-frontend"></a>

## jiuwenswarm/extensions/video_duplex/frontend

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1130_duplex-error-coverage](features/F_20261204_1130_duplex-error-coverage.md) | F | 补齐全双工错误展示入口与诊断详情 | yzdnh123 | 无独立 D：根据本次会话确认的分域状态诊断、普通用户原因说明和默认展开技术详情要求完善。 |
| [S_01_failure_states](specs/jiuwenswarm/video_duplex/S_01_failure_states.md) | S | 全双工状态与结构化错误契约 | yzdnh123 | — |

<a id="module-jiuwenswarm-extensions_v2"></a>

## jiuwenswarm/extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [B_20261126_2208_application-menu-slot-flicker](bugfix/jiuwenswarm/extensions_v2/B_20261126_2208_application-menu-slot-flicker.md) | B | 左侧导航栏 application.menu 槽位切换会话时入口闪烁 | kusanagima | 无独立 D：依据 GitCode issue |
| [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1406_system-plugin-zip-confirmation](bugfix/jiuwenswarm/extensions_v2/B_20261128_1406_system-plugin-zip-confirmation.md) | B | 上传系统插件 ZIP 时缺少多插件开启提醒 | lizhiyuan | 无独立 D：沿用插件广场已有的启用状态判断与确认弹窗，在上传入口补齐同一交互。 |
| [B_20261130_1035_command-session-context](bugfix/jiuwenswarm/server/B_20261130_1035_command-session-context.md) | B | server.run_command 未传递会话目录和模型快照 | 刘瑜 | 无独立 D：按现有会话查询和命令事件契约修复入口资料采集，无独立设计变更。 |
| [B_20261130_1423_web-composer-command-text](bugfix/jiuwenswarm/server/B_20261130_1423_web-composer-command-text.md) | B | Web 带正文的 plan 与 fork 被误判为未知命令 | 刘瑜 | 无独立 D：修复 Web 普通消息与 Worker 命令入口冲突；2026-12-02 按明确需求扩展为恢复 0.2.8 的原文与未命中回退语义，无独立设计文档。 |

<a id="module-jiuwenswarm-extensions_v2-webui"></a>

## jiuwenswarm/extensions_v2/webui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261129_2306_host-plugin-panel-auto-open](features/F_20261129_2306_host-plugin-panel-auto-open.md) | F | 宿主主动打开右侧栏插件页签与实时阶段信号自动唤起 | kusanagima | 无独立 D：对话内经全链路源码走读后确认的小范围协议信封与前端宿主导航演进，沿用既有 F_03 / F_06 / F_08 架构扩展，无独立 D 文档。 |
| [B_20261127_1547_webui-slot-capacity](bugfix/extensions/B_20261127_1547_webui-slot-capacity.md) | B | WebUI 槽位容量与投递回滚修复 | kusanagima | 无独立 D：基于现有 WebUI 槽位和投递契约的缺陷修复，无独立设计文档。 |

<a id="module-jiuwenswarm-gateway-channel_manager-web"></a>

## jiuwenswarm/gateway/channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0025](designs/proposals/SDD-0025-trajectory-session-store-and-serving/design.md) | D | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | @alan_cheng | — |
| [B_20261127_1021_rea-offline-cancel-recovery](bugfix/jiuwenswarm/channels/web/B_20261127_1021_rea-offline-cancel-recovery.md) | B | REA 断网取消后卡死且重装不可恢复 | zhongxiaotian | 无独立 D：修复现有 REA 安装作业的前端恢复语义，不改变后端安装协议或状态机。 |
| [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [B_20261203_2355_rea-install-single-runner](bugfix/jiuwenswarm/gateway/channel_manager/web/B_20261203_2355_rea-install-single-runner.md) | B | 并发 REA 安装请求为同一安装任务启动两个 runner | yuanyujie1993 | 无独立 D：安装任务去重的局部并发缺陷修复，不改变任务协议与前端交互。 |

<a id="module-jiuwenswarm-instance_manager"></a>

## jiuwenswarm/instance_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261128_1746_pid-file-atomic-write](bugfix/jiuwenswarm/instance_manager/B_20261128_1746_pid-file-atomic-write.md) | B | 实例 PID 文件写入非原子与占用失败 | openjiuwen_ai | 无独立 D：局部修复以仓库既有的唯一临时文件 + os.replace 原子写约定为依据，无独立设计。 |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |

<a id="module-jiuwenswarm-observability"></a>

## jiuwenswarm/observability

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [SDD-0025](designs/proposals/SDD-0025-trajectory-session-store-and-serving/design.md) | D | 轨迹数据面：会话级 SQLite 存储、实时变更提示与读取 API | @alan_cheng | — |
| [F_20261112_1120_goal-assessment-view](features/F_20261112_1120_goal-assessment-view.md) | F | Goal 评估轨迹独立展示与回放隔离 | alan_cheng | agent-core:D-20261112-1120-goal-assessment-isolation（非本仓或待定位） |
| [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |
| [S_01_goal-assessment-trajectory](specs/jiuwenswarm/observability/S_01_goal-assessment-trajectory.md) | S | Goal 评估轨迹的宿主投影契约 | alan_cheng | — |

<a id="module-jiuwenswarm-office"></a>

## jiuwenswarm/office

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261208_1650_server-memory-equivalent-changes](features/F_20261208_1650_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) |

<a id="module-jiuwenswarm-office-word"></a>

## jiuwenswarm/office/word

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0036_rewording-goes-through-cards](bugfix/jiuwenswarm/office/word/B_20261202_0036_rewording-goes-through-cards.md) | B | Word 里要求把一段改得更简洁，直接改了正文而没有先给建议卡片 | zhiwen | 无独立 D：Word 人设"改动含义的修改走建议卡片"的既有规则不变，本次只把改写措辞明确归入该规则。无独立设计文档，取舍记录在本文。 |

<a id="module-jiuwenswarm-resources"></a>

## jiuwenswarm/resources

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [B_20261124_1602_issue-4327-observability](bugfix/observability/B_20261124_1602_issue-4327-observability.md) | B | issue 4327：统一可观测性配置并分离轨迹存储与导出 | hh0205 | 无独立 D：依据 GitCode jiuwenswarm issue 4327，统一 observability 开关并分离轨迹存储、演进采集和可观测性导出的职责，无独立 D 文档。 |

<a id="module-jiuwenswarm-resources-agent-workspace-plugins-agent_groups-designer"></a>

## jiuwenswarm/resources/agent/workspace/plugins/agent_groups/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1150_tool-call-timeout](features/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills"></a>

## jiuwenswarm/resources/agent/workspace/skills

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [B_20261103_1636_builtin-catalog-upgrade](bugfix/jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261104_1509_catalog-script-paths](bugfix/jiuwenswarm/resources/B_20261104_1509_catalog-script-paths.md) | B | 内置能力搬迁后的生成目录与 PPT 同步路径回归 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261127_1452_builtin-catalog-direct-naming](bugfix/jiuwenswarm/server/runtime/skill/B_20261127_1452_builtin-catalog-direct-naming.md) | B | 内置能力总目录未列出子技能名称导致点名失效 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [S_01_builtin-catalog](specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md) | S | 内置能力目录规约 | kdgmpw | — |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [B_20261103_1433_npc-session-project](bugfix/jiuwenswarm/extensions/app_market/npc-session-project.md) | B | 微缩生活岛 NPC 会话归属错误 | kdgmpw | 无独立 D：根据明确的故障修复要求落实既有项目绑定接口，无独立设计。 |
| [S_01_app-session-project](specs/jiuwenswarm/extensions/app_market/app-session-project.md) | S | 应用角色会话的项目归属 | kdgmpw | — |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-advanced-daily-report"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261119_1547_daily-report-todo-collection](bugfix/jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/advanced-daily-report/B_20261119_1547_daily-report-todo-collection.md) | B | 日报技能的待办采集始终为空 | liujiayu75 | 无独立 D：采集路径与现行存储契约不一致导致的实现缺陷；按 workspace todo.json 契约修复，无独立设计。 |

<a id="module-jiuwenswarm-resources-agent-workspace-skills-workswarm-builtin-references-capabilities-workswarm-app-builder"></a>

## jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261105_1459_web-url-host-403](bugfix/jiuwenswarm/extensions/app_market/web-url-host-403.md) | B | Web 应用入口 403：静态服务未放行应用专属 localhost 主机 | kdgmpw | 无独立 D：依据 S_02_app-market-stop-and-page-lifecycle 的 Web 入口与来源隔离契约；本次修复使实现重新满足既有契约，无独立 D。 |

<a id="module-jiuwenswarm-resources-plugins-ttse"></a>

## jiuwenswarm/resources/plugins/ttse

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261027_1843_ttse-plugin-rail](features/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [S_02_ttse-plugin-runtime](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_ttse-plugin-runtime.md) | S | TTSE Coding 插件运行契约 | xinyang_bali | — |

<a id="module-jiuwenswarm-resources-rea"></a>

## jiuwenswarm/resources/rea

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261203_1735_macos-hopper-manual-configuration](features/F_20261203_1735_macos-hopper-manual-configuration.md) | F | macOS Hopper 改为手动下载与配置 | xiaotian077 | 无独立 D：这是 REA 安装页局部行为调整，目标是移除 macOS 上不可控的 Hopper 自动下载，不引入跨模块架构变更。 |
| [B_20261130_1528_rea-macos-clean-install-and-empty-ask](bugfix/jiuwenswarm/channels/web/B_20261130_1528_rea-macos-clean-install-and-empty-ask.md) | B | macOS REA 干净安装失败与 ask_user 空选择挂起 | xiaotian077 | 无独立 D：修复现有 REA 安装、状态投影和 ask_user 协议，不新增独立设计；固定 REA 6.8.0 与既有平台支持边界不变。 |
| [S_01_rea-macos-hopper-configuration](specs/jiuwenswarm/common/S_01_rea-macos-hopper-configuration.md) | S | macOS Hopper 手动配置规约 | xiaotian077 | — |

<a id="module-jiuwenswarm-runtime"></a>

## jiuwenswarm/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) | D | 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用 | chickeyton | — |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261123_1526_bundled-agent-memory](features/F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261130_1419_ag-ui-host-execution](features/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261205_0004_session-model-mode](features/F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [B_20261117_0452_team-attach-subscription-inflight](bugfix/jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261120_0927_unknown-answer-source-hang](bugfix/jiuwenswarm/runtime/B_20261120_0927_unknown-answer-source-hang.md) | B | 未知 source 的 answers 请求在团队会话中排队死锁、无终止帧 | openjiuwen_ai | 无独立 D：仅收紧既有 chat.send answers 校验的适用条件，不改变交互恢复协议、source 白名单与会话 lane 语义；无独立设计。 |
| [B_20261121_1545_team-pause-teardown-admission-race](bugfix/jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261121_1817_parked-team-busy-snapshot-reseed](bugfix/jiuwenswarm/B_20261121_1817_parked-team-busy-snapshot-reseed.md) | B | 暂停后页面持续转圈：挂起团队忙闲快照读到内存名册残留 | zhanglongmin | 无独立 D：依据运行日志与逐跳代码核实定位，无独立设计文档；修复走 Core 既有公开契约，不修改 agent-core。 |
| [B_20261128_1105_npc-team-attachment-mode](bugfix/jiuwenswarm/runtime/B_20261128_1105_npc-team-attachment-mode.md) | B | 原生 NPC Team 只读订阅模式错配 | kdgmpw | 无独立 D：修复现有原生 NPC Team 的只读观察契约。 |
| [B_20261130_1225_team-worker-interruption](bugfix/jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](bugfix/jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261208_0913_7871-team-stream-cleanup](bugfix/jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_1446_team-pause-mailbox-round-fence](bugfix/jiuwenswarm/B_20261208_1446_team-pause-mailbox-round-fence.md) | B | 团队暂停被回合围栏误拒：mailbox 驱动轮不在围栏快照口径内 | zhanglongmin | 无独立 D：无独立设计文档；依据运行日志时间线与代码逐跳核实定位。围栏机制来源于 B_20261121_1545_team-pause-teardown-admission-race（e4ce18dedd），本次不改变其防误杀语义，仅补全围栏快照对"回合世界"的采集口径。 |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |

<a id="module-jiuwenswarm-runtime-session"></a>

## jiuwenswarm/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_1009_approval-resume-session-input](bugfix/jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |

<a id="module-jiuwenswarm-runtime-symphony"></a>

## jiuwenswarm/runtime/symphony

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1147_skillpack-candidate-storage](bugfix/jiuwenswarm/runtime/B_20261202_1147_skillpack-candidate-storage.md) | B | 修复个人版 SkillPack 候选重复落盘 | lin-xiaoyu | 无独立 D：本次根据已确认的 SkillPack 修复计划调整宿主侧候选存储与确认回放。 |
| [B_20261203_2355_symphony-snapshot-off-loop](bugfix/jiuwenswarm/runtime/B_20261203_2355_symphony-snapshot-off-loop.md) | B | 修复 SkillPack 证据快照在事件循环上哈希成员技能 | yuanyujie1993 | 无独立 D：对既有 SkillPack 经验沉淀流程的小范围修复，仅把只读的成员哈希移出事件循环，不改变契约。 |

<a id="module-jiuwenswarm-runtime-tool_calls"></a>

## jiuwenswarm/runtime/tool_calls

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_2305_vllm-omni-duplex-protocol](features/F_20261202_2305_vllm-omni-duplex-protocol.md) | F | vLLM-Omni Web 双工与服务端工具执行 | chickeyton | [D-20261202-2112-vllm-omni-duplex-protocol](designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md) |
| [S_01_vllm-omni-duplex](specs/jiuwenswarm/extensions/video_duplex/S_01_vllm-omni-duplex.md) | S | vLLM-Omni 受管双工会话与工具调用契约 | chickeyton | — |

<a id="module-jiuwenswarm-server"></a>

## jiuwenswarm/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) | D | Server 内存优化设计 | kdgmpw | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261116_1710_web-session-mode-switch](features/F_20261116_1710_web-session-mode-switch.md) | F | Web 会话内模式切换（mode.set / mode.get） | Yanqing-Shi | 无独立 D：无独立 D。本次在服务端新增 mode.set / mode.get，只受理 Web 通道，方案在开发会话中与用户确认，未单独立项设计。 |
| [F_20261119_1624_beta3-extensions-develop-port](features/F_20261119_1624_beta3-extensions-develop-port.md) | F | beta3 扩展能力线性迁入 develop | lizhiyuan | 无独立 D：按用户明确确认的逐笔迁移、保留 develop 行为和 Gateway 跨仓边界执行；本次没有另立设计，原扩展契约沿用模块内规约。 |
| [F_20261201_1515_enterprise-link-mtls](features/F_20261201_1515_enterprise-link-mtls.md) | F | 企业 full 部署的内部链路 mTLS | Haoqiang Wang | 无独立 D：根据已确认的企业 full、HTTP/SSE 和共用 19000 范围迁移 dev-stable 的链路能力。 |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [F_20261208_1650_server-memory-equivalent-changes](features/F_20261208_1650_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) |
| [B_20261029_0927_missing-supervisor-entry](bugfix/jiuwenswarm/server/B_20261029_0927_missing-supervisor-entry.md) | B | 重启 AgentServer 时缺少 supervisor 启动函数 | xinyang_bali | 无独立 D：用户请求重启时发现当前工作区入口不完整，恢复既有 Front/Worker 启动契约。 |
| [B_20261031_1042_pr9317-review](bugfix/jiuwenswarm/server/B_20261031_1042_pr9317-review.md) | B | PR 9317 插件模式校验与 Front 遗留启动链清理 | xinyang_bali | 无独立 D：根据 openJiuwen-bot 检视意见清理现有实现，不引入新接口或架构方案，无独立 D。 |
| [B_20261116_1540_interrupt-intent-contract](bugfix/jiuwenswarm/server/B_20261116_1540_interrupt-intent-contract.md) | B | chat.interrupt 未知 intent 静默假成功：WS/HTTP 双入口统一契约校验 | ZHANGPP_ | 无独立 D：依据联调现场与 PR 检视意见定位，无独立设计文档；修复限定 intent 契约校验范围，并补回归测试。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261125_1412_personal-edition-enterprise-team-methods](bugfix/jiuwenswarm/server/B_20261125_1412_personal-edition-enterprise-team-methods.md) | B | 个人版收到企业 team 控制面方法时落入聊天分支：服务端入口补 edition 闸门 | mingo007 | 无独立 D：依据代码逐跳核实定位，无独立设计文档；修复只在服务端入口补一次 edition 判定，不改企业 handler 与协议枚举。 |
| [B_20261125_1658_unhandled-known-method-no-chat-fallback](bugfix/jiuwenswarm/server/B_20261125_1658_unhandled-known-method-no-chat-fallback.md) | B | 枚举内未接 handler 的方法落入聊天分支：runtime 两个入口补通用兜底 | mingo007 | 无独立 D：静态审计全部枚举成员的认领层，确认只有 4 个聊天入口方法允许落入 chat 执行器；兜底不维护 175 方法白名单，而是挂在两个入口的收口点上。 |
| [B_20261126_0212_team-delete-partial-quota-release](bugfix/jiuwenswarm/server/B_20261126_0212_team-delete-partial-quota-release.md) | B | 团队部分删除后配额占用残留：按会话清理与实体保留 | hanxinyang | 无独立 D：针对 Issue |
| [B_20261126_1621_health-native-telemetry-exclusion](bugfix/jiuwenswarm/server/B_20261126_1621_health-native-telemetry-exclusion.md) | B | 健康探测排除 FastAPI 原生遥测 | jrr | 无独立 D：对既有健康接口的小范围修复，无独立设计文档；依据 Issue 7091 及已确认的精确路径排除方案。 |
| [B_20261127_1718_rea-live-mcp-availability](bugfix/jiuwenswarm/channels/web/B_20261127_1718_rea-live-mcp-availability.md) | B | REA 能力状态必须以 Workswarm 实际 MCP 可调用为准 | zhongxiaotian | 无独立 D：修复现有 REA 安装与状态展示契约，不改变组件清单、可安装分类或卡片分组。 |
| [B_20261130_1225_team-worker-interruption](bugfix/jiuwenswarm/runtime/B_20261130_1225_team-worker-interruption.md) | B | Worker 退出后 Team 运行展示与停止确认收尾 | 刘瑜 | 无独立 D：修正既有中断、停止确认与快照可用性契约，不新增自动任务重放设计。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |

<a id="module-jiuwenswarm-server-control"></a>

## jiuwenswarm/server/control

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [B_20261112_1716_affinity-status-read](bugfix/jiuwenswarm/server/control/B_20261112_1716_affinity-status-read.md) | B | 控制面遗漏亲和状态导致开关与说明不一致 | MengHan18 | 无独立 D：修复 F_20261110_2026_affinity-settings 的读入口遗漏及用户反馈的开启交互。 |
| [B_20261112_2025_permission-profile-refresh](bugfix/jiuwenswarm/server/B_20261112_2025_permission-profile-refresh.md) | B | 刷新后智能审批档位错误回显为默认权限 | nypdmax | 无独立 D：补齐既有 config.get/config.set 权限档位回显契约，无独立设计；审批决策与持久化格式不变。 |
| [B_20261203_1615_rea-linux-runtime-and-entry](bugfix/jiuwenswarm/common/B_20261203_1615_rea-linux-runtime-and-entry.md) | B | REA 在 Linux 使用兼容的受管 Node 运行时并隐藏未验证入口 | zhongxiaotian | 无独立 D：小范围修复现有 REA 安装清单、宿主平台配置契约与入口可见性，无独立设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-jiuwenswarm-server-control-store"></a>

## jiuwenswarm/server/control/store

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261125_0115_cron-pin-sidebar-blackhole](bugfix/jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |

<a id="module-jiuwenswarm-server-front"></a>

## jiuwenswarm/server/front

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |

<a id="module-jiuwenswarm-server-handlers"></a>

## jiuwenswarm/server/handlers

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261201_2140_agent-id-quota-policy-match](bugfix/jiuwenswarm/enterprise/B_20261201_2140_agent-id-quota-policy-match.md) | B | 企业版 agent_id 配额策略匹配失效（issue #7427 / PR #11164） | DaiYuxin511 | 无独立 D：本次修复企业版 agent_id 维度的配额策略匹配（issue #7427），针对 PR #11164。根因包含 e2a 锁定版本缺 agent_id 允许名、DB match_expr JSON 字符串形式被 e2a 拒绝、agent_id 传递链路缺失与 agent_identity 优先选择；属于既有行为小范围修复，未另建设计文档。 |

<a id="module-jiuwenswarm-server-ipc"></a>

## jiuwenswarm/server/ipc

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261110_1042_issue6191-ipc-recovery](bugfix/jiuwenswarm/server/ipc/B_20261110_1042_issue6191-ipc-recovery.md) | B | IPC 突发积压与降级就绪重连导致 Runtime 失败 | 刘瑜 | 无独立 D：对现有有界 IPC 和 Runtime 恢复状态机的小范围修复，无独立设计。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](bugfix/jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261204_1057_control-thread-isolation](bugfix/jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](bugfix/jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [S_01_control-thread-isolation](specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md) | S | IPC 控制流线程隔离与业务接收容量 | 刘瑜 | — |
| [S_02_stream-completion-retention](specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md) | S | 驻留 Worker 流完成确认与恢复记录回收 | 刘瑜 | — |

<a id="module-jiuwenswarm-server-jiuwenmate"></a>

## jiuwenswarm/server/jiuwenmate

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](features/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261202_1429_private-web-reasoning-and-tool-activity](features/F_20261202_1429_private-web-reasoning-and-tool-activity.md) | F | Web 私聊原生思考、工具活动与审批等待展示 | cycong_1 | 无独立 D：基于既有 Web 私聊与权限契约补录已实现的展示能力；本次展示旁路没有独立 D 文档，本文不作为事前设计批准记录。 |
| [S_01_feishu-trigger-images](specs/jiuwenswarm/server/jiuwenmate/S_01_feishu-trigger-images.md) | S | HyperAgent 飞书触发图片输入 | huanghongyun | — |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |

<a id="module-jiuwenswarm-server-management"></a>

## jiuwenswarm/server/management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |

<a id="module-jiuwenswarm-server-personal_context"></a>

## jiuwenswarm/server/personal_context

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261124_1943_personal-context-failure-detail](bugfix/jiuwenswarm/server/B_20261124_1943_personal-context-failure-detail.md) | B | 个人知识空间采集失败只显示「采集失败」，无法定位失败阶段与失败文件 | openjiuwen_ai | 无独立 D：只修采集失败诊断信息的透出与展示，不改变采集调度、存储契约和授权流程；无独立设计。 |

<a id="module-jiuwenswarm-server-runtime"></a>

## jiuwenswarm/server/runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) | D | SwarmChat 群成员自动判断是否回复设计方案 | weichenhao | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261117_1752_colleague-swarmchat](features/F_20261117_1752_colleague-swarmchat.md) | F | AI 同事接入 SwarmChat 实施记录 | weichenhao | D-20261116-1201-colleague-swarmchat-membership（非本仓或待定位） |
| [F_20261121_0906_swarmchat-auto-reply](features/F_20261121_0906_swarmchat-auto-reply.md) | F | SwarmChat 群成员自动判断回复实施记录 | weichenhao | [D-20261120-1701-swarmchat-auto-reply](designs/proposals/D-20261120-1701-swarmchat-auto-reply/design.md) |
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261125_1245_memory-portal-team-migration](features/F_20261125_1245_memory-portal-team-migration.md) | F | 共享文档 Runtime 下的记忆 Portal 接入迁移 | Wang Tao | 无独立 D：无独立设计文档；本文记录 Portal 接入、页面开关及共享 Runtime 的设计取舍。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261204_1150_tool-call-timeout](features/F_20261204_1150_tool-call-timeout.md) | F | Swarm 单工具超时配置接入 | lizhiyuan | 无独立 D：依据用户桌面 design.md 第二部分及会话最终确认实施；旧未提交提案不作为本次提交内容。 |
| [B_20261110_1849_group-lock-cancellation](bugfix/jiuwenswarm/server/runtime/B_20261110_1849_group-lock-cancellation.md) | B | 群任务取消期间等待文件锁清理完成 | ShowHsiang | 无独立 D：修复现有群锁的取消清理契约，不新增管理器或调整任务并发策略。 |
| [B_20261116_1701_my-plugin-installed-only](bugfix/jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261128_1329_group-reinstall-team-memory](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261128_1329_group-reinstall-team-memory.md) | B | 专家团重装后恢复团队记忆访问 | zhengpeng | 无独立 D：沿用稳定团队身份和显式成员管理契约。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](bugfix/jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261202_0735_bundled-memory-plugin-uninstall-persistence](bugfix/jiuwenswarm/agents/harness/common/memory/B_20261202_0735_bundled-memory-plugin-uninstall-persistence.md) | B | 卸载内置 Agent Memory 插件后重启被自动重装 | CharlesWang2030 | 无独立 D：无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。 |
| [B_20261203_2358_expert-batch-metadata-off-loop](bugfix/jiuwenswarm/server/runtime/B_20261203_2358_expert-batch-metadata-off-loop.md) | B | 批量邀请专家团的会话元数据读写移出事件循环 | yuanyujie1993 | 无独立 D：只把 expert_team_batch.py 中已有的同步会话元数据读写移到工作线程（读用 asyncio.to_thread，写在取消时等待完成），不改 team_helpers、锁、协议与读写顺序。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [S_01_plugin-marketplace](specs/jiuwenswarm/server/runtime/S_01_plugin-marketplace.md) | S | 插件市场列表归属与操作契约 | lizhiyuan | — |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_02_colleague-swarmchat](specs/jiuwenswarm/server/runtime/S_02_colleague-swarmchat.md) | S | SwarmChat AI 同事接入契约 | weichenhao | — |
| [S_03_memory-portal](specs/jiuwenswarm/server/runtime/S_03_memory-portal.md) | S | 记忆 Portal 页面开关契约 | Wang Tao | — |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |

<a id="module-jiuwenswarm-server-runtime-agent_adapter"></a>

## jiuwenswarm/server/runtime/agent_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) | D | 应用角色会话的最小提示词运行配置 | kdgmpw | — |
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F-20261107-1700-coding-document-memory](features/F_20261107_1700_coding-document-memory.md) | F | Coding 接入 agent-memory 文档记忆 | Wang Tao | 无独立 D：依据已确认的跨仓 Coding 文档记忆方案；无独立仓内 D 文档。 |
| [F-20261118-1150-team-document-memory](features/F_20261118_1150_team-document-memory.md) | F | Team 接入 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据 D-20261113-2017-jiuwen-memory-team-upgrade 及已确认的跨仓 Team 方案。 |
| [F_20261027_1843_ttse-plugin-rail](features/F_20261027_1843_ttse-plugin-rail.md) | F | TTSE 以插件 Rail 接入主 Coding Agent | xinyang_bali | 无独立 D：用户确认执行 D:/files/自演进/方案/ttse适配code agent 中的外部适配方案，该资料没有仓内 D 标识。 |
| [F_20261027_2015_bilingual-progressive-tool-discovery](features/jiuwenswarm/agents/harness/common/tools/F_20261027_2015_bilingual-progressive-tool-discovery.md) | F | 中英文渐进式工具发现 | MengHan18 | 无独立 D：针对 Issue 5615 后续扩展的已确认实现，未建立独立仓内设计编号 |
| [F_20261029_1757_mcp-app-agent-stack-refresh](features/F_20261029_1757_mcp-app-agent-stack-refresh.md) | F | MCP App 到 Agent 的 stacked PR 更新 | LI Jinyang | 无独立 D：本次迁移已有 follow-up 实现，不新建方案；需求依据为主仓库 issue 4944 和原 MR !1。 |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261110_1438_opencode-go-provider](features/F_20261110_1438_opencode-go-provider.md) | F | 新增 opencode-go 模型供应商 | wang_njust_608 | 无独立 D：需求与方案由本地 Spec Kit 资产 specs/001-opencode-go-provider/ 承载（spec/plan/tasks，仅本地保留、不入库），未另建 .agents/agent-docs 下的 D 编号；上游供应商预设归 agent-gateway 仓。 |
| [F_20261111_1755_team-leader-goal](features/F_20261111_1755_team-leader-goal.md) | F | 调度模式领导目标驱动设置实施与验证 | alan_cheng | [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) |
| [F_20261123_1526_bundled-agent-memory](features/F_20261123_1526_bundled-agent-memory.md) | F | Work 与 Code 主 Agent 迁移到内置 Agent Memory 插件 | y00841611 | 无独立 D：本文记录插件迁移的实现与决策；运行契约见仓内 S_04。 |
| [F_20261130_1419_ag-ui-host-execution](features/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261201_1200_todo-write-consumer-migration](features/F_20261201_1200_todo-write-consumer-migration.md) | F | 对齐共享 todo_write 的宿主消费链路 | MengHan18 | 无独立 D：按用户确认，将完整提交版拆为 Todo 接口迁移和提示词精简两批；本记录只描述第一批。 |
| [F_20261202_1533_managed-chat-chrome](features/F_20261202_1533_managed-chat-chrome.md) | F | 外部 Chrome 按单 Agent 会话并行 | ShowHsiang | 无独立 D：用户明确选择每个会话独立进程和登录态，复用已有 SDK 实例机制，无独立设计文档。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261204_1022_session-hitt-toggle](features/F_20261204_1022_session-hitt-toggle.md) | F | 会话级人类成员（HITT）开关 | alan_cheng | 无独立 D：照搬会话级调度模式 / 启动即建队开关的既有链路，只多一个布尔字段，无独立设计文档。 |
| [F_20261205_1755_session-leader-harness](features/F_20261205_1755_session-leader-harness.md) | F | 会话级 Leader 引擎（harness）选择 | alan_cheng | 无独立 D：沿用会话级调度模式 / 人类成员开关的既有链路，落到 core 已有的 LeaderSpec.cli_agent，无独立设计文档。 |
| [B_20261031_0946_ttse-codecheck-boundaries](bugfix/jiuwenswarm/B_20261031_0946_ttse-codecheck-boundaries.md) | B | TTSE 相关 CodeCheck 受保护访问与关闭条件复杂度修复 | xinyang_bali | 无独立 D：按用户提供的 20 项 CodeCheck 清单修复实现边界，沿用当前 TTSE 通用运行契约，无独立 D。 |
| [B_20261031_1042_pr9317-review](bugfix/jiuwenswarm/server/B_20261031_1042_pr9317-review.md) | B | PR 9317 插件模式校验与 Front 遗留启动链清理 | xinyang_bali | 无独立 D：根据 openJiuwen-bot 检视意见清理现有实现，不引入新接口或架构方案，无独立 D。 |
| [B_20261031_1053_atomgit-review](bugfix/jiuwenswarm/server/B_20261031_1053_atomgit-review.md) | B | PR 9317 AtomGit 取消、补丁兼容与注销恢复修复 | xinyang_bali | 无独立 D：根据机器人检视修复现有资源生命周期和可选补丁边界，不引入独立方案。 |
| [B_20261106_1132_organization-round-cleanup](bugfix/jiuwenswarm/agents/swarm/B_20261106_1132_organization-round-cleanup.md) | B | 组织回合澄清等待、失败尝试与初次建卡取消的收尾修复 | “ZhangRan-Zora | 无独立 D：按 PR 9636 三条检视意见修复既有组织生命周期边界，无独立设计。 |
| [B_20261117_0452_team-attach-subscription-inflight](bugfix/jiuwenswarm/server/B_20261117_0452_team-attach-subscription-inflight.md) | B | Team 旁听订阅被记为在途请求，导致会话一直忙碌、无法从 Team 切回 Agent | 待确认 | 无独立 D：修复既有忙碌判定对旁听订阅的误判，不改变 mode.set 与归档的契约，无独立设计。关联实施记录见 F_20261116_1710_web-session-mode-switch。 |
| [B_20261119_2249_deep-adapter-sync-build](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261119_2249_deep-adapter-sync-build.md) | B | DeepAdapter 冷启动同步构建阻塞事件循环 | yangzequ | 无独立 D：本次是对现有 DeepAdapter 创建链路的局部阻塞修复，无独立设计文档。 |
| [B_20261121_1545_team-pause-teardown-admission-race](bugfix/jiuwenswarm/B_20261121_1545_team-pause-teardown-admission-race.md) | B | 团队暂停双执行与收尾窗口新消息误投递：回合交接竞态 | zhanglongmin | 无独立 D：依据运行日志时间线与代码逐跳核实定位，无独立设计文档；修复范围限定回合交接的暂停单入口、统一收尾屏障与路由守卫，不改变 Core 侧收尾顺序。 |
| [B_20261124_1214_skill-index-refresh-event-loop-block](bugfix/jiuwenswarm/server/runtime/skill/B_20261124_1214_skill-index-refresh-event-loop-block.md) | B | Skill 安装与索引刷新同步 rglob 扫描阻塞 Worker 事件循环 | Xiangju Zhu | 无独立 D：针对异步事件循环被同步磁盘扫描阻塞的运行时缺陷修复，不改变外部 RPC 协议与 agent-data.json 产物格式，无独立前置设计文档。 |
| [B_20261124_1717_main-agent-template-trace](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261124_1717_main-agent-template-trace.md) | B | 企业版 Work、Code 的主 Agent Trace 显示默认名 | 垚垚 | 无独立 D：本次修复企业版 Work、Code 主 Agent 的 Trace 展示名，沿用现有会话配置与观测接口，无独立设计文档。 |
| [B_20261126_1045_ui-lang-over-yaml-zh](bugfix/jiuwenswarm/enterprise/config/B_20261126_1045_ui-lang-over-yaml-zh.md) | B | 企业版 UI 语言被 AgentServer yaml preferred_language zh 盖过 | whds5279 | 无独立 D：无独立 D；依据 issue |
| [B_20261126_1052_team-memory-rail-race](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261126_1052_team-memory-rail-race.md) | B | Team 订阅与用户请求并发卸载记忆 Rail | Wang Tao | 无独立 D：按已确认的最小修复方案恢复被动订阅和记忆生命周期契约，无独立新设计。 |
| [B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple](bugfix/jiuwenswarm/agents/harness/common/rails/B_20261126_1625_enterprise-cron-permission-rail-a4p-decouple.md) | B | 企业版 Cron 权限护栏与 A4P 解耦，ask 无人值守 fail-closed | zhangxiangyu52 | 无独立 D：无独立 D：依据企业版安全护栏与定时任务无人值守契约的既有产品要求及 PR |
| [B_20261127_1143_chat-reply-loss](bugfix/jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261128_1245_minimal-workspace-binding](bugfix/jiuwenswarm/B_20261128_1245_minimal-workspace-binding.md) | B | minimal 首次请求的工作目录绑定与实际输入不一致 | MengHan18 | 无独立 D：修正 minimal 首次目录绑定实现；不改变运行后禁止切换会话根目录的契约，不恢复旧 E2A 导入入口，无独立设计。 |
| [B_20261130_1527_manual-compact-tool-schema](bugfix/jiuwenswarm/server/B_20261130_1527_manual-compact-tool-schema.md) | B | 手动压缩兼容无参数定义的智能体卡片 | l_x_d | 无独立 D：延续现有的手动压缩与用量查询契约，修正工具定义的统计转换。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261130_2154_goal-stream-terminal-busy](bugfix/jiuwenswarm/B_20261130_2154_goal-stream-terminal-busy.md) | B | Web 单 Agent Goal 已完成但输入区仍显示执行中 | lizhiyuan | 无独立 D：本次为既有 Web Goal 流状态机的竞态修复，沿用 goal.updated、chat.processing_status、request_id 与 metadata settle barrier 的现有契约，无独立设计文档。 |
| [B_20261201_1009_approval-resume-session-input](bugfix/jiuwenswarm/runtime/session/B_20261201_1009_approval-resume-session-input.md) | B | 审批恢复期间队列补充输入被拒绝且没有失败提示 | 刘瑜 | 无独立 D：对既有补充输入和审批恢复契约的局部修复，无独立设计。 |
| [B_20261201_1432_existing-session-login-model-switch](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261201_1432_existing-session-login-model-switch.md) | B | 已有单 Agent 会话切换登录模型时清除旧模型选择 | XinchenZzz | 无独立 D：恢复单 Agent 会话已有选模契约，沿用请求级鉴权和会话元数据写入机制。 |
| [B_20261201_2001_code-capability-search](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261201_2001_code-capability-search.md) | B | Code 会话能力检索的恢复与热重载 | lin-xiaoyu | 无独立 D：依据对话中确认的修复方案与现有 Symphony 会话冻结约定，无独立设计文档。 |
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_1029_team-mcp-round-auth](bugfix/jiuwenswarm/common/B_20261202_1029_team-mcp-round-auth.md) | B | 企业专家团调用 MCP 时传递本轮用户和 Agent 身份 | Haoqiang Wang | 无独立 D：沿用单 Agent 的 MCP 双令牌协议。 |
| [B_20261203_0854_team-reply-history](bugfix/jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261203_2259_resolve-selection-live-config](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261203_2259_resolve-selection-live-config.md) | B | 个人版 resolve_selection 恢复按实时配置解析模型 | yuanyujie1993 | 无独立 D：恢复 `_resolve_stable_model` 已有的“编辑无需重启即生效”契约，企业版模板 catalog 行为不变，无独立设计。 |
| [B_20261207_2317_ptc-ci-runtime-boundaries](bugfix/jiuwenswarm/B_20261207_2317_ptc-ci-runtime-boundaries.md) | B | PTC CI 回归中的适配器兼容与 Front/Runtime 边界修复 | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [B_20261208_0913_7871-team-stream-cleanup](bugfix/jiuwenswarm/server/B_20261208_0913_7871-team-stream-cleanup.md) | B | Issue 7871 团队暂停拒绝后输出流回收异常 | kdgmpw | 无独立 D：修复请求输出流资源的释放顺序，并用现有 E2A 错误信封传递轮次校验拒绝。 |
| [B_20261208_2127_enterprise-team-model-selection](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261208_2127_enterprise-team-model-selection.md) | B | 企业版 Team 模型选择被本地目录 restore 成幽灵模型 | zmingh | 无独立 D：无独立 D；修复分两半：网关侧见 agent-gateway 仓 B_20261208_2134（企业模型目录，前端拿到正确模板 UUID）；本仓承担服务端选择透传主体修复。 |
| [S_01_app-agent-interaction](specs/mcpApps/S_01_app-agent-interaction.md) | S | MCP App 到 Agent 交互规约 | LI Jinyang | — |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| [S_01_team-goal-config](specs/jiuwenswarm/agents/harness/team/S_01_team-goal-config.md) | S | Swarm 团队 Goal 配置契约 | alan_cheng | — |
| [S_01_tool-discovery-language](specs/jiuwenswarm/agents/harness/common/tools/S_01_tool-discovery-language.md) | S | 渐进式工具发现语言与原始执行契约 | MengHan18 | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |
| [S_03_native-plugin-runtime](specs/jiuwenswarm/server/runtime/agent_adapter/S_03_native-plugin-runtime.md) | S | 原生插件通用运行服务与生命周期 | xinyang_bali | — |
| [S_04_coding-document-memory](specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md) | S | Coding 文档记忆接入契约 | Wang Tao | — |
| [S_05_managed-chat-browser](specs/jiuwenswarm/server/runtime/agent_adapter/S_05_managed-chat-browser.md) | S | 单 Agent 会话的托管 Chrome | ShowHsiang | — |
| [S_06_tool-call-timeouts](specs/jiuwenswarm/server/runtime/agent_adapter/S_06_tool-call-timeouts.md) | S | 单工具与子任务超时配置 | lizhiyuan | — |

<a id="module-jiuwenswarm-server-runtime-assets"></a>

## jiuwenswarm/server/runtime/assets

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261129_1726_builtin-skill-duplicate-install](bugfix/jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261209_1453_enterprise_export_download_routing_triple](bugfix/jiuwenswarm/common/B_20261209_1453_enterprise_export_download_routing_triple.md) | B | 企业版资产导出签发 verified 下载并补齐路由三元组 | whds5279 | 无独立 D：与 agent-gateway B_20261209_1436_enterprise_export_download 配套。企业导出避开 AgentOS 路径根，并把 group/bot/user 写入短效 URL。 |

<a id="module-jiuwenswarm-server-runtime-commands"></a>

## jiuwenswarm/server/runtime/commands

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1035_command-session-context](bugfix/jiuwenswarm/server/B_20261130_1035_command-session-context.md) | B | server.run_command 未传递会话目录和模型快照 | 刘瑜 | 无独立 D：按现有会话查询和命令事件契约修复入口资料采集，无独立设计变更。 |
| [B_20261130_1423_web-composer-command-text](bugfix/jiuwenswarm/server/B_20261130_1423_web-composer-command-text.md) | B | Web 带正文的 plan 与 fork 被误判为未知命令 | 刘瑜 | 无独立 D：修复 Web 普通消息与 Worker 命令入口冲突；2026-12-02 按明确需求扩展为恢复 0.2.8 的原文与未命中回退语义，无独立设计文档。 |

<a id="module-jiuwenswarm-server-runtime-design"></a>

## jiuwenswarm/server/runtime/design

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1755_canvas-runtime-push](bugfix/jiuwenswarm/server/runtime/design/B_20261202_1755_canvas-runtime-push.md) | B | 建图成功后画布没有收到图和执行进度 | Huang, Zeyu | 无独立 D：沿用 Worker 已安装的运行时推送接口和既有画布事件协议。 |

<a id="module-jiuwenswarm-server-runtime-designer"></a>

## jiuwenswarm/server/runtime/designer

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261130_1156_design-mode-user-reference](bugfix/jiuwenswarm/server/runtime/B_20261130_1156_design-mode-user-reference.md) | B | 设计模式下的用户参考图问题记录 | Huang, Zeyu | 无独立 D：按接手讨论沿用统一工作流，修复新建项目的参考图绑定、无人镜头、首帧及拒图错误处理。 |
| [B_20261202_1753_plan-validation-retry](bugfix/jiuwenswarm/server/runtime/designer/B_20261202_1753_plan-validation-retry.md) | B | 建图最终校验遇到残缺 JSON 后直接结束 | Huang, Zeyu | 无独立 D：沿用建图校验与模型调用的既有契约。 |
| [S_03_design-mode-reference-binding](specs/jiuwenswarm/server/runtime/S_03_design-mode-reference-binding.md) | S | 设计模式下的参考图绑定 | Huang, Zeyu | — |

<a id="module-jiuwenswarm-server-runtime-gateway_adapter"></a>

## jiuwenswarm/server/runtime/gateway_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1816_im-tui-document-memory](features/F_20261207_1816_im-tui-document-memory.md) | F | TUI 与 IM 适配 Jiuwen 文档记忆 | Wang Tao | 无独立 D：依据用户确认的 IM/TUI 接入方案；未另建受管 D 文档。IM 保留原能力，不扩展项目管理，TUI 不包含跨机器直连适配。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261202_2305_desktop-export-zip-mime](bugfix/jiuwenswarm/channels/desktop/B_20261202_2305_desktop-export-zip-mime.md) | B | Windows 桌面端导出 zip 资产保存失败：注册表 MIME 与保存白名单不一致 | CharlesWang2030 | 无独立 D：传输层 MIME 声明与客户端保存白名单的契约对齐修复，无独立设计变更。 |
| [B_20261207_1815_file-project-rail-boundaries](bugfix/jiuwenswarm/B_20261207_1815_file-project-rail-boundaries.md) | B | URL 导入、项目授权根与 Rail 扩展执行边界修复 | wudawei | 无独立 D：本次依据外部 POC F-002、F-003、F-006、F-015、F-016 对现有文件与扩展入口作安全修复，无独立设计文档。 |

<a id="module-jiuwenswarm-server-runtime-marketplace"></a>

## jiuwenswarm/server/runtime/marketplace

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261119_1039_app-hub](features/F_20261119_1039_app-hub.md) | F | Hub 应用分发与本地安装实施 | kdgmpw | 无独立 D：设计输入为仓库外部的《App Hub 应用资产方案设计》与《App Hub 双仓实施方案》，未在 .agents/agent-docs/designs 建立 D 记录。 |
| [F_20261124_1556_app-market-ai-roles](features/F_20261124_1556_app-market-ai-roles.md) | F | 应用市场 AI 角色清单与接入指引 | kdgmpw | 无独立 D：依据对话中确认的 Skill 优化、角色清单及已安装应用详情范围实施，沿用现有发布和应用会话契约。 |
| [B_20261116_2059_hub-package-root](bugfix/jiuwenswarm/server/runtime/B_20261116_2059_hub-package-root.md) | B | Hub 安装把包内子资产 manifest 误判为多个包根 | openjiuwen_ai | 无独立 D：仅修正包根识别的深度判定，不改变 Hub 包格式、安装状态机与 marketplace 契约；无独立设计。 |
| [B_20261130_1519_app-publish-version-authority](bugfix/jiuwenswarm/extensions/app_market/B_20261130_1519_app-publish-version-authority.md) | B | 应用发布版本与入口声明的归属 | kdgmpw | 无独立 D：沿用 S_03 的应用分发与安装契约，补充 #7389 的版本归属规则。 |
| [B_20261201_1050_hub-install-state-lock](bugfix/jiuwenswarm/server/runtime/marketplace/B_20261201_1050_hub-install-state-lock.md) | B | Hub 安装账本读-改-写缺乏跨进程锁导致安装记录丢失 | openjiuwen_ai | 无独立 D：复用同目录 extension_install_state 已有的事务与 portalocker 锁实现，属缺陷修复，无独立设计文档。 |
| [S_03_app-hub-distribution](specs/jiuwenswarm/extensions/app_market/S_03_app-hub-distribution.md) | S | Hub 应用分发与本地安装契约 | kdgmpw | — |

<a id="module-jiuwenswarm-server-runtime-session"></a>

## jiuwenswarm/server/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) | D | NPC 主从会话与按需搜索工具 | kdgmpw | — |
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261103_1501_app-role-session](features/app-role-session.md) | F | 保留基础系统提示的轻量 NPC 会话 | kdgmpw | [D-20261103-1444-app-role-session](designs/active/D-20261103-1444-app-role-session/design.md) |
| [F_20261104_1225_npc-team-member-sessions](features/F_20261104_1225_npc-team-member-sessions.md) | F | NPC 主从会话与成员咨询 | kdgmpw | [D-20261104-1141-npc-team-member-sessions](designs/active/D-20261104-1141-npc-team-member-sessions/design.md) |
| [F_20261130_1419_ag-ui-host-execution](features/F_20261130_1419_ag-ui-host-execution.md) | F | AG-UI 应用调用与客户端工具恢复 | yukuanj | 无独立 D：本仓按 Gateway 与宿主的执行契约实施，当前分支没有对应的独立 D 文档。 |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [F_20261205_0004_session-model-mode](features/F_20261205_0004_session-model-mode.md) | F | 会话 Auto/Manual 选模模式持久化 | slichengsong | 无独立 D：依据 spec-home 的 specs/2026-12-02/01-auto-model-routing.md 实施，该跨仓设计未分配 D 标识。 |
| [F_20261208_1650_server-memory-equivalent-changes](features/F_20261208_1650_server-memory-equivalent-changes.md) | F | Server 首批等价内存优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) |
| [F_20261209_0920_committed-history-memory](features/F_20261209_0920_committed-history-memory.md) | F | 已提交会话历史的读取峰值优化 | kdgmpw | [D-20261208-1641-server-memory-optimization](designs/proposals/D-20261208-1641-server-memory-optimization/design.md) |
| [B_20261125_0115_cron-pin-sidebar-blackhole](bugfix/jiuwenswarm/server/runtime/session/B_20261125_0115_cron-pin-sidebar-blackhole.md) | B | 缺 cron_id 的 cron 执行会话置顶后从侧边栏所有区域消失且无法取消置顶 | CharlesWang2030 | 无独立 D：由缺陷分析归档 JW-78 逆向定位，无独立设计文档；方案取舍（入口拒绝 vs 准入放宽 vs 元数据自愈）记录在本文档决策节。 |
| [B_20261126_0954_native-npc-team-first-turn](bugfix/jiuwenswarm/server/runtime/session/B_20261126_0954_native-npc-team-first-turn.md) | B | 原生 NPC 队伍首轮发言失败 | kdgmpw | 无独立 D：修复现有原生 NPC Team 装配契约。 |
| [B_20261126_1308_session-metadata-corrupted-marker](bugfix/jiuwenswarm/server/runtime/session/B_20261126_1308_session-metadata-corrupted-marker.md) | B | 损坏 metadata.json 的会话在列表中伪装成合法旧会话，团队身份字段静默丢失 | zhangpu | 无独立 D：防御性呈现契约修复，复用 _read_metadata 既有读路径补显式失败状态并在合成层打标、投影层透传，无独立设计文档。 |
| [B_20261126_1628_upload-doc-block-auto-title](bugfix/jiuwenswarm/B_20261126_1628_upload-doc-block-auto-title.md) | B | 会话自动标题被【上传文档】协议块污染 | whds5279 | 无独立 D：修复既有标题生成与上传协议块注入的跨层契约冲突，不引入新方案。 |
| [B_20261127_1143_chat-reply-loss](bugfix/jiuwenswarm/server/B_20261127_1143_chat-reply-loss.md) | B | 修复会话无回复与集群审批后未执行 | kdgmpw | 无独立 D：修复现有对话派发和计划审批流程，依据 Issue #7119 的原始日志与复现。 |
| [B_20261127_1615_team-leader-context-usage](bugfix/jiuwenswarm/server/B_20261127_1615_team-leader-context-usage.md) | B | TokenWeather 在集群会话中缺少主 Agent 上下文用量 | lizhiyuan | 无独立 D：在现有插件用量查询与事件契约上修复集群主 Agent 的归属判断，无独立设计文档。 |
| [B_20261130_1415_windows-project-dir-alias](bugfix/jiuwenswarm/server/runtime/session/B_20261130_1415_windows-project-dir-alias.md) | B | Windows 项目目录尾点/尾空格别名绕过创建查重 | taozhenyu | 无独立 D：对现有项目目录唯一性契约的小范围实现修复，无独立设计文档。 |
| [B_20261130_1510_context-snapshot-lock](bugfix/jiuwenswarm/server/runtime/session/B_20261130_1510_context-snapshot-lock.md) | B | 上下文快照慢刷盘占用会话锁，导致原生消息落盘超时 | 刘瑜 | 无独立 D：修正现有持久化锁的范围，保留快照格式、原生 checkpoint 提交权威及生命周期围栏，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261201_1550_cross-session-reply](bugfix/jiuwenswarm/server/runtime/session/B_20261201_1550_cross-session-reply.md) | B | 跨会话消息的结果只靠目标模型自觉回传，发送方等不到下文 | zhiwen | 无独立 D：在跨会话消息既有设计（单向投递、目标需要回信时自行调用发送工具）之上，新增由平台保证的可选回传；无独立设计文档，取舍记录在本文。 |
| [B_20261201_2100_turn-language-follows-query](bugfix/jiuwenswarm/enterprise/config/B_20261201_2100_turn-language-follows-query.md) | B | 会话语言跟随请求 query，界面语言只控制界面 | whds5279 | 无独立 D：无独立 D；修复既有「UI 语言 / 会话语言」双轨契约的分叉，沿用既有 preferred_language 请求 memo 契约与 UserTurn 信封契约，不新增设计方案。 |
| [B_20261202_0036_closed-document-rejects-messages](bugfix/jiuwenswarm/server/runtime/session/B_20261202_0036_closed-document-rejects-messages.md) | B | 文档关闭后，另一个文档仍能给它的对话发任务 | zhiwen | 无独立 D：会话间消息的既有校验链不变，在发送入口和执行前各加一项文档是否打开的检查。无独立设计文档，取舍记录在本文。 |
| [B_20261202_1702_macos-git-availability](bugfix/jiuwenswarm/server/runtime/session/B_20261202_1702_macos-git-availability.md) | B | 修复 macOS 项目 Git 不可用时的分支名误报 | kdgmpw | 无独立 D：修复现有项目 Git 接口的错误归类，沿用项目与会话管理文档定义的 Git 状态。 |
| [B_20261203_0854_team-reply-history](bugfix/jiuwenswarm/server/B_20261203_0854_team-reply-history.md) | B | 修复集群模式历史恢复丢失轮内回复 | kdgmpw | 无独立 D：沿用既有模型调用和历史恢复协议，补齐团队回复的分段身份。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [B_20261207_1815_file-project-rail-boundaries](bugfix/jiuwenswarm/B_20261207_1815_file-project-rail-boundaries.md) | B | URL 导入、项目授权根与 Rail 扩展执行边界修复 | wudawei | 无独立 D：本次依据外部 POC F-002、F-003、F-006、F-015、F-016 对现有文件与扩展入口作安全修复，无独立设计文档。 |
| [B_20261208_1431_session-list-prewarm](bugfix/jiuwenswarm/server/runtime/session/B_20261208_1431_session-list-prewarm.md) | B | 预热标记目录进入会话列表 | kdgmpw | 无独立 D：恢复现有会话 ID 契约的小范围修复。 |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |
| [S_02_app-role-npc-team](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_app-role-npc-team.md) | S | app_role 的团队 NPC 与轻量咨询契约 | kdgmpw | — |

<a id="module-jiuwenswarm-server-runtime-skill"></a>

## jiuwenswarm/server/runtime/skill

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) | D | 内置 Skill 总目录与按需加载设计方案 | kdgmpw | — |
| [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) | D | 我的技能批量卸载设计方案 | william9200000 | — |
| [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) | D | 技能列表分页查询设计方案 | william9200000 | — |
| [F_20261103_1149_builtin-skill-catalog](features/builtin-skill-catalog.md) | F | 内置能力总目录实施记录 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [F_20261204_1044_my-skills-batch-uninstall](features/F_20261204_1044_my-skills-batch-uninstall.md) | F | 我的技能批量卸载实施记录 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [F_20261204_1551_skills-list-page](features/F_20261204_1551_skills-list-page.md) | F | 技能列表分页查询实施记录 | william9200000 | [D-20261204-1537-skills-list-page](designs/active/D-20261204-1537-skills-list-page/design.md) |
| [B_20261103_0936_skill-action-param-type-validation](bugfix/jiuwenswarm/server/runtime/skill/B_20261103_0936_skill-action-param-type-validation.md) | B | 技能安装/更新/卸载入口参数类型校验缺失修复 | openjiuwen_ai | 无独立 D：三个入口的参数契约（string 标识、boolean force）已由前端 webHttpClient 与 EnterpriseSkillSourcePanel 既有调用形态声明，本次为入口 类型校验层缺失的补接，无独立设计。 |
| [B_20261103_1636_builtin-catalog-upgrade](bugfix/jiuwenswarm/server/runtime/skill/builtin-catalog-upgrade.md) | B | 旧内置技能未归一与应用市场入口不明显 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261116_1412_skill-import-validation-and-list](bugfix/jiuwenswarm/server/runtime/skill/B_20261116_1412_skill-import-validation-and-list.md) | B | 技能导入元数据与 ZIP 路径安全校验修复 | zhangzhongteng | 无独立 D：用户确认统一个人版技能导入和市场安装的元数据校验，并修复 ZIP 原始文件名及路径检查；无独立设计。 |
| [B_20261117_1019_skill-upload-temp-leak](bugfix/jiuwenswarm/server/runtime/skill/B_20261117_1019_skill-upload-temp-leak.md) | B | 技能导入的两阶段上传临时目录永久残留 | mengliang0116 | 无独立 D：两阶段上传缺少文件生命周期归属，属实现缺陷的小范围修复，不引入新的架构设计；接口与生命周期契约记录在本文。 |
| [B_20261124_1214_skill-index-refresh-event-loop-block](bugfix/jiuwenswarm/server/runtime/skill/B_20261124_1214_skill-index-refresh-event-loop-block.md) | B | Skill 安装与索引刷新同步 rglob 扫描阻塞 Worker 事件循环 | Xiangju Zhu | 无独立 D：针对异步事件循环被同步磁盘扫描阻塞的运行时缺陷修复，不改变外部 RPC 协议与 agent-data.json 产物格式，无独立前置设计文档。 |
| [B_20261126_1750_source-skill-display-name-ledger](bugfix/jiuwenswarm/server/runtime/skill/B_20261126_1750_source-skill-display-name-ledger.md) | B | 企业源技能广场改名后账本 display_name 冻结及前后端展示优先级不一致 | meizi6 | 无独立 D：线上缺陷（Issue |
| [B_20261129_1726_builtin-skill-duplicate-install](bugfix/jiuwenswarm/server/runtime/skill/B_20261129_1726_builtin-skill-duplicate-install.md) | B | 外部技能可与内置子技能同名安装 | kdgmpw | [D-20261103-1123-builtin-skill-catalog](designs/active/D-20261103-1123-builtin-skill-catalog/design.md) |
| [B_20261201_1448_skill-uninstall-remove-failure](bugfix/jiuwenswarm/server/runtime/skill/B_20261201_1448_skill-uninstall-remove-failure.md) | B | 技能卸载删除目录失败仍返回成功 | liujiayu75 | 无独立 D：无独立 D；在既有 skills.uninstall 返回契约内补齐删除失败语义，不改变成功路径。 |
| [B_20261201_1627_skill-description-scalar-coercion](bugfix/jiuwenswarm/server/B_20261201_1627_skill-description-scalar-coercion.md) | B | 技能 description 为 YAML 对象时前端渲染崩溃 | gunner_beat | 无独立 D：对 SKILL.md frontmatter 解析契约的坏数据防御补齐，无跨模块契约变化，无独立设计。 |
| [B_20261207_1111_batch-shared-origin](bugfix/jiuwenswarm/server/runtime/skill/B_20261207_1111_batch-shared-origin.md) | B | 批量卸载把共享 local 来源当成唯一身份 | william9200000 | [D-20261204-1016-my-skills-batch-uninstall](designs/active/D-20261204-1016-my-skills-batch-uninstall/design.md) |
| [B_20261207_1715_teamskills-force-remove-failure](bugfix/jiuwenswarm/server/runtime/skill/B_20261207_1715_teamskills-force-remove-failure.md) | B | Team Skills Hub force 初始化删除失败仍返回成功 | liujiayu75 | 无独立 D：无独立 D；在既有 Team Skills Hub init 返回契约内补齐删除失败语义，不改变成功路径。 |
| [S_01_builtin-catalog](specs/jiuwenswarm/server/runtime/skill/builtin-catalog.md) | S | 内置能力目录规约 | kdgmpw | — |
| [S_02_skill-batch-uninstall](specs/jiuwenswarm/server/runtime/skill/S_02_skill-batch-uninstall.md) | S | 技能批量卸载规约 | william9200000 | — |
| [S_03_skill-list-page](specs/jiuwenswarm/server/runtime/skill/S_03_skill-list-page.md) | S | 技能列表分页查询规约 | william9200000 | — |

<a id="module-jiuwenswarm-server-supervisor"></a>

## jiuwenswarm/server/supervisor

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [B_20261107_1505_6226-forwarding-replay](bugfix/jiuwenswarm/server/supervisor/B_20261107_1505_6226-forwarding-replay.md) | B | 历史回放触发转发队列溢出及前端计时不收尾 | kdgmpw | 无独立 D：对现有有界转发及前端终态处理的小范围修复，无独立设计。 |
| [B_20261110_1042_issue6191-ipc-recovery](bugfix/jiuwenswarm/server/ipc/B_20261110_1042_issue6191-ipc-recovery.md) | B | IPC 突发积压与降级就绪重连导致 Runtime 失败 | 刘瑜 | 无独立 D：对现有有界 IPC 和 Runtime 恢复状态机的小范围修复，无独立设计。 |
| [B_20261127_1636_macos-resident-worker-clock-drift](bugfix/jiuwenswarm/server/supervisor/B_20261127_1636_macos-resident-worker-clock-drift.md) | B | macOS 升级后旧 Worker 因创建时间漂移无法退出 | XINCHEN ZHANG | 无独立 D：在现有 Worker HELLO、部署归属和关闭应答契约内修复旧版兼容路径，无独立设计文档。 |
| [B_20261130_2109_worker-failure-history](bugfix/jiuwenswarm/server/supervisor/B_20261130_2109_worker-failure-history.md) | B | Worker 异常退出后保留会话错误提示与侧栏标记 | 刘瑜 | 无独立 D：按 Issue 6794 修复已有失败提示的持久化缺口，沿用现有 chat.error 历史、会话生命周期锁和下一轮清除标记语义，无独立 D。 |
| [B_20261204_1054_worker-fingerprint-retirement-restart](bugfix/jiuwenswarm/server/supervisor/B_20261204_1054_worker-fingerprint-retirement-restart.md) | B | Worker 指纹变化后退役完成仍阻断重启 | 刘瑜 | 无独立 D：修复现有常驻 Worker 替换路径，不改变进程归属验证、IPC 协议或最终关闭的成功标准，无独立设计。 |
| [B_20261204_1057_control-thread-isolation](bugfix/jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](bugfix/jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [B_20261204_2243_worker-lease-release-race](bugfix/jiuwenswarm/server/supervisor/B_20261204_2243_worker-lease-release-race.md) | B | 强制结束 Worker 后立即检查生命周期租约导致替换偶发失败 | zzhang-fr | 无独立 D：只把退役后的租约检查从单次尝试改为在原有截止时间内轮询，不改变进程归属验证、IPC 协议或关闭成功标准，无独立设计。 |
| [S_01_control-thread-isolation](specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md) | S | IPC 控制流线程隔离与业务接收容量 | 刘瑜 | — |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_02_stream-completion-retention](specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md) | S | 驻留 Worker 流完成确认与恢复记录回收 | 刘瑜 | — |

<a id="module-jiuwenswarm-server-utils"></a>

## jiuwenswarm/server/utils

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_1840_diff-git-output-utf8-decoding](bugfix/jiuwenswarm/server/utils/B_20261204_1840_diff-git-output-utf8-decoding.md) | B | DiffService 的 git 输出严格 UTF-8 解码导致变更信息丢失 | openjiuwen_ai | 无独立 D：局部修复对齐同文件与 project_git.py 既有的 errors="replace" 约定，无独立设计。 |

<a id="module-jiuwenswarm-server-worker"></a>

## jiuwenswarm/server/worker

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261123_1801_team-worker-automatic-recovery](features/F_20261123_1801_team-worker-automatic-recovery.md) | F | Worker 换代后自动恢复原 Team 并补足事故取证 | MengHan18 | 无独立 D：按用户确认的故障恢复任务清单实施；沿用现有 Runtime、Session Coordinator、lifecycle 与 SDK 检查点，无独立 D 文档。 |
| [F_20261202_1750_session-state-diagnostics](features/F_20261202_1750_session-state-diagnostics.md) | F | 会话状态、历史恢复与 metadata 写入诊断日志 | douran | 无独立 D：用户明确要求补充现有路径的诊断日志，本次沿用现有状态与投递契约。 |
| [B_20261105_1518_worker-dispatch-slot-accounting](bugfix/jiuwenswarm/server/worker/B_20261105_1518_worker-dispatch-slot-accounting.md) | B | Worker 派发容量排除已返回的 handler | kdgmpw | 无独立 D：按会话中确认的最小修复方案调整 Worker 内部计数。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261130_1426_agent-group-uninstall-session-recovery](bugfix/jiuwenswarm/server/runtime/B_20261130_1426_agent-group-uninstall-session-recovery.md) | B | 专家团卸载后旧会话永久执行中，重装后仍不可对话 | weixin_44262710 | 无独立 D：依据 issue |
| [B_20261202_1713_frozen-management-adapter-imports](bugfix/scripts/B_20261202_1713_frozen-management-adapter-imports.md) | B | 修复冻结包缺失按模块名加载的管理适配器 | jackma547 | 无独立 D：打包配置遗漏动态导入模块的缺陷修复，沿用既有 hidden imports 契约，无独立设计文档。 |
| [B_20261203_1615_team-round-status-owner](bugfix/jiuwenswarm/channels/web/frontend/B_20261203_1615_team-round-status-owner.md) | B | Team 终态恢复与下一轮状态归属修复 | 刘瑜 | 无独立 D：修复既有轮次状态契约的竞态，无独立 D；延续 session.get_metadata、processing_status 和按事件身份恢复的现有约定。 |
| [B_20261204_1057_control-thread-isolation](bugfix/jiuwenswarm/server/ipc/B_20261204_1057_control-thread-isolation.md) | B | 业务阻塞下 ACK 积压和 IPC 心跳隔离补全 | 刘瑜 | 无独立 D：用户明确要求补全 !9604 的 IPC 独立线程隔离；沿既有线程和跨平台传输实现修复，没有独立 D。 |
| [B_20261204_1102_stream-completion-retention](bugfix/jiuwenswarm/server/worker/B_20261204_1102_stream-completion-retention.md) | B | Issue 7768 已结束流恢复记录提前回收 | 刘瑜 | 无独立 D：在已接纳流不重复派发的现有契约内补齐完成确认与回收，无独立设计。 |
| [B_20261207_0902_swarm-request-latency](bugfix/jiuwenswarm/server/runtime/session/B_20261207_0902_swarm-request-latency.md) | B | 修复请求中的重复记忆读取、会话装配与 checkpoint 等待 | kdgmpw | 无独立 D：Issue 7860 沿用输入接纳和原生 checkpoint 恢复契约，收缩前台工作量。 |
| [S_01_control-thread-isolation](specs/jiuwenswarm/server/ipc/S_01_control-thread-isolation.md) | S | IPC 控制流线程隔离与业务接收容量 | 刘瑜 | — |
| [S_01_process-identity](specs/jiuwenswarm/common/S_01_process-identity.md) | S | 受限系统进程身份与 PID 重用校验 | 刘瑜 | — |
| [S_02_stream-completion-retention](specs/jiuwenswarm/server/ipc/S_02_stream-completion-retention.md) | S | 驻留 Worker 流完成确认与恢复记录回收 | 刘瑜 | — |
| [S_04_team-automatic-recovery](specs/jiuwenswarm/server/runtime/S_04_team-automatic-recovery.md) | S | 普通持久 Team 的 Worker 换代自动续跑 | MengHan18 | — |

<a id="module-openjiuwen-agent_teams"></a>

## openjiuwen/agent_teams

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261111-1722-team-goal-config](designs/active/D-20261111-1722-team-goal-config/design.md) | D | Swarm 团队 Goal 配置接入方案 | alan_cheng | — |

<a id="module-packages-jiuwenswarm-office-addin"></a>

## packages/jiuwenswarm-office-addin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_0036_slash-command-plain-notice](bugfix/packages/jiuwenswarm-office-addin/B_20261202_0036_slash-command-plain-notice.md) | B | 侧边栏输入 /plan、/fork 显示红色 COMMAND_UNKNOWN 错误 | zhiwen | 无独立 D：侧边栏把一轮失败映射为提示的既有方式不变，只新增一种普通提示。无独立设计文档，取舍记录在本文。 |
| [B_20261202_1120_wps-closed-document-leaves](bugfix/packages/jiuwenswarm-office-addin/B_20261202_1120_wps-closed-document-leaves.md) | B | WPS 关闭的文档仍挂在打开的文件列表里，名称显示为 null | zhiwen | 无独立 D：文档登记靠侧边栏续租、租约到期即撤销的既有约定不变；WPS 侧边栏在文档关闭后自己停止续租，文档再打开时重新登记。无独立设计文档，取舍记录在本文。 |
| [B_20261204_1500_word-edit-card-undo](bugfix/packages/jiuwenswarm-office-addin/B_20261204_1500_word-edit-card-undo.md) | B | Office Word 中"直接修改"的建议卡片点撤销报"edited since"，撤不回 | zhiwen | 无独立 D：建议卡片用书签记下改动范围、撤销时按书签恢复的既有方式不变，只修正书签覆盖的范围。无独立设计文档，取舍记录在本文。 |

<a id="module-packages-ptc-v8-native"></a>

## packages/ptc-v8-native

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261202_1605_ptc-mode-p0](features/F_20261202_1605_ptc-mode-p0.md) | F | PTC 模式 P0 实施（I-01～I-04：模式矩阵、入口闸门、主进程内嵌 V8 运行时与双通道历史隔离） | yangzequ | [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) |
| [S_01_ptc-runtime-contract](specs/jiuwenswarm/agents/harness/ptc/S_01_ptc-runtime-contract.md) | S | PTC 模式主进程内嵌 V8 运行时、工具面与双通道历史契约 | yangzequ | — |

<a id="module-scripts"></a>

## scripts

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261202-1105-ptc-mode](designs/active/D-20261202-1105-ptc-mode/design.md) | D | JiuwenSwarm PTC（程序化工具调用）模式设计方案（主进程协程 + rusty_v8 内嵌引擎版） | yangzequ | — |
| [F_20261103_1124_sdk-web-retrieval](features/F_20261103_1124_sdk-web-retrieval.md) | F | 接入 SDK Web 质量控制与检索预算 | ShowHsiang | 无独立 D：用户在对话中确认实际搜索案例分析后的调整策略，无独立设计文档。 |
| [F_20261111_1528_unified-observability-config](features/F_20261111_1528_unified-observability-config.md) | F | Team 与单 Agent 可观测性配置统一为 observability 段 | alan_cheng | 无独立 D：用户在会话中确认的配置收敛改动，无独立设计编号。 |
| [F_20261120_1707_multica_acp](features/F_20261120_1707_multica_acp.md) | F | Multica 本地 ACP 运行时接入 | alan_cheng | 无独立 D：DEV-3 的首版接入方案记录在事项讨论中。 |
| [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |
| [B_20261118_1150_memory-frozen-registration](bugfix/scripts/B_20261118_1150_memory-frozen-registration.md) | B | 修复冻结后端中 JiuwenMemory 动态实现漏包 | ToNy_St4rk | 无独立 D：按已确认的发布包故障进行局部打包修复，不改变 Memory 的公共接口或运行时配置契约。 |
| [B_20261125_2150_windows-installer-restore-bootstrap](bugfix/scripts/B_20261125_2150_windows-installer-restore-bootstrap.md) | B | Windows 安装器恢复进程隔离初始化与分派测试修正 | XinchenZzz | 无独立 D：对 Issue 7056 已有恢复事务的局部故障修复及测试适配，没有新增独立设计。 |
| [B_20261130_2035_native-image-input-sdk-context](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261130_2035_native-image-input-sdk-context.md) | B | 原生图片输入在 SDK 常驻任务交接时丢失 | 刘瑜 | 无独立 D：恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。 |
| [B_20261202_1713_frozen-management-adapter-imports](bugfix/scripts/B_20261202_1713_frozen-management-adapter-imports.md) | B | 修复冻结包缺失按模块名加载的管理适配器 | jackma547 | 无独立 D：打包配置遗漏动态导入模块的缺陷修复，沿用既有 hidden imports 契约，无独立设计文档。 |
| [B_20261203_1908_frozen-python-script-import](bugfix/jiuwenswarm/channels/desktop/B_20261203_1908_frozen-python-script-import.md) | B | 桌面 EXE 启动 Python 脚本时恢复同目录导入 | kdgmpw | 无独立 D：局部修复使现有冻结脚本执行入口沿用 Python 的脚本目录搜索行为。 |
| [S_02_web-retrieval](specs/jiuwenswarm/server/runtime/agent_adapter/S_02_web-retrieval.md) | S | SDK Web 检索接入与免费来源配置 | ShowHsiang | — |

<a id="module-server-runtime-agent_adapter"></a>

## server/runtime/agent_adapter

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-server-runtime-mcp"></a>

## server/runtime/mcp

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-server-runtime-session"></a>

## server/runtime/session

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [SDD-0030](designs/proposals/SDD-0030-session-default-equipment/design.md) | D | 全局默认装备（Default Equipment）：新会话自动挂载默认扩展/连接器 | StoneChan_ | — |

<a id="module-tests"></a>

## tests

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261113_1040_del-ut-slim](features/F_20261113_1040_del-ut-slim.md) | F | develop 测试库瘦身第一批：删除 agent-gateway 镜像测试层与死代码副本 | kdgmpw | 无独立 D：基于会话内对 develop 测试库的两轮静态扫描（10 个分组深扫 + 17,316 个用例级 AST 指纹比对）与上游 agent-gateway 仓的逐字节校验，用户在会话中直接确认执行，无独立设计编号。 |

<a id="module-tests-fixtures-ttse_plugin"></a>

## tests/fixtures/ttse_plugin

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |

<a id="module-tests-unit_tests-agentserver"></a>

## tests/unit_tests/agentserver

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |
| [B_20261031_1048_ttse-core-dependent-ut](bugfix/tests/unit_tests/agentserver/B_20261031_1048_ttse-core-dependent-ut.md) | B | 暂时移除依赖未合入 core 工厂能力的插件 UT | xinyang_bali | 无独立 D：用户明确要求暂时删除依赖 core 的相关 UT，不调整依赖或运行实现，无独立 D。 |
| [B_20261116_1701_my-plugin-installed-only](bugfix/jiuwenswarm/server/runtime/B_20261116_1701_my-plugin-installed-only.md) | B | 未安装插件草稿混入我的扩展并显示安装按钮 | lizhiyuan | 无独立 D：用户在本次对话明确确认插件列表归属及按钮策略，属于现有市场行为的小范围修复，无独立设计文档。 |
| [B_20261117_1050_adapter-ut-fixtures](bugfix/tests/unit_tests/agentserver/B_20261117_1050_adapter-ut-fixtures.md) | B | 图片降级提示与付费搜索 UT 的测试替身和断言漂移 | TwZhang | 无独立 D：根据用户提供的 UT 报告修正测试替身及副作用断言，无独立设计。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |
| [B_20261203_2358_expert-batch-metadata-off-loop](bugfix/jiuwenswarm/server/runtime/B_20261203_2358_expert-batch-metadata-off-loop.md) | B | 批量邀请专家团的会话元数据读写移出事件循环 | yuanyujie1993 | 无独立 D：只把 expert_team_batch.py 中已有的同步会话元数据读写移到工作线程（读用 asyncio.to_thread，写在取消时等待完成），不改 team_helpers、锁、协议与读写顺序。 |

<a id="module-tests-unit_tests-common"></a>

## tests/unit_tests/common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261118_1127_tui-env-atomic-write](bugfix/jiuwenswarm/common/config_panel/B_20261118_1127_tui-env-atomic-write.md) | B | TUI 配置保存写回 .env 非原子且静默失败 | taozhenyu | 无独立 D：对齐上游 Web 路径既有原子写契约的小范围修复，无独立设计文档。 |

<a id="module-tests-unit_tests-gateway"></a>

## tests/unit_tests/gateway

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1038_cron-migration-ut](bugfix/tests/unit_tests/B_20261031_1038_cron-migration-ut.md) | B | cron 会话迁移的实时流测试与类清点兼容修复 | kdgmpw | 无独立 D：对现有测试契约和解释器兼容性的小范围修复，无独立设计。 |
| [B_20261124_2055_tui-config-get-contract](bugfix/jiuwenswarm/server/front/B_20261124_2055_tui-config-get-contract.md) | B | TUI config.get 被控制面拦截，返回 Web 面板契约 | taozhenyu | 无独立 D：按通道归还 TUI 自有配置契约的小范围路由修复，无独立设计文档。 |

<a id="module-tests-unit_tests-personal_context"></a>

## tests/unit_tests/personal_context

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1038_cron-migration-ut](bugfix/tests/unit_tests/B_20261031_1038_cron-migration-ut.md) | B | cron 会话迁移的实时流测试与类清点兼容修复 | kdgmpw | 无独立 D：对现有测试契约和解释器兼容性的小范围修复，无独立设计。 |

<a id="module-tests-unit_tests-server"></a>

## tests/unit_tests/server

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261110_1849_group-lock-cancellation](bugfix/jiuwenswarm/server/runtime/B_20261110_1849_group-lock-cancellation.md) | B | 群任务取消期间等待文件锁清理完成 | ShowHsiang | 无独立 D：修复现有群锁的取消清理契约，不新增管理器或调整任务并发策略。 |

<a id="module-tests-unit_tests-server-extensions"></a>

## tests/unit_tests/server/extensions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261031_1006_ttse-runtime-fixture](bugfix/tests/unit_tests/agentserver/B_20261031_1006_ttse-runtime-fixture.md) | B | TTSE runtime UT 使用版本化夹具修复整批 setup error | xinyang_bali | 无独立 D：修复用户报告的 CI 测试数据缺失，保持现有 plugin_runtime v1 与生产默认打包路径，无独立 D。 |

<a id="module-unclassified"></a>

## 未分类

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [README](designs/README.md) | D | 设计资产 | 待确认 | — |
| [REGISTRY](designs/REGISTRY.md) | D | SDD 编号台账 (REGISTRY) | 待确认 | — |
| [legacy-documents](designs/legacy-documents.md) | D | 旧格式设计资料 | 待确认 | — |
| [migration-20261026](designs/migration-20261026.md) | D | 设计文档迁移与跨仓引用 | 待确认 | — |
| [team_expert_group_manifest_design](designs/archive/team_expert_group_manifest_design.md) | D | Team 模式接入专家团 Manifest 加载设计 | 待确认 | — |
| [team_permission_design](designs/archive/team_permission_design.md) | D | Team 模式 Permissions 设计方案 | 待确认 | — |
| [team_plan_design](designs/archive/team_plan_design.md) | D | Team Plan 模式设计文档 | 待确认 | — |
| [team_worktree_isolation_agenttool_cn](designs/archive/team_worktree_isolation_agenttool_cn.md) | D | Team Teammate Worktree Isolation 设计文档 | 待确认 | — |
| [B_20261026_1602_code-multimodal-loading](bugfix/jiuwenswarm/server/runtime/agent_adapter/B_20261026_1602_code-multimodal-loading.md) | B | 配置多模态模型后，Code 未按 Work 规则加载工具 | 待确认 | 待核实 |
| [B_20261026_1602_code-multimodal-loading](bugfix/jiuwenswarm/server/runtime/agent_adapter/code-multimodal-loading.md) | B | 配置多模态模型后，Code 未按 Work 规则加载工具 | 待确认 | 待核实 |
| [B_20261026_1606_issue-5753-session-project-binding](bugfix/jiuwenswarm/server/runtime/session/B_20261026_1606_issue-5753-session-project-binding.md) | B | Issue #5753：普通会话发送消息后混入全局项目目录 | 待确认 | 待核实 |
| [B_20261026_1606_issue-5753-session-project-binding](bugfix/jiuwenswarm/server/runtime/session/issue-5753-session-project-binding.md) | B | Issue #5753：普通会话发送消息后混入全局项目目录 | 待确认 | 待核实 |
| [B_20261026_2035_gateway-contract-collection](bugfix/tests/unit_tests/common/B_20261026_2035_gateway-contract-collection.md) | B | Gateway 拆包后协议契约测试无法收集 | 待确认 | 待核实 |
| [B_20261026_2035_gateway-contract-collection](bugfix/tests/unit_tests/common/gateway-contract-collection.md) | B | Gateway 拆包后协议契约测试无法收集 | 待确认 | 待核实 |
| [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
| [S_01_multimodal-tool-loading](specs/jiuwenswarm/server/runtime/agent_adapter/multimodal-tool-loading.md) | S | Work / Code 多模态工具加载契约 | 待确认 | — |
