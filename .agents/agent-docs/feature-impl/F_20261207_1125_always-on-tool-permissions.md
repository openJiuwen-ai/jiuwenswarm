---
id: F_20261207_1125_always-on-tool-permissions
title: 接入工具权限常驻组件
type: F
author: NickFuryXXX
author_email: huhuanran2@huawei.com
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/agents/harness/common/rails/permissions
  - E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime
files:
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/agents/harness/common/rails/permissions/permission_compose.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/agentserver/test_dll_guard_runtime.py
  - E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime/engine.py
designs: []
design_note: 沿用 OfficeAce 的常驻组件配置，并将相同组件选择语义接入本地 DLL 运行时。
path_time: '11:25'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261207_1125_always-on-tool-permissions.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: always-on-tool-permissions
path_date: '2026-12-07'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261207_1125_always-on-tool-permissions.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: e0a729309e39e32b118c204260d788ba68367a36
  migration_sha256: 85ee2f05495bcbc5d8fcd056bdaf2e7e75e9003a46505df4d065afc9caec3f47
- migration_source: .agents/agent-docs/features/F_20261207_1125_always-on-tool-permissions.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: e0a729309e39e32b118c204260d788ba68367a36
  migration_sha256: 85ee2f05495bcbc5d8fcd056bdaf2e7e75e9003a46505df4d065afc9caec3f47
migration_source: .agents/agent-docs/features/F_20261207_1125_always-on-tool-permissions.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: e0a729309e39e32b118c204260d788ba68367a36
migration_sha256: 85ee2f05495bcbc5d8fcd056bdaf2e7e75e9003a46505df4d065afc9caec3f47
---

# 接入工具权限常驻组件

关联规约为 `S_06_always-on-tool-permissions`。初次接入时模板默认保留 HostGuard，随后将模板默认改为空列表，由用户显式启用。普通工具的装配和重载入口根据完整权限与常驻组件共同决定是否保留权限检查。DLL 复用普通引擎的组件选择，并单独处理选择 FileGuard 时的原生文件检查。

2026-12-07 在 Windows 验证。Swarm 定向测试 166 项通过、2 项跳过，Security 定向测试 60 项通过。真实 DLL 测试确认常驻 HostGuard 拦截匹配规则的进程操作，普通命令成功，空列表时交回系统。配置迁移回放确认缺失键得到模板默认，用户显式空列表保留。
