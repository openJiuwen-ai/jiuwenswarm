---
id: B_20261216_1641_clip-order-video-references
title: 修复重跑背景音乐后镜头被串联为视频参考
type: B
author: Huang, Zeyu
author_email: fhfuih@outlook.com
modules:
  - jiuwenswarm/agents/swarm
  - jiuwenswarm/server/runtime/designer
files:
  - jiuwenswarm/common/schema/designer_graph.py
  - jiuwenswarm/agents/swarm/assembly.py
  - jiuwenswarm/server/runtime/design/context.py
  - jiuwenswarm/server/runtime/designer/node_agent.py
  - jiuwenswarm/server/runtime/designer/orchestration.py
designs: []
design_note: 修复现有分镜排序与画布素材输入的语义冲突，沿用镜头独立生成的约定，无独立设计。
---

# 修复重跑背景音乐后镜头被串联为视频参考

## 现象与影响

0.2.11 测试中，五个镜头共用草坪场景。首次生成图片时配额不足。随后用户单独重跑背景音乐，团长先修改音乐节点，再新增四条镜头间数据边。重跑画布时，第二镜开始上传第一镜的 MP4，申请 DashScope 上传凭证失败，后续镜头也因依赖无法执行。

## 根因与修复

2026-12-16 的脱敏定位依据为同一会话的 trace 第 229、256、275、410 行。音乐 patch 返回三条排序警告，原图只有镜头到成片的输出边，随后一次 patch 新增四条镜头间连线，第二镜首次生成时报告参考视频上传失败。

同场景提示词继承曾将第一镜写入后续镜头的 `config.inputs`。排序检查把该字段当作前驱，判断第 3 至 5 镜均应紧跟第 1 镜。工具警告和团长规则要求按顺序连线。执行器将连线实际传入的视频作为参考，触发了上传。

[镜头顺序与视频参考的边界](../../../../../specs/jiuwenswarm/server/runtime/designer/S_02_clip-order-video-references.md) 约定按编号检查分镜顺序。提示词继承和画布恢复均不自动加入镜头依赖。团长只能按编号修正顺序，Agent 存储入口拒绝新增镜头对。保留用户手动引用和文字衔接功能，避免一律过滤视频输入造成用户素材丢失。

## 回归证据

在 Windows、Python 3.12 环境下，使用 0.2.11 锁定的 agent-core 运行 `python -m pytest -o addopts= --asyncio-mode=auto -q tests/unit_tests/design`，836 项通过。双语规则使用该分支已有的 `resolve_preferred_language()`。

离线重建同场景五镜头、28 条初始边的画布，先修改音乐节点，再重放新增四条镜头连线的请求。修复前出现三条排序误报，第二次修改获准，第二镜选中第一镜的模拟 MP4。修复后音乐修改无排序警告，第二次修改在保存和推送前被拒绝，第二镜无视频参考。该验证没有调用模型。

## 适用范围

修复预防新连线。无法可靠区分旧图上的用户连线与历史误连，已受影响的画布需断开不需要的镜头间连线。未调用真实视频服务，上传凭证失败的服务端原因仍待独立调查。
