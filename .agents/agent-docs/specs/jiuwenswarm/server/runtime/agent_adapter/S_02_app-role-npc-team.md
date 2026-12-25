---
id: S_02_app-role-npc-team
title: app_role 的团队 NPC 与轻量咨询契约
type: S
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/runtime
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/server/runtime
  - jiuwenswarm/agents/harness/common
  - jiuwenswarm/agents/harness/team
  - jiuwenswarm/agents/swarm
  - gateway/channel_manager/web
files:
  - gateway/channel_manager/web/web_connect.py
  - jiuwenswarm/runtime/app_role.py
  - jiuwenswarm/runtime/service.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_app_role.py
  - jiuwenswarm/runtime/session_provisioner.py
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - jiuwenswarm/server/runtime/session/execution_settings.py
  - jiuwenswarm/agents/harness/common/session_ops_service.py
  - jiuwenswarm/server/runtime/agent_manager.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/agents/swarm/assembly.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
---

# app_role 的团队 NPC 与轻量咨询契约

`session.create` 在 `execution_profile:"app_role"` 上支持创建时固定的 `npc_team`（主从成员名册）。未选择工具、MCP 或名册时行为与既有轻量角色一致：`model.stream` 收到 `tools=None`，无工具轮。

## NPC 会话标识

NPC 会话在创建时固定 `npc_session:true`，在创建响应、会话元数据和列表中对外提供。所有 `app_role` 会话自动具备标识，已有同 profile 的会话读取时同样识别。使用默认执行配置的角色可在创建时显式传入该字段。会话分叉保留标识。

Swarm Web/Electron 聊天页显示 NPC 标识和只读历史。当前前端通过 WebSocket 和 HTTP 发送对话时携带 `chat_surface:"swarm"`，Runtime 拒绝这类请求向 NPC 会话发送消息，并返回 `NPC_SESSION_READ_ONLY`。该标记用于识别发送入口，缺少标记的客户端仍走原有接口。Team 的空输入订阅继续用于只读观察。

原生 NPC Team 的空 `chat.send` 订阅携带 `attach_only:true`，且无正文或附件。Runtime 使用已保存的会话模式和工作模式订阅事件。历史会话缺少工作模式时，从已保存的会话模式推断。旧客户端传入 `mode:"team"` 时也沿用此规则。真实对话继续使用创建响应中的固定模式。

## 能力边界

轻量角色创建时可传 `tools`（`web_search` 为 `mcp_free_search` 的别名，也可指定 `mcp_paid_search`）和 `mcp`（服务名列表）。拒绝通配符和不支持的工具。名称去重排序后写入 `role_selection`，参与 create_token 幂等校验，恢复和分叉继承。旧 `role_tools` 不参与执行。聊天请求不能覆盖选择。个人版原生 Team 的队长和所有成员共享会话级工具及 MCP 选择，文件读取记录按成员和回合隔离。企业版原生 Team 不接受工具选择。

个人版额外支持 `fetch_web`（兼容 `fetch_webpage`、`mcp_fetch_webpage`，按 `mcp_fetch_webpage` 检查权限）、`list_files`、`read_file`、`write_file`、`edit_file`。不依赖搜索配置，允许按宿主策略访问公开 HTTPS 页面及任意目录的绝对路径。修改已有文件需本轮读取。选择这些内置工具时跳过不可用搜索，单独选择不可用搜索仍返回错误。

个人版还可显式选择 `glob`、`grep`、`diff_files`、`read_spreadsheet`、`read_pptx`、`inspect_archive`、`extract_archive`。按宿主原名检查权限，文件检索须指定绝对路径和模式。对比沿用工作区限制或直接比较文本。解压沿用宿主工作区和容量限制，目标须为新目录或空目录。检索、对比和预览不代替编辑前的读取。

每轮仅声明选定且可用的内置工具、搜索以及已启用 MCP 服务中同时对模型、应用可见的工具。按当轮声明映射执行，MCP 调用前复查服务和工具可见性。结果仅回填本轮模型。未选择时不加载工具。

