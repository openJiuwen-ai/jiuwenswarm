---
id: B_20261201_1127_subagent-dispatch-registration-order
title: 恢复晚注册浏览器的同步派发
type: B
author: ShowHsiang
author_email: xiangxiaoneng@h-partners.com
modules:
  - jiuwenswarm/agents/harness/common/rails
files:
  - jiuwenswarm/agents/harness/common/rails/browser_task_prompt_rail.py
  - tests/unit_tests/agentserver/test_symphony_expert_task_dispatch.py
designs: []
design_note: 恢复已约定的同步子代理与专家计划共用 task_tool 的行为，不增加工具或模型协议。
---

# 恢复晚注册浏览器的同步派发

11 月 30 日的 Windows 0.2.10 验收中，两次成功的计划节点实际创建的都是通用子代理，不是浏览器子代理。通用子代理可以操作网页，所以页面结果不能证明走过内置浏览器或 Jev。参见 [浏览器不可用](https://github.com/openJiuwen-ai/jiuwenswarm/issues/13598) 和[缺少浏览器日志](https://github.com/openJiuwen-ai/jiuwenswarm/issues/13601)。

SDK 在第一个子代理绑定时初始化派发工具，后续绑定只刷新已存在的工具。通用子代理先到，浏览器后到时，普通同步入口没有创建；Symphony 已开启时，同名工具因此一直只接受计划 ID 和节点 ID。反过来，只有浏览器先到时，也可能遗漏通用子代理的异步入口。

应用的派发 Rail 在绑定变化时只补缺少的工具，沿用 SDK 的路由白名单；成员名单改变但派发方式不变时保留原工具实例。最后一个同步子代理卸载后，不再发布普通同步入口；仍可用的专家计划和运行中任务的工具保留。不重启浏览器，也不改浏览器、Jev 或 SDK 配置。

Windows、Python 3.11、官方锁定 SDK `0d954133`：三个回归用例在修复前失败。用脚本模型走实际注册、派发和卸载入口，检查模型收到的参数、浏览器子会话的结构化回执，以及同一父会话内独立成功的专家计划节点。此测试不连接真实浏览器或 Jev，打包版仍需复测。
