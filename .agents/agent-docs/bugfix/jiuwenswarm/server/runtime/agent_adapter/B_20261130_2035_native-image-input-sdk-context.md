---
id: B_20261130_2035_native-image-input-sdk-context
title: 原生图片输入在 SDK 常驻任务交接时丢失
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/agents/harness/common/rails
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/common/config_panel
  - jiuwenswarm/server/runtime/gateway_adapter
  - scripts
files:
  - jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py
  - jiuwenswarm/agents/harness/common/rails/multimodal_image_rail.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - tests/integration/test_native_image_input_sdk.py
  - tests/unit_tests/agents/harness/test_native_image_run_context.py
  - tests/unit_tests/agentserver/test_image_input_status.py
  - tests/unit_tests/agentserver/test_evolve_command_edges.py
  - tests/unit_tests/agentserver/test_control_input_execution.py
  - tests/unit_tests/agentserver/test_runtime_prompt_model_identity.py
  - jiuwenswarm/common/config_panel/model_resource_handlers.py
  - jiuwenswarm/common/config_panel/models_handlers.py
  - jiuwenswarm/server/runtime/gateway_adapter/config_adapter.py
  - scripts/check_layering.py
  - tests/unit_tests/test_model_resource_fixes.py
designs: []
design_note: 恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。
---

# 原生图片输入在 SDK 常驻任务交接时丢失

## 现象与影响

