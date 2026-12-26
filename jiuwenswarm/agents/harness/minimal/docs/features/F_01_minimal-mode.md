---
id: F_01_minimal-mode
title: 独立 minimal 后端模式
type: F
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
- jiuwenswarm/agents/harness/minimal
- jiuwenswarm/server/runtime/agent_adapter
files:
- jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
- jiuwenswarm/agents/harness/minimal/spec.py
- jiuwenswarm/agents/harness/minimal/prompt.py
- tests/unit_tests/agentserver/test_minimal_runtime.py
- tests/unit_tests/agentserver/test_eval_mode_assembly.py
- pyproject.toml
- uv.lock
designs: []
design_note: 依据跨仓 docs_design/F-极简模式开发/02_方案/01_JiuwenSwarm极简模式方案.md v2，未另分配仓内 D 编号。
---

# 独立 minimal 后端模式

创建日期：2026-11-26；修订日期：2026-12-24。
当前契约见 [S_01_minimal-mode](../specs/S_01_minimal-mode.md)。

## 2026-12-24 复用 Code 所用的 Core 工具说明

Normal 补齐文件工具后，单独维护整份 Bash、read_file 和 limit 说明容易与 Core 的分页及搜索指引脱节。
现在直接沿用 read_file 和 limit 的英文说明。编辑与覆盖前需要读取哪些内容，仍由 edit_file 和 write_file 说明。
Windows 不提供 grep，Bash 和 read_file 均提示用 bash 搜索。

Bash 从 Core 英文说明出发。Normal 后台启动只返回进程号，提示自行查看进程及日志。
截断输出的路径可能在沙箱中不可读，此时提示缩小输出范围。保留测试超时定位和退出码指引。
工具集合、参数、执行逻辑与命令回显去重均保持原样。

Windows、Python 3.13.5、锁定 Core `30ee1a88d` 下，`test_eval_mode_assembly.py` 和
`test_minimal_runtime.py` 共 107 项通过，2 项 Windows 不装配 grep 的执行用例跳过。
用真实工具卡检查两种平台的装配分支，并用本地 HTTP 模型替身检查最终请求、后台执行和回显去重。
未在 Linux 原生环境运行，也未重测 Office 或 SWE 的性能。

## 2026-12-18：细化 Normal 工具调用和测试指导

基于 SWE55 轨迹，Normal 支持多工具调用，但较少在同一轮组合独立操作；
编辑工具存在 Bash 读取无法满足读前校验的失败，另有单题反复全量测试耗尽整题预算。
通用的独立操作同轮多调用、依赖操作等待结果、同文件不并行编辑指引放入系统提示词；
Bash 说明仅补充测试超时先定位而非原样重跑，以及保留测试退出码。
编辑前读取的要求已由 Core edit_file 原生说明覆盖，撤去 read_file 上重复的编辑要求。
工具集合、参数与执行策略保持原值，不新增硬预算或保证模型行为改变。
Core 依赖从 `6b080b3e` 更新到 `v0.1.22.agent_os` 的 `21f92431f`，同步 pyproject.toml 与 uv.lock，
包含已合入的 ADX 条件写兼容修复。下列 6 项结果仅对应第一版，调整后的复验结果单列。

验证使用现有本地 HTTP 模型入口检查最终工具声明，并回归模型切换和同轮多工具结果。
Windows / Python 3.13.5，使用锁定 Core `6b080b3e` 源码和既有本地环境，
工具声明、四组模型切换、后台 Bash 与同轮读取结果共 6 项通过；实际 HTTP 请求含新说明，
执行副作用与工具参数保持既有断言。未运行云端模型压测，不据提示词修改宣称性能收益。
Python 语法、变更文档链接和差异空白检查通过。本发布线文档脚本不支持只读 `--check`，
未改用会写入索引的同步操作；已有文档仅修订正文和修订日期。

调整后使用 Core `21f92431f` 源码与既有本地环境复验：Normal 运行时整文件 62 passed、
2 skipped（Windows 不注册 grep 的既有跳过）；Core 编辑及 Persistent 写工具相关用例
29 passed，其中不支持条件写的后端使用测试替身。实际 HTTP 请求验证通用指引位于 system，
Bash 中保留测试指导，edit_file 原生说明保留读取前置要求。`uv lock --check --offline` 通过，
解析包数仍为 341；保留既有锁文件元数据格式，仅更新 Core 来源提交，其他包版本不变。
未执行真实 ADX 服务联调或云端 SWE-bench 对照，不能据此宣称工具调用比例或时延已改善。

## 目标与调用方式

