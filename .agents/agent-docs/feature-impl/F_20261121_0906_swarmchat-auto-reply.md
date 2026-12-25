---
id: F_20261121_0906_swarmchat-auto-reply
title: SwarmChat 群成员自动判断回复实施记录
type: F
author: weichenhao
author_email: weichenhao3@huawei.com
modules: [jiuwenswarm/server/runtime, jiuwenswarm/server/jiuwenmate, jiuwenswarm/agents/swarm, jiuwenswarm/channels/web/frontend]
files: [jiuwenswarm/server/runtime/group_auto_reply.py, jiuwenswarm/server/runtime/group_service.py, jiuwenswarm/server/runtime/agent_adapter/team_helpers.py, jiuwenswarm/server/jiuwenmate/swarmchat/bridge.py, jiuwenswarm/agents/swarm/group_turn.py, jiuwenswarm/server/agent_ws_server.py, jiuwenswarm/channels/web/frontend/src/features/groupChat/AutoReplySettings.tsx, jiuwenswarm/agents/swarm/group_execution.py, jiuwenswarm/agents/swarm/group_chat.py, jiuwenswarm/channels/web/frontend/src/features/groupChat/state.ts]
designs: [D-20261120-1701-swarmchat-auto-reply]
path_time: 09:06
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261121_0906_swarmchat-auto-reply.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: swarmchat-auto-reply
path_date: '2026-11-21'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261121_0906_swarmchat-auto-reply.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 864e6fc1a285954be03b51d5682871521a171b0d
  migration_sha256: 7ea44e1c39b7a544035b36838718a3159744ed0b7646e178d570d2bc7c843073
- migration_source: .agents/agent-docs/features/F_20261121_0906_swarmchat-auto-reply.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 864e6fc1a285954be03b51d5682871521a171b0d
  migration_sha256: 7ea44e1c39b7a544035b36838718a3159744ed0b7646e178d570d2bc7c843073
migration_source: .agents/agent-docs/features/F_20261121_0906_swarmchat-auto-reply.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: 864e6fc1a285954be03b51d5682871521a171b0d
migration_sha256: 7ea44e1c39b7a544035b36838718a3159744ed0b7646e178d570d2bc7c843073
---

# SwarmChat 群成员自动判断回复实施记录

## 关联依据

- 设计：`D-20261120-1701-swarmchat-auto-reply`（草稿，未经评审；需求方在 2026-11-21 要求开始实现）。core 侧为 agent-core 的 `D-20261121-0832-group-member-notification`。
- spec：`S_02_colleague-swarmchat` 新增“自动判断回复”一节。
- 日期：2026-11-21。
- 实际实施范围：群级判断配置与成员回复规则、判断与通知模块、三类成员的送达、恢复与停止、群轮次校验、前端设置与状态展示、中英文使用说明。

## 决策归属与关系

新决定。`S_02` 中“只处理结构化 mentions 指向同事的公开消息”的适用范围缩小为没有通知的消息；同事的预留、去重、接力预算与投递不变。

## 上下文与跨边界影响

未 @ 的用户消息被 core 接受后，`team_helpers` 调度后台判断；判断结果写入 `auto_replies.json`；同事经桥接进入同事调度器，专家与专家团代理经 core 通知入口被启动并读到该消息；`group_turn` 依据同一份记录承认该轮；前端从群历史响应与 `group.auto_reply.updated` 读取结果。
依赖 agent-core 工作区中未提交、未发布的通知入口；本仓固定的 core 版本没有该入口。

## 实际实现与开发决策

- `group_auto_reply.py`：`schedule` 创建后台任务；`judge` 在按消息的锁内写 `pending`、调用模型、保存结果；`deliver` 按成员类型送达并逐成员标记；`recover_group` 重送未送达的通知并处理中断的判断；`stop` 取消任务、丢弃未送达通知（core 撤回已于 2026-11-23 删除，见下文）。
- 判断模型复用 `ModelSelectionResolver` 与 `build_model_from_selection`，并套用诊断模块对请求参数的清理，避免把 `reasoning_level` 等内部字段传给厂商 SDK。
- 同事通知通过 `register_colleague_notifier` 由桥接注册，运行时模块不反向依赖 JiuwenMate。
- 恢复没有做成独立的启动任务，而是挂在三个已有时机：运行时就绪、同事 5 秒补扫、同一群的下一次判断。
- 被 core 以 `ValueError` 拒绝的通知标为已丢弃，不重试。

## 与设计的偏差

