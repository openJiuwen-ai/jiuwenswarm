# 托管 Agent Memory 与宿主共享日志 handler 时的异常处理

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_16 / memory-plugin-shared-log-handler |
| 修复日期 | 2026-12-02 |
| 关联 spec | [S_27](../specs/S_27_agent-memory-plugin.md) |

## 复现场景

在同一进程内启动托管记忆服务，并让 SDK 与宿主向同一个日志 handler 输出。宿主处理模型请求头扩展异常、DeepResearch 子进程跟踪失败或配置管道写入失败时，可能在记日志的步骤抛出 TypeError。Linux CI 中三个 DeepResearch 用例触发了这条路径。

## 根因与修复

JiuwenMemory 0.2.1 会在每次装配时向 SDK logger 的所有 handler 安装隐私过滤器。共享 handler 同时接收宿主日志，该过滤器会改写宿主异常，并将合法的 `exc_info=False` 当成异常三元组解包。pytest 9 的日志捕获提供了一个真实的共享 handler 场景。

宿主在构建 SDK 服务前适配 0.2.1 的过滤器安装入口，按日志来源控制 handler 上的脱敏范围。宿主异常记录保持原样，SDK 的受保护参数和异常仍被遮盖。对于已经配置过的共享 handler，仅替换 SDK 安装的默认过滤器，并保留用户过滤器的顺序。升级 SDK 时，应重新核对它的日志装配行为以及适配是否仍有必要。

## 验证

`test_sdk_privacy_on_shared_handlers_preserves_host_records` 在同一进程内反复装配，检查宿主异常对象、SDK 脱敏结果与已有过滤器。顺序运行监听器测试和三个 DeepResearch 失败用例，验证 SDK 启动后的宿主异常处理。
