---
id: B_20261203_2356_auto-harness-token-file-mode
title: TUI 保存的 GitCode Access Token 以 0644 明文写入 auto-harness/config.yaml
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
designs: []
design_note: 对齐同模块 .env 既有 0600 权限收紧做法的小范围修复，无独立设计文档。
modules:
  - jiuwenswarm
  - jiuwenswarm/common/config_panel
  - tests/unit_tests/common
files:
  - jiuwenswarm/common/config_panel/tui_models_handlers.py
  - tests/unit_tests/common/test_tui_auto_harness_config_permissions.py
---

# TUI 保存的 GitCode Access Token 以 0644 明文写入 auto-harness/config.yaml

## 现象与根因

TUI `config.set` 设置 `auto_harness_gitcode_access_token` 后，token 以明文写入
`<数据根>/auto-harness/config.yaml`。在 POSIX 常见 umask 022 下文件权限为 0644，同机其他用户可读。
设置 Git 用户名、邮箱或自动补全 `ci_gate` 时也会重写整个文件，已有 token 随之保留在 0644 文件中。

根因在 `jiuwenswarm/common/config_panel/tui_models_handlers.py` 的 `_save_auto_harness_config`：
直接调用 `Path.write_text`，新文件权限取决于 umask，已存在的文件不改权限。同一模块的
`persist_env_updates` 已在写 `.env` 前收紧为 0600（b9a864237、80bae6b1b），auto-harness 配置文件没有同步这一处理。

## 修复与不变量

- `_save_auto_harness_config` 在写入前执行 `touch(mode=0o600, exist_ok=True)`，再
  `chmod(S_IMODE(st_mode) & 0o700)`：新文件以 0600 创建；已有文件只去掉 group/other 位，
  保留用户设定的 owner 位（0644 → 0600，0444 → 0400），与 `.env` 先收紧后写入的顺序一致。
- 不使用无条件 `chmod(0o600)`：否则用户刻意设为只读（0444）的文件会被改成可写，
  写入从 develop 上的 `PermissionError` 变为成功；现在只读文件保持只读，写入照旧失败、内容不变。
- 保留原有 `write_text` 写入方式与 YAML 序列化参数，不引入额外 fsync，不增加事件循环上的阻塞 I/O。
- 不新增平台分支；Windows 上 `chmod(mode & 0o700)` 只影响只读位：可写文件仍可写，只读文件仍只读，与 develop 一致。
- 不变量：写入后 auto-harness 配置文件在 POSIX 上不含 group/other 权限位；owner 位不被放宽；写入失败时异常照常上抛。

未改动 config.set 契约、错误码、YAML 字段和其他配置文件的写入方式。

## 行为验证

- 新增 `tests/unit_tests/common/test_tui_auto_harness_config_permissions.py`（Windows 跳过）：
  - umask 022 下新建文件为 0600，内容正确；
  - 预置 0644 旧文件，保存 token 后收紧为 0600，原有字段保留；
  - 写入失败时异常上抛，且权限已在写入前收紧；
  - 预置 0444 只读文件，保存 token 抛 `PermissionError`，权限变为 0400，内容未被写入（root 下跳过）。
- 在 96e734d91 原实现上 4 个用例均失败；在首版修复（无条件 `chmod(0o600)`）上只读用例失败（DID NOT RAISE）；
  当前修复 4 个均通过；变更行与分支覆盖率 100%。
- 回归 `test_tui_env_atomic.py`、`test_cli_channel_handlers.py`、`test_exec_secret_resolve.py`、
  `server/test_gateway_adapter.py` 与新增用例：182 passed。
- 复现脚本 `N4-03_auto-harness-token-world-readable.py`：修复前 `mode=0o644` 退出 1，修复后 `mode=0o600` 退出 0。

## 交接限制

openjiuwen `_bootstrap_config_file` 首次生成的模板仍按 umask 创建，但模板不含 token；
本仓第一次写入 token 时即收紧权限，覆盖该场景。未做真实 TUI 端到端验证。
