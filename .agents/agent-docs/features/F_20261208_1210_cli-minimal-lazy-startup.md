---
id: F_20261208_1210_cli-minimal-lazy-startup
title: Process CLI 极简模式与启动依赖按需加载
type: F
author: 刘瑜

modules:
  - jiuwenswarm/channels/process_cli
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents/harness/common/rails/interrupt
  - jiuwenswarm/agents/harness/code/rails
  - jiuwenswarm/agents/harness/minimal
files:
  - jiuwenswarm/channels/process_cli/commands.py
  - jiuwenswarm/channels/process_cli/display_context.py
  - jiuwenswarm/channels/process_cli/main.py
  - jiuwenswarm/channels/process_cli/repl.py
  - jiuwenswarm/server/runtime/agent_adapter/model_context_config.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/prompt_context.py
  - jiuwenswarm/server/runtime/agent_manager.py
  - jiuwenswarm/runtime/plan.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/resume_protocol.py
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/agents/harness/code/rails/__init__.py
  - jiuwenswarm/agents/harness/minimal/skill_preparation.py
  - tests/unit_tests/agentserver/test_minimal_runtime.py
  - tests/unit_tests/agentserver/test_startup_import_boundaries.py
designs: []
design_note: 用户明确要求联合优化、验证并适配 0.2.10/develop；本次复用已有 MinimalAdapter，调整 CLI 入口和导入边界，不新增运行时架构。
---

# Process CLI 极简模式与启动依赖按需加载

## 关联依据和范围

2026-12-08 的明确开发任务：缩短命令输入到 Agent 回复的时间，同时优化“注册后依赖加载与初始化”和 CLI 极简模式入口。
现行入口契约见 [Process CLI 模式](../../../docs/zh/Process_CLI_Model.md)，对应英文文档同步维护。
本记录描述本次 Swarm 实施，不替代 Core 的 Harness/Rail 契约。未修改 Core、第三方依赖版本或锁文件。

## 实际实现和决定

1. 非交互 `--mode minimal` 和交互 `/mode minimal` 复用已有 MinimalAdapter；参数补全包含 minimal，工作环境为 code，`/plan` 在 Minimal 下明确拒绝。保留现有 code.normal 默认值和模式名称规范化；不生成 minimal.normal。
2. 将原 Deep 模块中的模型上下文、tokenizer 和 KV affinity 配置函数原样移入 `model_context_config.py`。Minimal 调用共享配置模块，避免为了配置加载完整 Deep 适配器及其 Team/Code 依赖。Deep 保留原函数名的真实对象别名，已有 Code/Work 调用继续有效。压缩、模型切换和 tokenizer 选择逻辑保留。
3. 将恢复请求的纯分类函数及演化审批常量移入 `resume_protocol.py`，让 Runtime、AgentManager、prompt context 和 Facade 判断请求时不用加载权限 Rail 实现和审批 UI 辅助模块。旧位置保留真实对象别名；Gateway 新协议和旧 skill evolution interrupt transport 判定保持原样。
4. `interrupt_helpers.py` 按首次使用导入计划审批和 CUA 展示辅助函数；Code rails 包按首次访问加载真实类。导入成功后缓存实际对象，支持旧模块显式导入、类身份、可发现性及未知属性的 AttributeError，不缓存失败或吞掉异常。

选择按功能需要加载，而非后台预热：不增加竞态任务，也不把导入搬到首次工具调用之前的无条件路径。Minimal 仍正常构建权限控制、上下文压缩、事件和持久化设施，并通过实际 Runner、DeepAgent 和 Model 执行。

## 验证方法

基线分别固定 releases/0.2.10 `9d2c3b48bdacd3973812609dc7581ee4e888f338` 和 develop `b897df94addf6b59c023741b6cb92a674acb0416`。
使用 `uv sync --frozen --no-dev --no-install-project` 得到各自锁定依赖，再构建和安装 WHL。Core 分别为 `405f42082e971f22eaa0dce205c5a25693e28dcc` 和 `786194219701c7947e82c0cd449bb9f20d690bd2`。

