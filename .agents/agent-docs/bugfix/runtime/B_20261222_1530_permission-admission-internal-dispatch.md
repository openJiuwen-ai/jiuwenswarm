---
id: B_20261222_1530_permission-admission-internal-dispatch
title: 权限版本漂移时内部派发流量被交互准入门硬拒（permission_update_requires_external_input）
type: B
author: ZHANgPP_
author_email: zhangpu161@163.com
modules:
  - jiuwenswarm/server/runtime
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/tests/unit_tests/server/runtime/test_permission_admission_internal_dispatch.py
designs: []
design_note: 权限组替换仅由外部用户输入消费的契约不变；本修复仅放宽"漂移未收敛时内部流量的失败语义"为跳过本轮收敛，属错误语义的局部调整。
---

# 权限漂移下内部派发流量交互准入失败修复记录

## 现象与影响

用户在 Web 会话中发起任务（实测为「帮我开发一个 skill」，任务约 2 秒即失败），AgentServer 返回 `permission_update_requires_external_input`，会话内正在执行的智能体工作被整体终止。触发条件：会话运行时的已安装权限版本与当前配置权限快照不一致（漂移，典型诱因为会话中途安装技能或外部修改权限配置），且当前请求不是外部用户发起的 chat.send（例如 goal 附着、心跳、自动化派发等内部流量）。

## 根因

`_permission_request_admission` 的 `admit()` 在检测到漂移（`reconcile or snapshot[0] != permission_epoch`）后，要求当前请求必须通过 `_is_host_permission_update_input`（即外部用户发起的对话输入）才能继续，否则直接抛 `RuntimeError("permission_update_requires_external_input")`。该保护的本意是"权限组替换只能由真人输入触发"，但把不携带替换权限的内部流量一并硬拒：漂移由外部原因造成，与本次交互无关，拒绝不会提升权限安全性（会话在漂移前同样以已安装权限组运行），只会让进行中的任务失败。

## 修复决策

保留"权限组替换仅由外部用户输入消费"的约束：外部输入路径行为不变（漂移时照常执行 `_replace_permission_group`）。内部流量遇漂移改为跳过本轮收敛并记 warning 日志，交互继续使用当前已安装权限组；漂移在下一个外部用户输入到达时自然收敛。与同门已有的 `permission_session_busy:retry_after_settlement`（可重试、不破坏会话）的软处理哲学一致。

放弃的备选：其一，让内部流量也执行权限组替换——被否，弱化"替换仅由真人输入触发"的安全边界；其二，为内部流量构造一次合成外部输入——被否，伪造输入来源比跳过收敛更危险且实现复杂。

## 回归验证

`jiuwenswarm/tests/unit_tests/server/runtime/test_permission_admission_internal_dispatch.py` 两用例：

- `test_internal_dispatch_skips_reconcile_instead_of_failing`：漂移 + 非外部输入请求（HISTORY_GET）→ 不抛错、不替换权限组、会话标记活跃；红绿对照（回滚修复）确认旧代码抛 `permission_update_requires_external_input`。
- `test_external_user_input_still_replaces_permission_group`：漂移 + 外部用户 chat.send → 照常执行权限组替换，保护契约保留。

执行：`uv run pytest jiuwenswarm/tests/unit_tests/server/runtime/test_permission_admission_internal_dispatch.py`，2 passed（含红绿对照各一轮）。

## 遗留

错误码 `permission_update_requires_external_input` 在本仓不再由该路径抛出；若外部依赖此错误码语义需关注。内部流量在漂移未收敛期间继续以旧权限组运行（与漂移发生前一致），收敛时机为下一次外部用户输入。
