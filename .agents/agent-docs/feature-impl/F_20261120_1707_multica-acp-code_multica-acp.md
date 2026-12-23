---
id: F_20261120_1707_multica_acp
title: Multica 本地 ACP 运行时接入
type: F
author: alan_cheng
author_email: chengshuo5@huawei.com
modules: [scripts, docs]
files: ["scripts/run_multica_acp.sh", "docs/en/ACP_Client_Config.md", "docs/zh/ACP插件使用.md"]
designs: [D-20261211-1305-multica-acp-code]
path_time: '17:07'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261120_1707_multica_acp.md 的原日期；固定
  Git 来源见 migration_revision / migration_blob。
path_topic: multica-acp-code_multica-acp
path_date: '2026-11-20'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261120_1707_multica_acp.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: fabb41a22e65597e6025a7a0ba0a86640daaba77
  migration_sha256: d6c9305b44bc99d65626ee1ef1b381bef059d44469eaa037c6b63ab7500d8026
- migration_source: .agents/agent-docs/features/F_20261120_1707_multica_acp.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: fabb41a22e65597e6025a7a0ba0a86640daaba77
  migration_sha256: d6c9305b44bc99d65626ee1ef1b381bef059d44469eaa037c6b63ab7500d8026
migration_source: .agents/agent-docs/features/F_20261120_1707_multica_acp.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: fabb41a22e65597e6025a7a0ba0a86640daaba77
migration_sha256: d6c9305b44bc99d65626ee1ef1b381bef059d44469eaa037c6b63ab7500d8026
---

# Multica 本地 ACP 运行时接入

DEV-3 的首版接入方案记录在事项讨论中。Multica 的自定义 Profile 使用 `kimi` 协议族和本机启动器绝对路径。daemon 探测版本后，以 `acp` 子命令启动适配脚本。脚本将其余参数原样传给当前 checkout 的 `jiuwenswarm-acp`，由它连接已经运行的 Gateway。ACP 和模型配置沿用现有入口。

2026-11-20 在 macOS 验证了启动器版本探测、ACP 初始化、建会话和流式文本回复。两组现有 ACP 测试共 9 项通过。Multica daemon 0.11.1 注册 JiuwenSwarm 0.2.9b5 为在线运行时，冒烟事项 DEV-4 的运行进入 completed，事项收到了 `JIUWEN_ACP_OK`。

首版支持 Linux 和 macOS 启动脚本，在 macOS 上完成实际验证。首版 JiuwenSwarm ACP 声明 `loadSession: false`，跨运行恢复、MCP 配置转发和 Windows 启动未纳入首版验收。此后原生 provider 在 AgentServer 支持持久会话时声明 `loadSession: true`，MCP 配置转发见下节；Windows 启动仍未验证。

## DEV-10 原生 ACP 思考档位与远程 MCP

ACP 桥接进程在新建或加载会话时连接 HTTP、SSE 和 stdio MCP，沿用同一套工具声明、反向调用和会话关闭逻辑。远程请求头由桥接进程直接发送，Gateway 接收工具声明和调用结果。

AgentServer 用当前模型的 core 能力生成 `configOptions`。桥接进程验证并保存客户端所选档位，AgentServer 为该轮构建独立模型配置。选择默认值时沿用原模型配置。切换模型或重新连接后根据当前模型重新协商档位。

macOS 本地 Multica 开发 daemon 的 DEV-15 验收运行使用 DeepSeek V4 Pro 调用了 Streamable HTTP 工具，工具返回标记出现在运行结果中。隔离 AgentServer 与 Gateway 验证了 `max` 和 `off` 到模型 HTTP 请求的映射。自动化测试覆盖选项协商、设置与重置、远程传输和请求头。Multica 界面点选需在主 AgentServer 加载新版代码后验证。

## 单 Agent Code 与简报更新

[最终方案](../designs/proposals/D_20261211_1305_multica-acp-code/design.md)补充了原生 ACP 的新会话默认模式、持久化恢复和简报交付。上文保留首版自定义 Profile 与后续 MCP 接入的验证范围。

Multica 在启动 ACP 前统一将简报写入工作区 `AGENTS.md`，Work 与 Code 都由原生 Harness 加载。模式协商只影响新会话的模式。以下提交和首轮验收记录对应收敛前的联调。

| 仓库 | 实现提交 |
| --- | --- |
| JiuwenSwarm | `905e3227f9` 加载 `AGENTS.md`，`ac44237142` 追加短修订，`8dd85ff3f4` 保持 ACP 跨进程恢复，`a9b633f50d` 支持持久化单 Agent Code ACP 会话 |
| Multica | `ca9a732e3` 消除 ACP 提示中反复下发的环境上下文，`a92900416` 为新会话协商 Code 并写入 `AGENTS.md` |