- 导入边界回归启动独立 Python 进程，在目标模块加载前设置阻断器，验证 AgentManager 不加载完整 interrupt helpers，Minimal 上下文配置不加载 Work/Code/CUA/Code planning 模块。
- 现有 CLI、上下文、审批转换、Minimal 实际 SDK/工具/权限恢复测试使用 `pytest -q -o addopts= -o log_cli=false --asyncio-mode=auto`。清空 addopts 时显式保留项目的 asyncio auto 设置。
- 性能对照使用安装的 WHL。CLI-only 对照仅修改基线 WHL 的四个 CLI 文件并更新 RECORD；其 Runtime/Agent 导入保留基线。这样与联合候选的 Minimal 对照能单独衡量导入优化。普通模式作为联合变化前后的参照。
- 命令启动前在父进程记录 perf_counter_ns；sitecustomize 仅安装探针，不提前导入产品模块。在原始注册日志调用、Runtime.start、Agent 装配、Model.stream、实际 HTTP 和 CLI 输出记录单调时钟。五阶段首尾衔接，不重复累加嵌套 spans。
- 本地 OpenAI 兼容 HTTP/SSE 服务返回固定正文，通过实际 CLI → Runtime → Agent → Model → HTTP 路径执行；该服务是可控模型对照，不是真实远端大模型。新进程交错顺序采样、预热单列，并另做无探针核对；系统文件缓存保持自然状态。

## 实际结果

- 固定基线上的上下文、审批转换和导入边界：106 passed。
- 完整 CLI 加 Minimal/权限/恢复回归：1120 passed，2 skipped。

本分支安装 WHL 的本地 HTTP/SSE 对照，单位秒，保留全部样本：

| 对照 | 模式 | n | 解释器/核心 | 注册 | 注册后依赖 | Runner/扩展 | Agent→派发 | 派发累计 | CLI 回复均值 | CLI 回复中位数 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| cli-only | code.normal | 3 | 1.236 | 3.465 | 2.210 | 0.176 | 4.157 | 11.245 | 12.011 | 11.402 |
| cli-only | minimal | 5 | 1.229 | 3.376 | 2.145 | 0.177 | 1.920 | 8.847 | 9.754 | 9.791 |
| joint | code.normal | 3 | 1.228 | 3.373 | 0.483 | 0.900 | 5.457 | 11.439 | 12.204 | 11.448 |
| joint | minimal | 5 | 1.405 | 3.681 | 0.601 | 0.961 | 2.742 | 9.389 | 10.380 | 9.687 |

仅比较 Minimal，注册后阶段 2.145→0.601 秒，但 CLI 回复均值 9.754→10.380 秒，中位数约 9.791→9.687 秒。首组联合候选在前置导入和注册阶段较慢，未剔除，也未确定归因；本批样本不能证明额外按需导入带来稳定的端到端净收益。普通模式到联合 Minimal 的回复均值为 12.011→10.380 秒。

无探针核对每组仅一次：release 的 CLI-only/Joint Minimal 为 11.578/13.001 秒，develop 为 9.188/9.415 秒；这两组单次结果均未证明额外按需导入提速。importtime、预热和实模型结果均单列，未混入上表。预热中出现 72–83 秒样本，原始记录保留，不用于这批缓存自然预热后的主表。

- 安装包实际远端模型 `develop-joint-minimal-real-direct-no-proxy`：进程退出 0，收到回复 14.704 秒。
- 安装包实际远端模型 `develop-joint-minimal-real-read-file-smoke`：进程退出 0，收到回复 14.216 秒。
- read_file 实模型验证：随机内容未写入提示词，独立文件内容与最终回复逐字一致，并观察到实际工具调用。
- 实模型首轮继承代理时超时；独立 HTTPX 继承代理也超时，禁用代理继承后收到 HTTP 200。成功验证仅在子进程移除 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY，max_tokens=256、temperature=0，未改系统环境。
- 另一次 release 读文件在工具返回后，第二次模型请求超时；保留失败，未确定归因。release 无探针重试和 CLI-only 基线对照均成功，develop 带探针的完整读文件也成功。
- 两个安装包的真实 PTY 均通过 Work→Minimal、/plan on 拒绝和退出 0；该交互检查不调用模型。
- 对目标分支 `312be587c81871de5f78d335f53bfe71302d5880` 的真实合并结果回归：1229 passed, 2 skipped in 193.80s (0:03:13)；无文本冲突。

候选与安装包逐个核对 Python 文件：release 1827 个、develop 1949 个全部一致；各自对照依赖版本分别 273/274 个一致，CLI-only 相对原 WHL 的有效代码差异严格为四个 CLI 文件。所有 Joint Minimal 的首次 Model.stream 快照均不含完整 Deep/Code 适配器、Code planning rail 和 CUA approval rail。

