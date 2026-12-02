---
id: B_20261202_1418_cron-local-tool-calls
title: 恢复 LOCAL 定时任务会话的工具调用
type: B
author: XinchenZzz
modules:
  - jiuwenswarm/agents/harness/common/rails
files:
  - jiuwenswarm/agents/harness/common/rails/cron_storage_rail.py
  - tests/unit_tests/agentserver/test_cron_storage_rail.py
designs: []
design_note: 恢复 LOCAL 会话已有的工具调用语义，延续原有沙箱保护。
author_email: 279219073@qq.com
---

# 恢复 LOCAL 定时任务会话的工具调用

[#7312](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7312) 引入 `CronStorageRail` 保护 Gateway 定时任务目录。该检查也拦截了没有沙箱的 LOCAL 定时任务会话，使 `bash`、`write_file`、`edit_file` 等工具在执行前就被拒绝，导致 [#7608](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7608)。

当会话的 SysOperation 卡片明确为 `OperationMode.LOCAL` 时，Rail 直接返回，定时任务沿用普通 LOCAL 会话的工具执行规则和本机权限。沙箱模式继续要求受保护的 JiuwenBox 只读挂载，并拦截绕过会话 SysOperation 的外部写工具。卡片缺失时，对命中拦截清单的工具继续保守拒绝。此修复只涉及 Swarm 的 Rail 与测试。

`develop` 和 `releases/0.2.10` 分别使用各自锁定的 Gateway、Core 和 E2A 源码运行 `test_cron_storage_rail.py`，各 15 项通过。本机在 `develop` 上通过 RPC 验证了无交互审批的 Shell 执行、文件卡片事件、代码 Diff 数据和 60 秒超时中断。页面渲染、点击下载和原 Web 用例的 10 分钟等待仍未验证。

## Restore tool calls in LOCAL scheduled-task sessions

[#7312](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7312) added `CronStorageRail` to protect the Gateway cron directory. The check also rejected tools such as `bash`, `write_file`, and `edit_file` before execution in LOCAL scheduled-task sessions, causing [#7608](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7608).

When the session's SysOperation card explicitly declares `OperationMode.LOCAL`, the rail returns and the session follows the normal LOCAL tool execution rules and host permissions. Sandbox mode still requires the protected read-only JiuwenBox mount and blocks external write tools that bypass the session's SysOperation. A missing card still causes tools on the restricted list to be rejected. The fix changes the Swarm rail and its tests.

All 15 tests in `test_cron_storage_rail.py` passed on each branch with its pinned Gateway, Core, and E2A sources. Local RPC checks on `develop` covered shell execution without an interactive approval request, the file-card event, code diff data, and interruption at 60 seconds. Page rendering, clicking the download link, and the original Web case's 10-minute wait remain unverified.
