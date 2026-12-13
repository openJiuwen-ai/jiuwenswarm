---
id: B_20261213_1642_login-model-context-window-gateway-sync
title: 免费模型自定义上下文窗口保存不生效：设置写进 AgentServer 配置，Gateway 读的是另一份
type: B
author: xiaozou-second
author_email: 299442423+xiaozou-second@users.noreply.github.com
designs: []
design_note: 小范围实现修复，无独立 D；依据 server/jiuwenmate/docs/specs/S_03（模型保存与刷新）与 S_04（登录模型选择名）的现有契约，登录模型窗口的读写分工本身未单独设计。
modules:
  - model-management
files:
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/utils.py
  - tests/unit_tests/common/test_login_model_settings_sync.py
---

# 免费模型自定义上下文窗口保存不生效

Issue: 未建单（现象由本地 0.2.10 安装版真机定位，修复按 develop 代码落地）

## 现象

设置 → 模型 → 免费模型卡片 → 编辑，把 `DeepSeek-V4.1-Flash-1017` 的上下文改成 1M 保存后：

1. 保存成功、`<data>/config/config.yaml` 的 `models.login_model_settings` 已写入 1048576；
2. 弹窗回显仍是 256K，`models.list` 里所有免费模型与自配模型的 `context_window_tokens` 都是 262144；
3. 对话里上下文上限恒为 262144（`context_usage.jsonl` 的 `limit_tokens`），重启/换会话都不变。

同机只读复核：把同一段 `models.login_model_settings` 手写进 Gateway 自己读的配置文件后立即生效（DeepSeek 上限变 1048576），证明保存链路本身没问题，是读写落到了不同文件。

## 根因

登录模型的上下文窗口是“写在一处、读在另一处”：

- 写：免费模型弹窗走 `config.save_all`（`config_set_handlers.py` 的 `login_model_settings` 分支）→ `update_login_model_settings_in_config()`，只写 AgentServer 的 `<data>/config/config.yaml`。
- 读：`agent_gateway.auth.model_catalog.login_model_settings()` 给 `build_model_entry()` / 列表接口提供窗口，它读的是 Gateway 自己的配置文件。0.2.10 安装包内 `agent_gateway` 的 `get_config_file()` 优先返回 `<data>/infra/config/config.yaml`（该文件存在但 `models` 段为空）；develop 已改为 `<data>/config/config-gateway.yaml`，其模板同样没有 `models` 段。
- 桥接缺失：`_GATEWAY_OWNED_CONFIG_PATHS` 已把 `("models","login_model_settings")` 标为 Gateway 自有键，但 `_install_gateway_config()` 只在 Gateway 配置**首次生成/overwrite** 时从母仓配置拷贝；之后每次 `ensure_gateway_config()` 只做模板合并（`migrate_config_from_template`），保存后的新值永远进不去。

结果：模型条目没有 `model_config_obj.context_window`，`models.list` 回落 `DEFAULT_CONTEXT_WINDOW_TOKENS`，`interface_deep._build_deep_agent_context_engine_config()` 也只能给 `model_context_window_tokens[model] = DEFAULT_CONTEXT_WINDOW_TOKENS`（256K），core 侧据此得到 262144。

单测盲区：`tests/unit_tests/common/test_auth_model_catalog.py` 用 `monkeypatch.setattr(model_catalog, "login_model_settings", ...)` 直接改写了设置来源，配置源分叉未被覆盖。

## 修复

1. `update_login_model_settings_in_config()` 写完 AgentServer 配置后调用新增的 `sync_login_model_settings_to_gateway_config()`：把规范化后的 `models.login_model_settings` 用 ruamel 往返写进 Gateway 配置，保留注释与其他段；Gateway 配置不存在时不创建（避免只写一个 `models` 段把 channels 等设置挤掉），仅跳过并保持单侧写入。
2. 新增 `login_model_settings_snapshot()` 统一规范化（只保留 name 非空、`context_window` 为正整数的项；`"1M"` 这类可解析值归一为整数；`0`、布尔、非映射项丢弃），读写两侧共用同一规则。
3. `_merge_existing_gateway_config()` 增加 legacy 配置入参：`_install_gateway_config()` 与 `ensure_gateway_config()` 在网关配置已存在时也调用 `_copy_gateway_owned_config()` 重新抄一遍 Gateway 自有键，使升级/旧安装在下一次启动自愈；失败只记 warning，不影响启动。
4. `sync_login_model_settings_to_gateway_config()` 以 `config_write_lock` + 往返读写实现幂等：值未变化时不写文件。

## 验证

- 新增 `tests/unit_tests/common/test_login_model_settings_sync.py`（14 项）：保存后镜像写入、注释与其他段保留、清空后删除该段、值未变不重写、网关配置缺失不创建、`login_model_settings_snapshot` 的非法值过滤、`_merge_existing_gateway_config` 补齐自有键且不覆盖用户值；坏 YAML 降级为 warning（校验错误路径的局部导入）、空网关配置仍能写入、第二次合并不重写文件，以及 `ensure_gateway_config()` 真实路径链路补齐自有键。
- 回归：`tests/unit_tests/common/test_auth_model_catalog.py`、`test_login_model_name.py`、新增文件共 56 项通过；`tests/unit_tests/server/jiuwenmate`、`test_config_adapter_permission_reload.py`、`test_personal_deploy_init.py` 合计 2104 passed（5 项 Windows 平台既有失败：0600 文件模式与本地 CLI provider，与改动无关，已在基线 stash 复现）。
- 真机（0.2.10 安装版）用同一段配置手工写进 `infra/config/config.yaml` 后，DeepSeek 上限立即为 1048576；该手写绕过不随本修复发布，升级后由代码链路自动同步。

## 遗留

- 0.2.10 安装包内 `agent_gateway` 仍优先读 `infra/config/config.yaml`，本仓修复只覆盖 develop 的 `config/config-gateway.yaml` 形态；旧安装升级到含本修复的版本后由 `ensure_gateway_config()` 自动补齐。
- 更彻底的做法是把 `login_model_settings()` 的读取源统一到母仓配置（或让 `build_login_model_entry` 显式接收快照），属跨仓改动，需在 agent-gateway 侧另开变更。
- 保存回执当前仍以“写入成功”为准，不校验生效值；若后续要求“保存即生效”的强反馈，可回读 `models.list` 比对并在不一致时提示。
