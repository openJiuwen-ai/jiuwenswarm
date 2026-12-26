---
id: B_20261207_1500_updater-config-single-source
title: 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂）
type: B
author: zhuxiangju
author_email: zhuxiangjv@gmail.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/resources
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/common/utils.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/updater.py
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/channels/web/frontend/src/components/UpdatePanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - docs/zh/windows自动更新设计.md
  - docs/en/WindowsAutoUpdateDesign.md
designs: []
design_note: 常规缺陷修复，沿用个人版 Gateway 配置独立文件（config/config-gateway.yaml）的既有契约，无独立 D 文档。
---

# 自动更新源配置与恢复默认更新源失效（双份 config.yaml 割裂）修复记录

## 现象与影响

对应问题：[GitHub #14487](https://github.com/openJiuwen-ai/jiuwenswarm/issues/14487) / [GitCode #7824](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7824)。

- 用户按既有习惯或文档指引修改 `<数据目录>/config/config.yaml` 中的 `updater`（如 `repo_owner` / `repo_name`）后，应用更新页面显示的更新源与实际检查地址仍指向默认官方仓。
- 在应用更新页点击「恢复默认更新源」后，仅写回 Gateway 专属配置，`config/config.yaml` 中残留的 `updater` 段未清理且与页面状态割裂；同时用户在应用运行期间修改 `config-gateway.yaml` 后点击「检查更新」，前端展示的更新源配置不会随之刷新。

## 关联设计与当前契约

- 个人版 Gateway 配置已在既有改造（`!10760` 与 `!10876`）中与 AgentServer 的 `config/config.yaml` 解耦，落位于同目录下的 `config/config-gateway.yaml`（可由 `JIUWENSWARM_GATEWAY_CONFIG_DIR` 覆盖），由 `agent_gateway` 进程读取与写回。
- `updater.*` RPC（`get_status` / `check` / `download` / `upgrade` / `get_conf` / `set_conf` / `reset_source`）全部归属 Gateway 进程执行，因此 `config/config-gateway.yaml` 应为 `updater` 配置的唯一事实来源。

## 根因与修复决策

### 根因
1. `jiuwenswarm/resources/config.yaml` 在 Gateway 配置拆分后仍保留完整的 `updater:` 段，且 `docs/zh/windows自动更新设计.md`、`docs/en/WindowsAutoUpdateDesign.md` 仍指引用户编辑 `config.yaml`。
2. `ensure_gateway_config()` 仅在 `config-gateway.yaml` 不存在时一次性从 `config/config.yaml` 投影配置；当 `config-gateway.yaml` 已存在时，旧文件 `config/config.yaml` 中的 `updater` 修改被完全忽略，且残留的重复配置段长期并存。
3. `jiuwenswarm/common/config.py` 中的 `update_updater_in_config()` 与 `jiuwenswarm/common/updater.py` 仍固定读写 `config/config.yaml`。
4. 前端 `UpdatePanel` 未提示生效配置文件为 `config/config-gateway.yaml`，且 `handleCheck()` 未同步调用 `refreshConfig()`。

### 修复决策与备选取舍
- **采用方案**：收敛 `updater` 到单一事实来源 `config/config-gateway.yaml`：
  - 从 `jiuwenswarm/resources/config.yaml` 退场 `updater:` 映射段，改为注释指向 `config/config-gateway.yaml`（同时修正 `telemetry` 注释中的旧路径 `infra/config/config.yaml`），并在 `tests/unit_tests/test_config_template_key_coverage.py` 的 `_ACCEPTED_SUBTREES` 登记原因。
  - 在 `jiuwenswarm/common/utils.py` 增加 `_migrate_legacy_updater_config()`，接入 `ensure_gateway_config()` 与 `_install_gateway_config()`：当 `config/config.yaml` 存在残留 `updater` 段时，按「桌面端发布源关联组（`desktop_release_api_type`/`repo_owner`/`repo_name`/`release_api_url`）整体优先 + 其余独立键逐键合并」策略将未冲突的 legacy 自定义项迁移至 `config-gateway.yaml`（冲突键保留 Gateway 侧值并告警），同事务落盘 `updater._legacy_migrated: true` 迁移完成标记并在删旧段前从磁盘读回校验可恢复性；清理阶段持 `config.yaml` 写锁重读并与迁移快照对比，若迁移窗口期内经 legacy 路径写入新值则先同步进 `config-gateway.yaml` 并校验，再移除旧 `updater` 段，确保即便清理失败后用户执行「恢复默认更新源」重启也不会被残留旧值撤销。
  - 更新 `jiuwenswarm/common/config.py`（`get_updater_config_raw` / `update_updater_in_config`）与 `jiuwenswarm/common/updater.py` 优先读写 `config/config-gateway.yaml`（不存在时回退 `config/config.yaml`，并保持单测 monkeypatch `updater.get_config_raw` 兼容）。
  - 在前端 `UpdatePanel` 增加双语配置路径提示（`config/config-gateway.yaml`），并在手动点击「检查更新」时同步调用 `refreshConfig()` 刷新展示。
  - 同步更新中英文自动更新设计文档。
- **拒绝备选**：每次启动强制用 `config/config.yaml` 覆盖 `config-gateway.yaml`——会导致用户在界面点击「恢复默认更新源」或通过 `updater.set_conf` 保存到 `config-gateway.yaml` 的修改在下次重启时被旧 `config/config.yaml` 回滚。

## 回归证据与适用范围

- 候选分支：`fix/updater-config-source`（基于 `upstream/develop` `e1a624bb2`）
- 环境：Windows 11，Python 3.12.10（`.venv`），Node.js
- 后端定向测试（因非开发者模式缺少 Windows 符号链接权限，执行时设置 `JIUWENSWARM_DATA_LAYOUT=legacy`）：
  - `tests/unit_tests/test_personal_deploy_init.py`（含新增 13 个用例：legacy 自定义 `updater` 迁移、恢复默认后重启不回滚、保护已有自定义网关配置、纯默认值清理不重写网关配置、只读旧配置降级不阻断启动、畸形旧 YAML 降级不阻断初始化、模板同步串联启动顺序、Gateway 独立键覆盖时保留 legacy 更新源、Gateway 发布源组优先且合并独立 legacy 键、legacy 清理失败后 `reset_source` 重启不撤销（存量更新与首次投影双路径）、迁移窗口期 legacy 并发写入对账、Gateway 写回校验失败保留 legacy 段）
  - `tests/unit_tests/test_config_template_key_coverage.py`
  - `tests/unit_tests/test_config_open_ended_maps.py`
  - `tests/unit_tests/test_updater_install_mode.py`（含新增 `config-gateway.yaml` 优先读写、缺段回退 `config.yaml` 与隔离同目录 `.multimodal-transaction.json` 回归用例）
  - `tests/unit_tests/common/test_updater_release_metadata.py`（上述 5 个测试文件共 141 项全绿）
  - `tests/unit_tests/test_builtin_extension_dirs.py`
  - `tests/unit_tests/test_process_supervision.py`
- 前端定向测试：
  - `npm run test:update-panel`（10/10 通过，覆盖中英文配置路径提示、点击检查更新刷新配置、恢复默认更新源，以及 `check` 与 `get_conf` 失败互不覆盖错误态）
  - `npm run test:i18n-locales`（7/7 通过）
- 未验证范围：未在打包后的 Electron `.exe`/`.dmg` 安装包中做端到端真实升级回归。

## 防错模式与资料同步

- Gateway 专属配置段（如 `updater`）在从共享 `config/config.yaml` 拆分到 `config/config-gateway.yaml` 后，不得在 AgentServer 模板 `jiuwenswarm/resources/config.yaml` 中保留同名活跃配置块，否则会形成双源漂移；存量文件需采用「一次性迁移自定义项 + 从旧文件移除」策略。
- 已同步：`docs/zh/windows自动更新设计.md`、`docs/en/WindowsAutoUpdateDesign.md`、`jiuwenswarm/resources/config.yaml` 注释与前后端双语文案。

## 遗留与后续

无。
