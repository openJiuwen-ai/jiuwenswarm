---
id: B_20261229_1130_prewarm-drain-timeout
title: 限制前台请求等待已取消预热任务清理的时间
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules: [agent-server]
files:
  - jiuwenswarm/server/runtime/agent_warm_pool.py
  - tests/unit_tests/agentserver/test_agent_warm_pool.py
designs: []
design_note: 本次局部修复沿用 AgentWarmPool 的会话接管和取消语义，无独立设计。
---

# 前台请求等待预热清理超时

## 现象与证据

关联 #8975、#8976、#8978、#8979。重启后首条消息可能停在启动阶段，随后暂停找不到任务，重启后也可能没有可恢复消息。旧版 Worker 实测中，单 Agent 和团队均能在 `pending=9 cancelled=1` 后返回 `chat.final`。取消计数和缺少预热成功日志都不足以证明现场卡在清理阶段。

## 根因与取舍

`begin_foreground()` 原先等待全部已取消任务退出。只要一个清理操作一直不返回，前台就无法继续。现对这批任务合计等待最多 5 秒，超时记录告警，保留后台清理，不重复取消。完成回调移除跟踪并取回异常，避免前台离开后遗漏清理失败。

5 秒是前台等待预算。预热通常没有会话处理器，不能按 `close_session()` 的默认超时推算清理耗时。延长预算仍不能保证共享注册表已完成更新。超时后允许清理与新构建重叠，清理必须只释放自身会话拥有的资源。已由用户接管的构建仍需等到完成。

## 验证与边界

Windows、Python 3.11，运行 `tests/unit_tests/agentserver/test_agent_warm_pool.py`。用事件控制清理进度，验证限时内正常等待、前台取消、超时告警、延迟清理失败只记录一次，以及超时后仍等待已接管的构建。25 项通过。

本次未改变池关闭时的等待策略，也未解决底层清理本身可能卡住的问题。四个现场问题仍需用原 Windows 安装包和故障时的协程栈核实。