## 边界和遗留

- 连接器/解析器的 Core 注册链未在本次修改。仍需使用的 Core import、Runner、扩展、权限和上下文压缩不会因 Minimal 被移除。
- “注册后依赖加载与初始化”是最后注册日志到 Runtime.start 之间的经过时间，包含该窗口中的依赖加载，不是 lint 检查。延迟后若某模块在 Agent 装配阶段仍被需要，其成本仍计入命令到 Model 派发和回复的总耗时。
- Windows/Python 3.11.15，隔离 home/config/data 并使用既有 `JIUWENSWARM_DATA_LAYOUT=legacy`；未验证默认 profile 迁移、Linux/macOS、Web/TUI 外观、前端构建和完整远端 CI。
- 性能数字仅适用于所列硬件、依赖和样本；真实模型网络与生成时间单列，不把一次实模型成功解释为稳定 P95 或生产环境保证。

## 资料同步和交付判断

更新中英文 Process CLI 使用文档；增加导入边界回归，并继续运行现有行为回归。未新增公共 Runtime/E2A 协议或更改权限授权规则。
索引由 sync_documents.py 更新，仅纳入本次记录；证据目录保留版本、安装包哈希、逐次打点日志与测量脚本，配置中的真实凭据不进入 PR。

## 2026-12-08 后续复核与修复

复核发现两处需要修正的行为：审批模块改为延迟加载后，Work 计划审批及 Work/Code 共用 CUA 审批的 builder 会捕获导入异常并返回 None，装配器因此可以跳过审批 rail；另外，冷进程中的 `from interrupt_helpers import *` 缺失七个延迟导出名称。前述正常路径测试不能覆盖这两种故障或兼容场景。

本次删除两个审批 builder 的异常吞咽，让导入和初始化失败直接中止对应装配，异常保留原始类型及上下文；Cron 的 CUA 提前返回 None 保持原样。不新增基于 CUA 开关的装配分支，正常挂载位置和配置读取时机保持原样。为 interrupt helpers 显式声明原有 49 个通配导出名称，包括旧的重导出；普通导入仍保持延迟加载，显式请求或通配请求取得真实对象，失败不缓存。

影响范围是共享后端消费者，适用于使用相同 builder/helper 的 CLI、Web、TUI 等渠道。CLI 的 Minimal 模式参数接入仅影响 CLI。常驻 Worker 仍在 `preload_shared_execution_code` 预加载 Deep，不能将进程式 CLI 的导入收益直接推广到其他渠道或每次请求。

- 修复后的导入边界、CUA 审批、Cron 和必需 rail 组合回归：106 passed。
- 重新构建、安装 WHL 后，两个版本各自的冷通配导出集合与原基线 49 个名称完全一致；七个延迟名称保持真实对象身份，重复通配导出稳定，普通 import 不加载计划/CUA 审批模块。
- 安装 WHL 的故障注入：两类审批模块的导入失败和初始化失败均终止实际 rail 装配，解除故障后重试成功；Cron CUA 跳过保持有效。该验证不执行桌面操作。
- 修复后的 CLI、Minimal SDK/权限/恢复及共享 AgentServer/上下文/审批消费者回归：1488 passed，2 skipped。
- 两个版本共 8 次安装包实际 CLI 场景全部通过：Work 缺失计划或 CUA 审批、Code 缺失 CUA 审批均退出 1，服务端收到 0 次模型请求；同时阻断两类审批模块时，Minimal 正常请求并输出回复。模型服务为本地可控 HTTP/SSE，不是远端大模型。

此前性能表保留为修复前那一版候选的历史采样；本轮修复后的验证单列，不能将历史采样直接当作新包的测量。


### 修复后最终复验记录

对已拉取目标分支 `cbf14bf4e1dedfd0fddf8650c1732c2b9f42fb93` 的实际合并结果回归：1491 passed, 2 skipped in 213.34s (0:03:33)；无文本冲突，依赖声明及锁文件与固定基线一致。合并预览后仅补充文档验证记录，修复的 Python 代码及回归用例保持不变。

测试进程全部退出后，串行运行安装 WHL 的正常 CLI → Runtime → Agent → Model → 本地 HTTP/SSE 链路：

