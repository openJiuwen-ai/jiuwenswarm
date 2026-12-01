# 原始任务契约约束混合标准与加速流程

| 元信息 | 内容 |
|---|---|
| 类型 / 编号 | feature / F_13 |
| 日期 | 2026-11-30 |
| 状态 | 独立分支迁移及本轮回归完成；真实服务和真实模型待验收 |
| 关联 spec | [[S_11]]、[[S_12]]、[[S_13]]、[[S_14]] |

## 目标与实际实现

前轮允许修改 JiuwenSwarm 与 Relay 的 pptx-craft/turbo；本轮只修改 JiuwenSwarm，Relay 保持原状。开始前两个工作树都有既有修改；
保留既有差异，以临时源码副本核对本次增量，没有提交、服务重启、配置修改或真实文件投递。

执行契约从外层 invoke 的原始用户消息提取，基于当前技能声明做结构化语义解析。
契约保存在 SkillRunLedger 的隔离状态 owner 中，关联用户原话、会话、工作区和声明摘要。
本次工具 query 不能缩减完整目标。实际单段、展开批次、full 和恢复入口执行前检查范围。
单个获准阶段的默认调用编译为单段；恢复读取原断点形态，防止再按默认批次解释。

公开工具返回 task_progress/next_action。本轮按用户确认方案替代前轮 TaskExecutionRail 的业务拦截和专用接续：
请求先保存在会话，实际工具前从会话/SkillRunLedger 恢复并绑定 execution_turn，结束沿共用 reset 复位。
普通与 Flash 均在 CompatibleTodoModifyTool 的事务保存前调用 check_completion，阶段与整项任务区分；
skill_complete 使用同一函数。原 Rail 展示、提醒、待办管理保持，没有重写调度或增加重试机制。
被拒绝的 skill_complete 同时阻止激活状态清理、授权回收及使用关联移除，避免失败却收口。
标准发送 owner 在个人推送、OBS 流输出及分布式确认路径记录实际文件版本；失败和未知不记成功。
模型返回的 delivery_confirmed、磁盘存在文件或阶段 success 均不能独立完成交付任务。

Relay outline 通过 prep_state_path 验证标准准备文件，不再强制伪造 Turbo prep producer。
导出中的正文修复必须获准使用 Turbo 制作，否则返回原制作模式的 repair_request；
保持正文和生成进度文件不变，禁止发送不合格文件。

## Why / why-not 与边界

没有通过技能名、中文关键词或单个 case 的阶段个数决定权限；阶段语义来自当前声明。
没有新增通用标准执行器：标准工作沿用外层原技能的工具链，宿主负责范围、接续与完成门禁。
自然语言解析仍依赖模型；严格结构、身份与持久化检查不保证语义解析百分之百正确。
文件存在、版本及发送确认由宿主检查；具体内容质量仍由原技能的内容/版式审计负责。
工具、模型和人工审阅失败可以使任务保持未完成，不能为追求成功强行越界或重发。

## 前轮验证记录（保留历史事实，不代表本轮候选）

最终合并执行 SkillTurbo 模块、公开工具、发送、todo 收口与文本流控回归，954 项通过；
其中新增契约场景 22 项，覆盖不同根任务的权限/发送证据隔离与重复读取不累积回执。
Relay 原生通道 20 项通过；随后新增结构化修复交接断言，发现 error 字段会把 blocked 归一为 failed，
去除该字段后导出保护场景复验通过。标准准备交接也已通过。
注册门禁 4 项通过。

Relay 全仓 `pnpm check` 仍报既有 8236 项格式错误；`pnpm lint` 仍因 green-package/xlsx-editor
缺失 @relay/ui、@relay/docx-engine 等依赖失败。pr-fast 的 subchecks 因 Git Bash 路径不存在
（spawnSync C:/Program Files/Git/bin/bash.exe ENOENT）失败。
该 gate 使用 HEAD 对 HEAD，只验证基线环境，未验证本次未提交差异；没有把它当候选版本门禁通过。

