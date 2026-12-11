---
id: F_20261211_1650_generic-host-oauth
title: 声明式远程 MCP OAuth 与令牌生命周期
type: F
author: DuHu
author_email: 10329118+duhu2000@users.noreply.github.com
author_pending: false
modules: [mcpApps]
files: [jiuwenswarm/server/runtime/mcp/oauth_flow.py, jiuwenswarm/common/mcp_config.py, jiuwenswarm/common/mcp_dynamic_token_patch.py, jiuwenswarm/common/mcp_host_oauth_transport.py, jiuwenswarm/server/runtime/mcp/credential.py, jiuwenswarm/server/runtime/mcp/registry.py]
designs: []
design_note: 维护者要求以原生 OAuth 为基础补齐通用能力；契约在 specs/mcpApps/host-oauth-lifecycle.md。
---

# 通用 MCP OAuth 实施记录

关联 #6713；该 PR 的 resource 小修复继续独立，本变更承接维护者进一步提出的资源发现、包声明、刷新及撤销需求。无前端修改、无厂商域名或包名分支新增、无新 OAuth 协议栈。

契约：[host-oauth-lifecycle](../specs/mcpApps/host-oauth-lifecycle.md)。原生 provider 默认值保留；新增包显式声明 OAuth。测试只使用合成凭据和本机模拟服务器，不包含生产账号、返回数据或截图。

## 实际实现

- 401 的 Bearer resource_metadata 指路优先；支持 quoted-string、路径与根路径回退；resource/HTTPS/issuer/PKCE 校验。
- 包声明读取 client_name/scopes；复用原生 PKCE、DCR、回调和 CredentialStore，DCR 补 native。
- 完整 grant 原子加密落盘，跨进程连接锁序列化刷新/解绑，保留未轮换的 refresh token，invalid_grant 只删除本连接。
- 回调 generation 防止解绑后恢复凭据；撤销 refresh/access token 失败也清理本地；不回放工具调用。
- 真实 SDK HTTP/SSE 请求前取有效 token；配置构建、探活、单 agent 与团队装配复用同一凭据 resolver；配置 URL 改变时跳过失配连接，不降级泄漏旧 header。

## 2026-12-11 验证

基线已同步 develop `3c0bb111`；使用该版本锁定的 agent-core `808b3431`、agent-gateway `2fe2096d`、agent-protocol `908fe95e`。最终 11 个测试文件 **303 项全部通过**。

首次扩大回归发现本机旧依赖缺少接口，以及稀疏检出遗漏 resources JSON。已安装最新基线锁定依赖并补齐仓库资源，再完整重跑；这些障碍已解除，未通过伪造接口或跳过测试消除失败。

新增 32 项覆盖：通用包授权与重启、发现 fallback/指路/错配、非 OAuth 包隔离、DCR native、resource、线程与进程并发刷新、旋转、失效隔离、撤销失败、回调/解绑及刷新/解绑竞态、真实 SDK SSE/HTTP 请求、重定向防泄漏、探活/卡片临时连接绑定及写盘失败。

未完成生产企查查真实授权、桌面安装包及跨平台验收；未运行全仓测试。提交作为 Draft 供维护者检视，等待真实授权验收与新 head 的上游 CI，不声明已可合并。

测试命令：`PYTHONPATH=. .venv/bin/python -m pytest <以下文件> -q --no-cov`：

- agentserver/mcp：test_generic_host_oauth.py、test_host_oauth_flow.py、test_host_oauth_package_runtime.py、test_mcp_host_oauth_probe_failure.py、test_mcp_credential.py、test_mcp_config_placeholder.py、test_mcp_config_by_names.py、test_mcp_credential_boundary.py、test_enterprise_preset_mcp_cards.py。
- common：test_mcp_dynamic_token_patch.py、test_mcp_config_yaml.py。

以上均位于 tests/unit_tests 下；真实 SDK 测试使用本机模拟 HTTP/SSE 服务，跨进程测试使用 spawn，不是生产 OAuth 证明。按仓库约束未运行格式化或静态检查工具。
