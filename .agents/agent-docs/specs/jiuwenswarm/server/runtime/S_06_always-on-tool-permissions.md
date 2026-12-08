---
id: S_06_always-on-tool-permissions
title: 工具权限常驻组件规约
type: S
author: NickFuryXXX
author_email: huhuanran2@huawei.com
modules:
  - jiuwenswarm/server/runtime
  - jiuwenswarm/agents/harness/common/rails/permissions
  - E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime
files:
  - jiuwenswarm/resources/config.yaml
  - jiuwenswarm/agents/harness/common/rails/interrupt/interrupt_helpers.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - E:/project/workswarm/agent-security/agent_shield/tool_permission/runtime/engine.py
---

# 工具权限常驻组件规约

1. `permissions.enabled` 控制完整权限判定。关闭后，仅 `permissions.always_on_components` 列出的有效组件参与普通工具与 DLL 运行时权限判定。
2. 组件名为 `host_guard`、`file_guard`、`deletion_guard`、`high_risk_command`。组件仍须满足各自的启用条件。模板默认使用空列表，常驻检查默认关闭。用户已有列表由配置迁移保留。
3. 普通工具在冷启动及重载时保留常驻检查入口。DLL 运行时仅为所选组件评估原生命令，原生文件事件需要显式选中 `file_guard`。关闭完整权限时，网络判定保持关闭。