| 模式 | 探针 | 命令到 CLI 回复 s |
| --- | --- | --- |
| minimal | 打点 | 7.231 |
| code.normal | 打点 | 10.263 |
| minimal | 无探针 | 8.972 |

每格仅 1 次冒烟，用于确认修复后正常回复和导入边界，不能证明稳定提速或 P95。打点 Minimal 的首次模型请求前仍未加载完整 Deep/Code 适配器、Code planning、计划审批及 CUA 审批模块。新包的五阶段原始打点与无探针结果单列保存；既有历史 A/B 表不混入新样本。未做 Web/TUI/IM 完整联调或远端 CI 验收。

## 2026-12-08 Minimal 首次回复的进一步优化

前一轮五阶段复核说明：移除提前导入后，Runner 和 Facade 首次使用公共依赖时仍需付费，不能把第三阶段下降全部解释为总耗时收益。本轮只消除 Minimal 普通回复用不到的宿主 Skill 目录准备，不削减 Runner、权限、上下文压缩或持久化。

本轮同步基线固定为 releases/0.2.10 `22f9c64a985baa1f3b2f31ddd3fde987364009b2`、develop `5f36e0516b6ea24b79394c7c459564bae2aed818`，分别叠加上一版 PR head `28445f76593c0b3f35ba87c408935701f754c7f6`、`05b32ede5965f73adca20c8c7ed938e9cda47771`。这里的 base 是同步后的旧 PR，candidate 是本轮增量，不与前述历史表混为同一批采样。

1. AgentManager 仅为 Minimal 向既有 Facade 传入私有的按需初始化标记。默认 Facade 构造、Code/Work 初始化和真实管理接口保留；该行为对所有经过此 AgentManager 的 Minimal 消费者生效，不是渠道判断。
2. Facade 按需导入真实 SkillManager/SkillRpcError，保留显式及冷通配导出的对象身份。构造成功并绑定 SkillNet 完成回调后才缓存实例；失败不缓存空目录。MinimalAdapter 接收同一 Facade 的工厂，并在线程锁内共享首次创建结果。
3. 普通 Minimal 回复不读取宿主全量 Skill 目录；选中 Skill 在模型请求前通过既有启用校验并读取完整文件。原 SDK skill_tool、bash、read_file 的 schema 和实现保留。
4. 真实 SDK skill_tool 的 get_skills 是同步回调，因此新增轻量的 MinimalSkillPreparationRail：在权限放行后、原工具执行前通过 asyncio.to_thread 准备目录。SDK 会吞掉普通回调异常，故准备失败使用 AbortError(cause=原异常) 中止该回调链，阻止同步工具再次创建；后续调用仍可重试。SDK 拒绝工具后仍执行后续 Rail，因此准备 Rail 同时检查既有 _skip_tool 标记，避免被拒绝的调用创建目录。线程初始化不改写工具权限规则。
5. Release 的 Minimal 不再执行 Facade 中仅服务 Team 目录的准备；单 Agent SkillManager 继续解析原来的 Workspace/skills 路径。Develop 目标分支已去掉该无条件 Team 准备，本轮不重复改造。

当前 Minimal 契约同步至 `jiuwenswarm/agents/harness/minimal/docs/specs/S_01_minimal-mode.md`。本轮未修改 Core、连接器/解析器注册、依赖声明、锁文件或默认模式；未添加后台预热和并行启动任务。

### 本轮行为与兼容复验

- 补齐准备失败中止回调链后，CLI、Minimal、权限/恢复、上下文/审批和 Skill 管理相关广泛回归：release 1609 passed、2 skipped；develop 1624 passed、2 skipped。
- 随后修正 SDK 拒绝后仍继续执行后续 Rail 的多余准备，最终源码的真实 Minimal SDK、AgentServer 模式及冷导入边界复验：release 183 passed in 115.49s；develop 182 passed in 105.81s。两组验证分列，不将广泛回归称为最后局部修正后的全量重跑。
- 最终 WHL 的源码、包内及安装位置 Python 文件逐字节一致：release 1829 个，develop 1953 个，RECORD 有效；同分支对照的依赖版本和 Core pin 一致。
- 最终安装包冷 Facade 通配导出：release 115 个、develop 106 个名称均与各自同步基线一致；SkillManager/SkillRpcError 保持真实对象身份，普通 import 不加载 SkillManager。
- 最终安装包两分支共 6 个行为场景全部退出 0：真实 CLI 首次 skill_tool 通过真实 SkillManager 读取 SKILL.md，随机正文未写入提示词，在下一轮实际 tool 消息独立核实；选中 Skill 经 CLI 共用 Runtime client 在首次模型请求前读取完整 YAML/正文；真实 CLI 拒绝 skill_tool 时实例化计数为 0，模型未收到文件正文。前两种准备均不在 Runtime 事件循环线程执行。冻结的机器 JSON schema 未扩展 Minimal，选中 Skill 的程序驱动不当作完整 CLI 入口证据。