增加独立于 Code/Work 的 MinimalAdapter，用一句系统提示词和三个工具完成编码任务。
SDK、Gateway 或 BenchRunner 在创建会话和发送消息时显式传入 `mode="minimal"`。
模式不随 `work_mode` 改变，只接受正式模式名 `minimal`。

此版本只提供后端能力。Web/TUI 的菜单、类型、文案与命令补全保持开发前状态，
不增加 minimal 入口；运行时能力目录仍允许机器客户端查询 minimal。

## 实现与取舍

- `minimal/spec.py` 统一首次创建与重载时的能力装配；`interface_minimal.py` 承接宿主会话。
  不从 CodeAdapter 继承，避免通过开关逐项关闭 Code 能力时遗漏初始化或重载路径。
- 复用 SDK 的 BashTool、ReadFileTool、SkillTool 实现及参数，保留 Bash 后台执行。
  三项工具仅调整本模式实例的说明，明确 Shell 操作、按需读取及 Skill 附件与补读的分工。
  公共 read_file 分页、行号和图片处理由 agent-core 修复，不在宿主复制实现。
- 系统提示词只保留一句身份说明。环境信息沿用已有附件；本轮明确选择的 Skill 完整正文
  合并成一条 `<skill>` 补充 user 消息，放在任务之后，同轮工具循环只追加一次。
  标签内提供英文用途说明，不额外扩展系统提示词，也不注入全量 Skill 目录。
- 保留已有 ContextEngine 压缩、权限检查、模型切换和会话历史恢复。
  重载模型时只替换压缩处理器，保留其他 Rail，防止 SDK configure 清空已有装配。
- 复用审批队列和工具中断处理。取消、新任务替换及会话清理同时废弃审批卡片与 SDK 中断，
  旧回答拒绝，避免恢复已经取消的工具。
- 每个会话单独持有 Agent、操作资源与锁。项目根绑定后不静默变更，沙箱不可用时不回落宿主。
  清理先取消并等待执行退出，再释放本会话资源；其他会话及持久化历史保留。

不启用 Team、MCP、子 Agent、自定义 Agent 定义、任务规划或额外后台管理工具。
短提示词不代表取消权限和上下文压缩。KV affinity 继续遵循应用原有配置。

## 版本决策

本记录按最终实现重写，替代首版的前端入口、旧名映射和 Bash 前台限制方案。
首版历史实现保存在 `promptMode/minimal_v1` 存档分支；当前版本不沿用其验证结论。
公共 Bash 调用追踪导致自定义超时失效的问题在 agent-core 修复，所有模式共用该修复。

首次业务请求的目录绑定补充见 [目录修复记录](../../../../../../.agents/agent-docs/bugfix/jiuwenswarm/B_20261128_1245_minimal-workspace-binding.md)。
`minimal` 不恢复 develop 已清理的 E2A 旧导入入口；客户端使用现行协议适配接口。

## 验证范围

验收入口为 `tests/unit_tests/agentserver/test_minimal_runtime.py`、模式目录、mode matrix、
会话清理、UserTurn 和权限继续执行测试。真实 SDK 配合本地 OpenAI-compatible 模型服务，
核对出站工具声明、Skill 顺序、图片、分页、上下文压缩和后台 Bash 文件副作用。

2026-11-27，在 Windows、Python 3.13.5、本地源码与可控模型服务下，上述后端测试共 195 项通过。
Web/TUI 源码已核对与原开发基线无净差异；TUI 构建及现有测试通过。
Web 重建和发布包验证单独记录实际结果。
未重跑在线 SWEbench，不能把代码测试通过解释为效果或时长改善。

## 2026-11-28：SkillTool 说明与附件分工

通用 SkillTool 说明没有区分已注入的主文档与尚需读取的文件。本次只调整 minimal 工具实例的英文说明：
附件已提供主说明时直接使用，缺失或需要刷新时仍允许重新读取；补充文件及子技能通过 relative_file_path 读取。
保留已知名称加载其他启用技能的能力，不引入全局搜索或自动发现。

宿主读取选中技能并组装附件的流程保持原样；SkillTool 的结果仍作为 tool 消息进入后续请求。
SDK 实现、参数和其他模式的说明不变，系统提示词不增加 Skill 指令。
验证从实际本地 HTTP 请求检查工具说明与原生参数，并执行“已有主文档附件后读取引用文件”的完整工具循环。
同一 Windows/Python 3.13.5 环境中，`test_minimal_runtime.py` 共 21 项通过；使用可控模型服务，未验证在线模型减少重复调用的实际效果。

## 2026-11-28：提交分支对齐 develop

