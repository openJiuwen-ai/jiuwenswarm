---
id: F_20261201_1613_enterprise-work-memory-http
title: 企业 Work 通过独立 HTTP 服务使用逐用户记忆
type: F
author: LaiYongqiang
author_email: laiyongqiang1@huawei.com
modules: [jiuwenswarm/agents/harness/common/memory, jiuwenswarm/server, jiuwenswarm/server/runtime/agent_adapter]
files:
  - jiuwenswarm/enterprise/memory_request_auth.py
  - jiuwenswarm/server/agent_http_routes.py
  - jiuwenswarm/agents/harness/common/memory/enterprise_http.py
  - jiuwenswarm/agents/harness/common/memory/plugin.py
  - jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py
  - jiuwenswarm/resources/agent/workspace/plugins/plugin_packages/agent-memory-plugin/rails/memory_rail.py
designs: [D-20261201-1418-agent-memory-http-delivery]
---

# 企业 Work 通过独立 HTTP 服务使用逐用户记忆

企业普通 Work 的已选插件从部署配置读取 `memory.plugin.remote_url`。服务端逐用户签发、验证和撤销普通 USER Key。个人版托管监听器和企业版 Code、Team、Portal 沿用已有的生命周期。[设计](../designs/active/D-20261201-1418-agent-memory-http-delivery/design.md) · [有效契约](../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md)

## 实施决策

- 凭据在 ASGI 最外层从专用请求头取出并从下游原始头中剔除。请求上下文保存可失效的凭据对象；请求结束会同步清空复制到子任务中的引用。投递时核对租户三元组，装配时检查部署地址和当前用户。恢复回合也重新检查连接归属。
- 企业共享服务使用数据库模式。锁定版本的文档存储按文件根和项目解析路径。企业工具、自动召回和回写限于两个服务方法 `search` 和 `add`。服务端仍须按目标 Scope 实施数据授权。显式会话结束时只释放资源。
- 普通版本的 HTTP provider 会将某些拒绝检索降级为空结果，回合缓存还可能复用旧的召回。企业连接按次注入凭据并报告服务拒绝；每次模型调用前重新召回。写超时保留结果未知。普通 Work 在请求退出前完成本轮同步，慢写会占用本回合的收尾时间。
- 当前 Gateway 扩展字段可能进入普通会话元数据。接入方通过受信入口直传专用请求头到 AgentServer。用户认证、会话访问控制、持久化服务及 USER Key 的生命周期由部署方负责。

## 行为证据

`tests/integration/test_enterprise_memory_http.py` 在独立 loopback 端口启动锁定的 JiuwenMemory 0.2.1 服务，实际签发两个 USER Key，覆盖并发写入、跨会话隔离以及撤销已有凭据后的再次读写。此测试使用合成数据和离线记忆引擎。Work 模型的确定性回复用于验证调用链及授权，不用于评估生成质量。

`tests/unit_tests/server/test_memory_request_auth.py` 覆盖同步、流式、错误与清理路径。客户端回归覆盖错误脱敏、超时、凭据轮换和重复模型调用前的重新授权。生产负载、客户环境和外部身份网关的兼容性需要在部署现场验证。

在 `7b849744c` 锁定依赖下，四项双用户集成回归通过。REST 用例走 AgentServer 接口、租户绑定、DeepAgent 装备挂载、自动回写和独立服务，使用确定性对话模型并从最终 HTTP 响应核对召回内容。独立持久化试验使用 SQLite KV 和 Elasticsearch 8.13.4，在 Memory 进程重启和重新签发 USER Key 后，两位用户各自找回原标记。仅持久化 SQLite 且用临时全文索引的对照组在重启后未找回标记；据此将索引持久化列入部署说明。随后重启 Elasticsearch 并保留数据卷，再启动 Memory 并配发新凭据，召回和越界拒绝结果一致。该环境未运行生产压测。
