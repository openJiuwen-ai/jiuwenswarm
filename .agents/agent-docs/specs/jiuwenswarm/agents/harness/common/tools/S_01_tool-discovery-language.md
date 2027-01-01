---
id: S_01_tool-discovery-language
title: 渐进式工具发现语言与原始执行契约
type: S
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/tools
  - jiuwenswarm/agents/harness/common/rails
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/agents/harness/common/tools/tool_discovery_catalog.py
  - jiuwenswarm/agents/harness/common/tools/tool_retrieval_toolkits.py
  - jiuwenswarm/agents/harness/common/rails/tool_retrieval_prompt_rail.py
  - jiuwenswarm/agents/harness/common/prompt/deferred_tool_catalog.py
  - jiuwenswarm/agents/harness/code/rails/heartbeat_rail.py
  - jiuwenswarm/agents/harness/team/rails/team_member_skill_toolkit_rail.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
---

# 渐进式工具发现语言与原始执行契约

最近一次修订：2026-12-10。

## 范围与语言选择

Adapter 通过 `_resolve_runtime_language()` 为会话自己的工具目录选择显示语言。普通 Code 默认 `en`。个人 Work 与企业版 Work（含企业版 `team.work.*`）默认 `en`，可由 `work_runtime_language: zh/cn` 切换中文。个人版团队与 `auto_harness` 读配置偏好。不得依据用户本轮消息是否包含中文修改运行语言，不改变面向用户的回复语言。回合锁与团队会话锁不选择这项语言。

个人 Work 与企业版 Work 的模型运行语言与界面语言独立。超长输入、SESSION_BUSY、AskUser 交互提示及熔断终止消息
使用 `_resolve_user_facing_runtime_language()`，由既有用户可见语言策略归一为 `cn/en`；
不能因为模型默认英文，就把中文界面的这些提示切成英文。Code 延续既有策略。个人版团队的用户可见句继续跟配置偏好或既有回合规则。
`build_permission_group(language=...)` 中的语言参数控制 AskUser Rail，不改变权限判定与授权范围。

send_file 的工具说明和 schema 跟随模型运行语言，发送成功、失败等执行回显跟随用户可见语言。
每次请求刷新已有 SendFileToolkit 时也须更新回显语言，不能只在首次构造时设置。

`progressive_tool_optimize` 保持原开关语义：优化模式使用分类目录的 list/get_schema；未启用优化时仍使用框架自带 query 接口。不能假定修改分类目录就覆盖了默认 query 路径。

## 发现目录与查询

- `tool_discovery_catalog.py` 是产品内置工具发现信息的唯一来源。静态分类成员必须具有英文摘要与中文能力别名；缺项由测试失败暴露，不得从工具名自动生成伪翻译。
- 内置工具的 BM25 文本由原名称、原描述、原参数、英文摘要和中文别名组成。中文或英文 query 均可检索，别名只用于发现，不进入调用 schema。
- 默认路径把同一份数据写入 `ToolCard.properties["progressive_discovery"]`，由 agent-core `ProgressiveToolRail` 读取；优化路径由 `ToolRetrievalToolkit` 直接读取。两个开关路径不得分别维护翻译。
- 目录摘要必须保留相邻工具的选路边界。`heartbeat_create_job` 的英文摘要在最终渲染后仍须说明只用于继续当前会话的既有任务，并将独立调度指向 `cron_create_job`；摘要不得堆叠提醒、通知等竞争关键词，也不能只在原始工具描述中保留边界。
- `cron_create_job` 的中文别名覆盖提醒和通知表达，包括“提醒我”“一次性提醒”“通知我”“定时通知”；这些词参与词法召回，不代表已具备语义检索能力。
- 分类模式按 category 或 keyword 发现工具，再按实际返回名称获取 schema。query 模式在识别能力后可使用当前目录已公开的准确名称，不得猜测未注册工具名称或重复相近检索。
- MCP 通过 `McpToolCard` / `McpToolInfo` 类型与内置元数据隔离，名称、描述和 schema 保留提供方原文；连接器分组仍遵守 MCP 注册名称协议。未知工具不进行自动翻译。
- 默认 query 路径启用 `progressive_tool_enabled` 时，内置 Work/Code 的首份逐项工具目录在模型请求窗口独立显示，并排在首条用户问题前。每项保留原工具名、顺序和触发检索的短描述。该投影只处理正文与 Core section 状态一致的首份目录，Skills、后续目录更新和完整工具定义沿用原有载体与顺序。优化分类目录路径沿用原行为。
- 内置 Work/Code 的分组附件路径将平台与 Shell 能力写入 `runtime.environment`。模型窗口将可核对完整内容的初始环境附件置于首条用户问题前。它与默认延迟工具目录属于同一快照批次时合为一条，工具目录在前、环境信息在后。不同批次的附件独立保留。会话内的环境变更使用原有增量机制。工作路径、请求时间、当前模式及渠道、项目文件、Git 状态、记忆和内置 Skills 目录留在首条问题之后。
- 同一模型窗口投影将附件前言缩为一句。正文可明确识别为同一类别时使用类别提示，混合附件和其他附件使用通用提示。增量提示保留冲突时以最新内容为准的语义，Core 的历史和移除通知保持原样。