仅更新 `promptMode/minimal_v2_submit`；实验分支和已交付 wheel 保留原版本。
本次拉取的 develop 基线分别为 Swarm `f32264db9`、Core `4f6a92b48`、Gateway `463c4dcf7`，每仓保留一个开发提交。

Swarm 上游已将流式执行从 Facade 拆到 `StreamExecutionService`。保留这套拆分，
不恢复旧的流式执行代码；minimal 在统一输入构建阶段保留原始 UserTurn，并补齐该入口所需的常量导入。
模式只使用 `minimal`，去掉旧拼写的示例和专门测试，仍保留通用非法模式校验。

Windows/Python 3.13.5 定向回归：Swarm 790 项（含最新 MCP 注册边界）、Core 172 项、Gateway 178 项通过。
Core 沿用已有 Windows Grep 基线问题的排除范围，取消选择 6 项，本次不修改 Grep。
临时客户端副本仅更新两处 E2A 导入，连接真实 AgentServer 完成三种首轮请求和相对路径文件写入，
同目录继续、换根拒绝、拒绝后回原目录均通过；客户端源文件没有修改。
模型调用为本地可控 HTTP 服务，未运行在线模型或 benchmark 评分。

## 2026-11-28：面向 0.2.10 发布线

新增 `promptMode/minimal_v2_submit_0.2.10`，独立于已有 develop 提交分支。
Swarm 目标为 `upstream/releases/0.2.10`，基线 `8d864732d`；配套 Core 为
`upstream/release/v0.1.22`（`04d7b9477`），Gateway 为 `upstream/release/0.1.1`（`ececf7723`）。
两条配套发布线均包含 Swarm 发布分支锁定的依赖提交，每仓只迁入一个 minimal 补丁。

保留 0.2.10 原有 Facade 请求派发与导入结构，不引入 develop 的流式服务拆分。
功能边界、三工具、Skill 附件、上下文压缩、权限及稳定目录绑定保持相同；不恢复旧 E2A 导入入口。
配套源码回归为 Swarm 762 项、Core 174 项、Gateway 178 项通过，Core 按既有基线取消选择 6 项 Windows Grep。
真实 AgentServer 与本地可控模型完成三种首轮调用、实际写文件及目录保护联调，未运行在线 benchmark。

迁移时约定先处理 Core/Gateway 的配套补丁，再回填 Swarm 的官方依赖提交与锁文件。
当时的锁文件仍保留发布线原值；上述验证使用三个配套源码分支，不代表未合入补丁的原始依赖已具备全部能力。

## 2026-11-30：同步发布线及官方依赖

按已确认的发布线关系同步：Swarm 为 `upstream/releases/0.2.10`，Core 为
`upstream/release/v0.1.22`，Gateway 为 `upstream/release/0.1.1`。
Swarm 提交重放到 `1192af306cd177d4e9d8fb067df46c25507f3ea0`，无文本冲突；
develop 仅 fetch，不合入本分支；本分支继续保持一个 minimal 提交。

Core 工具修复已合入官方提交 `cee59fc6a498ea6f80111b3cefe6d1119ee3315c`，
本仓固定至该发布线的 `0d95413363aa9ce2c0426399d64c808daff80685`。
Gateway minimal 和补充测试随 MR !498 合入，固定至发布线合入提交
`39b26ec43661b36cbff69869a3136d21dbddf6d6`。
依赖、可选 extra、override 与 sources 中的引用保持一致，使用官方仓库地址。

原、新 Core/Gateway 提交的 pyproject.toml 内容分别完全一致。先使用两个官方
提交导出的源码回归，再使用按本仓锁文件实际安装的包复验，不以本地开发分支替代。

uv 使用系统证书成功重建锁文件，338 个包的解析结果中仅更新 Core/Gateway 的
Git 固定提交，第三方包版本保持原锁定。`uv lock --check --offline` 通过；
通过 `uv sync --frozen --system-certs --extra dev --inexact` 完成隔离环境安装。

官方源码首轮回归为 775 通过、2 失败：后台 Bash 的文件等待超时，以及本地模型
接口 502。两项在显式配置本地回环 NO_PROXY 后单独复验均通过，未修改测试或业务代码。
冻结安装环境为 Windows / Python 3.12.12，整组定向回归 **777 项通过**，
无跳过或取消选择。检查已安装包的 direct_url.json，确认 Core/Gateway 实际来源
分别为上述官方提交；真实服务模块导入、Gateway 延迟导出和扩展资源检查通过。
本次安装使用隔离环境，不覆盖原有 .venv。

