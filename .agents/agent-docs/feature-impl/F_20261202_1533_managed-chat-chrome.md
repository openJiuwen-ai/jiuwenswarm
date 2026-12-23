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
path_time: '15:33'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261202_1533_managed-chat-chrome.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: managed-chat-chrome
path_date: '2026-12-02'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261202_1533_managed-chat-chrome.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: e494cc3a5bbefa32b61b41b518600c88664ecd7e
  migration_sha256: 3e02984495373e143c11e8c3db248d0e4e6004f7572238a27dea2f0325ec2d54
- migration_source: .agents/agent-docs/features/F_20261202_1533_managed-chat-chrome.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: e494cc3a5bbefa32b61b41b518600c88664ecd7e
  migration_sha256: 3e02984495373e143c11e8c3db248d0e4e6004f7572238a27dea2f0325ec2d54
migration_source: .agents/agent-docs/features/F_20261202_1533_managed-chat-chrome.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: e494cc3a5bbefa32b61b41b518600c88664ecd7e
migration_sha256: 3e02984495373e143c11e8c3db248d0e4e6004f7572238a27dea2f0325ec2d54
---

# 外部 Chrome 按单 Agent 会话并行

以前未指定实例的两个会话会落到 SDK 的同一浏览器与任务锁。现在只在会话身份已知时给托管浏览器分配实例；宿主保留已有启动配置和权限判定，SDK 继续负责锁、端口、进程复用和重启。没有新建浏览器管理服务，也不修改 SDK 或依赖版本。

MCP 工具连接名和 ID 都按会话隔离，避免查找本会话连接失败时回退到另一个会话。每个实例用独立运行记录；Playwright 的实际工作目录保持原值，附件权限未放宽。会话越多，使用浏览器的会话也会相应占用更多进程和磁盘。

验证入口：`test_managed_session_browser.py` 覆盖两种适配器、同会话排队、跨会话并行和设置重启；`test_managed_chat_chrome.py` 通过本地站点和真实 Chrome 核对 Cookie、关窗重开、独立连接及附件访问边界，无需模型密钥。用户指南见 `docs/zh/浏览器.md` 和 `docs/en/Browser.md`。