- 设计 5.3 的 `group.member.update` 没有新增。网关对 Web 请求方法有固定放行清单（`agent_gateway` 的 `app_web_handlers.py`），新方法需要另发网关版本；成员回复规则改由已放行的 `group.update` 的 `reply_rules` 字段提交。
- 设计写 `members[].reply_mode`，实际在群公开信息顶层返回 `reply_rules`，成员条目不变。既有测试对成员公开字段做精确比对，成员条目也参与建群与加人的请求比对。
- 设计 5.11 的界面是成员详情里的两张单选卡片。现有界面没有成员详情页，实际在群设置面板增加“自动判断回复”区：总开关、判断模型下拉、每个成员一个开关。
- 设计 5.10 的 `recover` 在“服务就绪后执行一次”，实际见上一节。
- 以上偏差未回到设计阶段确认。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-11-21 V-01 至 V-07、V-11 部分、V-13 | 工作区未提交改动，基线 a40146121；`PYTHONPATH` 前置本地 agent-core 工作区；Python 3.11.14 | `python -m pytest tests/unit_tests/server/test_group_auto_reply.py --no-cov` | 17 项通过 | 模型、core 后端、同事调度器为替身 |
| 2026-11-21 群配置、群轮次、同事通知、群取消及相邻回归 | 同上 | `python -m pytest tests/agents/swarm/test_group_turn.py tests/unit_tests/server/jiuwenmate/test_swarmchat_recovery.py tests/unit_tests/server/test_group_service.py tests/unit_tests/server/test_group_requests.py tests/unit_tests/server/test_group_auto_reply.py --no-cov` | 163 项通过 | 无 |
| 2026-11-21 大范围回归对比 | `tests/unit_tests/server`、`tests/agents/swarm`、`tests/unit_tests/agentserver`，`-n 6`；基线为 `git archive HEAD` 导出的干净目录 | 同一命令分别在基线目录与工作区运行 | 基线 64 项失败；工作区 15371 通过、106 项失败，其中 52 项只在工作区失败，全部位于 agentserver 的 worker / IPC / 权限 / 技能用例及 1 项扩展包用例，群聊与同事用例无失败 | 工作区含未跟踪与被忽略文件，两目录不等价 |
| 2026-11-21 上述 52 项的归因 | 把本次改动的 10 个后端与测试文件叠加到干净基线目录，重跑涉及的 16 个测试文件，`-n 4` | `xargs python -m pytest --no-cov -n 4 < files.txt` | 这 52 项无一复现；该目录剩余 26 项失败均在基线失败清单内 | 未定位工作区中导致这些用例失败的具体文件 |
| 2026-11-21 V-08 | 前端工作区 | `npm run test:group-chat`、`npm run build` | 42 项通过；构建通过 | 设置组件与消息下方状态没有组件测试 |

不使用本地 agent-core 时（仅本仓 `.venv` 的固定版本），`test_group_auto_reply.py` 有 15 项因导入 `openjiuwen.symphony.discovery.CAPABILITY_SEARCH_TOOL_NAME` 失败；该错误来自 `.venv` 中的 core 与本仓代码不匹配，与本次改动无关，但说明这些测试目前只能在前置本地 core 的环境下运行。

### 可见行为、副作用与证据有效范围

- 判断模型实际收到的内容由单测断言：系统段含自动成员的名称、类型与简介，不含仅被 @ 时回复的成员；工具参数的成员枚举只含自动成员；上文不含当前消息。
- 没有任何真实模型调用、真实运行时或浏览器页面验证。小模型是否稳定产生工具调用、专家被通知后是否实际公开回复、判断耗时、界面观感均无证据。
- 没有截图。

## 验证结论

- 已证明范围：判断的触发条件、一次性、结果校验、分路径送达、恢复、停止、历史清空后的隐藏；群配置的读写与旧数据缺省；被通知成员的群轮次；前端占位逻辑。
- 未覆盖的承诺：设计 V-09（真实 core 上专家被通知后启动并回复）仅在 core 侧以 DAO 与处理器验证；V-10 真实模型端到端未执行；V-12 仅在 core 侧覆盖。
- 可支持的交付判断：可进入联调，不可直接发布。前置是发布 core 通知入口并更新本仓固定版本。

## 真实联调（2026-11-23）

环境：本机调试服务，数据根 `~/.jiuwenswarm`，`PYTHONPATH` 前置本地 agent-core 工作区（含未提交的通知入口）；经 Vite 开发服务器（5174）访问页面；模型 DeepSeek-V4-Pro。默认模型 deepseek-v4-flash 在供应商侧返回 402 余额不足，未使用。
重启时 `jiuwenswarm-start debug` 执行的 `uv sync` 使 `.venv` 中 `openjiuwen-e2a` 只剩元数据、缺少 `e2a` 包，服务无法启动；按锁定版本重装该包后恢复。旧的常驻 worker 未被 `jiuwenswarm-stop` 停掉，手动结束后新服务才使用新代码。

在页面新建群“自动回复联调”（`web_1a20607f458_0fe332de6f05`：活动策划助手、设计专家团、小九），群会话模型选 DeepSeek-V4-Pro，判断模型为跟随群会话模型。实际结果：

