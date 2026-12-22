---
id: B_20261130_1423_web-composer-command-text
title: Web 带正文的 plan 与 fork 被误判为未知命令
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
designs: []
design_note: 修复 Web 普通消息与 Worker 命令入口冲突；2026-12-02 按明确需求扩展为恢复 0.2.8 的原文与未命中回退语义，无独立设计文档。
modules:
  - jiuwenswarm/server/runtime/commands
  - jiuwenswarm/extensions_v2
files:
  - jiuwenswarm/server/runtime/commands/adapter_commands.py
  - tests/unit_tests/extensions_v2/test_server_run_command_adapter.py
  - tests/unit_tests/extensions_v2/test_server_run_command.py
  - tests/unit_tests/extensions_v2/test_slash_command_chat_compat.py
  - docs/zh/Slash命令表.md
  - docs/en/SlashCommands.md
  - jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md
  - jiuwenswarm/extensions_v2/docs/features/F_30_server-run-command.md
---

# Web 带正文的 plan 与 fork 被误判为未知命令

## 现象、契约与根因

[Issue #7121](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7121) 中 `/plan 你好` 已按原文进入用户气泡，计划标签未出现，Worker 却在流式任务启动 27 毫秒后报 COMMAND_UNKNOWN，最终 total_chunks=0。自动化等待 120 秒超时是错误结束后的结果。

Web `shouldExecuteRegisteredSlashCommand` 只在没有正文时执行本地 plan/fork 操作。新增 `server.run_command` 入口按通用斜杠正则再次分类，原生命令返回 None 后被改写成 COMMAND_UNKNOWN，破坏了普通消息语义。当前边界维护在 [CMD-12](../../../../../jiuwenswarm/extensions_v2/docs/specs/S_17_server-run-command.md)。

## 2026-11-30 初次修复决策

仅在 Web 渠道、命令名为 plan/fork 且正文去空白后非空时，跳过命令事件并将完整原文交回原生处理；保留大小写、前后空白及多行正文。原生处理返回 None 后，既有消息入口继续执行 Agent。

当时未将所有未知命令回退为聊天，以保留初版事件的未知命令拒绝策略；未限定原生命令白名单，以保留用户扩展自定义命令。该次修复没有覆盖无参输入和其他渠道，Web goal 的既有规则保持原状。前述未知文本拒绝策略于 2026-12-02 按明确的 0.2.8 兼容要求替代，初次修复的 Web plan/fork 前置规则继续有效。

## 回归证据与适用范围

- 最终比较基线：develop `f38d1220bca16c3afad63a44d65825955c14704d`，releases/0.2.10 `83f9ee4c2ba7db7a5b637844a979da2389719d48`；候选为各自分支的本次修复差异。首次负向对照使用 develop `ddf05e5ed`，相关后端入口与最终基线相同。
- Windows / Python 3.12，使用各分支锁定源码：develop Core/Gateway 为 `4f6a92b4` / `463c4dcf`，0.2.10 为 `76b5a0a6` / `5634c2b0`；不修改依赖锁。
- 新增 16 个参数化回归，覆盖原文、中文、大小写、制表符、多行正文、Web 渠道归一化、真实 DeepAdapter、无参输入及其他渠道扩展命令。修复前 8 个目标回归均在预期断言处失败，无 setup 错误。
- 命令事件、命令适配、会话查询、模型查询、演进边界及 projectless 工作区六个测试文件在 develop 共 230 项通过，在 0.2.10 共 239 项通过。命令为 `python -m pytest tests/unit_tests/extensions_v2/test_server_run_command.py tests/unit_tests/extensions_v2/test_server_run_command_adapter.py tests/unit_tests/extensions_v2/test_session_query_events.py tests/unit_tests/extensions_v2/test_session_model_ops.py tests/unit_tests/agentserver/test_evolve_command_edges.py tests/unit_tests/agentserver/test_projectless_agent_workspace.py -q -o addopts= --asyncio-mode=auto`。
- 另用真实扩展装配和 DeepAdapter 的流式、非流式消息消费入口，在两分支各做四项受控验证：plan/fork 原文各送达 Agent 一次，返回预设回复内容，流式输出正常完成且没有 chat.error。Agent 交互输出使用替身，不调用模型 API。
- 真实模型调用、原始 WHL、Gateway/Front/Worker 跨进程链路及浏览器重放未验证；本地定向测试不代表远端 CI。

## 资料同步与重验条件

CMD-12 和 F_30 已补充渠道普通文本的优先分类规则。变更渠道语义、命令分发、消息入口或锁定依赖时，重跑上述边界与消费者回归。

## 2026-12-02：补齐 #7602 与 0.2.8 兼容范围

[Issue #7602](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7602) 的 Linux 0.2.10 dailybuild 截图中，定时任务输入 `/version-daily-test-progress 总结下今日测试进度` 报 COMMAND_UNKNOWN。单 Agent cron 将任务正文作为 query 送至 Worker，旧链路使用 `__cron__` 渠道；Web 的 plan/fork 两个名称例外无法覆盖此输入。

用户明确要求只修复 releases/0.2.10，并与 0.2.8 保持一致。比较 `v0.2.8` 标签 `068f148b59e140a179e31c9fe58eed8ea1700c1e`、0.2.8 分支 `a9d840e0f440294148dbbdb4659e26beac93d8d5` 和 release 基线 `5be4237f18064fc2f8ed51ab5437366a758d20c1`：原生处理器的语法相同，0.2.8 未命中时返回 None，随后由原消息消费者执行 Agent；回归来自新增事件适配将 None 改写成 COMMAND_UNKNOWN。

修复在 `run_adapter_slash_command.execute` 中以 `NativeCommandResult(None)` 保留真实的未处理回执，复用现有 ref、至多一次执行与命令链收尾。扩展未接管时，消息消费者收到 None，继续将完整原 query 交给 Agent；不按命令名增加例外。已识别原生命令、扩展主动接管/拒绝和 post-next 接管继续被消费；原生错误、取消和备注写入失败继续传播，不通过捕获异常实现回退。

默认调用原生处理器时保留原 query，仅当 USER 实际改写 args 时重建原生命令入参。这样 `/EVOLVE_LIST absent`、`/evolve_list\tabsent`、`/evolve_list\nabsent` 和 TUI `/GOAL get` 不会因适配器统一大小写/空白而变成 0.2.8 原生语法以外的命令。扩展仍接收规范 command/args，并可按既有契约改写参数。

### 本次证据

- Windows / Python 3.12；使用该 release 锁定的 Core `0d95413363aa9ce2c0426399d64c808daff80685`、Gateway `39b26ec43661b36cbff69869a3136d21dbddf6d6` 和 E2A `10ad4a2eeff11e0600c06a8235a797c5dd9f0a38` 源码，数据与扩展报告目录隔离，不修改依赖。
- 生产修复前，定时任务的 10 个真实 unary/stream 消费者用例均因 COMMAND_UNKNOWN 失败，初始化错误为 0；另 4 个真实原生命令大小写/分隔符边界用例在预期断言处失败。
- 首次候选的七个测试文件共 290 项通过，包含 24 个真实消息消费者用例；覆盖无参/有参自定义名称、Web/cron/Process CLI、原文/大小写/多行、扩展接管、重复 next、隐藏备注、参数改写、真实错误与取消，以及会话/模型/演进/projectless 既有回归。
- 使用相同对照脚本分别运行 0.2.8 与修复候选：58 个共同场景的处理结果逐项一致，其中 28 个实际 unary/stream 消费者的 Agent 入参也完全一致；候选额外通过 2 个真实安装扩展的接管场景。0.2.8 的两个扩展事件场景因该版本没有该事件而明确跳过。
- 本地记录位于 `artifacts/issue7602-analysis-20261202/`：`red-summary.json`、`red-native-summary.json`、`regression-summary.json`、`compatibility-proof.json` 和各自日志；源码级验证使用受控 Agent 回复，不调用外部模型。

CMD-13、F_30 及中英文 Slash 命令表同步该兼容规则；客户端前置路由与独立 command.* RPC 仍由其所属入口负责。原现场 Linux WHL、服务器日志、浏览器和真实模型技能执行未重放；远端 CI 与本地结果分别核验。候选代码、依赖、原生解析器或扩展回执契约变化时，重新运行上述对照和消费者回归。

### 同日补充：扩展命令执行与旧行为隔离

按“扩展包含的斜杠命令正常执行，其余行为同步 0.2.8”的要求，生产修复保持不变，补充 36 个回归。通过真实 ZIP 安装三个自定义命令，在 Web、`__cron__`、Process CLI 的 unary/stream 消费者中验证无参、中文、多行、大小写、短横线名称及无文字返回共 30 个场景；每个处理器从安装目录运行，独立文件记录确认执行恰好一次，Agent 输入为零。另 2 个生命周期用例验证扩展仍安装时的未匹配输入、卸载后的同名输入都将原文交给 Agent；4 个用例确认已识别演进命令在扩展安装后保持原生结果。

补充后的相同七个测试文件共 326 项通过，初始化错误、失败和跳过均为 0；其中 56 个 pytest 用例经过实际消息消费者。记录为 `extension-compat-command.json`、`extension-compat-summary.json`、`extension-compat-loaded-sources.json` 和 `extension-compat.log`。生产文件哈希与首次修复一致，因此前述 58 个 0.2.8 共同场景的对照继续适用。CMD-03 和生命周期条款明确空文字接管仍被消费，扩展匹配范围外维持旧分类；Web 渠道前置语义继续有效。

### 同日续验：develop 与 releases/0.2.10 双分支

用户随后将交付范围明确为 develop 与 releases/0.2.10，继续排除 TUI。此要求替代上文仅交付 release 的范围；原生 None 回退、原文保留和扩展接管决策不变，不回退其他版本已新增的功能。

- 更新到 develop `0b7f27f67c9ac2cdb40dc1c0c33a8e855426d716`、release `2012559e3043cb668630a53e5d0f57a5ffcbe0e8`，使用各自锁定的依赖。develop Core/Gateway/E2A 为 `5eba664c40da` / `e59a7ee05729` / `15146004031a`；release 继续使用上文的锁定版本。
- 补充 Web 五类本地命令作为原始后端 query 提交时的无参/有参回退，以及真实 ZIP 安装后全部五类演进命令的原生结果保持，共新增 48 项回归。它们不将浏览器本地操作误当成后端文本命令。相同七个测试文件在两分支均为 **374 passed / 0 failed / 0 errors / 0 skipped**。
- 正式 `v0.2.8` tag `068f148b59e` 使用其锁定 Core `2e77c1af1b2d284a5a02cbac070397048bc5678f` 独立重跑；不再仅以 0.2.8 维护分支代替正式 tag。对照为 **232 passed / 2 skipped**，两项跳过仅因旧版没有 `server.run_command` 扩展事件；两候选各 **234 passed**。
- 232 个后端共同场景中包含 140 次实际 unary/stream 消费，原始 query、普通执行类型、Plan 标志、原生命令结果及其余有效上下文均一致。新 Core 的 `run.context` 增加三个 null 字段，当前 Swarm 另增加空图片列表；完整原始记录保留这些结构差异，只将这四处缺省空值归一化，不归一化正文、命令输出或非空上下文。逐项差异为零。
- 使用各版本真实 Web registry、semantics 和 InputArea 执行回调，对五类既有命令的无参/有参、欢迎页/已有会话、Agent/Team 及目标子命令运行 52 个共同场景；两分支与 tag 的路由、调用及命令结果逐项一致。当前新增的 `/extension` 管理入口保留，不将其回退成旧版不存在的功能。
- 本轮证据位于 `artifacts/issue7602-dual-pr-20261202/`：各版本 `*-regression-summary.json`、`*-comparison-summary.json`、`*-command.json`、`*-loaded-sources.json`、`*-observations.json`、`*-web-results.json` 及 `comparison-proof.json`；记录实际候选工作区差异、源码哈希、锁定依赖路径和命令。生产与测试源码在提交前后按哈希核对，文档或提交元数据变化不视为重新执行测试。

Web 回调的 store/RPC 和 Agent 回复使用受控替身；ZIP 安装、事件装配、命令 Handler、消息消费者及独立执行回执为真实实现。没有将这些结果扩大为浏览器、真实模型、原现场 Linux WHL 或完整跨进程验收。远端 CI 以新 head 为准，旧 PR head 的成功状态不能替代新提交。
