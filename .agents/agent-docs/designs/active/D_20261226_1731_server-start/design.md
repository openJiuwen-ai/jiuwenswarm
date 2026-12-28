---
id: D-20261226-1731-server-start
type: D
title: Worker 首次就绪时通知插件
slug: server-start
status: in-development
stage: active
approved-date: 2026-12-26
author: 刘瑜
author_email: liuyu524@huawei.com
reviewers: []
created: 2026-12-26
updated: 2026-12-28
domain: core
modules: [extension-runtime, worker-dispatch]
files:
  - jiuwenswarm/server/worker/service.py
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/extensions_v2/event_types/server_start.py
tags: [worker, extensions]
scope: 每个 Worker 的首次就绪通知
related: []
---

# Worker 首次就绪时通知插件

插件希望在 Worker 启动时记录版本或准备可选缓存。此时还没有指定会话，等到 `session.start` 才通知会遗漏从未收到输入的 Worker。

## 时机与取舍

IPC 开始监听时插件还未激活。等扩展装配结束、调度器首次完成 `mark_ready()` 后，由 Worker 托管后台任务，向现有总线发送一次 `server.start`。沿用插件注册方式，不提供主动触发的 Ops。

通知不阻塞准入，插件不能假定自己先于第一条请求执行完毕。平台不为整条通知链设置超时。插件可按需限制自身初始化的耗时，避免占用其他插件的执行时间。Worker 正常退出时取消尚未完成的通知任务。

## 验收

核对无订阅、真实订阅、慢处理和处理失败时的准入行为。预热重试期间不提前发送，重复就绪、Front 重连及热加载不补发，重启 Worker 后重新通知。验证无会话上下文时仍能查询宿主版本。

[实施与验证记录](../../../feature-impl/F_20261226_1731_server-start.md)
