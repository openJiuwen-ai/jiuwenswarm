---
id: B_20261203_2353_lite-cidr-allowlist
title: Lite runtime 的 allowed_ips 网段不再被截成网络地址，公网 IPv6 单主机不再被静默丢弃
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenbox/src/jiuwenbox/server
files:
  - jiuwenbox/src/jiuwenbox/server/runtime/lite.py
  - jiuwenbox/tests/unit/test_lite_runtime.py
  - jiuwenbox/README.md
  - jiuwenbox/README_CN.md
designs: []
design_note: 针对 LiteRuntime 出网 allow-list 映射的最小修复，沿用该文件既有的创建期 fail-closed 约定，不改对外 HTTP 协议、policy 模型与默认 process runtime。
---

# Lite runtime 的 allowed_ips 网段不再被截成网络地址，公网 IPv6 单主机不再被静默丢弃

## 现象与根因

`runtime: lite`、`network.mode: isolated` 的 policy 写 `allowed_ips: ["1.1.1.0/24"]` 时，沙箱能创建成功，但网段内任何主机都连不上，只有网络地址 `1.1.1.0` 被放行。IPv6 条目（如 `2606:4700:4700::1111/128`）被静默丢弃，创建同样成功。

根因在 `jiuwenbox/src/jiuwenbox/server/runtime/lite.py` 的 `_endpoints_from_egress`：它用 `str(cidr).split("/", 1)[0]` 丢掉前缀长度，把网段当成单个主机；含 `:` 的地址直接 `continue`。engine（enclio）只放行精确匹配的 `(kind, address, port)`，而创建期的 `compile_plan` 预检只看到一个合法的公网地址，所以不会报错。

## 修复决策

1. 新增 `_ip_endpoint_address`，用 `ipaddress.ip_network(entry, strict=False)` 解析每个条目，并按以下顺序处理：
   - 无法解析的条目丢弃，不会变成放行 endpoint。
   - 网络地址为未指定地址的条目丢弃，包括 `0.0.0.0`、`::`、`0.0.0.0/0`、`::/0`。这与 develop 一致：develop 只看 `/` 前的地址，`0.0.0.0` 和 `::` 一律忽略。
   - 非公网 IPv6 条目丢弃，例如 `::1/128`、`fd00::1`、`fd00::/8`。这与 develop 一致：develop 从不把 IPv6 交给 engine。公网判断复用 engine 的 `enclio._address.public_ip`。
   - 多地址网段（IPv4 或公网 IPv6）以 CIDR 文本保留。如果整个网段落在某条 `blocked_ips` 内，则直接丢弃：拒绝规则优先，网段内已没有可放行的地址（由新增的 `_network_is_blocked` 判断）。
   - 单地址条目（IPv4 `/32`、IPv6 `/128` 或不带前缀的地址）映射为该主机的 endpoint；被 `blocked_ips` 覆盖时丢弃。IPv4 私网单主机的行为不变：仍交给 engine，由 `compile_plan` 预检拒绝。
2. `check_deployment` 在 `compile_plan` 之前检查 endpoint：只要还有 CIDR 网段，就由 adapter 抛出 `PolicyValidationError`，说明 Lite 只接受公网单主机 IP（IPv4 `/32` 或 IPv6 `/128`），需要逐个列出主机。这不依赖 engine 的 ipaddress 解析报错，沿用该文件对私网地址、通配或单标签域名的既有 fail-closed 做法。
3. 不把网段展开成主机列表。engine 最多接受 256 个 endpoint，展开后放不下，也会改变策略语义。
4. `compile_plan` 失败时的提示文案改为"公网单主机 IP 或多标签域名"，因为现在也接受 IPv6 主机。

## 行为变化

- 公网 CIDR 网段（IPv4 或 IPv6，包含多个地址）现在会让 Lite 沙箱创建失败，并给出明确原因。以前它们被静默截断成网络地址。
- start 和 restart 都会重新调用 `LiteRuntime.create`。因此已有 Lite 沙箱的已存 policy 如果含有此类条目，start 或 restart 同样会失败，需要改为逐个列出主机后重建沙箱。
- 公网 IPv6 单主机现在会按 policy 意图被放行。以前它们被静默丢弃，所以这是按 policy 意图恢复访问，并不只是收窄。实际能否连通取决于宿主机的 IPv6 出网能力。
- `0.0.0.0/0`、`::/0`、非公网 IPv6 条目和无法解析的条目仍被忽略，与 develop 一致。唯一的例外是 `1.1.1.1/33` 这类前缀非法的条目：develop 会把它当成主机 `1.1.1.1` 放行，现在会丢弃。
- `jiuwenbox/README.md` 与 `jiuwenbox/README_CN.md` 的 Lite 运行时章节已补充上述约束。

## 验证与边界

`jiuwenbox/tests/unit/test_lite_runtime.py` 新增以下用例：

- 公网 IPv4 `/24`、公网 IPv6 `/32` 和私网 IPv4 `/24` 不会被截断，并在创建期被 adapter 以 CIDR 文案拒绝；`LiteRuntime.create` 对网段失败，且不登记 policy。
- IPv4 和公网 IPv6 单主机（带或不带前缀）生成正确的 endpoint，并通过预检。
- 未指定地址及其网段、非公网 IPv6 主机和网段、无法解析的条目都被丢弃；其中 `0.0.0.0/0`、`::/0` 和非公网 IPv6 与域名共存时，创建成功。
- 被 blocked 网段覆盖的 IPv6 主机被丢弃。
- 网段整体落在 blocked 内时被丢弃；blocked 规则只部分重叠、无法解析或属于不同协议族时，不影响拒绝。

不涉及默认 process runtime、conch runtime、企业版、前端或 Windows。
