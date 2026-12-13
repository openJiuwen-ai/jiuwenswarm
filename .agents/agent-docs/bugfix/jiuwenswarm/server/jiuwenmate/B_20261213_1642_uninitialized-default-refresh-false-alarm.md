---
id: B_20261213_1642_uninitialized-default-refresh-false-alarm
title: 个人设置页误报“模型后台刷新失败”：未发布的默认员工被当成刷新失败
type: B
author: xiaozou-second
author_email: 299442423+xiaozou-second@users.noreply.github.com
designs: []
design_note: 小范围实现修复，无独立 D；直接以 server/jiuwenmate/docs/specs/S_03 的刷新状态契约修正“跳过 vs 失败”的判定。
modules:
  - jiuwenmate
files:
  - jiuwenswarm/server/jiuwenmate/service.py
  - tests/unit_tests/server/jiuwenmate/test_persistent_agent_service.py
  - tests/unit_tests/server/jiuwenmate/test_model_refresh.py
---

# 个人设置页误报“模型后台刷新失败”

Issue: 未建单（本地真机日志与团队库定位，见下）

## 现象

个人版设置 → 模型里修改免费模型上下文（或任意 `models.*` 保存）后，页面顶部出现：

> 配置已保存，但模型后台刷新失败。请检查同事未发布的修改和模型配置，发布或重新保存后重试。

配置本身已保存，重新保存也永远复现；用户没有未发布的员工草稿，团队版也不一定用过。

## 根因

`models.*` 保存会被判为 model scope，触发 `schedule_model_refresh()` → `PersistentAgentService.refresh_published()`。该函数对每个同事尝试重新发布，并把“任一同事未应用”记为整代 `failed`。

自动创建的默认员工（小九）在“尚无可用已配置模型”时只创建不发布（`revision=1`、`published_revision=NULL`、`model=NULL`）。刷新时 `_needs_model_initialization()` 会尝试补做首次初始化，但 `ConfiguredModelProvider` 只读母仓 `models.defaults`；新装环境里该段只有模板占位（`${MODEL_NAME}` / `your-model-name`），`default_selection()` 返回 `None`，`publish()` 抛 `MODEL_NOT_CONFIGURED`。`refresh_published()` 把它计入失败，队列状态写成 `failed`，前端 `ModelsSettings` 就渲染上述文案。

免费模型来自登录叠加，本来就不在 `models.defaults` 里，所以免费模型用户必然命中该分支：每次改免费模型上下文都会“保存成功但刷新失败”，且文案指向“同事未发布的修改”，与真实原因无关。

真机证据（0.2.10，Windows）：`agent_server.log` 连续出现
`[JiuwenMate] colleague kept its version: agent=mate_... code=MODEL_NOT_CONFIGURED`（创建时亦有 `default colleague awaiting model: code=MODEL_NOT_CONFIGURED`），团队库 `agents.sqlite3` 中该员工 `revision=1, published_revision=NULL, current_version=NULL, model=None`。

## 修复

`refresh_published()` 增加 `_awaits_initial_model()` 判定：仅当“本代正在做首次初始化 + 该员工从未发布（`current_version is None`）+ 异常码为 `MODEL_NOT_CONFIGURED`”时，按“等待配置模型”跳过并记 info 日志，不计入 `applied=False`。其余情形语义不变：

- 已发布同事用 `MODEL_NOT_FOUND`/冲突/其他异常失败时仍计失败并保留旧版本；
- 有未发布草稿的同事仍不自动发布，仍返回 `False`（S_03 的草稿边界）；
- 有真实模型后，下一次保存/重启仍会自动完成首次初始化（既有 `test_default_initialization_completes_when_a_model_becomes_available` 覆盖）。

`initializing` 在 try 外先置 `False`，保证 `_needs_model_initialization()` 自身抛错时不会被误判为“等待模型”。

## 验证

- `tests/unit_tests/server/jiuwenmate/test_persistent_agent_service.py`：`test_placeholder_model_does_not_publish_the_default_colleague` 期望改为 `True` 并断言员工仍未发布；新增 `test_uninitialized_default_is_awaited_without_failing_the_refresh`（未配置默认员工 + 干净已发布同事：返回 True、默认员工仍无版本、同事升到 v2 且窗口更新）与 `test_uninitialized_default_does_not_hide_a_draft_that_was_not_refreshed`（草稿仍返回 False）。
- `tests/unit_tests/server/jiuwenmate/test_model_refresh.py` 新增 `test_unconfigured_default_employee_keeps_the_refresh_applied`：真实 service + adapter，仅模板占位模型时 `refresh_models()` 返回 True，员工保持未发布。
- 回归：`tests/unit_tests/server/jiuwenmate`、`test_config_adapter_permission_reload.py`、`test_personal_deploy_init.py` 合计 2104 passed、3 skipped；5 项失败均为基线既有（Windows 0600/0666 文件模式、本地 CLI provider），已用 git stash 复现。

## 遗留

- 前端失败文案仍固定为“请检查同事未发布的修改和模型配置”，未消费后端 `detail`/错误码；真正的草稿场景仍会显示同一句，可单独改为按原因分档提示。
- 个人模型设置页仍会展示团队态刷新结果，跨模式信息泄漏未消除；若后续要求隔离，需按“是否存在已发布同事”决定是否渲染该状态行。
- 本次未改变 `_FAILED` 的固定 detail 文案与 S_03 的 `failed` 语义，只修正了“等待首个模型”不应计入失败。
