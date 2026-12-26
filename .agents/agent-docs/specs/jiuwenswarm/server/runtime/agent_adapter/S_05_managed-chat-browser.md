---
author: ShowHsiang
author_email: xiangxiaoneng@h-partners.com
id: S_05_managed-chat-browser
title: 单 Agent 会话的托管 Chrome
type: S
modules: [jiuwenswarm/server/runtime/agent_adapter]
files: [jiuwenswarm/agents/harness/common/session_browser.py, jiuwenswarm/common/playwright_mcp_runtime.py, jiuwenswarm/server/handlers/ops.py, jiuwenswarm/server/runtime/agent_adapter/interface_deep.py, jiuwenswarm/server/runtime/agent_adapter/interface_code.py]
---

# 单 Agent 会话的托管 Chrome

- 范围：使用外部托管 Chrome 的 Work / Code 单 Agent。绑定会话后构造浏览器实例配置；只有实际浏览器任务才启动 Chrome。没有浏览器任务的聊天不创建资料目录。
- 在同一用户数据域内，由宿主会话 ID 决定资料目录、SDK 实例和 MCP 工具连接。不同会话并行且不共享 Cookie、页面或 MCP 连接；同一会话沿用 SDK 任务锁与同一份持久资料。普通个人 Chrome 和旧的共用资料均不自动导入。
- 手动关窗后，同一会话的下个浏览器任务重新启动 Chrome；显示模式或浏览器路径改变时，清理匹配的旧运行实例，不删除资料。网站自身的 Cookie 到期规则仍然适用。
- Playwright 对相对路径及文件上传继续使用原工作区；隔离浏览器状态不扩大文件访问权限。显式配置全局 `BROWSER_PROFILE_STORE_PATH` 与当前 SDK 的按会话记录不兼容，托管浏览器不注册并记录原因；普通任务不受影响。
- Electron 内置面板、Swarm 成员、远端 CDP 和扩展不重新绑定，不共用本功能的命名空间。
