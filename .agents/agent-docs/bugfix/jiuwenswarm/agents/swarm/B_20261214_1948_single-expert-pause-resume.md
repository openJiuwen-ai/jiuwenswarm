---
id: B_20261214_1948_single-expert-pause-resume
title: 单专家暂停后旧回合将群聊任务卡改为中断
type: B
author: weichenhao
author_email: weichenhao3@huawei.com
modules:
  - jiuwenswarm/agents/swarm
  - jiuwenswarm/server/runtime
files:
  - jiuwenswarm/agents/swarm/group_task_control.py
  - jiuwenswarm/agents/swarm/group_execution.py
  - jiuwenswarm/server/runtime/group_execution.py
  - tests/unit_tests/server/test_group_task_control.py
designs: [D-20261208-0953-swarmchat-subtask-control]
---

# 单专家暂停后旧回合将群聊任务卡改为中断

## 现象与根因

2026-12-14 17:05:48，群聊单专家卡片的 stop 请求成功返回 paused。随后成员回合因暂停退出，
同一卡片的两次 resume 均返回 CONFLICT，提示当前状态为 interrupted。重试可重新执行。

成员暂停请求发送成功时，回合清理可能尚未完成。任务卡仍占用成员槽位，after_invoke 将未交付的任务
判为 interrupted。即使跳过这一步，成员执行状态事件也可能把卡片改成 cancelled。

## 修复与边界

沿用已有整卡控制协议和 paused 状态。通知成员之前更新任务卡，控制失败时按状态和控制版本回滚。
恢复沿用 reopen 递增 control_epoch，旧调用的收尾不能中断恢复后的执行。真正未提交结果仍判中断。

成员执行事件没有回合 ID。监控接收时间早于本次恢复或重试的事件不再影响新回合，暂停期间的取消也不改卡片。
恢复后即使没有 starting 或 running，仍处理真实取消。缺少时间、时间相同或旧事件直到恢复后才被监控收到时，
无法精确区分回合，按当前事件处理。发布前校验调用回合，暂停中的卡片拒绝交付。
旧运行时缺少暂停或恢复能力时，在写入卡片前返回 UNSUPPORTED_RUNTIME。

## 回归证据

基于 d6bfaa97aa 工作区和本机 agent-core 0824c8519，在 Python 3.11 下运行 pytest。
修复前，暂停调用内、暂停响应后、快速恢复后三种收尾顺序均错误中断。修复后，
test_group_task_control.py 通过真实建卡工具、GroupService.update、回合回调和成员事件投影验证
上述顺序、请求失败回滚、恢复交付、正常取消及真中断。成员运行时和消息发送使用测试替身。

扩展回归中，专家团队列取消的五例与自动回复开关的一例在替换回原实现后仍失败。

2026-12-14 在本地浏览器使用系统架构工程师和 DeepSeek-V4.1-Flash-1017 实测。
19:53:22 暂停，刷新后原卡片仍显示已暂停。19:54:03 恢复，19:54:59 同一执行完成。
暂停前生成的 checkpoint.md 校验值未变，恢复后生成的 design.md 沿用了相同项目代号和业务约束。
两份附件均可在群消息中预览，全程未重试。

当时仓库锁定的 agent-core 808b3431f 缺少成员暂停和恢复接口，
部署需使用具备这两个接口的运行时。

2026-12-15 复查时，PR 基线锁定的 agent-core 6b29a03ff3 也缺少成员暂停和恢复事件。
运行时仅过滤已定义的内部事件。test_monitor_handler.py 验证监控接收时间透传，
test_group_task_control.py 覆盖恢复后首条事件为取消、无时间的取消、跨回合交付和暂停时清除暂存结果。