关联 [Issue #7295](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7295)。在 `agent.work.normal` 会话同时上传 PNG 与 PDF，正文只用 `@路径` 引用 PDF，模型最终只处理 PDF 并表示没有图片。

未修复版本即使记录了图片提取成功和启用原生图片输入，首个真实模型请求仍没有图片内容块。将图片与 PDF 放在同一目录时，模型可能通过列目录再读取 PNG，偶然掩盖输入丢失；分目录夹具可稳定区分这两条路径。独立直接调用同一视觉模型可以识别同一 PNG 的校验码，排除了夹具本身和模型识图能力。

## 关联设计与当前契约

主模型支持图片、原生输入开启时，附件应进入当前模型窗口，无需用户再次提供图片路径。PDF 仍通过文档工具读取；工具装配、热更新和权限保持 [S_01_multimodal-tool-loading](../../../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) 的现有边界。该规约不单独定义 SDK 异步任务传递细节，本次依据当前锁定 Core 的 `SendInputRequest.inputs`、`RunContext` 及 Rail 回调公开契约修复产品侧资源交接。

## 根因与修复决策

宿主先提取附件，将图片列表绑定到请求任务的 `ContextVar`，再移除内部 `_multimodal_image_files` 字段并执行 SDK `send_input`。SDK 的常驻 interaction supervisor 在请求绑定之前已经启动，入队的 work item 与其调度任务不会继承请求任务随后更新的 ContextVar。`MultimodalImageRail` 因此读到空列表；`RuntimePromptRail` 同时可能生成没有当前图片的提示。

在公共 prompt builder 中，将规范化后的本轮图片快照写入既有 `run.context.extra.jiuwenswarm_multimodal_image_files`。SDK 将 RunContext 随 work item 传到外层 Agent 及内层 ReAct 回调；两个 Rail 读取同一份调用上下文。保留 `run.kind`、会话/目标信息和已有 extra 值的类型，不修改调用方原字典。非原生路径及无图轮次显式携带空快照，屏蔽常驻任务可能继承的旧图片，并清理既有窗口 mutator。

保留进程内 Team 等调用方原有 ContextVar 兼容入口，优先使用明确的当前调用快照。未增加会话全局图片表，避免引入另一套清理和并发所有权；未把 base64 拼进纯文本提示，也未要求模型通过目录探索弥补缺失输入。不修改 Core/Gateway 依赖、E2A、权限或图片大小/MIME 限制。

## 回归证据与适用范围

Windows、Python 3.12，分别固定候选基线及依赖：

- develop：`4908055ae8e5d2548e3141c53ae20f560c8fb620`；Core `4f6a92b48f07da9b483f6eb3d6429c50aa1d3ca1`。
- releases/0.2.10：`902da6a0374d455fac30545a7585e80f2f95cc3a`；Core `0d95413363aa9ce2c0426399d64c808daff80685`。

新增 SDK 集成测试使用真实 `Runner -> DeepAgent.start -> send_input -> Rail -> 模型消息`，仅外部模型使用记录输入的测试实现。supervisor 先于图片绑定启动，断言第一轮最终模型消息中的图片字节；覆盖单图/多图、同一会话连续换图后纯文本清空、并发会话隔离。配套单测覆盖映射和类型化 RunContext、SDK 内层桥接、原始数据不变、非图片元数据类型保持、空快照及工具降级。

定向测试集合为上述新增测试、`test_image_input_status.py`、`test_image_routing_logging.py`：develop 49 项、release 37 项通过。新增首轮图片回归放到未修改基线上失败，实际图片列表为空，可区分修复前后。相邻回归单独与相同未修改基线对照，既有 steering 失败不计为本次通过结果。

真实验收通过 WebSocket 执行 `session.create(mode="agent.work.normal")`、混合 PNG/PDF 的 `chat.send`，正文只引用 PDF，等待 `chat.processing_status.is_processing=false`。沿实际 Gateway、Front、常驻 Worker 调用真实 Qwen3.8-Flash；透明代理只记录图片哈希及请求结构。两个分支首次 provider 请求都包含原 PNG（SHA256 `addcaf535c2c5a6aacbe63d3cb2b8130b6f2cfdb773f3bb02775eecdb7e6d36d`），最终回复同时包含图片独有的 `NOV30-H72K9` 和 PDF 正文。该结论不依赖模型再次查找 PNG 路径。服务正常停止后，核对本次进程、端口及 Worker IPC 均已释放。

## 防错模式与资料同步

进入已经启动的异步任务或队列时，请求资源应随工作项显式传递；ContextVar 只能证明当前任务的绑定，不能证明常驻消费任务收到资源。每轮应同时定义有资源与空资源的语义，防止旧窗口复用。本次以真实 SDK 回归保护该约束，并同步中英文 `multimodal-model-settings.md` 和受管文档索引。

## 遗留与后续

真实验收使用等价生成的 PNG/PDF 夹具，没有取得 issue 原始附件或事故版本的 Linux 安装包；不将 Windows 源码实测等同于原始发布包验收。远端 CI 与其他平台仍需按 PR 执行结果确认。

## 2026-12-01 评审与 UT 补充

依据 !11352 的四项评审建议完善边界，并同步 !11353：原生图片快照仅接受 list，`None` 等非列表值按空快照处理；`run` 先检查 Mapping 再复制；读取侧同时支持属性、dict、UserDict 和只读 Mapping 形态的 inputs、RunContext 和 extra，显式空快照仍优先于旧 ContextVar。新增 20 个边界用例，未修正实现时其中 15 项实际失败，修正后全部通过。

并发 SDK 用例改为逐个登记已启动 Agent，后续创建失败时也能进入清理。对真实 SDK 注入第二个 Agent 创建失败，原用例未调用第一个 Agent 的 stop，修改后调用一次；两个依赖版本均验证该差异。

附件 CI 日志对应 develop 候选合并树 `0cc08c4393c546f1dbcef6b2ec75bf11bdf0cd1d`，结果为 4 failed / 31121 passed / 282 skipped。三项 evolve UT 用完整键集合断言宿主模型元数据，未允许新增的本轮图片快照；改为检查所需键是子集，继续校验 run.kind、模型引用类型和长度，不维护额外资源的白名单。

另一项 control-input 清理 UT 只模拟了历史 append，却仍调用真实请求完成写入并在两秒内等待回执。该用例单独运行可通过；在受控写入队列延迟下可复现相同超时。修正 fixture，将完成回执也作为受控外部端口，并明确断言回执未完成时不能关闭适配器，回执完成后任务取消、终态为 cancelled、所有权释放且适配器仅关闭一次。保持生产清理和持久化等待逻辑、原两秒超时不变。该服务及用例只存在于 develop，不向 release 引入不存在的业务模块。

本次最终同步目标基线为 develop `bd4d455a30f1dff89cdd18048112dfb6d8aaede5`、releases/0.2.10 `a584e8edc7ae601af29479b3b4c1c4fee3af901b`。采用各自锁定 Core/Gateway，Windows Python 3.12：定向 develop 113 项、release 88 项通过；图片降级、媒体热更新、会话消息、完成回执和 steer 图片等相关回归分别通过 276 / 271 项，合计 389 / 359 项。合入最终基线后再次运行相同测试集合。SDK 回归使用记录最终模型消息的测试模型；此前真实 Qwen 验收仍是 2026-11-30 的对应候选证据，不冒充本次重新调用真实模型。

当前 develop 上游迁移在 Windows 空数据目录也需要符号链接权限，本次本地验证使用现有 `JIUWENSWARM_DATA_LAYOUT=legacy` 诊断开关及全新隔离目录；release 使用默认 profile 布局。未修改机器权限或迁移代码。上述结果不代表 Linux 全量 3 万项 UT 已重跑，新 PR HEAD 的远端流水线应独立确认。

## 2026-12-01 中断恢复图片补齐

本节续写同一故障的恢复边界，完善“无图清空”规则：普通无图新任务传 `[]`；原生图片路由下，没有新图片的 `InteractiveInput` 传内部 `None` 继承标记。Core 加载中断状态、恢复原查询后，图片读取器才从该模型上下文已经安装的图片适配器读取原快照。新上传图片优先替换；非原生路由仍显式传空。没有恢复上下文或原图片时返回空，不回退其他请求的 ContextVar。

复用已有窗口适配器保存的文件清单，不新建全局或会话图片缓存。显式空快照仍优先于原适配器，任务结束或取消后开始的新无图任务不会再次入图。RuntimePromptRail 与图片 Rail 使用同一读取器，恢复时移除“本轮没有附带画面”提示，新无图任务重新添加该提示。

证据修正：此前本地恢复探针的测试模型 `stream()` 只输出文本，没有传递 `tool_calls`，不能作为实际 ask_user 暂停证据。本次补齐流式工具调用，并断言 Core Session 确实持有相应 `ToolInterruptionState` 和 pending tool call，恢复完成后状态消失。以此替代旧恢复探针的中断证明；2026-11-30 的单轮真实模型入图验收不受该探针问题影响。

使用相同的新测试、仅换回本轮修改前的生产 helper，两个分支均有四个 SDK 用例因恢复后缺图失败，暂停状态断言全部先通过。补丁后验证连续两次 ask_user 恢复、恢复时上传新图、并发会话各自恢复、恢复执行中取消后新无图任务，模型请求中的 PNG 完整字节均符合预期；同时覆盖非原生路由、不成立的恢复上下文、无原图及旧 ContextVar 隔离，中英文当前媒体提示恢复/清空。

关闭原生图片能力时，原 Rail 只清理消息中的图片块，没有移除之前安装的窗口适配器，后续构建请求仍会再次注入旧图。本次同时在非原生分支移除该适配器；两个分支的开启→关闭→重新开启 SDK 用例在修改前均因关闭后仍携带旧图失败，修复后三次模型入图数量为 `[1, 0, 0]`。该清理只移除本模块标记的适配器。

本次主回归 develop **405 passed**、release **375 passed**。新基线相关的中断输出交接、历史读取、记忆装配和结构化问题测试分别 **449 passed / 7 skipped**、**448 passed / 7 skipped**，合计 **854 / 823 项通过**。跳过项为 Windows 符号链接权限限制一项及已有 init.prompts.ts 路径缺失六项，没有把跳过项计为通过。

测试使用分支锁定 SDK 和可记录最终消息的脚本模型，没有重跑真实 Qwen、原始 Linux 安装包或远端全量 UT。本地证据目录为 `artifacts/issue7295-resume-fix-20261201/`，包含 `real-resume-before`、`final`、`target-integration` 的日志/XML、对照源码指纹及候选提交证明；验证前已合入各自目标分支的最新可见基线。

## 2026-12-01 最新评审建议与复验

最新 !11352 / !11353 评审均为 PASS，没有 Must Fix 或 Should Fix。本轮处理其维护建议：

- NTH-11353-01：在 `user_prompt_builder.py` 模块 docstring 集中定义非空列表、空列表和 `None` 的三态含义，以及两处 RunContext 的读取优先级、缺键时才使用旧 ContextVar 的规则。
- NTH-11353-02：保持先取 `inputs.run_context`、再取内层桥接值的既有行为；新增三态优先级矩阵和外层仅有其他 metadata 时的桥接回归，没有为风格一致改动当前行为。
- NTH-11353-03：明确窗口适配器属于进程内资源；仅恢复 interruption checkpoint 不会重建它。受控回归对恢复后的 RunContext 进行 JSON 往返，在全新空模型上下文中断言不读取旧上下文或其他请求的 ContextVar 图片。该用例是缺资源保护，不冒充真实 Worker 重启后的图片恢复验收。中英文用户说明明确图片上下文丢失后需要重新上传；本轮不新增 SDK 图片持久化能力。
- develop 前次文档索引建议：在本记录 modules 增加实际输入交接所在的 `jiuwenswarm/server/runtime/agent_adapter`，通过文档工具把本记录登记到相应模块章节。

本轮没有改变快照写入、读取或清理的运行逻辑，没有修改接口、依赖、权限或默认配置。新增五个边界项，在同步最新目标 develop `46a48660f7bcc629153db5ae2b5042af7476204d`、release `00df7d4d0556d84b38ae02cb71d4119ab58e7210` 后，主回归分别 **410 / 380 passed**；相关回归含本次上游浏览器分派变更，分别 **464 / 471 passed、各 7 skipped**，合计 **874 / 851 passed、0 failed、各 7 skipped**。源码、依赖声明和测试指纹在每组检查前后核对一致。

远端 develop 上一候选 `f3c04243f99536d4005045859ae3db90591c2754` 的 UT 报告已独立下载核对：报告内 GIT_COMMIT 一致，**31373 passed / 282 skipped / 0 failed / 0 errors**。这属于该提交的全量结果，本轮后续提交的 CI 仍需单独确认。报告摘要、评审原文、本地命令/XML 与实际服务验收保存在 `artifacts/issue7295-final-review-20261201/`。

### 最新源码的真实服务验收

使用新生成的 PNG（独有校验码 `DEC01-R3-08D37149`）与等价 PDF，文件分目录存放。验收客户端先创建隔离 Work 项目并按当前 Web 流程切换至新会话，再执行 `chat.send`：`media_items` 同时包含 image/document，正文仅以 `@路径` 引用 PDF，等待 `chat.processing_status.is_processing=false`。辅助项目与视图绑定仅用于客户端准备，不改变图片载荷或模型路由。模型使用现有 Qwen3.8-Flash 配置，启用原生图片输入，沿真实 Gateway、Front、常驻 Worker 调用模型。

未修复 release 基线 `00df7d4d0` 的首次 provider 请求图片数仍为 0。一个基线运行在后续文件工具中找到了 PNG 并最终给出正确文本，说明只看最终答复会把工具补救误判为原生投递；此处使用首次 provider 请求作为核心负向证据。另一次未绑定会话视图的初步采集仅获得后台最终回复、客户端收流不完整，未计为完整接口验收。

两个 PR 的首次 provider 请求均携带原 PNG，SHA256 为 `9ce4eeccfd6945e3d27ca2b17a69f6354f06e96b9fa9e2609ba27613c1c866f1`；三次主模型请求的图片数均为 `[1, 1, 1]`，最终答复同时包含图片独有校验码和 `上传文档测试专用pdf文档`。实际工具仅搜索并读取 PDF，没有列目录寻找 PNG 或再次读取 PNG。两个会话都收到 `is_processing=false / is_complete=true`，验收时三处图片相关运行源码指纹已记录，并与最终候选核对。

停止 CLI 在基线与两个 PR 的这组 Windows 服务运行中均曾返回 1；未将其返回码记为成功，也未修改生产关闭逻辑。服务退出后独立等待并核对本次拥有的 PID/创建时间、监听端口与 Worker IPC，最终全部释放。验证平台仍为 Windows Python 3.12；原 Linux 日安装包和原始附件没有取得，跨 Worker 重启后的图片自动保留仍属于上述已说明的支持边界。

### 最终目标整合补充

收尾整合到 develop `5dea077c97723fc39fed37dc483f2dca5e07c36c`、release `7bfe782a31daffc9f80d0d2c7bb22e38be5c059f`。Office 历史分页改动在两个分支分别加测 33 项通过。develop 后续模型选择改动涉及 ModelFactory 实际调用方，已重新运行同一 410 项主回归、追加 81 项模型选择/分派检查，并在最终调用方代码上再次运行真实 Gateway/Front/Worker/Qwen 验收；81 项中 15 项为重复复验。按用例去重后最终为 **develop 973 passed / 7 skipped、release 884 passed / 7 skipped，均 0 failed**。

develop 最后一次真实验收主模型入图数为 `[1, 1, 1, 1]`，release 保持 `[1, 1, 1]`；首次请求均有同一原 PNG，最终同时识别图片独有编码和 PDF 正文，正常收流结束。首次模型请求的文本不含独有编码，也不含与图片矛盾的“本轮没有附带画面”提示；工具仍没有另行寻找或读取 PNG。记录同时包含最终 ModelFactory 源码指纹，实际验收数据与最终候选运行代码再次核对一致，服务退出后的进程、端口及 IPC 均已释放。此次之后仅同步验收记录与 PR 信息，不再改变运行逻辑；新 HEAD 的 CI 结果仍独立确认。

## 2026-12-01 新 HEAD 分层 UT 修复

附件 `99fd8057-2e6e-49a2-b3ab-ed378b0272f6.zip` 的流水线对应 develop PR !11352：source `de6382f4cd22b169362853b82d3af28dc16355fa`、target `748ad715499c5038958c2abf84b88e9fddfed3dc`、CI 合并提交 `b97df6aa5f3825b2a8be046676d139e58e1519d1`。实际结果为 **1 failed / 31428 passed / 282 skipped**，另有 30 个 subtest 通过。唯一失败是 `test_root_regressions.py::test_no_new_layering_violations`；不是图片 SDK 回归失败。

根因是已集成上游 `5dea077c9` 的企业模型选择校验从 common 直接引用 enterprise。将企业生效配置解析与版本判定移回 AgentServer 的 ConfigAdapter，通过当前请求的注册参数注入异步校验函数；common 保留通用选择校验、计划任务限制和落盘职责。企业模板选择继续使用与对话一致的有效 catalog，未知模型与缺失有效配置均在落盘前拒绝，原请求对象传入企业配置解析。个人版与没有宿主回调的共享入口保持本地 catalog 校验。未增加进程全局注册表或放宽分层白名单。

同时移除 `common.schema.message -> enterprise.edition` 已消除依赖的旧白名单；该条在日志中属于清理提示，并非本次新增违规。0.2.10 没有上述企业校验反向依赖，修复前该 UT 已通过，本分支只同步白名单清理和验证记录。

本地 Windows / Python 3.12、分支锁定依赖与隔离数据目录：develop 失败 UT 先复现相同两条新增违规；修复后包含该 UT、模型资源/空配置和原生图片 SDK 的主回归 **222 passed**，配置面板注册链、企业模型、模型选择存储及 Gateway 共享消费方 **443 passed**（两组有重叠，不相加）。新增四个用例通过真实 ConfigAdapter 注册链分别覆盖个人版、合法企业模板、企业环境误选本地模型、有效配置缺失，并核对校验发生在持久化之前和原请求身份。0.2.10 同类定向回归 **110 passed**。原生图片快照和 Rail 运行代码没有变化；本轮没有重新调用真实外部模型。新提交的远端全量 CI 仍独立确认。

### 当前目标与新依赖复验

修复提交为 develop `bab1fb70229d7e24933d4ad02f398fcdadbad8a3`、release `aee2f287f7bfffaf5ba03709bb13a7312b791b9d`。推送前整合目标 develop `7b849744cdd135e57ccff2bbfa299450e7bfb253` 与 release `7ee09bdefbd8697d8f262454bc9db1affa5469ef`，合并无冲突。develop 上游同时更新 Core 为 `5eba664c40daed81a1304c2ab6bebbb4d961b153`、E2A 为 `15146004031aa4b8328b944491d6c3b8473bcfea`；在独立 SDK 安装目录按新 pin 复验，Gateway 仍为 `47ffa704cce079b5fa20899bb84e5907ba1e052f`。release 保持原锁定依赖。

develop 整合后运行图片输入主回归、配置面板消费方和本次上游 Todo/权限/中断相关用例，结果 **1054 passed / 1 failed / 0 skipped**。附件中的分层 UT、四项 ConfigAdapter 校验链和原生图片 SDK 用例均通过。额外失败 `test_read_pdf_requires_matching_invocation_path_facts` 为 Windows 原生反斜线与测试 `as_posix()` 断言不一致，在未修改的 develop 目标 `7b849744c`、相同新 SDK 上单独复现；对应权限实现和测试与目标相同，不归因于本次修复。

release 整合后目标 UT 与 SDK 检查 **199 passed / 2 skipped**。额外检查 `tests/agents/swarm/test_swarm_assembly.py` 得到 **210 passed / 16 failed**；在未修改的 release 目标 `7ee09bdef`、相同 SDK 上得到同样 210/16，逐项失败集合一致，相关源码和测试与目标相同。两项跳过为 Windows 平台条件。上述基线问题单列，不把整组测试写成全绿。本轮没有重新调用真实外部模型，更新后的远端全量 CI 仍需按新 HEAD 独立确认。

## 2026-12-02 目标分支冲突同步

以 PR !11352 原 head `af1e0db4279025d9271da8f0cf2e8973edeff6ee` 整合 develop 目标 `ca15f566ec171925c1cc8ea9a25b2ac39bff7fe6`；配对 !11353 整合 release 目标 `89f472c07208f13cd332095e4f79fffaf91de782`。develop 唯一文本冲突在 `scripts/check_layering.py`：上游为 common 的企业模型目录依赖增加两个白名单条目，本 PR 已用 ConfigAdapter 按请求注入校验器消除对应依赖，合并后继续移除这两个不再对应实际引用的条目，保留其余有效基线及上游改动。release 自动合并，无文本冲突。

develop 目标的 Gateway pin 更新为 `33f27d7238f61c7b34c4c10318e172afcd93b9ef`，在独立目录安装并核对实际 SDK 来源；Core `5eba664c40daed81a1304c2ab6bebbb4d961b153`、E2A `15146004031aa4b8328b944491d6c3b8473bcfea` 保持目标锁定版本。release 按本分支锁定 Core/Gateway/E2A 验证。合并状态下定向回归 **develop 619 passed / release 567 passed，均 0 failed、0 skipped**，覆盖分层 UT、模型资源与选择存储、真实注册链校验、图片状态/热更新、暂停持久化、Gateway 配置面板及原生/补充图片 SDK 场景；两个分支各九项原生图片 SDK 场景均通过。记录了源文件、测试和锁文件指纹，提交前再次核对；本轮未重新调用真实外部模型，先前平台/团队基线问题保留原有适用范围。

已独立读取原 develop head `af1e0db4` 的远端 UT 报告，报告内 GIT_COMMIT 与原 head 一致：**31461 passed / 282 skipped / 0 failed / 0 errors**。该结果仅证明原提交；本轮同步后的新 HEAD 全量 CI 单独确认。

收尾时 develop 目标推进至 `5e9ec13d1a1525f08d9bfdb59bfa01e67608160c`，仅增加应用终态流结束标记与对应测试。继续合入后，补测客户端执行/恢复、流完成边界、事件约定和原生图片 SDK，**117 passed / 0 failed / 0 skipped**；其中九项图片 SDK 为重复复验，和前述 619 项按用例去重后共 **727 passed / 0 failed / 0 skipped**。运行依赖不变，除上游 `stream_projection.py` 的终态标记变更外，先前回归的源码/测试指纹仍匹配；该文件已由本次增量回归覆盖。release 目标保持 `89f472c`，567 项结果仍适用。
