---
id: D-20261211-1305-multica-acp-code
type: D
title: Multica 原生 ACP 单 Agent Code 会话与工作区简报
slug: multica-acp-code
stage: proposals
status: draft
author: alan_cheng
author_email: chengshuo5@huawei.com
reviewers: []
created: 2026-12-11
updated: 2026-12-11
domain: protocol
modules: [jiuwenswarm/acp, jiuwenswarm/server, jiuwenswarm/agents/harness, multica/server/pkg/agent, multica/server/internal/daemon]
files:
  - jiuwenswarm/acp/provider.py
  - jiuwenswarm/acp/session_protocol.py
  - jiuwenswarm/server/handlers/acp_session.py
  - jiuwenswarm/agents/harness/common/rails/agents_md_prompt_rail.py
  - jiuwenswarm/agents/harness/common/rails/workspace_instruction_memory.py
tags: [acp, multica, code, context]
scope: 原生 ACP 会话模式协商、持久恢复、工作区指令交付
related: []
legacy_path: .agents/agent-docs/designs/proposals/D-20261211-1305-multica-acp-code/design.md
legacy_revision: ca01afe2c372265d281a207d7fdd547d909a7daa
legacy_blob: 3d94c971a09127a789496aa91095415bd9974044
---

# Multica 原生 ACP 单 Agent Code 会话与工作区简报

## 目标与范围

Multica 的聊天续轮和任务评论应沿用同一个运行时会话。简报由 Multica 在任务工作目录原位更新，JiuwenSwarm 在后续调用中使用最新版本。内容未改时无需再次投递。变更追加在会话末尾，使简报更新无需重写长系统提示。单 Agent Code 是支持该能力的对端上 **Multica 新会话**的默认选择。

## ACP 协商与恢复

| 阶段 | 协议与职责 |
| --- | --- |
| `initialize` | 支持持久化 Code 会话的原生 provider 在 `_meta._jiuwenswarmAcpSession` 声明 `codeSession: true`，能力由 AgentServer 提供。 |
| `session/new` | Multica 收到该能力后在同一扩展传 `workMode: "code"`。AgentServer 保存会话 ID、所有者、工作目录、`mode=agent.code.normal` 与 `work_mode=code`。其他 ACP 客户端可继续沿用原默认模式。 |
| `session/load` | 从已保存的会话读取模式及工作目录。Code 和 Work 使用同一工作区指令文件，文件交付独立于模式协商。 |
| 提示及中断 | Gateway 透传原始 ACP 会话 ID。AgentServer 核对保存的所有者、客户端、通道和 Code 模式后，将 Gateway 内部别名解析为持久会话 ID，从会话元数据恢复路由和目录。 |

Multica 在启动 ACP 前统一把简报写入工作目录的 `AGENTS.md`。受管标记只覆盖 Multica 自己的区块，保留同文件中的用户内容，并沿用本地工作树的文件保护和上下文回执。简报通过 JiuwenSwarm 原生加载，ACP 用户消息只携带该轮的任务内容和必要的会话连续性提示。部署版本须包含工作区 `AGENTS.md` 原生加载能力。ACP 进程的握手与已有会话的生命周期解耦，故障原因和修复见[跨进程恢复记录](../../../bugfix/jiuwenswarm/server/runtime/B_20261211_1117_acp-cross-process-resume.md)。

## 工作区指令与历史

原生 Harness 用 `AgentsMdPromptRail` 在模型调用前检查当前执行已绑定的工作目录。它在项目边界内从当前目录向上查找最近的 `AGENTS.md`，限制符号链接的解析范围。团队成员和 Reviewer 使用自身绑定的目录。原有 `AGENT.md`、`CLAUDE.md` 和 `JIUWENSWARM.md` 继续由各自的加载路径管理，`AGENTS.md` 使用独立附件区段。外部 BYO Harness 由其自身的加载机制决定。

| 文件状态 | 会话处理 |
| --- | --- |
| 首次加载，附件标题与正文合计不超过 12,000 字符 | 在附件历史写入完整快照，记录路径和文件 SHA-256。 |
| 路径及内容未变 | 复用已有附件历史，无新增消息。 |
| 同一文件小幅更新 | 有完整快照时，在末尾追加一条带版本号的多段差异。差异最多 1,200 字符，省略区段间未变行。 |
| 首版过长、变更过大，或上版按索引交付 | 投递当前版本和区段索引。需要正文时，使用 `read_project_instructions` 按版本和行号读取。每次最多 40 行、4,000 字符，超长行可续读。 |
| 文件切换、删除、压缩、快照丢失或达到修订预算 | 将活跃模型上下文中的旧指令快照和修订换成当前快照或索引。文件已删除时交付撤销说明。最多保留 3 次修订，累计修订正文上限 3,600 字符。 |

指令消息带独立来源标识，普通续轮沿用已发前缀，修订追加在当轮。重建会改变历史输入前缀，缓存读取量以实际模型用量为准。原始审计历史继续保留，结构化快照与区段读取结果从长程记忆提炼输入剔除。自动预取和显式长程记忆检索也会过滤可识别的旧文件规则。

## 验收口径

- 通过真实 Multica daemon 完成聊天首轮、未变续轮、原位更新、再次续轮，以及任务分配和 `@` 评论跟进。核对数据库中的会话 ID、工作目录、模式、上下文回执，并验证实际新生成的智能体评论。
- 在两个 ACP 进程间加载同一会话，核对 Code 与 Work 的持久模式和工作目录。覆盖未声明能力、旧会话加载以及 Gateway 别名路由。
- 用会话轨迹 SQLite 展开实际模型调用输入，配合 `history.jsonl` 核对完整简报份数、变更追加次数、系统提示和工具读取。Claude Code 读取本地 session JSONL 的 API 请求记录，Codex 读取本地 rollout。比较缓存收益时需另取可比的模型和请求级用量。
- 具体验收结果、已知问题及待验场景见 [Multica ACP 实施记录](../../../feature-impl/F_20261120_1707_multica-acp-code_multica-acp.md#单-agent-code-与简报更新)。