| 用户消息 | 判断结果（耗时） | 成员行为 |
| --- | --- | --- |
| 你好 | 通知小九（7.0 秒） | 小九约 16 秒时回复 |
| 帮我策划一场 20 人的团队秋游活动… | 通知活动策划助手（4.3 秒） | 专家经 core 通知被启动，约 35 秒时公开回复 |
| 好的，谢谢 | 通知小九（2.8 秒） | 同事请求以 ignored 结束，未回复 |
| 给一个咖啡店 logo 选配色… | 通知设计专家团（4.7 秒） | 专家团代理约 30 秒时公开回复，未形成组织执行 |
| @活动策划助手 用一句话说说秋游要带什么 | 未判断 | 被 @ 的专家回复 |
| 你好，在吗（小九已改为仅被 @ 时） | 通知活动策划助手（8.6 秒） | 理由写的是“暂不需要该成员响应”，属于模型误用工具 |

- `history.jsonl` 中全部未 @ 的用户消息 `mentions` 为空，带 @ 的那条只含用户所选成员；`auto_replies.json` 有 5 条记录且均已送达；重启后页面恢复出这 5 条判断结果。
- 设置面板的总开关、判断模型下拉、成员开关均可用并持久化。
- 重启后的服务日志中没有自动判断相关的异常。

联调中的修改：
- 前端竞态：发送后的刷新若在判断完成前发出，会用过期的 `pending` 覆盖已推送的结果，界面要等下一次 10 秒轮询才更新。刷新结果不再把非 `pending` 的状态降回 `pending`；修复后第四条消息在 5.7 秒时显示结果。
- 被通知的成员可以选择不回复，此时没有终态信号，等待占位会一直显示。对自动判断产生且尚无执行的占位加 3 分钟时限（`AUTO_REPLY_WAIT_MS`），被 @ 的占位不变。
- 判断提示词与工具描述补充“每次调用都会唤醒成员，不要为了说明不需要而调用”。用真实模型对 5 条消息各调用 2 次复测：寒暄类稳定通知一位成员、闲聊不通知、职责内问题通知对应成员；“好的，谢谢”一次不通知、一次仍以“无需进一步回复”为理由通知。

### 补测（2026-11-23，同一测试群）

| 场景 | 做法 | 实际结果 |
| --- | --- | --- |
| 一次通知多位成员 | 一条消息同时包含物资分工与海报配色两件事 | 判断模型通知活动策划助手与设计专家团；专家团约 44 秒、专家约 110 秒时各自回复；无组织执行 |
| 旧格式群 | 手工删除 `group.json` 的 `auto_reply` 与 `reply_rules` 后发送未 @ 消息 | 按默认开启判断，小九被通知并回复 |
| 整群停止 | 发送后约 1.8 秒经 `chat.interrupt`（intent=cancel）停止 | 请求被接受；判断被取消，记录为 failed / stopped，无成员被唤起 |
| 判断失败 | 判断模型单独设为余额不足的 deepseek-v4-flash | 约 1.4 秒显示“未能自动判断由谁回复，可 @ 成员”，无成员被唤起 |
| 关闭总开关 | 在设置面板关闭后发送未 @ 消息 | 不产生判断记录，无成员回复 |
| 重启后恢复 | 停服后把一条记录手工改为“已决定、未送达”，重启；运行时未激活时保持未送达；随后一条 @ 消息激活运行时 | 运行时就绪后通知被送达，活动策划助手回复了那条较早的消息 |

补测中的修改：
- 网关转发 `group.auto_reply.updated` 时只保留事件标识，状态与成员字段被剥离，前端此前实际依赖 10 秒轮询显示结果（先前记录的“修复后 5.7 秒显示”是刷新时机的巧合）。前端改为收到事件后读取一次群历史头部取得结果。该修改后的显示时延未重新测量。
- 停止时把判断中的记录标为失败后同步发布事件。

未实测：单独配置可用的小模型作判断模型及其耗时、升级前真实存在的群（仅以删除字段模拟）、群页面上没有整群停止按钮（停止经其他入口的 `chat.interrupt` 触发）。

### 同事请求卡住的排查（2026-11-23）