按真实工具名合成全局、用户和会话权限。个人版将已选工具的本次调用作为会话级 allow，不落盘，不覆盖全局或用户的显式拒绝和参数级拦截。只有最终允许才执行。轻量会话不支持审批中断，需确认或拒绝时返回 chat.error。MCP 按当前配置解析唯一实例 ID 并校验连接配置，调用前复核配置及可见性。发现可重试，执行不自动重放。有工具时缓存每轮文本，仅最终无工具调用轮发出 chat.delta 与 chat.final。

## 原生团队 NPC

`execution_profile:"app_role"`、`mode:"team"` 和合法名册共同启用原生 Team 模式。创建结果回显按项目工作模式确定的 `team.work.normal` 或 `team.code.normal`，之后固定。成员名保留 `leader` 和框架保留标识。创建仅保存 Team 会话配置，首次发消息时由 framework bootstrap 装配固定成员，使用 scheduled dispatch 和进程内原生成员流。成员使用各自的 Team 会话上下文及 Team 内独立工作区，装配保留 Team 协作能力及个人版显式选择的工具，关闭其他项目工具、技能与团队记忆。

原生 NPC Team 启动时跳过常规代码团队的工具执行环境初始化。请求启用独立 Git 身份或设置非空工具执行环境时，宿主返回配置错误。

应用只提交普通玩家文本到 Team 会话。宿主将内容作为 leader 的普通文本输入，玩家文本中的成员寻址和斜杠命令不参与路由。leader 按角色分配发言任务，自己的最终文本独立发出。每个已发言的角色产生独立 `chat.final`，带 `member_name`、`display_name` 和完整 `content`。应用只展示这些发言，按 `turn_request_id` 关联回合，在 `chat.processing_status` 的 `is_processing:false` 时读取 `npc_missing_members` 检查角色是否齐全。

原生 Team 会话沿用 Team 删除生命周期。分叉保留角色定义，分叉后的 Team 独立装配成员。原生 Team 不写独立轻量会话的 `npc_member_sessions` 绑定。

## 旧版轻量名册与咨询

`mode:"agent"` 携名册时走兼容的轻量咨询路径。leader 在已选工具之外声明固定名册中的 `ask_<name>` 咨询工具，未选工具的普通角色和成员的模型请求使用 `tools=None`。收到未声明的宿主工具调用时明确报错。

`npc_team.members` 为 1–5 个成员，每项含 `name`（匹配 `^[a-z][a-z0-9_]{1,31}$`、不重复）、`role_instructions`（1–12000 字符）及可选 `title`/`desc`（desc 缺省取 role_instructions 前 200 字符）。名册创建后固定，运行时绑定存于宿主内部字段 `npc_member_sessions`，不由请求参数表达。

每个成员由 provisioner 在 leader 创建事务内级联创建一个标准 app_role 会话，继承同 `project_id`/`work_mode`/`channel_id`/`user_id`，`persist_session:false`，metadata 携带 `npc_member:{leader_session_id, name}`。初始化失败清理已写目录。成员不进入预热池；leader 的 create_token 幂等身份包含名册定义。

`AppRoleMemberExecutor` 校验成员 profile 与所属 leader/name；适配器选择锁内强制刷新元数据、复核绑定并通过 lifecycle guard 后，才将自包含问题交给成员自己的 `AppRoleAdapter`，并通过 `append_history_record` 将 user 问题和 `chat.final` 答案写入成员历史。成员无工具、不递归咨询；leader 工具轮上限 5。工具中间消息只在当轮内存，不写 leader 持久化历史。leader 流产生 `npc.member` started/finished 事件，含成员名、会话 ID、回答摘要与用量。Gateway 完整透传这些结构化字段，并补齐主请求的 request_id。

## 旧版轻量会话生命周期与 fork

删除 leader 成功后 best-effort 级联删除成员，失败不回滚 leader 删除。fork leader 复制名册定义并创建全新成员会话（空历史）；fork 单个成员剥离 `npc_member` 成为独立轻量 NPC。`npc_team`/`npc_member`/`npc_member_sessions` 为 metadata 首绑定字段，陈旧快照不得覆盖。

不进入产品 team 体系：不写 `TEAM_CANONICAL_MODES`、不物化 `.agent_teams/`、不出现在团队看板。成员在同项目会话列表展示，Swarm 中可只读查看咨询历史。

成员单独删除后咨询返回明确错误且不重建；leader 可依据错误结果继续回答。
