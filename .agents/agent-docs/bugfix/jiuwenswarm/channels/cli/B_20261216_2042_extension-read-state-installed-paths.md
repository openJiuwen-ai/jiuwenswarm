---
id: B_20261216_2042_extension-read-state-installed-paths
title: CLI 扩展 read_state 未校验 installed 元素类型导致后续 TypeError
type: B
author: xiaozou-second
author_email: 299442423+xiaozou-second@users.noreply.github.com
modules:
  - jiuwenswarm/channels/cli
files:
  - jiuwenswarm/channels/cli/extension.py
  - tests/unit_tests/channels/cli/test_extension_read_state.py
designs: []
design_note: 补全既有协议响应校验分支，不改变正常状态契约，无独立设计。
---

# CLI 扩展 read_state 校验 installed 路径修复记录

## 现象与影响

`read_state()` 接收查询响应后，只校验了 `state["active"]` 元素是否为 `dict`，并在同一条 `raise` 中顺带检查 `installed` 是否为 `list`，从未校验 `installed` 元素类型。协议响应中若出现非字符串安装路径（如 `1`、`None`），校验会放行并在后续流程中因字符串操作抛出 `TypeError`，而不是以明确协议错误失败。

## 关联设计与当前契约

无独立设计。当前契约是 `read_state()` 拒绝缺失/类型非法的状态字段，并以 `ClientError("INVALID_RESPONSE")` 报错；`active` 每项必须是 `dict`，`installed` 每项必须是 `str`。

## 根因与修复决策

旧实现把两处校验合并到一个条件表达式，`any(not isinstance(item, dict) for item in state["active"])` 与 `installed` 列表检查共用同一分支，遗漏了 `installed` 元素类型检查。修复拆分为两个独立分支：先校验 `active` 元素为 `dict`，再校验 `installed` 为 `list` 且每项为 `str`，两者均抛出原有错误码 `INVALID_RESPONSE`。

`installed` 缺失或非列表时先短路拒绝，不遍历；`active` 错误消息与基线保持一致，行为仅收窄为拒绝非法 `installed` 元素。

## 回归证据与适用范围

- 新增 `tests/unit_tests/channels/cli/test_extension_read_state.py`：合法状态透传 1 例，`installed=[1]`、`installed=[None]`、`active=["not-a-dict"]` 3 例均断言 `ClientError` 且 `code == "INVALID_RESPONSE"`。
- 红绿证据：基线（fa3f9cf360）上注入的非法用例失败（未抛出 `ClientError`）；修复后 4/4 通过。
- 未验证范围：真实 CLI 与扩展进程的端到端查询链路未在此单测覆盖。若扩展查询响应字段含义变化，需重跑该回归。

## 防错模式与资料同步

列表字段校验同时覆盖容器类型与元素类型，避免仅检查容器后让非法元素穿透。本次未新增 spec 变更。

## 遗留与后续

无。