单段编译后的 HITL 恢复先出现 failed（被重新解释为 batch），修正恢复形态选择后，同一回归通过。
标准准备文件测试先出现 invalid_args（声明仍 required topic），修正为 required prep_state_path 后通过。
以上测试用真实 SDK 状态、执行器和临时文件/PPTX；语义模型、Office 工具与发送传输端使用测试替身，
未重放用户会话，也未把模型替身结果当作真实线上验收。

## 本轮接线与共用完成入口验证（2026-11-30）

- 核对中断前备份及 dirty diff，保留已有原始需求解析、契约、范围和 HITL 能力；仅移除 TaskExecutionRail 上一轮新增且已被替代的业务门禁/初始化/接续，文件恢复为 HEAD 的原流程。
- 新回归通过真实 chat.send 输入构造、Flash adapter 绑定、SDK EventManager/长驻 supervisor/round task、AbilityManager 和实际工具 invoke；测试不调用 begin_turn。只控制每轮模型选出的调用与语义解析/传输边界，未运行完整在线 Flash 服务或真实模型。
- 四种实际业务执行范围为 [prep]、[outline]、[generate]、[outline, generate]；每种随后尝试 full 均由原范围函数拒绝，无额外业务副作用。
- 普通/Flash 共用修改入口拒绝整项任务提前收口，todo 文件字节不变；阶段完成可以保存并继续后续工作。
- 真实发送 owner 配模拟传输确认，证据跨后续工具、新 Session 对象及“继续”/HITL 请求恢复；skill_complete 发送前拒绝、发送后放行。原始和归一化失败结果均不清理技能生命周期状态。
- 旧入口对照：在独立测试进程中加载本轮修改前备份的 StreamEventRail，同一 outline-only 回归失败，实际多执行 generate。未替换工作区源码。日志：E:/ZQH/11.16-11.27/contract_queue_before_fix.log。
- 首次广泛回归为 1210 通过、1 失败：新增 HITL 测试使用了不属于实际协议的 ask_user source。改为真实 ask_user_interrupt 后定向通过；这项失败未通过修改生产判定规则处理。

本轮最终广泛回归 **1211 passed in 45.15s**（contract_binding_final.log），覆盖 SkillTurbo 模块、普通/Flash todo、原 TaskExecutionRail 收口、技能激活/休眠、公开工具及原 HITL/中断恢复回归。
补充授权与 StreamEventRail 消费方回归 **71 passed in 5.30s**（contract_consumers_final.log），其中 9 项为重复复验的新请求回归，两组共 1273 个不同用例。
补充回归首次出现 3 项失败：原授权回调测试允许 ctx 缺少 inputs，新增 guard 直接访问导致 AttributeError；改回与既有入口一致的 getattr 读取后，原测试和新增失败完成用例均通过。
旧入口负向对照 **1 failed** 为预期：outline-only 实际多执行 generate；当前候选同一场景通过。候选基于分支 fix/ppt-segment-file-handoff、HEAD 903e1976a 的未提交差异。

命令使用仓库 .venv/Scripts/python.exe -m pytest，统一 PYTHONUTF8=1 与 -o addopts=--asyncio-mode=auto -q --tb=short；没有运行格式化或静态检查。
日志位于 E:/ZQH/11.16-11.27/。独立源码对照确认 check_scope / authorize_full / auto_selection 与中断前备份完全一致。
无服务重启、配置变更、真实发送或提交。
页面遮挡、正文缺失、文档绑定恢复及真实模型端到端四案例仍分别验收，不包含在本轮模拟模型证据中。

## 仅大纲加速的范围拒绝接续修复（2026-11-30，侧会话授权）

用户授权修复 12:41 实际请求中的错误接续。基于主线程已有未提交修改继续；不清理或提交其他差异。
本轮修改：accelerator_renderer.py 中英文指南区分大纲交付目标与仅大纲加速，并给出标准准备 JSON 的 outline 单段示例；
execution_contract.finish_call 仅为已有 execution_scope_violation 结果补充现有 display 视图，包含错误、允许段、原 task_progress 和接续约束；
skill_turbo_tools._wrap_segment_result 将契约未完成计入 outer_work_remaining。
Relay 只更新 SEGMENTS.md 的交接说明、调用示例和对应测试/开发记录，未改 Turbo 节点算法、声明 schema 或标准制作代码。
前置文件仍由 Agent 按原技能通过已有 write_file 生成，沿用 segment_files.validate_prep 校验，不新增自动准备文件生产器。

