# 个人版 Agent Memory 插件

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_27 / agent-memory-plugin |
| 关联模块 | harness/common/memory、runtime/agent_adapter、runtime/managed_memory_http、resources/agent/workspace/plugins |
| 最近一次修订日期 | 2026-12-01 |
| 关联 feature | [F_04_agent-memory-plugin.md](../features/F_04_agent-memory-plugin.md) |

## 范围与边界

个人版单人 Work 和 Code 主智能体使用插件。Flash、Team、子代理、企业部署与永续会话沿用各自的记忆路径。用户配置见[记忆系统](../../../../../docs/zh/记忆.md)。

## 不变量

- N1 `memory.builtin.provider=jiuwen`、引擎允许内置记忆、对应模式启用记忆且 `memory.plugin.default_enabled` 为真时，符合范围的主会话才接管。接管时旧内置 Rail、外接 Rail、自动提取和云记忆钩子让位。
- N2 Work 只将成功完成的前台轮次交给 SDK 抽取。Code 通过显式工具写文档。召回附件、工具和异步写入由会话 Rail 持有。
- N3 监听器只绑定回环地址。每次创建监听器生成独立令牌。适配器从同一次启动领取地址、身份与令牌。状态和日志不能展示令牌。
- N4 项目键与 develop 使用相同的路径规范化和摘要算法。相同身份下的全局记忆可跨项目召回。Work 工具可显式指定项目或全局文档，Code 工具绑定当前项目。HTTP 身份边界由托管服务决定。
- N5 默认身份的存储根为 `get_agent_root_dir()/memory/managed-http/`，其他身份分配到同级 `managed-http-owners/` 中的独立子目录。SDK 管理 Markdown、SQLite 索引与审计数据。回切提供方保留两套数据。

## 接口契约与数据结构

- `bundled_memory_owns_turn` 供流式、非流式调用及 Rail 装配共同判定本轮归属。
- `start_bundled_memory_http` 在工作线程内解析宿主及 SDK 配置，复用配置相同的活动实例，返回这一次启动的连接快照。
- `_jiuwen_memory_rail` 属于单个 adapter。指纹覆盖插件路由、项目和连接代际。指纹相同的 reload 复用 Rail。
- JiuwenMemory 0.2.1 的 HTTP 请求将 `identity_org/identity_user` 映射为认证主体，将 `agent_id/user_id` 映射为数据的 agent/session。`scope_id` 和聊天 session ID 不构成该协议的权限边界。

## 执行路径全景

1. Adapter 根据请求模式和配置决定记忆归属，卸载原有主会话 Rail。
2. 首次符合条件的挂载启动本机服务，插件工厂基于启动快照和项目键构建 Work 或 Code Rail。
3. Rail 在模型调用前召回并添加提示附件。Work 完成回合后异步提交写入，Code 将显式工具调用交给 SDK。
4. 重载或会话关闭时排空当前写入，移除该 Rail 的工具和上下文，再释放客户端。服务进程停止时关闭监听器。

## 异常分支与退出路径

启动或挂载失败时记录警告，本轮继续对话，下次装配重试。回退到其他写入器会改变数据归属，因此挂载失败时保持本轮接管策略。注销失败时保留 Rail 引用以便重试。停止进程时拒绝晚到的启动操作。

## 边界 case 清单

| 场景 | 期望行为 | 验证入口 |
|---|---|---|
| stock → 插件 → stock | 只有选中的主会话记忆 Rail 生效，关闭后下一轮无插件请求 | test_bundled_memory_plugin.py |
| 两个父目录下的同名项目 | 各自有独立的项目键 | test_bundled_memory_rail.py |
| 同端口轮换身份或令牌 | 重建 Rail，新请求使用新连接快照 | test_bundled_memory_plugin.py |
| 重启后读取文档与索引 | 保留相同身份的已写数据，校验新的 Bearer 令牌 | test_managed_memory_listener.py |

## 修改检查单

更改门禁时同时检查流式、非流式、Work、Code 和 Flash。更改存储或 SDK 版本时，用真实监听器验证文档读写、重启、身份和项目坐标。更改附件或工具注册时，检查旧会话关闭和新会话重建。

## 与其它 spec 的关系

适配器模式和生命周期见 [agent_adapter/AGENTS.md](../../../../server/runtime/agent_adapter/AGENTS.md)。插件只拥有本轮记忆能力，由 AgentServer 管理进程级监听器。
