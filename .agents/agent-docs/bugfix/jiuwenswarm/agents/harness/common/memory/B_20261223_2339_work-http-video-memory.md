---
id: B_20261223_2339_work-http-video-memory
title: Work 在 HTTP 连接初始化后补注册视频记忆工具
type: B
author: ToNy_St4rk
author_email: dengjiahao9@huawei.com
modules: [jiuwenswarm/agents/harness/common/memory, jiuwenswarm/server/runtime]
files:
  - jiuwenswarm/agents/harness/common/memory/jiuwen_rail_builder.py
  - jiuwenswarm/agents/harness/common/memory/plugin.py
  - jiuwenswarm/server/runtime/managed_memory_http.py
  - jiuwenswarm/server/runtime/managed_memory_models.py
  - tests/unit_tests/agentserver/memory/test_http_memory_connection.py
  - tests/agents/swarm/test_team_memory_runtime.py
designs: []
design_note: 修复现有 Work 视频记忆工具在 HTTP 路径的装配和注册，无独立设计。
---

# Work 视频记忆工具缺失

网页联调补充发现，个人版内置 HTTP 未装配 Portal 多模态配置，Memory 页面还引用了已删除的手动新增按钮。Swarm 通过 `managed_memory_models.py` 装配配置，Memory 将视频操作挂在现有刷新按钮旁。先用浏览器分别保存三项示例配置，重启回读并切换音频启停。专用卡片接管视频模型后不再开放普通文本配置里的同名字段。

真实模型验证使用隔离的 1024 维空索引，从 Swarm 网页的记忆仓库上传两段 15 秒视频。人声样片保留原始转写时间戳，无人声样片覆盖百炼明确返回无可识别语音的情况。两段样片分别生成一条中文片段记忆和一条事件记忆，分镜就绪。两次中文语意查询均将对应视频的两条结果排在前两位，另一个视频的条目也在返回列表中。本轮只覆盖 Portal 上传和检索，未验证聊天模型自主选择工具。

[agent-memory #506](https://gitcode.com/openJiuwen/agent-memory/issues/506) 涉及两个时机。内置 HTTP 启动时未装配视频流程，Rail 同步注册工具时也还没有拿到服务能力。只修改适配器会使初始化后的工具清单与 Agent 实际持有的工具不一致。

监听器复用既有媒体配置，Work 首次初始化成功后仅补注册视频工具，保留 Core 的工具封装、权限与释放逻辑。详见 [S_04](../../../../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md#work-视频记忆)。

Windows 联调使用 agent-memory 工作区源码和 Swarm 锁定的 Core。用注册后的工具提交、重复提交、轮询，确认两条记忆及项目文档，验证目录外文件被拒绝。另用真实 H.264 片段验证异步归档生成封面与分镜，模型推理用固定样例。SDK 的文本占位样例关闭归档以免 FFmpeg 解析非视频内容。发行包 0.2.2 验证保留原工具集，打包启用视频工具需要包含配套修复的 JiuwenMemory。
