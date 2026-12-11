---
id: S_01_compose-audio-edges
title: 成片音频输入的连边契约
type: S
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
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerStore.ts
---

# 成片音频输入的连边契约

`compose_audio_source_ids(graph, target_id)` 以当前目标节点的直接数据入边选择音频源，按边顺序去重。同一图快照中的音频参与集合是确定的，与节点来自自动规划、手工添加、聊天补充或上传替换无关。连接到另一成片或其他节点不构成当前成片的音频输入。

- `config.inputs` 是兼容缓存，不能恢复连边或扩充混音输入。成片节点在图归一化时由数据边刷新该缓存；前端连线、断线操作同时刷新受影响目标的缓存。
- `audio_policy`、全局上传参考、节点命名和存在于图中都不能决定是否混入 BGM。无音频入边时不做 BGM 对齐、混音或由配乐触发的镜头音轨预处理，保留原始镜头声音，包括静音。
- 音频依赖检查、音轨收集、配乐判断及生成音乐对齐采用相同来源集合。运行指定成片时不等待另一个成片独有的音乐。
- 扩展分镜保留已经存在的音频数据边，不按 `n_music` / `n_speech` 名称补连；手工音频和默认音乐节点等价。
- 输入文件仍按上传替换、当前运行、图上保存产物的既有优先级读取。文件可用性、生成失败的静音占位、FFmpeg 失败处理仍按既有规则执行；本契约规定音频成员资格，不承诺模型内容或跨版本编码字节完全一致。

已有历史图缺少音乐入边时，不从旧 `config.inputs` 推断用户意图。用户需显式连接并重新生成。已有成片产物不随拓扑编辑自动重写。原始视频内已经烘焙的音乐属于原视频音轨，本契约不承担音源分离。

本次约束针对成片音频；镜头收集仍遵循已有“完整分镜成片”规则。无图上下文的旧 `mix_compose_bgm` 独立函数仍保留静音补乐兼容行为，画布执行总是传入上下文。

回归入口：`test_compose_supplied_music.py`、`test_node_uploads.py`、前端 `test:designer-store-save`。根因与验证记录见 [B_20261210_1507_compose-audio-edges](../../../../../bugfix/jiuwenswarm/server/runtime/designer/B_20261210_1507_compose-audio-edges.md)。
