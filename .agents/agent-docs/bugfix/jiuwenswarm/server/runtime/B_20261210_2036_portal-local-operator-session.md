---
id: B_20261210_2036_portal-local-operator-session
title: 个人版 Local Portal 未签发本机 Operator 会话
type: B
author: xwh
author_email: xuweihao9@huawei.com
modules: [jiuwenswarm/server/runtime]
files: [jiuwenswarm/server/runtime/memory_portal.py, jiuwenswarm/common/memory_portal_endpoint.py, jiuwenswarm/channels/web/memory_portal_proxy.py]
designs: []
design_note: 无独立 D；修复个人版 Local 连接未按现有 Portal 契约签发本机 Operator 会话的局部缺陷。
---

# 个人版 Local Portal 未签发本机 Operator 会话修复记录

## 现象与影响

GitCode Issue #8115（GitHub #15122）中，JiuwenSwarm 0.2.11 个人版 Local 连接打开「Agent 接入」后，
客户端仅显示为待扫描，页面提示扫描和接入需要本机个人管理权限。普通记忆页面仍可签发链接，因此故障
集中在 Portal 会话身份，而不是 Memory 服务不可达或客户端探测失败。

## 关联设计与当前契约

修复依据 [S_03_memory-portal](../../../../specs/jiuwenswarm/server/runtime/S_03_memory-portal.md)：
Swarm 负责选择连接方式和签发 Portal 链接，Memory 负责页面内身份、权限、扫描和接入。
企业版、显式 HTTP 与 SDK 连接继续使用普通 Provider；仅个人版 Local 连接需要本机 Operator 会话。

## 根因与修复决策

`MemoryPortalService.open` 对所有非托管连接统一选择运行 Agent 的普通 Provider。个人版 Local 连接
因此使用普通安装身份打开 Portal，Memory 的 Agent 扫描和接入操作无法获得本机 Operator 权限。

修复在个人版 Local 分支直接调用 Memory 的本机 `operator_url`，并将配置中的 `install_id` 和
`agent_id` 绑定到该会话。AgentServer 将返回链接中的本机 Portal 端口登记到现有同源代理发现文件，
浏览器只拿到相对 `/portal/` 地址；登记失败时返回不可用，不降级为直连回环地址。返回前移除 Memory
固定附加的 `tab=agents` 参数，使通用记忆入口首次进入概览。没有复制 Memory 的权限判断或扫描逻辑，
也没有把管理员会话交给聊天 Agent。企业版保持原 Provider 路径，避免扩大管理员权限范围。

## 回归证据与适用范围

新增 `test_personal_local_portal_uses_operator_session`，验证普通 `memory.portal.open` 在个人版
Local 模式下不初始化普通 Provider，而是签发绑定当前安装和 Agent 的 Operator URL。
`test_personal_local_portal_does_not_fallback_without_install_id` 验证目标安装缺失时返回不可用，
不会降级到普通 Provider。
`test_personal_local_portal_does_not_fallback_when_proxy_registration_fails` 验证同源代理解析失败时
同样拒绝返回直连 Portal。
`test_enterprise_local_portal_keeps_ordinary_provider` 验证企业版仍走普通 Provider。
`test_personal_local_portal_endpoint_failure_does_not_skip_provider_shutdown` 验证端点撤回遇到
`OSError` 或 `TimeoutError` 时，自有 Provider 仍会关闭且资源状态只释放一次。
`test_personal_local_portal_reuses_current_endpoint` 验证重复打开同一端口不会重发或撤销现有登记；
`test_personal_local_portal_replaces_changed_endpoint_after_publish` 验证端口变化时先发布新登记再
清理旧代次；`test_personal_local_portal_publish_failure_keeps_current_endpoint` 验证替换发布失败
不会删除仍有效的旧登记。
`test_portal_runtime_assets_use_the_current_loopback_listener` 验证 Portal 根目录下的
`task_memory.js`、`task_memory.css` 和原有 `assets/` 资源均经当前回环监听器转发。

2026-12-11 使用最新 Local Memory 服务完成联调：WorkSwarm `memory.portal.open` 返回 `ready`，
返回链接绑定 `jiuwenswarm` 安装；通过链接完成 Portal bootstrap 后，
`/v1/agent_connections` 返回 `availability=ready`，不再落入无本机管理权限的只读状态。

本仓库只负责 WorkSwarm 宿主侧的会话选择；运行时使用包含本机 Operator 目标绑定能力的
agent-memory Local 服务。

## 防错模式与资料同步

Portal 连接模式与页面内权限身份不能混为一谈。新增连接分支时，应核对 Memory 对目标操作要求的
实际会话身份，并保留企业版与个人版之间的权限边界。本次同步更新 `S_03_memory-portal` 及中英文用户文档。

## 遗留与后续

本次自动化联调覆盖 Portal 链接签发、浏览器 bootstrap 和 Agent 接入状态；具体客户端的扫描、
接入、断开和重连仍需在用户界面完成安装级验收。Local 模式部署时，本机运行中的 agent-memory
服务需包含本机 Operator 目标绑定能力。