现象：10:06 重启后，为激活群运行时发送“@小九 回一个“收到”即可”，同事请求停在 dispatched 约 13 分钟。
已证实：
- 参与判定调用正常返回；随后的主流式调用（DeepSeek-V4-Pro，12 个工具）报 `stream frame timeout: stage=first_token, timeout=300.0s, chunk_count=0`，进程内自动重试两次，每次同样等满 300 秒。
- 卡住期间从进程外对同一模型做非流式、流式、流式加 12 个工具的最小调用，均在 3 秒内返回。
- 经 `chat.interrupt` 停止后请求以 cancelled 结束；之后同一会话中不带 @ 由小九回复的消息、@小九 的消息、原样重发的同一句话都正常回复（8 至 20 秒）。
- 再次重启后，第一条 @小九 的消息 18 秒回复。
结论：未能复现，原因未查明。已排除 @ 路径本身、消息内容、“重启后首次执行”以及模型端点整体不可用。该请求走的是原有的提及路径，判断与通知代码不在其调用链上；卡住发生在同事执行内部的模型流式调用。未取得当次请求的消息内容（模型日志不记录消息体），因此不能排除当时会话上下文的影响。
与本次改动的可能关联只有时间上的重合：卡住时群运行时刚就绪，恢复流程正在向专家送达通知。没有证据表明两者有因果关系。

### 停止状态与停止按钮（2026-11-23）

- 整群停止时，判断中的记录改记为独立的 `stopped` 状态，页面显示“已停止，未判断由谁回复”，不再与判断失败共用文案。该状态是终态，恢复流程与重复请求都不会重新判断。
- 群聊页面在有判断进行、有成员等待回复或有执行未结束时，在发送按钮旁显示停止按钮，点击发送 `chat.interrupt`（intent=cancel, mode=team）。
- 停止成功后，停止时刻之前发出的消息下、没有执行卡片的等待占位不再显示（仅当前页面有效，刷新后由服务端状态决定）。这一条超出了需求方点名的两项，是为了让停止按钮点击后能消失。
- 验证：后端相关 142 项、前端群聊 42 项通过，构建通过。页面实测两次：判断进行中点击停止，显示“已停止”且无成员回复；专家被通知并显示等待占位后点击停止，占位与按钮消失，45 秒内无回复。空闲时不显示按钮。未测执行卡片运行中的停止与多成员同时回复时的停止。

### 第二次同事请求卡住（2026-11-23 10:47）

需求方在新群（`web_1a2064c62e2_96a6178c1e36`）发送“你好”，判断在 4 秒内通知小九并已送达，之后无回复。同事请求停在 dispatched，尚无执行事件；卡在参与判定的非流式模型调用（10:47:00 发出，至 10:56 未返回）。
10:53 至 10:56 从进程外对 DeepSeek-V4-Pro 端点做了 7 次最小对话调用（含 4 次并发），全部在 25 至 30 秒超时；同一地址的 `/v1/models` 在 0.08 秒内返回 401。结论：端点可连通，但对话补全在该时段不响应，同事请求因此挂起。判断调用本身在 10:46:56 至 10:47:00 正常完成，说明端点是在其后停止响应的。
这与上午那次卡住的表现一致（模型调用无返回），但上午那次卡住期间进程外调用曾成功，两次是否同一原因未能确认。图像能力探测调用（温度 0、无结束日志）曾被怀疑，已排除：它有 5 秒超时且关闭了观测日志。

### 不带 @ 的实质性任务（2026-11-23 11:22 起，端点恢复后）

同一测试群，DeepSeek-V4-Pro。
- 第一次发送“帮我做一份完整的 30 人团建活动方案，写成 Markdown 文档交付给我…”：判断调用 15 秒超时，记为 failed，无成员被唤起（端点仍不稳定，同时段 3 次进程外探测 3.0 至 5.7 秒返回）。
- 原样重发：5 秒内通知活动策划助手。专家先 `write_file`，再调用 `send_file_to_user` 被拒，随即在 11:25:19 发出一条不带附件、声称“已发送”的文字回复；之后查环境变量、读文件、检索源码，约 3 分钟后调用 `start_group_task` 开出任务卡片，11:28:07 以带附件的消息交付 `30人团建活动方案.md`。从发送到交付约 3 分 45 秒，群里出现两条回复，其中第一条的“已发送”不属实。
- 对照：随后发送“@活动策划助手 帮我做一份完整的 20 人年会活动方案…”，专家 `write_file` 后立即 `start_group_task`，37 秒交付附件。
结论：不带 @ 的消息可以触发任务卡片与文件交付，`mentions` 仍为空。两次的差别不能归因于是否带 @：对照发生在同一成员会话中、紧随第一次之后，专家已在第一次中摸索出流程。未在全新会话中先做带 @ 的对照。专家的工具配置中两种情况下都包含 `swarm.group_start_task`。

### 全新会话对照（2026-11-23 11:36 起）

新建两个只含活动策划助手的群，模型 DeepSeek-V4-Pro，首条消息为同一任务（30 人团建方案，Markdown 交付）。

| 群 | 首条消息 | 第一条回复 | 带附件交付 | 工具调用顺序 |
| --- | --- | --- | --- | --- |
| A `web_1a206782185_d80a4563750f` | 带 @ | 111 秒，无附件，称“文件已单独发送” | 143 秒 | write_file → group_send_message 带附件被拒 → send_file_to_user 被拒 + 文字回复 → start_group_task → 带附件交付 |
| B `web_1a2067c82e9_a8e56a746789` | 不带 @（判断 5.1 秒后通知） | 106 秒，无附件，称“已交付，请查收” | 139 秒 | write_file → send_file_to_user 被拒 + 文字回复 → start_group_task → 带附件交付 |