### 本轮最终安装包五阶段对照

测量代码提交 `d5dff88c12c3e7617478e92f266275fc8820c5ce`，base 为本轮上述固定目标叠加旧 PR 的同步结果。使用实际安装 WHL，包内 Python 文件与提交、源码及安装位置均已核对；后续只追加本段文档，不改测量代码。两分支八组共 48 次启动全部退出 0：每组额外预热一次，Minimal n=5、code.normal n=3，另有每组一次无探针；各次均为新 OS 进程，串行交错顺序，复用前一轮隔离测试 profile，系统文件缓存保持自然状态。预热不进入均值，不据此比较空 profile 或完全冷文件缓存。

单位秒，正式样本均值，全部保留：

| 构成 | 模式 | n | 解释器/核心 | 注册 | 注册后依赖 | Runner/扩展 | Agent→派发 | 派发累计 | Agent 首段正文 | CLI 首段回复 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| base | minimal | 5 | 1.205 | 3.101 | 0.405 | 0.765 | 2.225 | 7.702 | 8.464 | 8.464 |
| candidate | minimal | 5 | 1.102 | 2.936 | 0.431 | 0.760 | 2.124 | 7.353 | 8.132 | 8.132 |
| base | code.normal | 3 | 1.152 | 3.215 | 0.450 | 0.840 | 4.427 | 10.084 | 10.848 | 10.849 |
| candidate | code.normal | 3 | 1.078 | 2.968 | 0.437 | 0.798 | 4.202 | 9.483 | 10.092 | 10.092 |

Minimal 的 CLI 回复中位数 base/candidate 为 8.455/8.101 秒；范围分别为 7.955–9.316、7.569–8.537 秒。无探针单次为 8.039/8.049 秒，仅作链路与探针核对，不单独作为稳定提速证据。

首次模型派发前的 Facade import 均值 base/candidate 为 0.727/0.656 秒，Facade 构造为 0.006/0.003 秒，SkillManager 构造为 0.003/0.000 秒；这些是嵌套 span，不与五阶段重复累加，整个端到端降幅也不全部归因于 Skill 延迟。所有 candidate Minimal 普通回复快照均未加载 SkillManager、Team bootstrap、完整 Deep/Code、Code planning、计划审批或 CUA 审批，仍为真实 MinimalAdapter 与三个原工具。

本地固定 OpenAI HTTP/SSE 返回用于隔离网络与文本生成波动；实际经过 CLI → Runtime → Agent → Model → HTTP。五阶段之和到首次 Model.stream，Agent 首段正文和父进程读到 CLI 回复分别记录。注册窗口包含伴随 import，Runner 窗口包含持久化及共享启动，不等于纯 Runner.start。n=5/3 的小样本和单次无探针不能承诺稳定 P95；code.normal 只是控制组，不将其波动归因为本轮提速。

本轮完整日志和脚本单列于 `cli-minimal-next-final-20261208-1820`，不混入旧候选或 importtime 诊断。仍未验证默认 profile 迁移、Linux/macOS、Web/TUI/IM 完整联调和远端 CI，也不把旧版实模型成功当作本轮远端模型性能证据。

本轮 Minimal 回复均值减少约 0.332 秒，Agent→派发阶段减少约 0.101 秒。SkillManager 构造原本仅约 0.003 秒；整个总耗时差值包含其他启动窗口和调度的变化，不能全部归因于本轮 Skill 按需初始化。 样本范围明显重叠，控制组亦有波动，当前数据不能作为稳定端到端提速的充分证明。


### develop 提示词更新合并后的复验（dc9e2c4）

