---
title: Web 首轮重复启动已预热的 MCP，多服务串行等待
author: zhongxiaotian
id: B_20261224_1419_mcp-prewarm-registration
type: B
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/common/mcp_config.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agentserver/test_mcp_startup_prewarm.py
  - tests/unit_tests/agentserver/mcp/test_warm_session_registration.py
designs: []
design_note: 直接修复已有启动预热复用契约，并让独立注册并发执行，未设独立设计。
author_email: zhongxiaotian@huawei.com
---

# Web 首轮重复启动已预热的 MCP，多服务串行等待

## 原因与处理

Worker 启动时探测已连接的 MCP，SDK 按 server_id 缓存客户端。静态 MCP 的 ResourceKernel 工厂另生成带随机后缀的 ID，使首轮即使在预热成功后仍会启动第二个进程。再发消息以及同一 Worker 中匹配相同资源键的新会话原本就能复用。首次增加多个 MCP 时，逐个 await 还会把独立服务的启动时间相加。

启动预热给静态 MCP 分配独立 ID，按事件循环、工作空间及解析后的完整配置匹配。首个匹配的静态注册调用领取一次（含无内核身份路径），尚在预热则等待结果，失败回到普通注册。SDK 用同一 ID 取回客户端并添加 Agent 标签。后续复用继续检查原有 ResourceKey，其他项目和凭据不能直接复用已领取的连接。私有探测被取消、被替换、抛异常、返回失败或领取后注册失败时，均按私有 ID 清理。并发等候同一探测的调用方收到相同的失败原因。动态令牌和显式连接探测保留原路径。

每次会话选择发生变化时，对新增项最多并行注册 6 个。每个成功项独立保留，汇总失败项后上报，下一轮仅重试未成功的项。移除、技能刷新和会话选择仍由各自会话负责。

## 2026-12-24 验证

基于工作区 1317a18ad，Windows、Python 3.11、Web 单 Agent，经 WebSocket 发“你好”。本地模型接口固定返回 OK，真实 stdio 服务启动等待 10 秒后响应 initialize 及 tools/list。首字计时从发起创建或发送开始，恢复场景从重新发送开始。每次回复后单独调用工具核实进程号。主表各三次，单位毫秒，取中位数。

| 场景 | 首字前 → 后 | 新增注册前 → 后 |
|---|---:|---:|
| 新建 A，预热已完成 | 14863 → 5215 | 10140 → 8 |
| 同一会话第二轮 | 1624 → 1562 | 0 → 0 |
| 同一 Worker 新建 B | 2301 → 2366 | 6 → 5 |
| 切回 A | 1559 → 1653 | 0 → 0 |
| 重启 Worker，完成预热后恢复 A | 14896 → 5529 | 10135 → 5 |
| 两个未预热的服务 | 22833 → 12463 | 20298 → 10190 |

第一组中，预热与真实调用的进程号由 23888、19788 变为同一进程 13972。两个独立服务启动间隔中位数由 10149 缩短为 4 毫秒。另单测预热开始约 3 秒后发消息，注册由 10182 降至 4427 毫秒。预热仅前移连接耗时。以上不含模型网络时间和浏览器绘制，不推断生产分位数。开发期间补充取消、替换清理及兼容处理，最后一组主测和预热中补测使用最终实现。

回归覆盖 agentserver/mcp、启动预热、连接探测、适配器服务、企业模板、配置合并及 Harness 导入约束，共 690 项通过。未实测远端 HTTP、动态令牌、多租户或跨 Worker 共享连接。

## 2026-12-25 目标分支验证

Windows、Python 3.11，使用目标分支锁定的 agent-core。对照基线 be1146cc0，覆盖 agentserver/mcp、启动预热、连接探测、配置、动态令牌、资源内核和 MCP Apps。通过数从 948 增至 961，新增 13 项均通过。两次均有相同 13 项失败，涉及凭据删除、CLI 命令前缀和路径校验。按失败用例名逐项核对，无新增失败。

在真实 stdio 子进程上另行验证了注册路径。两个相同资源键的会话共触发一次启动、一次握手和一次工具清单读取，两次工具调用返回同一进程号。两个独立的未预热服务都在对方完成初始化前启动。未对这一分支重新测量上方的端到端时延。

补充复核无内核身份的注册路径。预热、注册、调用并注销一个真实 stdio MCP，仅有一次进程启动、一次握手、一次工具清单读取。注销后按私有 ID 查询，SDK 中已无该注册。
