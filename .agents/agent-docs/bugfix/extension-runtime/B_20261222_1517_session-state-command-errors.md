---
id: B_20261222_1517_session-state-command-errors
title: /session_state 查询失败时返回错误码
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
files:
  - examples/extensions_v2/session_state/extension.py
  - tests/unit_tests/extensions_v2/test_session_state.py
  - jiuwenswarm/extensions_v2/docs/specs/S_08_session-query-events.md
designs: []
design_note: 沿用 S_08 会话查询和 S_22 状态查询契约，修正已有示例的错误处理。
---

# /session_state 查询失败时返回错误码

## 现象与原因

示例命令未捕获 `ops.session.state()` 的查询错误。身份不符时，状态读取器始终拒绝访问。
旧版 Core 跳过外层命令处理器，继续调用原生命令。agent-core !4655 合入后，嵌套事件中的
`STATE_ACCESS_DENIED` 直接传出，三个请求入口的回退断言随之失败。显式 `deny` 在事件返回后
才转换为 `SessionQueryDenied`，仍可能触发回退。

## 修复与验证

示例在命令入口捕获 `SessionQueryError`，仅返回错误码，不传递拒绝原因或调用原生命令。
保留原有身份校验、取消传播和会话查询接口。错误处理边界见 S_08 第 3 节和示例的中英文说明。

Windows、Python 3.11，基于 JiuwenSwarm `daf09cdf66`，分别使用锁定的 Core `0b0f253130`
和开发版 `45b3b57ea0` 运行 Extensions V2 全部单测，两版均 2398 项通过，1 项因平台不支持命名管道跳过。
实际安装示例 ZIP 后，普通请求、调度请求和流式请求均向会话本人返回状态，向其他用户仅返回
`STATE_ACCESS_DENIED`。六种组合均未调用原生命令，请求作用域均已释放。验证范围为进程内命令链，
未覆盖跨进程服务或真实模型。
