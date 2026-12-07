---
id: S_01_minimal-mode
title: minimal 运行契约
type: S
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
- jiuwenswarm/agents/harness/minimal
- jiuwenswarm/server/runtime/agent_adapter
files:
- jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
- jiuwenswarm/agents/harness/minimal/spec.py
- jiuwenswarm/agents/harness/minimal/prompt.py
- jiuwenswarm/agents/harness/minimal/attachments.py
- jiuwenswarm/server/runtime/agent_adapter/user_message_xml.py
---

# minimal 运行契约

修订日期：2026-12-08。

## 范围与边界

MinimalAdapter 是独立产品适配器，与 CodeAdapter、Work 适配器平级；共用公开 DeepAgentSpec、模型编译、工作目录、权限组件和历史恢复服务。SDK、Gateway 和 BenchRunner 可显式传入 `mode="minimal"` 调用；Web/TUI 不增加模式入口、文案或命令补全。运行时模式目录保留供机器客户端查询。

## 不变量

1. `minimal` 固定路由至内部 minimal，work_mode 和 Plan 状态不能把它改为 Code/Work。它不提供自定义 Agent 定义、Team、MCP、子 Agent 或额外后台任务管理工具。
   它与 `agent`、`team` 并列，不属于 `agent.*`，只使用正式值 `minimal`，不提供旧名兼容映射。
2. 系统提示词固定为 `You are JiuwenSwarm, an interactive coding agent that helps users understand, modify, and test software.`；模型只看到 bash、read_file、skill_tool。三项工具的参数结构与执行行为直接复用 SDK，不删参数或增加前台执行限制；Bash 保留既有 `run_in_background` 能力。Bash 说明按可用工具适配：允许 Shell 搜索及修改文件，保留工作目录、实际 Shell、路径引用、输出范围、针对性测试、并行与依赖顺序、超时、后台结果获取和避免长等待等必要指导，删除未提供工具的要求及冗长示例、通用 Git 工作流。read_file 的工具说明和 limit 参数说明也在本模式的 prompt.py 中维护，强调按需读取、通过 Bash 搜索；skill_tool 说明强调按已知名称读取技能，已有附件正文直接使用，缺失或需要刷新时才重新读取，通过 relative_file_path 获取补充文件或子技能。说明覆盖只作用于 minimal 的工具实例；read_file 的绝对行号、按需分页和图片限制修复继续使用公共 SDK 实现，两个图片输入开关均为 True。
3. 内部 UserTurn 保留用户原文；发给模型的普通文本使用轻量 `<user_message>`，日期进入 timestamp 属性，正文进入 content 文本节点；XML 1.0 可表示的文本在转义后解析仍与原文一致。ANSI ESC、分页符、响铃符、孤立代理项等不可表示字符统一显示为可读的 `\uXXXX`，不因此拒绝整轮请求，内部原文不变。此规则同样应用于上下文、指令正文及属性。日期不再单独追加 user，不再输出 `Prompt context:` JSON。仅将首个非空 currentDate 用作 timestamp，其余准备上下文（含空白或重复日期）与 instructionFiles 保留在同条 XML 的 context 中；显式清空的准备结果不被默认上下文覆盖。
   上传图片和文件在同条 XML 的 attachments 中提供引用；有效图片路径标为 model_input="tool_required"，缺失或空白路径时标为 unavailable 且不生成 path；非字典的 JSON 文件描述通过 metadata 载体保留。需调用已有 read_file 后才有图片多模态载荷，XML 不含 Base64，也不宣称主模型已经直接收到图片。新一轮不继承上一轮的上传清单，旧消息不批量重写。
   选中 Skill 经启用状态校验后，完整读取 SKILL.md，包括 YAML；以 `<skill>`、`<name>`、`<path>` 和英文用途说明组成独立补充 user，位于 XML 任务之后。多个 Skill 合成一条补充消息，本轮工具循环只加入一次。未选中的全量技能目录不注入。
   附件由宿主在调用模型前组装，不经过 skill_tool。模型随后调用 skill_tool 读取的内容作为普通 tool 消息进入下一次请求，不自动转成附件；该工具不提供按任务搜索全局技能的能力。
   异步输入入口保留 `prompt.context` 的准备阶段；宿主返回的新 UserTurn 同步交给 minimal 适配器，不能继续使用准备前的副本。审批恢复等结构化输入不经过普通文本 XML 渲染；常规 Code/Work 封装不在本次变更范围内。
