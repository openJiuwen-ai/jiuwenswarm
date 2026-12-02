# JiuwenBox 健康检查缺少鉴权

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_12 / jiuwenbox-health-auth |
| 关联规约 | [Sandbox 生命周期](../specs/S_04_sandbox-lifecycle.md) |
| 日期 | 2026-12-01 |

Windows JiuwenBox 要求 Bearer 鉴权。早期联调用本地脚本提供凭据，普通源码启动缺少这个步骤。已有凭据时，启动等待、实例复用和状态查询共用的健康探针还曾因缺少凭据收到 401。

`JiuwenBoxRunner` 在 Windows 内部启动时生成缺省凭据，注入 Box 子进程环境，并和该进程的端点一起保存在内存。健康检查和 Core 的 HTTP 请求从同一端点取凭据。外部部署继续使用配置的凭据。

完整 URL 比较会把尾斜杠或路径前缀算进端点身份。按最近一次启动模式取凭据也会让一次 external 探针影响仍存活的托管进程。回归用例覆盖带路径的 SDK 请求、external 探针后的托管鉴权和跨端点隔离。
