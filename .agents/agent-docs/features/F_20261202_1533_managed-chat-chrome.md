---
author: ShowHsiang
author_email: xiangxiaoneng@h-partners.com
designs: []
design_note: 用户明确选择每个会话独立进程和登录态，复用已有 SDK 实例机制，无独立设计文档。
id: F_20261202_1533_managed-chat-chrome
title: 外部 Chrome 按单 Agent 会话并行
type: F
modules: [jiuwenswarm/server/runtime/agent_adapter]
files: [jiuwenswarm/agents/harness/common/session_browser.py, jiuwenswarm/common/playwright_mcp_runtime.py, jiuwenswarm/resources/runtime/playwright-mcp/session-cwd.cjs, jiuwenswarm/server/handlers/ops.py, tests/integration/test_managed_chat_chrome.py, tests/unit_tests/agents/harness/test_managed_session_browser.py]
---

# 外部 Chrome 按单 Agent 会话并行

以前未指定实例的两个会话会落到 SDK 的同一浏览器与任务锁。现在只在会话身份已知时给托管浏览器分配实例；宿主保留已有启动配置和权限判定，SDK 继续负责锁、端口、进程复用和重启。没有新建浏览器管理服务，也不修改 SDK 或依赖版本。

MCP 工具连接名和 ID 都按会话隔离，避免查找本会话连接失败时回退到另一个会话。每个实例用独立运行记录；Playwright 的实际工作目录保持原值，附件权限未放宽。会话越多，使用浏览器的会话也会相应占用更多进程和磁盘。

验证入口：`test_managed_session_browser.py` 覆盖两种适配器、同会话排队、跨会话并行和设置重启；`test_managed_chat_chrome.py` 通过本地站点和真实 Chrome 核对 Cookie、关窗重开、独立连接及附件访问边界，无需模型密钥。用户指南见 `docs/zh/浏览器.md` 和 `docs/en/Browser.md`。
