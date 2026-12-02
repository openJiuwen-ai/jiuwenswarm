---
id: B_20261201_1550_cross-session-reply
title: 跨会话消息的结果只靠目标模型自觉回传，发送方等不到下文
type: B
modules:
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/server/runtime/session/session_message_service.py
  - jiuwenswarm/server/runtime/session/session_message_store.py
  - jiuwenswarm/agents/harness/common/tools/session_messaging_toolkit.py
  - jiuwenswarm/server/runtime/agent_adapter/user_turn.py
  - jiuwenswarm/office/documents.py
  - jiuwenswarm/office/excel/persona/excel.md
  - jiuwenswarm/office/powerpoint/persona/powerpoint.md
  - jiuwenswarm/office/word/persona/word.md
  - tests/unit_tests/agentserver/test_session_message_reply.py
designs: []
design_note: 在跨会话消息既有设计（单向投递、目标需要回信时自行调用发送工具）之上，新增由平台保证的可选回传；无独立设计文档，取舍记录在本文。
author: zhiwen
author_email: sunshinehzw@gmail.com
---

# 跨会话消息的结果由平台回传

## 现象与影响

关联 [Issue #7184](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7184)。在 Excel 工作簿 A 的侧边栏里让它和 B 比对：A 把任务发给 B 的会话后回复"收到回复后就能比对"，之后一直没有下文。B 读完自己的表就结束了这一轮，没有把结果发回 A。

普通会话同样受影响：A 用 `session_send_message` 委托 B 的任务，B 做完后 A 不会被唤醒，只能等用户回到 A 再问一次、由 A 用 `session_read` 自己去读。

## 关联设计与当前契约

跨会话消息的原始设计（提交 `bab69e65a` 附带的设计文档）是单向、异步的：源工具调用只等待消息持久化；第一版不向源会话自动回传目标的输出；需要回信时由目标 Agent 显式调用同一个发送工具。消息状态变化通过 `session.message.updated` 推给目标会话的界面，不唤醒源会话。

本次在此基础上新增可选回传，不改变未声明回传时的行为。

## 根因与修复决策

此前的修复（!11300）只在提示词层面要求 A 请 B 回传、B 做完回传，并修正了平台对 B 回传的误拒（投递 worker 继承上下文导致的 `SESSION_SEND_REENTRANT`）。但 B 是否回传仍由它的模型决定：测试复测使用的模型（DeepSeek-V4.1-Flash）做完就结束，A 因此一直等待；目标消息正文对 B 也只是数据、不具备指令优先级，B 不照做并不违反设计。

修复决策：由平台保证回传，不依赖目标模型。

- `session_send_message` 新增可选参数 `expect_reply`（默认 false，字符串 "true" 与数字 1 也视为开启）。信箱新增 `reply_requested` 列，老库在 `ensure_schema` 中自动加列，默认 0。
- 声明回传的消息一律按独立任务排队。steer 投递进目标正在运行的任务时在送达即结束，没有可回传的结果。
- 消息到达终态（succeeded、delivered、failed、cancelled、unknown）时，`_notify` 调用 `_return_result`：成功时从目标保存的历史中取 `[started_at, finished_at]` 窗口内最后一条非空 `chat.final` 作为最终回答（最多向前翻 20 页），否则回传未完成的状态和原因；以目标会话的身份发给源会话，源会话随即执行。客户端工具暂停（`waiting_user`）期间消息不算结束，会跟到这一轮真正结束。
- 历史时间戳单位不一：客户端工具暂停后续跑的一轮，经 `interface_deep.py` 的 output_order 路径以毫秒（`time.time() * 1000`）写入 `chat.final`，其余路径写秒。取最终回答时把大于 1e11 的时间戳按毫秒换算成秒再与窗口比较；否则续跑后的最终回答被当成窗口之后而跳过，回传的是中途的过程句，源会话会再追问。
- 回传只发一次：幂等键为 `reply:<message_id>:<status>`。结果不确定（unknown）的消息后来被用户确认为 succeeded 时，会再回传一次真实结果。
- 回传消息本身不声明回传，且沿用原消息的跳数（`hop_count` 不增加），不会因"最多 4 跳"发不出，也不会来回循环；链内消息数仍受每链 16 条的限制。
- 回传超过 32KB 时截断，并提示用 `session_read` 读全文。
- 回传失败（被投递钩子拒绝、源会话已删除、存储不可用或任何异常）只记录告警，不影响状态推送；消息已处于终态，不会自动重试。
- 目标会话收到的信封带 `reply` 字段，说明最终回答会自动发回，目标不必自己再发一份。
- Office 的 `list_open_documents` 说明与三份人设：发送方设 `expect_reply`；接收方以结果作为最终回答结束，仅在信封没有 `reply` 字段时自行回传。

未采用的方案：只加强提示词（对不照做的模型无效）；在侧边栏里轮询目标状态再唤醒发送方（绕开平台，普通会话仍有同样缺口）。

## 回归证据与适用范围

- `test_session_message_reply.py`：回传目标本轮最后一条回答（不取更早一轮）并在源会话执行；未声明时不回传；失败时回传原因；重复通知只回传一次；unknown 后确认 succeeded 再回传答案；回传被钩子拒绝或抛异常时只记录告警；声明回传的消息按独立任务排队；老库加列与幂等冲突；工具参数透传与字符串、数字写法。修改：信封测试（有/无 `reply`）、Office 说明测试、两个既有测试替身补新参数。
- `test_an_answer_saved_in_milliseconds_after_a_pane_tool_call_is_the_one_that_comes_back`：最终回答以毫秒时间戳保存时仍回传它；修复前该用例回传的是前一句过程句。
- 相关测试（跨会话、信封、Office、投递钩子、工具搜索排名）在 releases/0.2.10 与 develop 上全部通过。工具说明只保留一句，详细说明放在参数里：说明过长曾改变 `test_tool_discovery_language` 的工具搜索排名。
- 端到端（真实后端，测试同款模型，两个普通网页会话）：用户只说"让会话 B 帮我算一下 17 乘以 23，然后告诉我结果"，不提回传。连续 6 次：A 都自行设置了 `expect_reply`，B 只给出答案、没有自己回传，平台把结果发回 A，A 接着回答用户。
- 真机（Mac Excel，测试同款模型）：在 A 里发"帮我看下现在这张表和报表B-auto.xlsx，这两个文件的区别"，A 设置 `expect_reply` 发给 B，B 读完结束，平台在同一秒把回答发回 A，A 自动给出与文件数据一致的比对；信箱里没有重复回传。

适用范围：发送方仍需在发送时声明 `expect_reply`，这一步依赖发送方模型；未声明时行为与修复前一致。

## 防错模式与资料同步

跨会话协作需要结果时，由平台在终态回传，不要把"请对方回传"写进提示词作为唯一保障。回传逻辑挂在 `_notify` 的终态分支上，新增终态或状态迁移时需确认回传仍只发一次。

## 遗留与后续

- 回传在消息终态后失败时没有补偿重试，源会话可用 `session_read` 读取目标历史。
- 服务重启时被恢复为 unknown 的在途消息不经过 `_notify`，不会回传。
