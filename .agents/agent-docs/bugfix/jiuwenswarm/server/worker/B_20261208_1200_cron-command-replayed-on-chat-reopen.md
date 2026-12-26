---
id: B_20261208_1200_cron-command-replayed-on-chat-reopen
title: 重开聊天使已撤销的定时提醒重新出现
type: B
modules:
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/server/worker/gateway_bridge.py
  - tests/unit_tests/agentserver/test_inflight_stream_recovery.py
designs: []
design_note: 修复会话恢复时重复投递定时命令的实际故障。
author: Song Haoran

---

# 重开聊天使已撤销的定时提醒重新出现

## 现象与根因

在真实 WorkSwarm 中创建两条停用提醒，将它们删除，再从新浏览器打开原会话。仅打开聊天，网关就再次收到历史创建命令。定时任务存储中出现了两个原 ID，撤销清单中没有新增操作记录。

Worker 把服务端推送加入可回放的事件队列。定时工具使用推送给网关下达命令。页面恢复历史时，再投递一份创建命令就会产生实际写入。

## 修复与验证

Worker 对定时命令采用实时投递，等待 Front 的转发回执，网关执行结果仍由原有的定时命令回执返回。会话重连可以回放聊天中的工具结果。标准 `cron` 命令和旧格式 `cron.response` 均适用。

两个格式的回归测试在修复前均能重现重复投递。修复后，创建和删除各实时投递一次。两次从头回放都只得到聊天结果。断线时发送定时命令会报告投递失败。

在真实 WorkSwarm 网页中，通过 `cron_create_job` 创建提醒 A，通过 `cron(add)` 创建提醒 B，二者均停用。模型申请撤销 B，经网页确认后刷新页面，再从新的浏览器上下文打开原会话，两次均只查到 A。随后从人工看板撤销 A，再次分别刷新和重开，两次均查不到 A、B。最后从游标 0 请求会话恢复，结果一致。

四次检查都核对了网关列表、磁盘存储中的原任务 ID、撤销操作编号及网关的定时命令日志。页面恢复期间新增定时命令数为 0。相关 92 项自动化测试通过。
