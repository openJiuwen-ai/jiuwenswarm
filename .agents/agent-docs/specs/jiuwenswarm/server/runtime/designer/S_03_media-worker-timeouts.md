---
id: S_03_media-worker-timeouts
title: Design 媒体节点的单轮执行时限
type: S
author: Huang, Zeyu
author_email: fhfuih@outlook.com
modules:
  - jiuwenswarm/server/runtime/design
  - jiuwenswarm/server/runtime/designer
files:
  - jiuwenswarm/server/runtime/design/team_worker.py
  - jiuwenswarm/server/runtime/designer/media_generation.py
  - jiuwenswarm/server/runtime/designer/node_agent.py
---

# Design 媒体节点的单轮执行时限

每次启动执行图时，`build_worker_backend` 为本次执行复制媒体成员的配置，设置 `completion_timeout`。会话缓存、公共模板和文本成员的配置保持不变。切换视频模型后，下次启动时按新后端计算时限。

| 成员 | 条件 | 单轮、工具及生成等待时限 |
| --- | --- | --- |
| clip、compose | vLLM-Omni 视频模型 | 7200 秒 |
| clip、compose | 其他视频模型 | 1800 秒 |
| character、scene | 所有图片模型 | 600 秒 |

各层独立计时。单轮从 Agent 启动开始，包含提示词准备、生成和结果提交。工具从调用开始计时，视频任务轮询从提交返回后计时。外层到期会取消仍在运行的内层调用。各层时限不能累加。

回归测试见 `test_node_agent.py` 和 `test_video_gen_clip_inputs.py`。
