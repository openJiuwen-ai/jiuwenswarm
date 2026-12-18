---
id: B_20261218_1421_personal-context-local-source-cleanup
title: 本地采集来源消失后清理 PersonalContext 残留页面
type: B
author: xhyyxl
author_email: 1215937291@qq.com
modules:
  - agent-server
  - web-ui
files:
  - jiuwenswarm/server/personal_context/host_api.py
  - jiuwenswarm/server/personal_context/ws_handler.py
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/ServicesPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/stores/personalContextStore.ts
  - tests/unit_tests/personal_context/test_host_api.py
designs: []
design_note: 沿用现有来源删除接口和 Core 知识发布事务，为本地来源补充清理行为。
---

# 本地采集来源消失后清理 PersonalContext 残留页面

[Issue #7827](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7827) 的前两项发生在本地文件移出采集目录，或删除该目录的采集来源之后。原采集游标只追踪新增和更新。来源管理会移除采集配置和游标，正文与图谱继续读取旧的发布文件。

成功重扫后，Core 在同一个发布事务里回收能确认归属的正文，更新导航、使用索引和游标。重新放回同一文件时，即使内容和修改时间相同也能重新采集。扫描失败或根目录身份改变时保留已生成的页面。

Web 删除本地目录来源时明示同时清理其专属页面，并通过 `cleanup_collected_pages` 请求 Core 执行。省略该字段的旧调用仍只删除来源配置。Host 在删除配置前保存清理意图，重启后会按落盘配置判断要继续还是放弃清理。共享页面和检测到手工修改的正文保留，重叠来源对应的文件仍可以从其他来源采集。

## 验证

macOS 上使用 Swarm `54a9ca189` 和 Core `bfec36be0` 的本地候选。通过真实 Web 入口采集两份约 970 KiB 的 Markdown。移出第一份文件后重扫，图谱只剩第二份正文。删除第二个本地来源后图谱仅剩根目录，磁盘上有零篇正文、索引有零条有效正文记录，两份原文件内容均保留。Core 回归 423 项、Swarm 回归 368 项通过，相关前端测试和构建通过。

本次清理需要来源和生成页面的可核验归属。早期版本留下的无归属哈希页保留。按内容合并不同路径的重复文档属于另一项行为。