结论：两种路径的行为与耗时基本相同，都先发一条不带附件却声称已交付的回复，再开任务补交付；两次都生成了任务执行且状态为 completed。此前那次 3 分 45 秒的绕路不是通知路径造成的。每组只有一个样本。
该“先声称已交付、后补附件”的行为在带 @ 的原有路径上同样出现，属于专家交付流程的既有问题，本次未修改。

### 专家文件交付流程修复（2026-11-23）

问题（既有，带 @ 与不带 @ 都出现）：专家写完文件后调用 `send_file_to_user` 被拒，同一步里发出一条不带附件、声称已交付的文字回复，之后才开任务补交付。
修改（`jiuwenswarm/agents/swarm/group_execution.py`）：
- `group_send_message` 带 `attachments` 而没有 `execution_id` 时，自动为该成员登记（或复用其未完成的）执行并作为任务结果交付，不再要求先调用 `start_group_task`。专家团代理仍被拒绝并引导到 `run_team`。
- 同一模型步内 `send_file_to_user` 被拒后，不带附件的 `group_send_message` 也被拦截，提示把文件放进 attachments 一并发送；下一步模型调用时复位。
- 拒绝文案与规则文本明确“文件未送达，成功前不要声称已发送”。
验证：`tests/unit_tests/server/test_group_execution.py` 新增 3 项；该文件与 `tests/agents/swarm` 共 705 项通过、2 项失败（`test_manifest_catalog`、`test_swarm_assembly` 各 1 项，均在改动前的基线失败清单中）。
页面实测：新建群“对照C-修复后”（`web_1a206862bad_2cd969f62b03`），不带 @ 发同一任务。专家 write_file → send_file_to_user 被拒 → 一次带附件的 group_send_message 即交付；75 秒交付（修复前 139 至 143 秒），群里只有一条带附件的回复，执行记录为 completed。单个样本；未在修复后重测带 @ 路径，也未实测“不带附件的回复被拦截”这一分支（本次模型没有走到）。

### 任务卡片出现时机（2026-11-23）

需求方指出修复后任务卡片在完成时才出现。原因是上一节的“带附件自动登记执行”：卡片在交付那一刻创建并立即完成，标题为自动生成的“Deliver …”。与是否带 @ 无关。
修改（替代上一节的第一条，其余两条保留）：
- 撤掉自动登记；带附件而没有 `execution_id` 的 `group_send_message` 返回“先调用 start_group_task”的提示。
- 单个专家（`agent_template`）在没有进行中的执行时调用 `write_file` / `edit_file` 被拒，提示先开任务。专家团代理、AI 同事不受影响。
- 既有测试 `test_individual_expert_keeps_file_tools` 原断言专家可直接使用写文件工具，按新规则改为“开任务后可用”。
验证：`test_group_execution.py`、`tests/agents/swarm`、`test_group_auto_reply.py` 共 723 项通过，2 项为基线失败。
页面实测：新建群“对照D-先开任务”（`web_1a2070c96a1_be776a6fba6a`），不带 @ 发同一任务。卡片在 102 秒出现，标题为专家所写的任务说明，状态进行中；131 秒带附件交付，群里只有一条回复。卡片出现前约 95 秒没有任何工具调用记录，时间花在模型调用上（当日端点响应不稳定），未单独测量。单个样本，未重测带 @ 路径。

### 判断超时调整（2026-11-23）

需求方在一个三成员群里对同一条消息连发四次：前三次判断在 15 秒超时（failed / TimeoutError），第四次 14.2 秒返回并通知活动策划助手。当日 DeepSeek-V4-Pro 端点响应慢，早些时候同类判断为 3 至 8 秒。
按需求方要求把 `JUDGE_TIMEOUT_SECONDS` 从 15 调为 30。代价：端点不可用时失败提示最晚 30 秒才出现。调整后未在慢端点下重测。

### 重启后群聊列表为空（2026-11-23）

现象：服务重启后侧栏只剩同事会话，群聊全部不显示。群数据完好（磁盘上 11 个 `group.json`，直接调用 `GroupService.list` 与页面内直接请求 `group.list` 均返回正常），请求的用户身份未变。
根因：页面加载时浏览器的客户端声明切换会以 `CONTEXT_CHANGED`（文案“请求已取消”）中止在途请求；`useGroupDirectory.reload` 把它当作失败且不重试，列表保持为空，错误只出现在未打开的编辑/删除弹窗里。既有问题，非本次功能引入；同事会话列表不受影响。此前记录的“重启后页面停在请求已取消”是同一原因。
修改：`useGroupDirectory.reload` 遇到该错误时等待声明切换完成后重读一次，沿用 `extensionsV2Api` 的 `isTransientManagementError` / `waitForClientContext`。
验证：预览页面修改前刷新两次均复现（列表为空、目录错误为“请求已取消”）；修改后刷新一次，5 个群全部显示且无错误。前端群聊测试 42 项、类型检查、构建通过。只验证了一次刷新；未在服务重启的瞬间验证，也未验证需求方浏览器身份下的列表。

