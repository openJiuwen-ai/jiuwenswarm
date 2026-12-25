---
id: S_01_app-session-project
title: 应用角色会话的项目归属
type: S
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/extensions/app_market
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin
files:
  - jiuwenswarm/extensions/app_market/app_market/market_service.py
  - jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md
---

# 应用角色会话的项目归属

最近修订日期为 2026-11-24。

应用市场在启动与停止脚本的环境中设置 `WORKSWARM_SOURCE_SESSION`，值为应用清单的 `source_session`；未登记来源时为空，不继承宿主进程中其他应用的来源值。

市场应用运行时都需要可用项目。Hub 应用安装提交后按安装目录尝试创建或复用项目并保存归属。绑定失败或被取消时保留已安装应用，所有缺少绑定的市场应用均在启动前补齐。启停脚本获得 `WORKSWARM_APP_PROJECT_ID`、`WORKSWARM_APP_PROJECT_DIR` 和项目实际的 `WORKSWARM_APP_WORK_MODE`。本地来源应用可沿用来源会话的项目。

应用服务端使用既有 Gateway `session.get_metadata` 查询来源会话的 `project_id` 与 `work_mode`，在 `session.create` 中传入这两个字段。消息请求沿用相同工作模式。项目路径由既有创建接口解析，不以应用所在子目录推断项目。工作模式必须与项目匹配，不能固定为 `work`。

应用既没有显式项目上下文，也缺少可访问的来源会话时，明确报告错误，不静默退回默认项目。来源本身属于默认项目时，继承其默认项目 ID 与工作模式。旧宿主未注入变量时，应用可使用自己保存的来源会话配置。

市场只提供运行上下文，不承担 AI 转发、角色记忆或会话创建；具体应用负责消费上下文。既有应用需要更新自己的客户端才能遵循此约定。

纯对话角色可使用独立的 `execution_profile: app_role`，不改变以上项目与 work_mode 约束。创建时同时传入非空 `role_instructions`（最长 12000 字符），服务端持久化两者并固定到该 session。角色会话的独立标识和 Swarm 历史查看约束见 [NPC 会话规约](../../server/runtime/agent_adapter/S_02_app-role-npc-team.md#npc-会话标识)。

模型输入包含精简基础系统提示、应用角色规则、该 session 最近完整对话和当前用户文本。基础系统规则定义角色助手身份、输入数据边界、能力边界与格式遵循，不为空。轻量执行不构建通用 DeepAgent，因此不加载项目指令、项目/个人记忆、技能、插件或子代理。工具与 MCP 仅加载创建时显式选择的能力。后续聊天不得变更 profile 和人格或装备工具。

轻量角色不进入普通预热池；创建 token 的幂等身份包含 profile 与角色规则。分叉复制 profile、规则和 work_mode；恢复/热更新不能变回普通执行。永续记忆、cron、team 与显式增强执行不受支持；仍保存普通聊天历史，支持流式响应和取消，暂停/继续返回明确错误。角色 adapter 限制模型输入总字符数为 48000，优先保留最近完整对话对，固定系统规则与当前输入超过限制时明确报错，不自行摘要或检索其他记忆。

## 应用之间的 MCP 访问

- 入口页 head 中的 `application-mcp` 声明应用自身端口上的根相对路径。服务 ID 为 `app:<app_id>`。不写入普通 Agent 的 MCP 配置。
- `app_market.set_access(app_id, key, enabled)` 按管理者归属修改本地清单的 `allow_app_list` 或 `allow_mcp_access`。两者默认为 false，保留到更新和同一登记的本地重发。应用制品不能授予权限。
- `app_market.discover` 校验实例凭据、存活状态、所有者和租户。仅允许开启列表查询的应用得到同范围内其他已共享服务的 ID、名称、简介。查询不要求提供方运行。
- `app_market.mcp_tools` 与 `app_market.mcp_call` 按已知 ID 访问运行实例，分别查询可见工具及执行调用。只允许 App 可见工具。上述接口沿用 WebChannel，HTTP 对应 POST /api/v1/app-market/{set-access,discover,mcp-tools,mcp-call}。
- 应用服务端持有独立的 `WORKSWARM_INSTANCE_TOKEN`。登记只保存摘要。直接请求提交 `instance_id` 和 `instance_token`，角色创建时将两者放入 `app_instance`，服务 ID 放入 `mcp`。角色仅持久化经验证的实例、所有者与应用标识，不保存令牌。停止后原身份失效。角色工具还须对模型可见并通过会话执行策略。
- 未绑定实例的角色按普通 MCP 配置解析 `app:` 前缀的名称。市场服务的角色与直接调用均在实际派发前复查调用方实例和提供方共享开关。直接调用未列出或不可见的工具返回 `PERMISSION_DENIED`，服务未运行时返回 `MCP_UNAVAILABLE`。关闭后下一次访问被拒绝，不中止已经发出的请求。该保证限于平台入口，应用自行提供的 HTTP 接口由应用负责鉴权。

### 个人版 MCP 来源与角色默认选择

- 已共享且运行中的应用通过本地 MCP 清单提供稳定名称，普通聊天按现有会话选择启用。注册只使用当前实例地址，调用复查共享和实例，停服不拉起。
- `app_market.list` 返回本机可配置的 `mcp_names` 和各应用的 `selected_mcp`。详情用 `app_market.set_access` 提交 `key=selected_mcp` 和同名字符串数组，可选择本机服务名和其他开放应用的 `app:<app_id>`。不要求调用方开启列表查询。重发、更新保留用户选择。
- 已验证实例的新建单角色会话省略 `mcp` 时继承选择。显式列表（含空列表）优先。取消勾选阻止后续继承调用，新增项只进入新会话。不可用的默认服务不阻断其他工具。