本轮没有修改 check_scope、auto_selection、authorize_full、通用结果归一器、Rail 调度及完成判定规则。
范围拒绝仍是失败；display 使模型在失败状态也能看到合法下一步，不将回退建议伪装为执行成功。

验证：先红的 SDK 队列单段/批次模型消息及中英文指南 4 项失败，修复后同组 4 项通过；
真实 PPT 入口使用新文档 JSON 和调用示例，在拒绝 prep 后读取标准准备文件、只执行 outline 并生成 6 页大纲，1 项通过。
初轮模块回归 955 通过、4 失败：英文新 JSON 示例粘连后续说明导致解析失败，中文旧载体断言仍只允许一个示例。
修正英文换行，并扩展原 Deep/Flash × 中英文 × 三载体断言同时验证完整生成与混合执行两种示例；完整 SkillTurbo 模块、公开工具及相关 HITL/中断恢复回归 **959 passed in 59.07s**。

日志：E:/ZQH/11.16-11.27/outline_scope_recovery_red.log、outline_scope_recovery_green.log、
outline_scope_real_ppt_handoff.log、outline_scope_engine_final.log、outline_scope_relay_final.log。
真实请求回归只替换模型/外部传输边界，未对运行中的服务热重载、重启或发送真实文件；尚未证明真实模型必然按新指导选段。

Relay 全仓检查已执行：pnpm check exit=1，8236 项既有格式错误（Checked 8254 files，No fixes applied）；
pnpm lint exit=1，未改动的 green-package/web 消费 AiPanel.tsx 等文件时出现 Window.projectApi 类型缺失。
日志为 outline_scope_relay_check.log、outline_scope_relay_lint.log。本次未改 TypeScript、包依赖或测试门禁配置。
未提交/推送，pr-fast 的提交范围不覆盖本次工作区差异，因此不将 HEAD 对 HEAD 的 gate 冒充候选验收。

## 2026-12-01 本地多入口代码恢复

用户授权恢复上午可用的本地实现。11:12:51 合并前的 stash 保存了自动组批、条件审阅及执行契约配套修改；
撤销合并后这些修改未恢复，15:46 请求加载清单时拒绝 batch.auto_next / hitl.review_when_param，prep 调用返回
unknown_or_invalid_accelerator，executed=false。上午 10:56 的同类调用已实际执行 prep、outline 并进入 generate。

从该 stash 恢复 33 个已跟踪文件和其第三父提交保存的 12 个新增文件，含实现、测试和文档。
恢复文件逐字节核对与 stash 一致；恢复前已有的 20 项工作区修改逐项哈希不变，Git 暂存区不变，stash 保留。
恢复前文件与状态备份、命令日志和 JUnit 结果位于
`E:/Jiuwenswarm-zqh/merge-backups/multi-entry-restore-20261201-897zeq5_/`。

使用现有 JiuwenSwarm .venv 和临时测试存储复验：

- SkillTurbo 模块、公开工具及既有 HITL/中断恢复回归：986 passed，零跳过。
- 发送去重/路由、todo、技能激活/休眠/授权及文本收尾相关回归：279 passed，零跳过。
- PPT 注册门禁：4 passed，四个阶段声明均可发现。
- 原生 PPT 四段交付与不重发、审阅边界、范围拒绝后标准准备交接、六页自动组批：4 passed。
- 额外 test_segment_auto_batches.py：1 passed、8 failed；两项仍假设指南只含 prep 示例，
  另六项使用未准备原生 MCP 的 runtime 替身，停在 mcp_native_ready 门禁。本次未修改这些测试或 Relay 实现。

原生回归使用真实 SDK 台账、临时文件与 PPTX，模型、MCP 和发送传输为替身；不等同真实产品端到端验收。
本次未修改运行配置、重启 OfficeAce、提交或推送；运行进程需重启后加载恢复的代码。


## PR1/PR2 合入后的独立迁移（2026-12-01）

用户授权从最新 dev-stable 建立独立分支，迁入剩余 32 个文件的契约增量，并恢复 PR2 为
满足文件限制撤回的技能记录缺失修复。基线为 eb9e6ce17，包含 PR1 11161、PR2 11316
最终合入内容；个人 fork 的 dev-stable 以快进方式同步。原工作区的文件及暂存状态保持。