### 被通知的同事仍可能不回复（2026-11-23）

现象：需求方在群 `web_1a207303ad3_050b872eed2c` 发“1”，判断通知小九，界面显示“已通知 小九 回复”，但小九没有回复。
根因：同事执行前有自己的参与判定（agent-core `persistent_agent/execution/participation.py`），只有消息的 `mention_ids` 含该同事时才强制回应；通知路径不改写 @，于是小九的参与判定以“单字符、意图不明”为由 ignore，请求以 ignored 结束。专家与专家团代理经 core 通知被视为寻址，不经过这一层。
修改：`ColleagueGroupBridge._submit` 在通知路径下，只在交给同事的输入中把该同事加入 `mention_ids`；群消息本身的 mentions 不变。新增测试覆盖通知时加入、@ 时不重复、原消息不变。相关 41 项通过。修改后未在页面重测“1”。
另：在该群上下文中用真实判断模型抽样（每条 3 次）：“1”3 次都通知小九，“谢谢”1 次，“好的”0 次，“嗯嗯”2 次。判断模型可以返回“无需成员回复”，但在刚与某成员对话后，对简短追问倾向于继续通知该成员。

### 删除 core 撤回入口（2026-11-23）

需求方决定删除 core 的 `cancel_group_notifications`，原因是群聊页面已无整群停止入口。`group_auto_reply.stop` 不再调用 core；整群取消仍会取消进行中的判断、把尚未送出的通知标为已丢弃，但已交给 core 的通知不再撤回，被通知的专家之后仍可能回复。相关测试 102 项通过；core 侧见 `F_20261121_0906_group-member-notification`。

### 判断提示词调整（2026-11-23）

按需求方要求，在判断提示词中加入按顺序的判定规则：成员刚向用户提问且本条是回答时通知该成员；仅确认、致谢、同意、收尾或过短过模糊的消息（单个数字、字母、表情、符号）不通知；用文字的开场寒暄通知一位最合适的成员；其他请求按职责通知；“刚聊过”本身不构成通知理由。
真实模型（DeepSeek-V4-Pro）在群 `web_1a207303ad3_050b872eed2c` 的成员名单下各判断 3 次，括号内为通知次数：

| 上下文 | 调整前 | 调整后 |
| --- | --- | --- |
| 实际群（小九刚问过口味、人数、预算） | “1”(3) “谢谢”(1) “好的”(0) “嗯嗯”(2) | “1”(0) “谢谢”(0) “好的”(0) |
| 无上文 | 未测 | “1”(2) “谢谢”(0) “你好”(3，均为小九) |
| 小九陈述后未提问 | 未测 | “1”(1) “谢谢”(0) |
| 实际群，正常请求 | — | “那就吃牛肉面吧，附近有推荐吗”(3，小九) “帮我做一份团建海报的配色方案”(3，设计专家团) |

确认与致谢类稳定判为无需回复，寒暄与正常请求不受影响。单个“1”仍不稳定：无上文时 3 次中 2 次通知；而在小九刚问过人数时 3 次都不通知（此时“1”可能正是回答）。单个符号类消息的结果取决于模型，本次不再继续调整。只用一个模型、每条 3 次，未在页面上重测。

### 移除按成员的回复规则（2026-11-23）

需求方决定一个群只保留一个总开关。此前按需求方确认保留的逐成员开关（设计评审记录 2026-11-20）被本次决定替代；设计文档未同步修订。
删除：`reply_rules` 的读写、校验与公开投影，`group_auto_reply` 中的 `reply_mode` / `auto_members`，前端成员开关、类型、样式与文案。判断候选改为群内全部成员；送达前只复核名册与群开关。旧 `group.json` 中残留的 `reply_rules` 不再读取也不清理；`group.update` 传入 `reply_rules` 返回 BAD_REQUEST。
上文各节中关于成员回复规则的内容不再有效。

### 移除停止按钮（2026-11-23）

需求方指出该按钮无法停止专家团与组织的任务，要求移除。已删除按钮、`groupChatClient.stop`、停止后隐藏等待占位的逻辑、样式与文案；上文“停止状态与停止按钮”一节中关于按钮与占位的内容不再有效。
保留：后端整群取消时把判断记为 `stopped` 及其文案（经其他入口取消时仍适用）。
按钮为何停不了专家团与组织任务未排查；此前的实测只覆盖了判断阶段和单个专家被通知后的停止。

