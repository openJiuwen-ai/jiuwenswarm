---
id: F_20261208_0202_logs-by-service-and-agentcore-handlers
title: 服务日志与配置
type: F
author: hh0205
author_email: huanghao206@huawei.com
modules:
  - observability
files:
  - jiuwenswarm/app.py
  - jiuwenswarm/channels/cli/chat.py
  - jiuwenswarm/channels/desktop/desktop_app.py
  - jiuwenswarm/channels/desktop/electron/logging_dir.cjs
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/electron/target_mcp_wrapper.cjs
  - jiuwenswarm/channels/process_cli/diagnostics.py
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/frontend/src/components/LogsPanel/index.tsx
  - jiuwenswarm/common/background_logging.py
  - jiuwenswarm/common/debug_dump.py
  - jiuwenswarm/common/log_context.py
  - jiuwenswarm/common/paths.py
  - jiuwenswarm/common/process_supervision.py
  - jiuwenswarm/common/startup_diagnostics.py
  - jiuwenswarm/common/system_plugin_recovery_sidecar.py
  - jiuwenswarm/common/utils.py
  - jiuwenswarm/agents/harness/common/memory/external_memory_builder.py
  - jiuwenswarm/extensions/video_duplex/backend/video_live.py
  - jiuwenswarm/gateway/channel_manager/web/speech_handlers.py
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/resources/config.team.distributed.leader.yaml
  - jiuwenswarm/resources/config.team.distributed.teammate.yaml
  - deploy/adx/conf/gateway-config.template.yaml
  - scripts/jiuwenswarm_exe_entry.py
  - scripts/build-electron-exe.ps1
  - scripts/build-electron-exe.sh
  - tests/unit_tests/common/test_log_files.py
  - tests/unit_tests/common/test_log_levels.py
  - tests/unit_tests/common/test_log_directories.py
  - tests/unit_tests/common/test_log_request_scope.py
  - tests/electron/logging_dir.test.cjs
  - tests/unit_tests/common/test_profile_migration_aliases.py
  - tests/unit_tests/agentserver/test_worker_logging_cold_load.py
  - tests/unit_tests/channels/web/test_web_logs_panel_path.py
  - docs/zh/日志.md
  - docs/en/Logs.md
designs: []
design_note: "服务日志的目录、格式、轮转和配置方法见日志指南。"
migration_source: .agents/agent-docs/features/F_20261208_0202_logs-by-service-and-agentcore-handlers.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: ca56007b698a91e497d3215477c82af0f8a9b1f2
migration_sha256: 4ba47ee1baf520b646ad19c0960eb462938900b68ef568fbcb2b6961c44a4661
---

# 服务日志与配置

JiuwenSwarm 按服务组织日志。启动器、网关、AgentServer、Worker、渠道、Runtime 和音视频服务分别在数据目录的 `logs/` 下使用各自的子目录。`async_dump/` 保存现场快照，`link_inventory.txt` 记录兼容链接及其目标。

## 日志输出

- AgentServer 的应用日志和框架通用日志写入 `server/agent_server.log`，权限检查结果写入 `server/permissions.log`。
- Worker 的框架日志按类别写入 `worker/`，包括 `jiuwen.log`、`llm.log` 和 `session.log`。Worker 在后台线程写入日志，并保留记录产生时的会话和请求标识。
- 网关的应用日志写入 `gateway/gateway.log`。Gateway 的组件日志写入 `gateway/agent_gateway/`。
- 主要应用和框架日志采用 `时间 | 级别 | logger | 关联键 | 消息` 格式。关联键记录可用的 `session_id` 和 `request_id`。文件按 20 MiB 轮转，最多保留 20 份编号归档。

## 日志配置

数据目录的 `config/config.yaml` 通过 `logging` 配置日志级别和存放位置。`level` 设置文件的默认级别，`console_level` 设置控制台级别。支持单独调整的文件使用目录键下的文件名设置级别，例如 `worker.llm` 对应 `llm.log`。

`unified_dir` 设置日志根目录。服务目录下的 `dir` 设置该服务的日志路径。相对路径以数据目录为基准。保存配置后重启相关服务。

完整的目录树、配置示例和排查方法参见[日志](../../../docs/zh/日志.md)和 [Logging System](../../../docs/en/Logs.md)。
