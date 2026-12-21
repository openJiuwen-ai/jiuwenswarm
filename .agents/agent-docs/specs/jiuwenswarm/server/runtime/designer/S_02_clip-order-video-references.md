---
id: S_02_clip-order-video-references
title: 镜头顺序与视频参考的边界
type: S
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
---

# 镜头顺序与视频参考的边界

## 分镜与成片

镜头按 `config.clip_index` 读取分镜行，成片按相同编号排列。旧图缺少显式编号时沿用 `node_clip_index` 的解析规则。检查有效编号是否覆盖 1..N，报告重复、缺号和越界。镜头之间可以没有连线，用户手动引用非相邻镜头也不改变编号。

## 场景连续性

同场景镜头通过 `scene_prompt_handoff_from` 和 `scene_master_node_id` 继承提示信息。自动建图和恢复展开镜头时不串联相邻镜头。旧图的 `config.inputs` 可能含场景主镜头 ID，排序检查忽略该字段。保留前一镜动作、对白等文本信息。

## 编辑与执行

- 团长收到 `clip_order_warning` 后只修正编号。Agent 对比修改前的画布和归一化后的候选图中的镜头连线端点，出现新的镜头对时拒绝整次修改，不保存也不推送。已有连线可以保留或删除。
- 用户手动连接的镜头保留视频参考语义。执行时按数据入边顺序取第一个可用视频文件。镜头到成片的连线、上传参考和其他类型素材连线沿用原逻辑。
- 验证入口为 `tests/unit_tests/design/` 下的 `test_clip_order.py`、`test_designer_foundation.py` 和 `test_story_edit.py`。详见[故障与回归记录](../../../../../bugfix/jiuwenswarm/server/runtime/designer/B_20261216_1641_clip-order-video-references.md)。
