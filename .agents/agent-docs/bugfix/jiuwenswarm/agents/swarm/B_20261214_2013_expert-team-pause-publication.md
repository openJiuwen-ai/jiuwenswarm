---
id: B_20261214_2013_expert-team-pause-publication
title: 专家团暂停时进度回复误作最终交付
type: B
author: weichenhao
author_email: weichenhao3@huawei.com
modules:
  - jiuwenswarm/agents/swarm
  - jiuwenswarm/server/runtime
files:
  - jiuwenswarm/agents/swarm/group_chat.py
  - jiuwenswarm/server/runtime/group_execution.py
  - tests/unit_tests/server/test_group_task_continuation.py
designs: [D-20261208-0953-swarmchat-subtask-control]
---

# 专家团暂停时进度回复误作最终交付

## 现象与影响

2026-12-14 16:59:20 用户在恢复过的专家团任务上再次暂停。16:59:22 服务端将负责人等待汇编的回复
当成最终结果并发到群里。六项中五项完成，汇编仍为 paused，整卡却已 completed，无法恢复。
原始任务看板中，汇编最后更新于 16:35:39，早于恢复后本轮的启动时间 16:35:59。

## 根因与修复

每次启动都重新计算未完成任务的时间边界，漏掉了暂停前领取且恢复后尚未更新的子任务。
流结束时采用负责人文本的兜底路径可以直接设置结果，原有暂停检查仅在没有结果时生效。
清理期间也可能发生暂停，导致旧结果被缓存或在发布时覆盖暂停状态。

沿用整卡控制协议。首次启动时间随本次运行记录持久化，恢复沿用原时间，独立续作使用自己的记录。
相同 run_id 重放时不能绕过暂停。流结束和提交均核对暂停状态及 control_epoch，暂存与发消息在
群锁内分别校验版本。暂停抢先时清除尚未发布的暂存内容，恢复时忽略旧版本的结果缓存。
同一版本内断线重试仍可复用结果。其他队列项的指令更新不持有当前任务的发布锁。

## 验证与边界

基于 3e4d03e3fd 工作区，Python 3.11.14，本地 agent-core 0824c8519。修复前，负责人文本与显式提交
两例均将暂停卡变成 completed。修复后，通过真实建卡、控制、存储、交付逻辑配合模拟团队流和群消息出口，
验证连续两轮暂停与恢复、看板暂不可用、重复调用、暂停前附件保留、发布前及暂存后暂停。
恢复始终使用原团队会话，未完成时拒绝交付，最终只发出一条结果。队列取消测试的存储替身补齐 read，
覆盖旧后台任务退出时读取控制版本的路径。

群聊后端相关测试 417 项通过，其中 macOS 进程身份测试因沙箱限制单独运行。前端 test:group-chat
46 项通过。未用真实模型在浏览器重跑专家团任务。已发布的历史群消息和已完成卡片保持原样，
旧进程退出后可通过 run_team 的 continue 复用原团队会话发起续作。

2026-12-15 复查补充。暂停被拒绝时，旧执行器已失去交付权限，卡片转为 interrupted 并保留已完成的子任务，
等待用户决定是否重试。test_group_task_continuation.py 覆盖暂停返回失败或抛错后手动重试、
恢复时等待旧执行器退出，以及完成、取消、移除成员和删除群聊时释放执行器引用。