### 已验证

- **真实使用流程。** macOS 上用本地 Multica API 与 daemon 驱动 JiuwenSwarm、Claude Code 和 Codex。每套运行时完成五轮聊天（初始 A、记住首轮约定、未更新时读 A、原位更新后读 B、再次续聊读 B），以及任务首次执行与 `@` 评论跟进。Multica 数据库确认每个聊天或任务分别沿用同一运行时会话 ID。JiuwenSwarm 聊天与任务均为 `agent.code.normal`，目录与 Multica 工作区一致，回执记录 `AGENTS.md`。
- **模型实际收到的上下文。** 由 JiuwenSwarm 轨迹 SQLite 展开 `gen_ai.input.messages` 和 `gen_ai.system_instructions`，与 `history.jsonl` 的用户消息和工具结果互证。五轮聊天的 7 次模型调用中，每次只有一份完整简报。第 4 轮只新增一条 A→B 的短修订，第 5 轮复用同一条修订。系统提示中没有简报或修订。约 18.7 KB 的任务简报首轮通过文件引用读取，评论跟进复用历史。任务共 32 次模型调用，每次最多一份完整简报。
- **跨进程恢复与兼容。** 独立原生 ACP 客户端退出后，新进程分别加载原 Work、Code 会话并继续提示。Multica 定向用例覆盖兼容旧端、新建 Code、加载 Code 和加载 Work。JiuwenSwarm 251 项定向测试通过，覆盖原生 ACP、Gateway 别名的提示和中断路由、附件变更与压缩重建、目录隔离及模式装配。Multica 的 agent、daemon、execenv 和 repocache 定向测试通过。
- **本地对照证据。** Claude Code 直接读取本机 session JSONL 的 `api-request` 引用及可用的 `api-request-blob`。Codex 直接读取本机 rollout 的 `response_item` 与 `world_state`，可对照会话和文件状态，无法据此还原完整线上模型请求。逐轮结果、会话 ID、原始文件位置和缓存读取 token 保存在本地验收产物 `jiuwenswarm-code-agents-md-e2e.json`。跨进程恢复的根因与早期回归见[故障记录](../bugfix/jiuwenswarm/server/runtime/B_20261211_1117_acp-cross-process-resume.md)。

### 统一为 AGENTS.md 后的复验

- Multica 提交 `bc6d5258a`在真实 Multica 中通过五轮 Code 聊天和两次任务运行（分配与 `@` 评论跟进）。会话回执均记录 `AGENTS.md`，聊天和任务分别沿用自己的会话 ID。轨迹确认 7 次聊天和 31 次任务模型调用各最多出现一份完整简报，聊天只出现一个修订版本。实际用户消息没有内联简报或旧文件引用。
- 独立 ACP 客户端用 `AGENTS.md` 建立 Work 会话并读到 A。关闭客户端、原位更新为 B、重新加载同一会话后读到 B，保存模式仍为 Work。
- Multica 四个相关 Go 包的定向测试和 JiuwenSwarm 十项 ACP、附件测试通过。复验数据保存在本地 `jiuwenswarm-unified-agents-md-e2e.json`。

### ACP 并行会话复验

Gateway 提交 `e506ee5b6` 以通道和原始 ACP 会话 ID 匹配在途请求。新提示替换本会话旧轮，显式取消只中断指定会话。Gateway 的事件携带原请求 ID，ACP 用它把被替换旧轮的 `cancelled` 终态交回旧请求，迟到事件也按原请求归属。

本地 JiuwenSwarm 通过 `PYTHONPATH` 加载 Gateway 工作区候选版本，Multica 测试 daemon 使用同一源码路径启动 ACP 客户端。真实 ACP 实测覆盖单连接双会话并行完成、双客户端并行时单独取消 A，以及同会话新提示替换旧轮。AgentServer 日志确认，双客户端实验中只有 A 收到 `chat.interrupt`。轨迹 SQLite 与 `history.jsonl` 也确认各会话分别见到自己的工作区标记。

Multica 的五轮续聊、任务分配和 `@` 评论跟进均通过。轨迹记录了聊天与任务之间 9 对时间重叠的模型调用。聊天 7 次、任务 26 次模型调用均没有出现另一会话的标记，每次最多一份完整简报。两条流程分别沿用自身会话 ID，且聊天里的简报 A→B 只产生一次修订。逐轮结果、持久会话 ID、轨迹位置和中断路由见本地 `jiuwenswarm-acp-parallel-e2e.json`。

