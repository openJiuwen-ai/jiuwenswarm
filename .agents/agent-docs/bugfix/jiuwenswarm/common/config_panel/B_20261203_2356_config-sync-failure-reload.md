---
id: B_20261203_2356_config-sync-failure-reload
title: TUI config.set 同步 models/embed 失败时已写入 config.yaml 的开关未触发热重载
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
designs: []
design_note: 补齐 .env 失败分支既有的部分失败 reload 处理，属同一 handler 内的小范围修复，无独立设计文档。
modules:
  - jiuwenswarm
  - jiuwenswarm/common/config_panel
  - tests/unit_tests/common
files:
  - jiuwenswarm/common/config_panel/tui_models_handlers.py
  - tests/unit_tests/common/test_tui_config_set_partial_failure_reload.py
---

# TUI config.set 同步 models/embed 失败时已写入 config.yaml 的开关未触发热重载

## 现象与根因

TUI 一次 `config.set` 同时修改 YAML 开关（如 `permissions_enabled`、`preferred_language`）和模型字段
（`model`、`api_base`、多模态或 embed）。模型段的 `update_config` 事务失败时，调用方收到
`CONFIG_SYNC_FAILED`，但开关已经写入 config.yaml。AgentServer 没有收到 `AGENT_RELOAD_CONFIG`，
继续按旧值运行，直到下一次成功保存或重启；`config.get` 读到的却是新值。

根因在 `jiuwenswarm/common/config_panel/tui_models_handlers.py` 的 `config_set_handler`：
YAML setter 逐个立即落盘并记入 `yaml_updated`，随后模型段失败分支直接 `send_response` 后返回。
`_schedule_config_reload()` 定义在该分支之后，只有 `.env` 写失败分支（80bae6b1b）在同类部分失败时调用了它。

## 修复与不变量

- 将 `_schedule_config_reload()` 的定义原样移到模型段事务之前（它只在调用时读取 `yaml_updated` 与
  `_yaml_sections_updated`），在 `CONFIG_SYNC_FAILED` 分支落盘 env 后、`send_response` 前调用一次，
  做法与 `.env` 失败分支一致。
- 失败分支中 `_yaml_sections_updated` 为空，因此只有 YAML 开关确已落盘时才调度 reload；仅模型键失败时不调度。
- reload 仍为 fire-and-forget 后台任务，异常只记 warning，不阻塞事件循环与回包。
- 同一 handler 的另一条提前返回路径：`preferred_language` 校验原本位于 setter 循环中间，排在它之前的开关
  （如 `permissions_enabled`）已经写入 config.yaml，再返回 `BAD_REQUEST` 且不 reload。现把该校验提前到
  setter 循环之前，与 provider 校验一致：被拒绝的请求不写 config.yaml，也就无需 reload；错误文本与响应码不变。
- 返回给调用方的响应（`ok=False`、`code="CONFIG_SYNC_FAILED"`、错误文本）保持不变；成功路径和 `.env` 失败路径行为不变。

## 行为验证

- 新增 `tests/unit_tests/common/test_tui_config_set_partial_failure_reload.py`：
  - YAML 开关加模型键、模型段失败：响应不变，reload 调度一次；
  - 仅模型键失败：不调度 reload；
  - reload 抛异常：只记 warning，响应不变；
  - 非法 `preferred_language` 加靠前的开关：返回 `BAD_REQUEST`，不写开关、不调度 reload。
- 在 develop 原实现上（96e734d91 与 07d8338ec 结果相同），第 1、3、4 条失败（3 failed；仅模型键用例为守护用例，原实现即通过），修复后 4 个均通过；
  变更行与分支覆盖率 100%。
- 回归 `test_tui_env_atomic.py`、`test_cli_channel_handlers.py`、`test_exec_secret_resolve.py`、
  `server/test_gateway_adapter.py` 与新增用例：182 passed。
- 复现脚本 `N4-04_config-set-sync-failure-skips-reload.py`：修复前 `reloads=0` 退出 1，修复后 `reloads=1` 退出 0。

## 交接限制

同一 handler 在事件循环中同步调用 `update_config` 与 YAML setter（跨进程写锁加文件 I/O），属另一问题，本修复不涉及。
未做真实 TUI 与 AgentServer 端到端验证。
