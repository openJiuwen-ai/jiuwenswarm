---
id: B_20261208_1357_browser-member-busy
title: 集群浏览器任务结束后成员页签持续忙碌
type: B
author: ShowHsiang
author_email: xiangxiaoneng@h-partners.com
modules:
  - jiuwenswarm/channels/desktop/electron
  - jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane
files:
  - pyproject.toml
  - uv.lock
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/web/frontend/src/components/DesktopBrowserPane/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/browserReopen.test.mjs
  - tests/electron/browser_panels.test.cjs
designs: []
design_note: 用户确认 issue 14233 现场分析后要求同步分支并修复，沿用现有生命周期及面板状态契约，无独立设计。
---

# 集群浏览器任务结束后成员页签持续忙碌

## 现象与因果

[Issue #14233](https://github.com/openJiuwen-ai/jiuwenswarm/issues/14233) 的现场日志确认：
两个成员的 MCP/page 不同，但 SDK reader/batch 工具共用 owner。17:06:03 B 完成并清理后，
17:06:26–29 A 的 reader 调用区间有 B 的 MCP 重新注册及北大页面结果；17:14:29 A 清理自身，17:15:39 团队结束。
这些归属使用 run/session、tool_call_id 和 MCP resource_id 交叉核对，不按混合日志相邻行猜成员。
尾部健康 heartbeat 持续至 17:36:28，但缺少成员身份，不能逐条认定来自 B。
独立以真实 SDK 工厂、注册表、不同 Session、工具派发和生命周期复现：旧版 A 调用 B 的工具并重启 B，
双方清理后 B heartbeat 残留；实例 owner 修复及旧版显式不同 owner 两种对照均消除该现象。
该受控复现证明代码缺陷存在，不能等同于逐条复原现场尾部连接归属。
这批决策为 LLM 模式，没有 Jev 请求；不归因于模型、验证码或供应商故障。

另外发现两个独立 UI 边界：状态事件只改当前工具栏，未改成员列表中的 busy；
MCP 进程异常退出时，失效租约检查没有定时向页签发布结果。

## 修复与边界

- SDK 在 `create_browser_agent` 使用已有 `tool_owner_id` 隔离每个实例的辅助工具，
  并复用 prepare/cleanup 注册和移除自身工具。契约与回归留在 core 的 S_18 及
  `F_20261208_1357_browser-tool-ownership`，跟踪于 [agent-core #3486](https://github.com/openJiuwen-ai/agent-core/issues/3486)。
  Swarm develop 已在 `pyproject.toml` 和 `uv.lock` 锁定包含这项修复的官方 SDK 提交 `388467b6c`。
- DesktopBrowserPane 将状态事件同步到对应成员列表，过滤其他会话，保持当前选择；
  初始 getState 只用于当前工具栏，不再回写已有页签快照；晚到响应不能恢复旧 busy 图标。
- Electron 复用已有 10 秒端点发布心跳检查死亡连接，仅 busy 与上次面板广播不同才刷新面板快照。
  未变化时不遍历历史页签组装快照或发送 IPC；读取已提前清掉死租约时仍能发布漏掉的 busy 变化。
  正常 DELETE 仍即时更新；任意活租约保留 busy。

不新增计时器或状态管理器；不以 LLM 完成文本强制 busy=false；不关闭其他成员页面，
不重启浏览器、不清 Cookie。当前契约同步到 `docs/zh/desktop-electron-packaging.md` 的双语说明。

## 回归证据

2026-12-08，Windows，develop 合并基线 `b8e2df6f8` 与官方 release `c85a70b77`：

- 两个基线分别运行 `node --test tests/electron/browser_panels.test.cjs tests/electron/browser_display.test.cjs`：各 **10 项通过**。
  新用例运行真实主进程状态函数及既有心跳回调，验证死亡成员转 idle、另有活租约的成员保持 busy。
- 两个基线分别运行前端 `npm run test:browser-reopen`：各 **30 项通过**。
  实际 React 组件覆盖当前/后台成员 idle、会话隔离、选择保持与晚到初始响应。
- SDK 最新 develop 与 release 实际 pin 分别通过 **87 项**定向回归；
  真实工厂/注册/派发/清理链验证 B 先结束或取消、A 继续调用不会重启 B。

未重跑打包 Electron 的外部网站集群全流程；上述测试使用受控 IPC/MCP I/O，不声称已经现场验收。
发布时应验证两个成员并发，先完成者不再被另一成员的工具调用重启，最终所有连接解除且页签停止忙碌。
原始日志仅用于本地分析，不进入提交。

## 同日补丁复查

保留已独立复现的 SDK owner 隔离、对象身份清理和成员状态事件投影。
收缩三处上一补丁引入的边界：SDK prepare 不绕过 event 注册、不重复刷新；
端点心跳不无条件广播历史面板；初始 getState 不把晚到旧状态写回新页签列表。
新增回归在修改前分别复现上述问题，再验证修改后的行为；事件注册兼容及其测试由 core 维护。
定时死租约更新是异常退出兜底，并非现场活进程连接泄漏的替代修复。
本轮 develop/release 两个基线的 Electron 测试各 **10 项通过**、前端各 **31 项通过**，
SDK 的并发/生命周期及事件注册测试各 **98 项通过**。正常页签选择、另一活成员 busy、
读取先清理死租约后的状态发布及晚到 getState 都有回归覆盖；仍未替代打包现场全流程验收。

## 官方 PR 基线验证

同日从官方 develop cbf14bf4e 整理净修复，Electron **10 项**、React **31 项**回归通过。
当时的 PR 仅提交面板投影、死亡租约变化发布及其测试与文档，SDK 仍为 `786194219`。

## 2026-12-09 同步官方 SDK

[agent-core #3487](https://github.com/openJiuwen-ai/agent-core/pull/3487) 在 Swarm 依赖的官方 GitCode 源合入为 `5d3c830f1`。该提交暂时迁出了 Swarm CLI 正在导入的 `openjiuwen.harness.security.permission_engine`。后续提交 `388467b6c` 恢复了这些模块。其浏览器工厂及运行时与已审查的 PR 源文件逐字节相同，SDK 自身的包依赖声明也与 Swarm 旧 pin 相同。

常规安装、可选依赖组以及桌面打包现均解析到同一个官方提交。`uv lock --check` 验证了 339 个包，Windows 桌面打包使用的 `uv sync --locked --extra dev --extra cua` 安装计划解析通过。逐项比较新旧清单与锁文件，唯一变化是 SDK Git 提交号。

在本地从官方 GitCode 安装该提交后，安装件的 VCS 记录与锁文件一致。Swarm 浏览器和权限用例 156 项通过，1 项由仓库标记为不稳定而跳过。以同一安装件运行 SDK 工具所有权测试，8 项通过。Electron 面板用例 10 项、React 页签用例 31 项均通过。

真实 Electron 43.7.6 与 Playwright MCP 0.0.78 在独立 profile 和本地页面上跑通了双成员页签及跨会话隔离，覆盖连接释放后转为空闲、页签重开、SDK 实际派发、登录状态保留。打包安装器上使用真实模型和外部站点的集群场景仍待现场验收。
