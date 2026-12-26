---
id: B_20261208_2038_user-backend-proxy-link-binding
title: 企业版 user-backend 合入原样转发后转发请求报 NameError
type: B
author: yechenzhen
author_email: yechenzhen1@huawei.com

designs: []
design_note: 两个已合入的改动在同一个函数上的合并缺陷，没有独立设计；原样转发的设计见 F_20261205_1817_user-backend-passthrough。
modules: [jiuwenswarm/channels/web]
files:
  - jiuwenswarm/channels/web/enterprise_backend.py
  - tests/unit_tests/channels/web/test_web_server_catalog.py
---

# 企业版 user-backend 合入原样转发后转发请求报 NameError

## 现象与根因

**现象**

develop 上 `tests/unit_tests/channels/web/test_web_server_catalog.py` 和 `tests/unit_tests/channels/web/test_web_enterprise_passthrough.py` 共有 6 个用例失败：

- `test_identity_proxy_keeps_browser_binding_cookies_separate`、`test_a_data_request_is_forwarded_unchanged`、`test_the_request_body_is_forwarded_as_sent` 报 `NameError: name 'user' is not defined`，位置是 `enterprise_backend.py` 的 `proxy()`。
- `test_enforced_gateway_proxy_uses_bound_client` 的三个参数化用例断言链路端点函数被调用一次，实际调用零次。

对运行时的影响：企业版 user-backend 转发的每一个 HTTP 请求都返回 500，包括 `api`、`gateway-api`、`file-api`、`share-api` 四类数据路径和 `/idp/` 登录代理。WebSocket 转发不受影响。

**根因**

1. 提交 `fefee00e7`（mTLS 双向认证，2026-12-07 合入）在 `proxy()` 里新增 `if user is not None and gateway_link is not None:`，借 `user` 参数识别“这是发给 Gateway 的数据请求”，只有这类请求绑定 Gateway 链路。
2. 提交 `641c39ce5`（数据请求原样转发，2026-12-08 合入）去掉了 `proxy()` 的 `user` 参数，因为用户改由 Gateway 认证，转发时不再需要。
3. 两个提交合并时，两处改动相邻但不重叠，git 没有报冲突，合并结果里留下了对 `user` 的引用。
4. 原样转发的分支基于 2026-12-05 的 develop，它的最后一次流水线早于 mTLS 提交合入的时间，所以合并后的代码没有运行过测试。

三个 `test_enforced_gateway_proxy_uses_bound_client` 用例在修正 `NameError` 之后仍然失败，另有一个原因：这组用例的夹具用 `Catalog.resolve` 的替身提供实例，请求不带 `cluster_id` cookie。原样转发之后，数据请求按 cookie 用 `Catalog.instance` 查实例，不带 cookie 时查不到实例，请求在进入 `proxy()` 之前就被拒绝，链路端点函数因此没有被调用。

## 修复与不变量

- `proxy()` 增加关键字参数 `to_gateway`，默认为 `False`；只有 `gateway_proxy` 传入 `True`。绑定 Gateway 链路的条件改为 `to_gateway and gateway_link is not None`。
- 登录代理 `identity_proxy` 和管理面代理不传这个参数，继续使用普通的上游客户端。这与 mTLS 提交原本的区分相同：发给 Gateway 的数据请求绑定链路，其他代理不绑定。
- 原样转发的行为不变：user-backend 仍然不校验会话、身份和准入，这些由 Gateway 完成。
- 用例夹具 `gateway_proxy_app` 改为替换 `Catalog.instance`：给了实例标识才返回实例，否则返回 `None`，与真实查询的行为一致。`test_enforced_gateway_proxy_uses_bound_client` 的请求带上 `cluster_id` cookie。

没有采用的做法：恢复 `proxy()` 的 `user` 参数。原样转发之后没有任何调用方需要用户对象，恢复它等于把“是否绑定链路”重新挂在“是否带有已认证的用户”上。

## 行为验证

- 基线为 develop `9af3a405b`。验证环境为 macOS，仓库 `.venv`。
- 修复前，上述两个文件共 6 个用例失败、27 个通过，与流水线上的失败一致。
- 修复后，两个文件共 33 个用例通过；`tests/unit_tests/channels/web` 目录 388 个通过、2 个跳过。
- 没有验证的部分：全量 `tests/unit_tests`、流水线运行，以及真实 mTLS 环境下 User Web 到 Gateway 的联调。

## 防错模式与资料同步

本次不新增规则文件。两个改动分别修改同一个函数时，文本合并不冲突不代表合并结果正确；合并前应把分支变基到目标分支的最新提交，并重新运行受影响的测试。回归由修正后的 `test_enforced_gateway_proxy_uses_bound_client` 和原样转发的用例共同固定：前者固定“发给 Gateway 的数据请求绑定链路”，后者固定“转发时不读取用户”。

## 遗留与后续

无。原样转发的上线顺序要求不变，见 `F_20261205_1817_user-backend-passthrough`。