上一节 develop 对应 5f36e05 快照；测量后目标更新为 `dc9e2c4df2acf824e27321d355e3a7b7c1c5aa0b`，因此重新冻结对照。候选合并提交为 `a87d3db3527462159c79e4c516e6eac267ef31a6`，旧 PR 加新目标的对照为 `8c53af9d78a9ceae79cc7196f3607ca12ba3a0ae`。两者均保留共享上下文函数的真实别名和上游新加的 `_build_context_assemble_rail(compact=...)` / `include_tools=not compact` 语义，没有把配置帮助函数复制回重型模块。

新目标与此前锁定目标的依赖声明及锁文件一致。合并后最终源码扩大回归 **1868 passed，2 skipped in 282.21s**，包含最新 Work/Code 提示词、compact 装配及上下文测试。重新构建安装的候选 1953 个 Python 文件与提交、源码、包内和安装位置一致；真实 CLI Skill 读取、Runtime client 选中 Skill、CLI 拒绝工具三个场景及 106 名称的冷导出比较均通过。

本批次未证明端到端收益：Minimal 均值增加约 0.391 秒，code.normal 控制组均值也增加约 0.356 秒；Minimal 无探针单次只相差约 0.009 秒。全部样本保留，包括候选 10.717 秒的慢样本。普通回复的 SkillManager/Team 导入和构造已排除，但不能把模块边界变化或先前批次的小幅下降宣称为稳定总耗时提升。

测量代码提交 `a87d3db3527462159c79e4c516e6eac267ef31a6`，base 为本轮上述固定目标叠加旧 PR 的同步结果。使用实际安装 WHL，包内 Python 文件与提交、源码及安装位置均已核对；后续只追加本段文档，不改测量代码。develop 四组共 24 次启动全部退出 0：每组额外预热一次，Minimal n=5、code.normal n=3，另有每组一次无探针；各次均为新 OS 进程，串行交错顺序，复用前一轮隔离测试 profile，系统文件缓存保持自然状态。预热不进入均值，不据此比较空 profile 或完全冷文件缓存。

单位秒，正式样本均值，全部保留：

| 构成 | 模式 | n | 解释器/核心 | 注册 | 注册后依赖 | Runner/扩展 | Agent→派发 | 派发累计 | Agent 首段正文 | CLI 首段回复 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| base | minimal | 5 | 1.208 | 3.069 | 0.431 | 0.791 | 2.316 | 7.815 | 8.602 | 8.602 |
| candidate | minimal | 5 | 1.208 | 3.149 | 0.476 | 0.823 | 2.455 | 8.111 | 8.994 | 8.994 |
| base | code.normal | 3 | 1.103 | 2.902 | 0.419 | 0.744 | 4.226 | 9.394 | 10.094 | 10.094 |
| candidate | code.normal | 3 | 1.148 | 3.175 | 0.432 | 0.766 | 4.167 | 9.689 | 10.450 | 10.450 |

Minimal 的 CLI 回复中位数 base/candidate 为 8.731/8.938 秒；范围分别为 8.167–9.095、7.884–10.717 秒。无探针单次为 8.809/8.818 秒，仅作链路与探针核对，不单独作为稳定提速证据。

首次模型派发前的 Facade import 均值 base/candidate 为 0.704/0.785 秒，Facade 构造为 0.007/0.003 秒，SkillManager 构造为 0.004/0.000 秒；这些是嵌套 span，不与五阶段重复累加，整个端到端降幅也不全部归因于 Skill 延迟。所有 candidate Minimal 普通回复快照均未加载 SkillManager、Team bootstrap、完整 Deep/Code、Code planning、计划审批或 CUA 审批，仍为真实 MinimalAdapter 与三个原工具。

本地固定 OpenAI HTTP/SSE 返回用于隔离网络与文本生成波动；实际经过 CLI → Runtime → Agent → Model → HTTP。五阶段之和到首次 Model.stream，Agent 首段正文和父进程读到 CLI 回复分别记录。注册窗口包含伴随 import，Runner 窗口包含持久化及共享启动，不等于纯 Runner.start。n=5/3 的小样本和单次无探针不能承诺稳定 P95；code.normal 只是控制组，不将其波动归因为本轮提速。

本轮完整日志和脚本单列于 `cli-minimal-next-final-20261208-1820`，不混入旧候选或 importtime 诊断。仍未验证默认 profile 迁移、Linux/macOS、Web/TUI/IM 完整联调和远端 CI，也不把旧版实模型成功当作本轮远端模型性能证据。