## 执行与版本不变量

`get_schema` 返回真实注册工具的完整描述和参数约束；发现摘要不是完整约束的替代品。已有对象参数传递提示继续生效，不翻译参数名、枚举值或用户数据。

仅当前 live deferred registry 中的工具可以被发现和调用。英文摘要、搜索别名、旧目录和历史结果均不能恢复已删除或失去授权的工具。

冻结快照和实时目录增量使用相同的摘要投影；schema 与授权版本仍依据原始工具的完整 fingerprint。发现元数据参与搜索索引版本，修改别名会重建索引，但不得制造权限变化。

缓存的 `ToolRetrievalToolkit` 仅在运行语言一致时复用。语言画像变化时创建新 toolkit，并沿用会话适配器的既有重建边界，不能在同一个冻结目录中混用两种语言。

## 回归入口与边界

`tests/unit_tests/agentserver/test_tool_discovery_language.py` 覆盖 Code/Work 英文运行语言、全部静态分类成员、默认/优化检索的中文 query、原始 schema 与 MCP 原文。既有 tool retrieval 与权限用例继续作为消费者回归。

注册链路回归通过真实 Adapter 的 cron/session 注册入口、HeartbeatRail 及 DeepAgent 初始化装配两种发现方案；通过实际工具查询与模型调用前回调检查排序、工具过滤和最终目录边界。覆盖 Code 英文、Work 中英文，以及 cron 重新注册和删除后实时搜索结果的变化。排序用例同时覆盖创建、查询、取消提醒、会话跟进和跨会话读取。

该契约不保证模型总能作出正确语义选择，不等于引入多语言语义搜索。原始故障与验证依据见 `B_20261027_1553_reminder-tool-routing`。

## 简明英文元数据与宿主注解

Code 使用原 Code builder 和 Todo 元数据生成位置，不再挂载说明替换 Rail 或设置 brief 配置。共享英文输入、输出、浏览器、环境及目录规则同步供 Work 等消费者使用；中文文本按既有语言路径生成。探索超过三次查询时考虑派生的建议属于 Code，位于 Code 的工具使用规则中，仍受明确授权和独立工作条件约束。

工具的英文短说明在原 provider / 构造函数中维护，注册发现和模型声明采用同一来源；自定义工具与外部 MCP 不经过全局名称匹配改写。call_goal 仅对 bash、task_tool、subagent_spawn、subagent_send_input 在模型视图注入单句短注释；按当前界面语言生成或刷新，显示值最多60字符。仍复制 schema，保留工具自带字段并在执行边界剥离 UI 参数。文件投递工具在构造时接收语言，缺省中文保持兼容。

这些变化不新增 Code 模式，也不关闭 Skills、修改实际工具参数或绕过权限。


## Todo 后端一致性

主 Agent 的 TaskPlanningRail、StreamEventRail 的待办展示、DeepAdapter 的中断取消均使用 deep_config.sys_operation，复用同一 SysOperation.fs() 后端和 core 的 todo_write 存储契约。只读展示不能因另建工具而默认切到宿主机文件系统；中断取消也不能绕过远端条件写。没有配置 operation 时沿用 core 的本地默认行为。回归入口为 test_deep_adapter_interrupt.py 的 configured_filesystem 两个消费者场景。