Gateway 193 项定向测试通过。另有一项初始化版本快照在干净基线上同样失败，定向通过数未包含该项。JiuwenSwarm 10 项 ACP 与 `AGENTS.md` 测试通过。

### 版本化简报复验

macOS 本地原生单 Agent Code ACP 使用三个隔离会话完成 18 轮。约 21.8 KB 的长简报首轮交付索引，模型用 `read_project_instructions` 读取首尾区段。约 9.2 KB 的简报在大范围改动后改走索引，后续小改继续按新版索引读取。多段修订场景从 A 连续更新到 E，B、C、D 各追加一条包含两个变更区段的修订，E 达到修订次数预算后收敛为一份当前快照。

通过原生 `command.compact` 实际压缩。轨迹 SQLite 展开压缩后第一笔模型输入，只有一份当前 E 版快照。未变续聊和跨 ACP 进程加载保留同一版本及会话 ID。原始 `history.jsonl` 保留压缩边界与摘要。模型收到的摘要、长程记忆快照和自动检索均未回注旧工作区标记，用户另行交代的会话标记在恢复后仍可答出。定向测试覆盖自动压缩后的重建回调、版本检查、分段读取，以及显式和自动的长程记忆检索过滤。

真实 Multica 使用 `bc6d5258a` 复跑五轮聊天、一次任务分配和一次 `@` 评论跟进。Multica 数据库确认聊天和任务各自复用同一运行时会话 ID，回执均为 `AGENTS.md`。聊天 5 次模型调用各有一份完整初始简报，第 4 轮追加一条修订，第 5 轮复用。任务简报为 18,667 字节，50 次模型调用均通过索引配合按需读取交付，输入中没有完整简报。检查轨迹 SQLite、未截断的 Raw History 模型输入和 `history.jsonl` 后，两条流程均未出现另一条流程的独立标记，实际用户消息未内联简报。一次并行联调遇到本地 Gateway 转发队列达到 256 条，顺序复跑通过。

| 首笔模型调用 | 输入 token | 缓存读取 token |
| --- | ---: | ---: |
| 原生 ACP，E 版未变续聊 | 22,821 | 3,200 |
| 原生 ACP，压缩后首次续聊 | 20,633 | 2,688 |
| 原生 ACP，跨进程恢复后首次续聊 | 21,709 | 3,328 |
| Multica 聊天，A 更新为 B | 17,550 | 2,688 |
| Multica 聊天，B 未变续聊 | 17,885 | 3,200 |
| Multica 任务，评论跟进 | 28,014 | 2,816 |

逐次请求的输入、缓存读取量、版本、会话 ID 和原始证据位置记录在本地 `jiuwenswarm-versioned-agents-e2e.json` 和 `multica-versioned-agents-e2e.json`。定向测试为 108 项通过、1 项跳过。

### 遗留问题与未验证场景

| 项目 | 当前结论 | 后续验证或判定条件 |
| --- | --- | --- |
| 版本化简报、压缩和长程记忆 | 已实测长简报、连续改版、未变续聊、手动压缩和跨 ACP 进程恢复。正常工具仍可以按需读工作区文件。 | 自动达到压缩阈值、旧版部署现场迁移、删除后重建及深层目录切换未做完整端到端。历史记忆中缺少文件来源、且已被改写为不同措辞的旧规则无法可靠追溯。 |
| 重启和混合版本部署 | 已验证 ACP 子进程退出重连。旧版对端是否支持默认 Code 由协商决定，简报始终要求原生 `AGENTS.md` 支持。 | 实际部署中重启 Gateway 或 AgentServer，再加载原 Work/Code 会话并核对历史、模式和工作目录。用支持原生 `AGENTS.md` 的不同发布版本跑真实初始化、续聊和简报更新。 |
| 原生模式和运行环境 | 真实联调覆盖单 Agent Work/Code，其他原生入口主要核对装配与定向测试。 | 补齐 Plan、Team Work/Code 的成员及 Reviewer、PTC、Minimal 的真实模型调用，验证各入口使用自身授权目录。Windows、Linux 及企业多租户或共享工作区部署未参与本次端到端验收。 |
| KV 缓存横向结论 | 已确认 JiuwenSwarm 简报变更没有改写系统提示，且轨迹有缓存 token。系统提示的其他内容仍可能变化。 | 在可比模型、服务端缓存策略、工作负载和输入下拿到三端逐请求指标。现有记录不足以断言缓存命中率或线上请求完全等价。 |
