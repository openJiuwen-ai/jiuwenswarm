---
id: B_20261210_1507_compose-audio-edges
title: 修复断开音乐连线后成片仍混入 BGM
type: B
author: 一个不留意
author_email: fhfuih@outlook.com
modules:
  - jiuwenswarm/common/schema
  - jiuwenswarm/server/runtime/designer
  - jiuwenswarm/channels/web/frontend/src/features/designer
files:
  - jiuwenswarm/common/schema/designer_graph.py
  - jiuwenswarm/server/runtime/designer/handlers/compose.py
  - jiuwenswarm/server/runtime/designer/node_agent.py
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerCanvasNodes.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerStore.ts
designs: []
design_note: 用户明确要求以当前连边作为所有音乐来源参与成片的唯一拓扑依据，直接修复 Issue 8081，无独立设计。
---

# 断连音乐仍混入成片

## 现象与根因

[Issue #8081](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8081) 报告：删除 `n_music -> n_compose` 后重新执行成片，仍产生音乐对齐和混音文件。

在上游 `develop` 基线 `993de1370e1e1298c1e934e7a8da96a79a2bfc9a` 核对：

1. 前端 `removeEdges` 只改 `edges`，未更新目标 `config.inputs`；后端音频收集将两者取并集。`e628d626e` 引入该兼容读取，后续 `159f7b07a` 的音乐对齐复用了它。
2. `5a65b8c7e` 中的混音兜底在无上游音轨时读取全局上传音频，无音轨的成片还会自动生成配乐。只清理缓存仍无法满足断连语义。
3. `expand_shot_nodes` 按固定名称补回音乐/语音边，既会恢复用户删除的默认音乐边，也会丢失手工音频边。
4. 旧节点工具的成片准备检查合并所有成片的音频依赖，可能被另一个成片的音乐阻塞。

这些是确定的错误输入选择，不能归因于模型随机决定是否混音，也不能据 Git 作者字段推断个人当时的完整设计意图。

## 修复决策与契约

统一使用直接数据入边解析音频来源；运行时不信任缓存，前端编辑与后端归一化维护缓存一致性。取消有图上下文的全局音频和静音补乐兜底；分镜扩展只保留原有音频边；依赖检查指定目标成片。普通音频按类型识别，不依赖 ID 前缀。

Issue 建议的“清理 inputs + edges 权威”方向正确，但必须同时覆盖配乐预处理、对齐、隐式兜底和图重建。`audio_policy` 保留创作信息，不再作为隐式 BGM 输入开关，避免制造第二个事实源。

当前契约见 [S_01_compose-audio-edges](../../../../../specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md)。这是新的独立故障记录；已有参考图绑定文档继续有效。

## 验证与适用范围

使用 Python 3.12 与仓库锁定依赖验证，无付费模型调用。新增的无连边回归使用 FFmpeg 替身记录命令，验证输入选择及混音文件是否生成，不验证媒体编码质量。

- 现有后端用例覆盖已连接音乐的混音、上传替换、音乐生成与对齐、全局 BGM 布线及图编译就绪性；`test_compose_supplied_music.py::test_unwired_uploaded_music_does_not_mix_into_film` 覆盖有全局上传音频但无音乐入边的场景，断言返回原成片、不生成混音文件，且 FFmpeg 不读取上传音频。
- 前端 `test:designer-store-save` 覆盖断线、改连、重连、删除音乐节点和平行边移除；`test:designer-canvas-nodes` 验证节点映射。
- 人工核对执行路径：配乐对齐、成片音轨收集和节点依赖检查均读取目标成片的直接数据入边；分镜扩展保留现有音频边，不补回已断开的默认音乐边。

2026-12-11 补充验证：新增用例在 `develop` 基线 `993de1370e1e1298c1e934e7a8da96a79a2bfc9a` 上因返回 `film_bgm.mp4` 而失败，在两个修复分支上均通过。针对 supplied music、node uploads、designer foundation、design regressions 和 graph compiler upstream ready 的现有测试文件执行回归，develop 分支 95 项通过、releases/0.2.11 分支 94 项通过。

已连线的视频输入保留原有顺序；音乐成员资格和混音顺序只取直接数据边。没有新增图字段、模型调用或用户可见控件。原视频中已经烘焙的音乐不属于此次修复范围。

文档索引仅增加本次 B、S 文档对应的条目。中英文设计使用文档没有改动。

## releases/0.2.11 迁移验证

从发布分支 `09faca6b1183c35dce31b83a16a9af248034ed79` 创建 `codex/fix-8081-bgm-edges-0.2.11`；修复代码及测试文件与 develop 分支一致。发布分支使用自身锁定依赖执行相同回归。