### 多专家团协作决策（2026-11-24）

依据设计 5.12（D-06）。需求方要求不 @ 时也能由模型判断让多个专家团组成组织，并在方案写入设计后要求开始实现；设计未经评审。

实现：

- `group_auto_reply.py`：群内至少两个专家团代理时向判断模型多提供 `coordinate_expert_groups`，并在指令中加入第 5 条规则。合法的协作决策写入记录的 `organization`，`notified` 只留 Owner；`public_record` 原样投影。`deliver` 在通知 Owner 前调用 `group_route.record_candidate` 登记组织候选，新增 `organization_members` 供群轮次读取。
- `group_turn.py`：成员不在 `mentions` 中时，判断记录与组织候选都包含它则轮次为 `organization`；`_verified_public_broadcast` 同样接受。
- `group_execution.py`、`group_chat.py`：专家团代理的静态说明补充“未 @ 的消息也可能被指派给多个专家团并指定 Owner”；Owner 待决策提示带上候选的成员名单。
- 前端：`GroupAutoReply.organization`；`pendingMentionReplies` 在候选事件到达前也按组织占位；提示文案由新增的 `autoReplyNotice` 生成，区分“已请 Owner 协调”。
- 组织候选、Owner 准入、`run_team`、其余专家团加入、卡片与汇总均未改动；core 未改动。

与设计的偏差：

- 群轮次要求“判断记录与候选同时存在”才判为 `organization`。只有判断记录时 Owner 仍为 `direct`、其余成员为 `unknown`。设计只写了“有协作决策且存在包含该成员的候选”，实现与之一致，这里补充的是候选缺失时的结果。
- 协作决策的占位在候选始终未出现时沿用自动通知的 3 分钟上限后收起；设计未写这一点。

验证（2026-11-24，本机，`.venv`）：

- `python -m pytest tests/unit_tests/server/test_group_auto_reply.py tests/agents/swarm/test_group_turn.py -q --no-cov`：72 通过。新增用例覆盖 V-14、V-16、V-17、V-19。
- `python -m pytest tests/unit_tests/server/test_group_execution.py tests/unit_tests/server/test_group_service.py tests/unit_tests/server/test_group_task_continuation.py tests/unit_tests/server/jiuwenmate/test_swarmchat_recovery.py tests/agents/swarm -q --no-cov`：843 通过，2 失败。失败的是 `test_manifest_catalog.py::test_every_registry_name_has_descriptor`（`swarm.group_org_lifecycle` 缺少注册常量）与 `test_swarm_assembly.py::test_swarm_skill_retrieval_prompt_uses_same_live_inventory[connector]`，涉及的注册表与 skill 检索装配不在本次修改的文件内；未在改动前的代码上复跑确认。
- 前端 `npm run test:group-chat`：43 通过，新增 1 个用例覆盖 V-18。
- 未执行：V-15（Owner 追问后启动、只建一个组织、只回一份汇总的真实 core 流程）与 V-20（真实模型端到端）。候选登记之后的流程只靠既有组织测试覆盖，未与自动路径连起来跑过。
- 前端执行过一次 `npx tsc --noEmit`，`groupChat` 下本次修改的 `state.ts`、`client.ts`、`GroupChatWorkspace.tsx` 没有报错；其余文件的输出未查看。未运行格式化工具与 Ruff、Pylint、mypy、ESLint。

### 协作决策真实联调（2026-11-24，需求方中止）

环境：本机调试服务，`PYTHONPATH` 前置本地 agent-core 工作区；经 Vite 开发服务器（5174）访问；群会话与判断模型均为 DeepSeek-V4-Pro。在页面新建群“协作决策联调”（股市分析专家团、PPT 生成专家团）。该群已于 11:02 被删除，以下时间与结论来自服务日志、`~/.jiuwenswarm/logs/llm.log` 与删除前读取的会话文件。

发送未 @ 的“分析新能源汽车板块最近一个季度的走势和主要风险，并做成 5 页汇报 PPT 大纲，给一份完整成果”：