三方迁移保留 PR2 的父会话写流异常保护、批次恢复/游标/共享台账、公开 artifact_holder、
segment_task_key 和归一化交付业务状态修复。批次使用现有显式 env/run_state 参数，
工具入口通过 SkillTurbo 的只读 environment 属性读取同一环境，避免重新访问私有字段。
契约解析、范围判定和完成规则沿用已验证本地实现，不增设调度、重试或第二套持久化 owner。
源码比较时 8 个重叠文件逐处合并，没有覆盖上游文档关联或退回旧执行接口。

恢复修复归档为 B_17_unknown-segment-skill-record.md；原工作区 B_10 混合流程归档
迁为 B_18_mixed-mode-scope-and-completion.md，保留已有 B_10 会话 scope 文档。
撤回修复单独一个 fix 提交，契约实现、测试和文档保持三个连续提交。

### 本轮验证

环境：Python 3.13.14，uv.lock 指定的 agent-core 228bd7da2 源码通过 PYTHONPATH 加载，
其余依赖复用原 venv；不宣称重建全部锁定依赖。模型、MCP 与发送使用已有替身，真实执行
SDK、隔离 checkpointer、临时业务文件和 PPTX 校验，没有使用生产持久化数据。

- 先仅恢复技能记录缺失的回归测试，原基线 4 failed、30 deselected（10.84s），复现 RuntimeError。
- 恢复代码并迁入契约后，契约、SDK 请求队列、上下文通道和段边界定向回归 76 passed（14.27s）。
- 完整 SkillTurbo、Flash 披露、stream source、旧工具及 HITL/中断/恢复回归 1148 passed（72.48s）。
- 发送去重/路由/OBS、普通/Flash todo、激活/休眠/授权及 StreamEventRail 消费方 338 passed（11.55s）。
  初轮同组 335 passed、3 failed，三个失败为 Windows 默认 GBK 读取 UTF-8 临时 todo 文件。
  按既有运行约定增加 PYTHONUTF8=1 后完整重跑通过，未修改生产代码、测试或断言。
- PPT 注册门禁、原生四段交付与不重发、审阅恢复、范围拒绝后标准准备交接 7 passed（48.20s）。
  使用现有 test_native_segments 原生边界 fixture，没有用缺少原生 MCP 的旧 SVG fixture 代表验收。

本机日志目录为 pr3-submit-20261201-urhemamv，分别对应 guard-red.log、targeted.log、
engine-regression.log、consumers-utf8.log、ppt-native.log；失败首轮保留在 consumers.log。

引擎回归命令沿用 F_10 的完整模块及八个 agentserver 文件组合，指定
-o addopts="--asyncio-mode=auto" -q -o log_cli=false --tb=short --show-capture=no。
消费者 16 个测试文件清单保存在同目录 consumer-test-paths.txt。全部使用
E:/Jiuwenswarm-zqh/jiuwenswarm/.venv/Scripts/python.exe -m pytest，当前独立工作区在
PYTHONPATH 首位，锁定 SDK 源码路径位于其后；消费者组设置 PYTHONUTF8=1。

本轮未重启业务服务、修改运行配置、执行真实模型/发送、产品 UI 或独立代码检视。
按 jw-dev 约定未运行格式化或静态检查；后续候选、SDK、声明或发送/待办消费方变化需重验。

## 交付及收尾错误边界修复（2026-12-02）

修复原检视意见 1、5、6，保护发送后的交付记账、缺失契约视图的收尾，以及普通 reason 的错误归一化。
范围及候选验证见 [B_20](../bugfix/B_20_delivery-and-finalization-error-boundaries.md)。原意见 2、7 暂不修改。

## 完成否决及批次参数前置（2026-12-02）

复用兼容入口标记 skill_complete 否决，在准备契约前校验批次纯入口参数，保持既有授权及恢复逻辑。
范围及新旧 core 验证见 [B_21](../bugfix/B_21_completion-veto-and-batch-prevalidation.md)。
多契约管理、逐工具恢复性能及末尾标准阶段完成机制暂不修改。
