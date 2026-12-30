---
id: B_20261228_1730_jiuwenbox-gateway-idle-evict
title: AgentServer 网关 idle 驱逐误删仍在使用的 jiuwenbox 共享沙箱
type: B
author: hanjiahui
author_email: hanjiahui5@huawei.com
modules:
  - agent-server
  - sandbox-service
  - agent-core/sandbox
files:
  - jiuwenswarm/common/config.py
designs: []
design_note: 无独立设计文档。根因与主修复在 agent-core 沙箱网关；本仓只同步 idle_ttl_seconds 注释，使其与 Box reaper 回收语义一致。主修复记录见 agent-core B_20261228_1730_jiuwenbox-gateway-idle-evict。
---

# AgentServer 网关 idle 驱逐误删仍在使用的 jiuwenbox 共享沙箱

关联 issue：GitCode openJiuwen/jiuwenswarm#8740。主修复在 agent-core：`B_20261228_1730_jiuwenbox-gateway-idle-evict`。

## 现象与影响

企业版 soak 中，同一 profile 共享沙箱仍在使用时被 AgentServer 删除，随后出现 HTTP 409 `deleting`。Box reaper 不是这两次失败沙箱的删除方。

## 关联设计与当前契约

无独立 D。`sandbox.idle_ttl_seconds` 继续传给 launcher，供 jiuwenbox provider `PUT /api/v1/timeout` 使用；空闲回收由 Box reaper 执行。

## 根因与修复决策

根因是 agent-core `SandboxGateway._evict_idle` 按进程内 `last_used_ts` 删除 jiuwenbox 沙箱。本仓配置注释原先写“默认 None = 不进行 idle 驱逐”，容易被理解成网关负责回收。本次只改注释，不改配置默认值、不改 `sysop_builder` 传参、不改 Box reaper。

## 回归证据与适用范围

本仓改动仅为注释。Box reaper 行为未改。在 Windows 上执行 `tests/unit_tests/test_jiuwenbox_idle_reaper.py` 时，该文件按既有条件整文件跳过：`jiuwenbox server runs on Linux`。企业版 soak 复测待做。

## 防错模式与资料同步

企业版 `idle_ttl_seconds` 表示 Box idle timeout，不表示 AgentServer 网关会删除 jiuwenbox 沙箱。

## 遗留与后续

- 需要包含 agent-core 网关修复的版本一起发布。
- 企业版 soak 复测待做。
