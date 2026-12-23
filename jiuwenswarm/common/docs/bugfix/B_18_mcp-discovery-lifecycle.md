# 冷启动 MCP 预取遗漏鉴权，复用 Flash 会话后重复建连

2026-12-22 · 关联 [S_09 MCP 集成](../specs/S_09_mcp-integration.md)

## 现象与根因

首次远程预取可能早于 DeepAdapter 构造，首个 initialize 遗漏 HTTP 鉴权扩展，工具发现失败。
复用 Flash 会话时，常驻 supervisor 继承首轮上下文。第二轮注册能拿到工具定义，
调用却查不到本轮连接，SSE 和 Streamable HTTP 都会额外握手一次。

## 决策

首次远程预取与 DeepAdapter 构造共用幂等的超时及鉴权装配函数。工具列表刷新、MCP Apps
仍在构造时装配。本轮工具弱引用本轮发现作用域，首次调用时核对请求号、服务名、参数指纹和连接状态。
已接管连接随请求池释放，未接管连接在发现作用域关闭时释放。

## 拒绝的方案

等 Adapter 构造后才预取会失去并行时间。按会话缓存连接可能跨请求复用旧鉴权信息。

## 验证

`test_mcp_remote_lifecycle.py` 在独立进程验证首个 initialize 已签名且能发现工具。
同一 supervisor 连续两轮分别调用工具，两种传输均为每轮一次建连、一次关闭。