真实 AgentServer 和 Runtime Worker 使用上述已安装依赖及本地可控模型，三种首轮
请求均完成 Bash 相对路径写文件，模型请求中只有 bash、read_file、skill_tool。
同目录续聊、换根拒绝且不调用模型、拒绝后回原目录续聊均通过。
首次临时探针因冷启动超过 180 秒而超时；仅将探针就绪等待窗口延长到 420 秒后复验，
业务流等待与断言未修改，验证服务已退出。
客户端仅在内存副本中调整两处旧 E2A 导入，未修改 BenchRunner 或增加兼容入口；
未运行在线模型或 benchmark 评分。

## 2026-11-30：再次同步发布线

上游推进至 `a668c93cf1d98ef95b44bc86aa0d692118d4d072`，重放时仅
`pyproject.toml`、`uv.lock` 出现内容冲突。上游临时固定的 Gateway
`XinchenZzz/faae3493` 未包含 minimal 路由，仍采用已确认的官方发布线
Core `0d9541336`、Gateway `39b26ec43`，依赖声明与锁文件保持一致。
官方 Gateway 已提供本次上游定时任务保护所需的存储路径接口。

逐文件核对保留上游新增的定时任务保护、只读沙箱挂载和流式结束处理，
minimal 的提示词、工具、附件及独立适配器实现不变。
`uv lock --offline` 解析 338 个包，隔离环境冻结安装通过。
Windows / Python 3.12.12 下，minimal、目录绑定、模式矩阵、打包入口及新增的
流式结束、定时任务保护、沙箱挂载相关回归 **918 项通过**；1 项只读目录权限
测试沿用原规则在 Windows 跳过，未修改用例或断言。
本轮不重跑历史 WebSocket 探针，前述联调记录仍对应 `1192af306` 基线。

### 发布线推进至 ebecbb336

再次重放到 `ebecbb336cc658fa308ade765ea3db0a8ec4a04d`，冲突仍仅在依赖声明和锁文件。
上游改回官方 Gateway `51bb9f6ad`；已核实它是本分支所用 `39b26ec43` 的祖先，
两者定时任务存储实现一致，后者另含 minimal 路由。因此继续固定 Core `0d9541336`、
Gateway `39b26ec43`，不丢弃配套能力。
minimal、Facade 及依赖文件与上次交付逐字一致；保留上游最新定时任务检视修复、
ADX 生命周期参数透传、命令处理和外部 CLI 认证回退。
Windows / Python 3.12.12，按锁定的官方依赖运行 7 个相关测试文件：234 通过、
3 失败、1 跳过；minimal 用例全部通过。3 项失败均来自 ADX 测试使用
`/home/agentos/users/alice`，Windows Path 将其判为非绝对路径。相关实现及用例与
上游一致，另从 `ebecbb336` 原文提取路径校验函数执行，复现相同 ValueError。
1 项只读目录权限用例沿用 Windows 跳过规则，未修改测试或上游实现。
离线锁文件检查与 Git 合并检查通过，依赖固定值及第三方版本不变。

## 2026-11-30：处理 minimal 检视意见

采纳会话 ID 和热加载并发两项意见。原代码只在创建时 strip，会让带空白 ID 的
请求反复重试准入，其他查询和权限作用域也会找错键。现统一规范化所有会话入口，
请求内部使用 dataclass 副本，保持调用方原对象不变；审批恢复、取消、清理、
上下文查询及模型选择使用同一个 ID。空白值仍明确拒绝创建。
热加载改为会话快照遍历，持锁后确认该实例仍归当前会话所有；清理或替换后不再修改旧 Agent。

模型切换“清空所有 Rail”的结论不采纳。实际锁定 Core `0d9541336` 的
`DeepAgent._hot_reload_rails()` 对非空列表按类型更新，只有 `rails=None` 才全量替换；
`_stream_with_context()` 每轮执行 `_ensure_initialized()`。minimal 不走评论引用的
常驻交互循环，现有配置逻辑保留，只补充说明与真实调用回归。

修复前的新回归复现 4 项失败：空白 ID 准入循环，以及热加载中的新增、删除、同键替换。
同一版业务代码上，5 项模型切换/审批调用测试已通过，未复现第三项意见的权限或附件丢失。
修复后使用官方锁定依赖，Windows / Python 3.12.12，6 个相关测试文件 **787 项通过**，
无跳过或取消选择。切换模型的 disabled/manual/auto 三组检查真实写文件或拒绝副作用、
实际 HTTP 模型请求中的新 Skill 和环境内容、常驻 Rail 的对象身份及已注册状态；
审批用例还验证切换模型后可以继续回答一次。并发用例用事件精确阻塞锁获取，
验证新增、删除、替换不会打断热加载或修改退役实例。测试使用本地可控模型，未跑在线模型。
