---
id: B_20261217_1611_design-media-worker-timeouts
title: 修复 Design 长程任务 Agent 遗漏超时覆写
type: B
author: Huang, Zeyu
author_email: fhfuih@outlook.com
modules:
  - jiuwenswarm/server/runtime/design
  - jiuwenswarm/server/runtime/designer
files:
  - jiuwenswarm/server/runtime/design/team_worker.py
  - jiuwenswarm/server/runtime/designer/media_generation.py
  - jiuwenswarm/server/runtime/designer/node_agent.py
designs: []
design_note: 修复已有媒体生成流程的超时配置，沿用各模型的执行时限，无独立设计。
---

# 修复 Design 长程任务 Agent 遗漏超时覆写

## 现象与根因

一次五镜头任务分两批运行，五个镜头均在各自 Agent 回合启动 600 秒后被取消。重试时两个镜头在 600 秒内完成，第三个再次于第 600 秒取消。视频服务持续响应轮询。音乐请求失败后已回退到静音。

Design 成员继承了公共的单轮时限。视频工具配置的 1500 秒和轮询配置的 1800 秒均晚于外层取消时间。排查时应按任务 ID 核对回合开始、工具取消和 `Cancelling timed-out task` 日志，单凭工具取消文案无法区分用户停止与回合超时。

## 修复和验证

在创建每次执行的 Worker 时覆写媒体成员配置，避免改动共享模板或复用上次的模型时限。详见[媒体节点单轮执行时限](../../../../../specs/jiuwenswarm/server/runtime/designer/S_03_media-worker-timeouts.md)。

使用分支锁定的 agent-core 运行节点、视频输入、成员工具和节点分发单测。验证同一会话切换后端、图片和视频工具时限、轮询到期及非媒体成员配置隔离。轮询通过模拟时钟验证，未调用付费服务。远端任务是否在本地取消后继续执行取决于平台。
