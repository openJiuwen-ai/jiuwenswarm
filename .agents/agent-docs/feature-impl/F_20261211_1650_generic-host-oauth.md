---
id: F_20261211_1650_generic-host-oauth
title: 声明式远程 MCP OAuth 与令牌生命周期
type: F
author: DuHu
author_email: 10329118+duhu2000@users.noreply.github.com
modules: [mcpApps]
files: [jiuwenswarm/server/runtime/mcp/oauth_flow.py, jiuwenswarm/common/mcp_config.py, jiuwenswarm/common/mcp_dynamic_token_patch.py, jiuwenswarm/common/mcp_host_oauth_transport.py, jiuwenswarm/server/runtime/mcp/credential.py, jiuwenswarm/server/runtime/mcp/registry.py]
designs: []
design_note: 维护者要求以原生 OAuth 为基础补齐通用能力；契约在 specs/mcpApps/host-oauth-lifecycle.md。
path_time: '16:50'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261211_1650_generic-host-oauth.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: generic-host-oauth
path_date: '2026-12-11'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261211_1650_generic-host-oauth.md
  migration_revision: c560431139f2b45edff6225410cdd8821db5a784
  migration_blob: 77311a5b3d7f7a85f883e218ff875612c3d06f30
  migration_sha256: 9ce85e7e74d85342c198b2f148811def91f65564acd3a97f4238fa609b381ab0
- migration_source: .agents/agent-docs/features/F_20261211_1650_generic-host-oauth.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 77311a5b3d7f7a85f883e218ff875612c3d06f30
  migration_sha256: 9ce85e7e74d85342c198b2f148811def91f65564acd3a97f4238fa609b381ab0
migration_source: .agents/agent-docs/features/F_20261211_1650_generic-host-oauth.md
migration_revision: c00546704a147e0364155407a446d2f5a50cdf01
migration_blob: 77311a5b3d7f7a85f883e218ff875612c3d06f30
migration_sha256: 9ce85e7e74d85342c198b2f148811def91f65564acd3a97f4238fa609b381ab0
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

## 2026-12-12 检视修订

上游当前 head 的 UT 报告生成于 2026-12-11 17:38:23，确认两项失败：删除测试替身未提供锁路径/凭据读取接口且补丁落点已改变；未知 state 回调测试把新建 flow 的 generation 标记误判为已发放凭据。分别补齐替身、验证删除调用，以及验证未知 state 不改变原有标记且不产生 access/refresh token。

补齐 Gateway 与 management 配置探活的 credential resolver；OAuth 强制 TLS 校验时记录忽略 server_tls_verify=false 的诊断。当前锁定 SDK 在连接方法内导入 SSE 工厂，并在 Streamable HTTP 连接方法内读取 transport 模块，因此无需按模块顶层别名重复补丁。新增真实 SDK、回环 HTTP 服务的同源/跨源 307 测试，覆盖两种传输，不替换 transport 工厂，验证重定向目标收不到请求/凭据。

13 个文件 320 项通过：上述 11 文件加 test_delete_custom_mcp.py、gateway/test_mcp_oauth_http.py。初次本地回环测试受沙箱端口限制，获准回环网络后完整重跑通过。上游静态检查失败明细尚未确认；新提交仍需上游 CI。真实生产授权、安装包及自然过期验收仍未完成。

## 2026-12-13 首次连接修正

更正上一轮对首次 SSE 的判断。独立运行同源 307 用例时，SDK 在认证回调之前已经导入旧工厂，前置测试安装的守卫掩盖了该问题。现在仅有宿主 OAuth 绑定的客户端在构造时提前安装守卫。四个重定向用例分别还原未包装工厂，覆盖 SSE 和 Streamable HTTP 首连。独立同源 SSE 回归修复前失败、修复后通过，以上 13 个文件 320 项通过。仅使用本机模拟服务和合成凭据。

## 2026-12-15 联调反馈回归

凭据识别和注册表共用包目录顺序（内置、Hub、本地导入），覆盖三类来源的远程 OAuth 判定。授权启动被拒时记录包名和白名单内的诊断，其余原因使用固定提示，保持前端错误协议不变。13 个测试文件共 334 项通过，含新增 7 项。测试使用临时目录、合成凭据与本地回环服务。上游静态门禁需按新提交单独确认。WebChannel 回调地址、内部回调放行和超时配置由框架侧另行处理。

## 2026-12-16 同步 develop

合入 1bdaf2dd9，沿用上游动态令牌配置变更，宿主 OAuth 仍强制校验证书。移除 SDK 回归用例对上游已删除的 read_instance_credentials 的替身，保留授权和重定向断言。按项目锁定版本同步 agent-core、agent-security 后，原 13 个文件加 test_mcp_ssl_verify.py 共 289 项通过。上游调整了动态令牌测试集，数量与前一轮不可直接比较。

## 2026-12-16 静态检查与行评

按 G.FMT.02、G.CTL.03、G.CLS.11 修改换行、URL 判定及公开工作区与锁路径接口，保留原有锁文件名。无 OAuth 声明的同名旧包可回退内置提供方。令牌校验、获取锁或保存凭据失败时清理回调状态，锁超时和写入失败按授权错误处理。新增同名包和失败后重启回归。上轮 14 个文件加 test_mcp_hub_marketplace.py 共 326 项通过，使用模拟凭据与本机回环服务。上游静态结果以新提交回写为准。