4. cwd、平台及实际 shell 选择说明经现有环境 attachment 提供。沙箱启用但不可用时失败，不回落宿主执行。会话绑定项目根后，后续请求不能静默换根；允许根内 cwd。
   创建会话时未提供项目目录，可在首轮业务请求中使用已通过宿主检查的 workspace_dir 完成绑定。
   初始化、权限和工具装配与后续请求校验使用相同的有效目录；被宿主拒绝的目录覆盖不能重新启用，裸 cwd 不作为项目身份。
5. 原 ContextEngine 配置与 ContextProcessorRail 压缩链保持生效。模型切换、配置重载后保留其余 Rail，并重建压缩处理器。长任务指导、长期记忆与检索能力不随之启用；全局 enable_reload、compression_recall_config.enabled 不为本模式加入额外系统段或回溯工具。
   当前锁定 SDK 的 `configure(rails=[...])` 按类型替换对应 Rail；minimal 每轮调用 `DeepAgent.stream()`，由其初始化待注册 Rail，不使用 Work/Code 的常驻交互循环。
6. 执行仍经过宿主权限检查、会话工具身份和中断队列。审批问题按当前完整中断集建立队列，只展示队首，回答只能消费一次。取消、新任务替换和会话清理必须同时废弃队列卡片与 SDK 已持久化的工具中断，补齐取消结果，不执行原待批工具。旧回答拒绝。关闭长 SecurityRail 不代表关闭工具授权。
   如果无法验证或保存审批废弃结果，清理仍停止 Agent、清空内存卡片并释放系统操作和会话运行态，但向宿主报告失败，不伪装为取消成功。未确认已清除的检查点保留原状；新建运行态发现残留中断时拒绝恢复，要求新建会话，不能把旧待批工具当成新任务执行。
7. 每个会话独立持有 Agent、操作资源和请求锁。模型、目录更新与执行在会话锁内完成；宿主可查询并清理单会话运行态，保留其他会话及持久化历史。清理先等待本会话执行退出，再释放 Agent 和系统操作资源；与清理竞争的新请求重新取得有效实例。KV affinity 使用既有应用配置，默认关闭，不由模型名称推断开启。
   所有会话入口对 session_id 去除首尾空白，实例、锁、模型选择、权限队列与检查点使用同一个规范化值；不修改调用方传入的请求对象。空白 ID 拒绝创建运行态。热加载遍历会话快照，取得会话锁后再次核对实例身份，跳过已清理或替换的实例。

## 接口与状态

`MinimalAdapter` 提供 create_instance、process_message_impl、process_message_stream_impl、process_interrupt、handle_user_answer、pending_interactions、reload_agent_config、get_context_usage，以及 has_session_runtime、cancel_session_tasks、cleanup_session_adapter、cleanup。暂不支持的心跳和 SwarmFlow 请求返回 NOT_SUPPORTED。

会话保持 Agent、目录绑定、系统操作、模型身份、权限队列和当前任务。Skill 正文进入既有模型历史；上下文压缩仍可处理它。新建 Agent 使用既有 warmup_session_context，在当前请求边界之前恢复历史，避免重复本轮输入。

进程退出后不把旧审批卡片当成可继续使用的授权；没有当前队列的旧回答拒绝。已完成的会话历史可恢复；冷启动检查点仍有未回答审批时，返回 `minimal_unanswered_permission_requires_new_session`，不支持恢复旧审批交互。

## 关联契约

公共 read_file 的 skip 分页、字节和图片限制以 agent-core 的 S_05_tools-contract 为准；本模式不另建分页协议。实现依据为 docs_design 中的极简模式 v2。