| 时间 | 事件 |
| --- | --- |
| 10:22、10:24 | 前两次发送判断均 30 秒超时（`TimeoutError`，卡在等待模型响应），无人被唤醒，页面显示“未能自动判断由谁回复” |
| 10:27:38 | 第三次发送 |
| +21.4 秒 | 协作决策：Owner 股市分析专家团，成员两个专家团；组织候选已登记，只通知 Owner；页面显示“已请 股市分析专家团 协调 …… 共同完成”，只有 Owner 一个占位 |
| 10:32:58 | Owner 代理思考约 5 分钟后调用 `run_team`；候选转为 `task`，组织计划建立，Owner 实例启动，PPT 生成专家团收到 Owner 私信 |
| 10:34:00 | PPT 生成专家团代理调用 `run_team` 并加入同一组织（`organization_teams` 两个实例同一 `organization_id`）；页面只有一张组织卡片 |
| 10:35:31 | 90 秒内 Owner 未建组织子任务，现有看门狗发出提醒 |
| 10:34 至 10:56 | Owner 实例的单次模型调用多次持续 5 至 6 分钟；10:56:59 才建出两个私有分析任务，分析员 10:57 起开始收集数据；PPT 生成专家团一直未收到子任务，卡片显示 0 个子任务 |
| 11:00:32、11:00:47 | 需求方在群里发送未 @ 的“先停止吧”“组织先停止吧”；判断模型分别在约 6 秒、4 秒内判为结束话题，不通知任何成员，组织继续运行 |
| 11:02:48 | 需求方删除群聊，组织随之结束；删除过程中有一条“group organization card update failed”错误日志 |

结论：

- 本次新增的链路在真实服务中走通：协作决策、候选登记、只唤醒 Owner、Owner 的 `organization` 轮次与 `run_team`、非 Owner 专家团经私信得到 `organization` 轮次并加入同一组织、前端只显示 Owner 占位与一张卡片。
- 未验证到底：组织未产出汇总，Owner 追问路径未触发，“只回一份汇总”未确认。V-15、V-20 仍只部分完成。
- 组织之后的慢与不可见属现有组织流程和模型时延，`run_team` 之后的代码本次未改动；但未在当日用显式多 @ 做对照。
- 发现两个问题，已写入设计 5.13 与 Q-06、Q-07，待需求方确认：未 @ 的停止请求不会被转给任何成员，页面也没有停止入口；判断模型在 30 秒超时下失败率高。

用同一判断模型离线调用 `ask_model`（同一进程外、同一群名册，无历史消息）：

- 带与不带协作工具耗时相近（带：15.0、10.0、23.1 秒；不带：13.5、18.6 秒），协作工具不是超时原因；三次带工具的调用都给出协作决策。
- 对照请求每条两次：“两个团各自说说看法”两次都为独立通知（一次两个团、一次一个团）；“光伏板块怎么样”两次都只通知股市分析专家团；“周报做成 3 页 PPT 大纲”两次都只通知 PPT 生成专家团；“你好”两次通知一个团；“好的，谢谢”两次不通知。10 次中没有误判为协作；其中 3 次耗时超过 30 秒。

## 遗留

- 群聊页面没有停止入口；被取消或卡住的请求下，被 @ 成员的等待占位在刷新前不会消失。


- 同事参与判定的非流式调用在端点不响应时至少挂起 9 分钟未超时（观察到的时长，未查其超时配置）。

- 同事主流式调用在首个 token 超时为 300 秒且会重试，期间界面只显示“正在处理中”，没有超时提示；这是既有行为。

- 判断模型偶尔会以“不需要回复”为理由调用通知工具，被通知的成员会被唤起一次。
- 判断耗时 2.8 至 8.6 秒（DeepSeek-V4-Pro），未用小模型测量。

- 提示词 `conversation.context` 把触发消息称为“本次 @ 的触发消息”，被通知的成员会读到同样的措辞；未修改，待联调时观察是否影响成员行为。
- 判断失败不自动重试；消息写入后、调度前进程退出的消息不会被判断。
- 界面形态与设计不同，需要需求方确认。
- 协作决策（2026-11-24）的真实联调未完成：组织汇总、Owner 追问路径与小模型下的判断质量都没有实测；运行中任务的停止入口待 Q-06 确认。
- 协作候选登记后若 Owner 通知迟迟未被消费，候选会在 900 秒后按超时失败，用户需重发或改用 @。

## PR 10818 检视复查（2026-11-24）

- 修复 CodeCheck 标记的条件、拼接、推导式和重复抛出；`CancelledError` 仍自然传播。协作参数先验证类型和名册再去重，非法工具调用不影响同轮合法通知。
- 群轮次使用绑定时传入的会话 ID；周期扫描在同事与后端筛选前尝试补投。整群停止后，已进入恢复流程的判断结果不能把 `stopped` 改回 `notified`。
- 单组织、单专家、定向请求和断连清理不取消全群自动回复。Owner 等待态继续按请求的路由终态收起，同一 Owner 的其他发言不关闭该请求。
- 定向验证使用本地 Agent Core 和仓库锁定的 Agent Gateway 源码，自动回复、群轮次、同事恢复、群执行、群服务与 WebSocket 取消共 260 项通过。前端 `npm run test:group-chat` 共 43 项通过。远端 CodeCheck 与真实服务联调尚未重跑。

- [关联设计 D-20261120-1701-swarmchat-auto-reply](../designs/proposals/D_20261120_1701_swarmchat-auto-reply/design.md)
