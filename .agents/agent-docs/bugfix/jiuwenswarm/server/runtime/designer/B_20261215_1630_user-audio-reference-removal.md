---
id: B_20261215_1630_user-audio-reference-removal
title: 设计模式上传参考音频后无法删除且 BGM 节点无法生成新音乐
type: B
author: "BarakeelFanseuKamhoua"
author_email: padacobarak@gmail.com
modules:
  - jiuwenswarm/server/runtime/designer
  - jiuwenswarm/server/runtime/design
  - jiuwenswarm/server/runtime/gateway_adapter
  - jiuwenswarm/agents/swarm
  - jiuwenswarm/channels/web/frontend/src/features/designer
files:
  - jiuwenswarm/server/runtime/designer/user_references.py
  - jiuwenswarm/server/runtime/designer/graph_store.py
  - jiuwenswarm/server/runtime/designer/pipeline/reference_led.py
  - jiuwenswarm/server/runtime/designer/handlers/audio_nodes.py
  - jiuwenswarm/server/runtime/design/context.py
  - jiuwenswarm/server/runtime/gateway_adapter/designer_adapter.py
  - jiuwenswarm/agents/swarm/assembly.py
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerStore.ts
  - jiuwenswarm/channels/web/frontend/tests/designerStoreSave.test.mjs
  - tests/unit_tests/design/test_user_references.py
  - tests/unit_tests/design/test_music_generation.py
designs: []
design_note: 让用户参考音频与普通画布节点一样可删除，并在 BGM 节点有提示词时忽略全局上传音频捷径，沿用现有 user_references 元数据与参考节点重建契约，无独立设计文档。
---

# 设计模式上传参考音频后无法删除且 BGM 节点无法生成新音乐

## 现象与根因

[Issue #8317](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8317)：设计模式上传参考音频（`bgm-15s.mp3`）后，参考节点无法删除；修改 BGM 节点提示词或重新生成仍返回上传音频的拷贝；手动删除画布上的参考节点后，素材面板仍显示该音频，重载/保存后节点又被重建。

根因有四处：

1. `handlers/audio_nodes.py` 的 `MusicNodeHandler.execute` 只要发现全局 `metadata.user_references` 中有音频，就无条件走 `music from user audio reference` 拷贝路径，忽略节点自身的生成提示词。
2. 参考节点由 `user_references.attach_user_reference_nodes` 依据 `metadata.user_references` 挂载；`graph_store.save_graph` 每次保存都调用 `reapply_user_reference_routes`，因此仅从画布删除节点不会清除元数据，保存/重载后又被挂回。前端 `designerStore.removeNodes` 也未同步清理 `metadata.user_references`。
3. 通过 agent/gateway 的 graph patch 删除参考节点时，没有把删除结果同步回参考元数据；且删除一个参考后，存活参考会被重新编号为 `n_ref_01`，若补丁随后继续删除旧 id 会误删存活节点。
4. `agents/swarm/assembly.py` 规则 6 无条件禁止删除 `n_ref_*` 参考节点，用户明确要求删除时 leader 也没有可用路径。

## 修复

- `user_references.py` keeps surviving node IDs stable. Removal prunes only deleted nodes, edges and input references, refreshes the Brief, and remaps image slots in the analysis and creative intent. The remaining image classifications drive video binding.
- `graph_store.py` reconciles reference changes under the save lock before routes are reapplied. A stale full save that conflicts with the stored reference revision requires a reload, even when the client timestamp is newer.
- `handlers/audio_nodes.py`：`MusicNodeHandler.execute` 仅在节点提示词为空时复用上传音频参考；存在提示词时按提示词调用音乐生成。
- `design/context.py` and `gateway_adapter/designer_adapter.py` share `apply_reference_aware_patch`. Each patch is validated and applied as a whole before removing matching upload records.
- `agents/swarm/assembly.py`：规则 6 允许在用户明确要求时通过 `designer_graph_patch` 的 `remove_node_ids` 删除 `n_ref_*` 节点。
- `designerStore.ts`：`removeNodes` 本地同步清理被删参考节点的 `metadata.user_references`、`metadata.user_reference_nodes` 与 Brief `user_reference_ids`，且不把参考节点 id 记入隐藏节点集合。

## 契约

- `metadata.user_references` 仍是用户参考的唯一事实源；删除参考节点即从该列表移除并规范化存活参考，保存/重载不会再挂回。
- BGM 节点无提示词时默认行为保持不变（复用上传音频参考）；节点存在提示词时生成新音乐。
- Display order can change. A surviving node keeps its ID so a replayed deletion cannot target it and a mixed edit can still update it.

## 验证

- The Designer unit suites passed on develop (306 backend, 27 frontend) and releases/0.2.11 (302 backend, 20 frontend). Both production frontend builds passed.
- The focused music, composition and reference handler checks passed separately (59 develop, 55 release). They overlap the backend totals. Cases include mixed edits, repeated deletion, both deletion field names, stale saves and preserving scene routing after deleting a portrait.
- The store forces a full save after deletion even if a layout save was queued. A regression test covers dragging a node and deleting two references in quick succession while the first save is pending.
- Two fresh Design projects used an MP3 followed by a photo. The empty prompt reused the six-second upload. An explicit prompt produced a playable WAV while the MP3 was still attached. Deletion via chat with a retry (develop) and via the canvas (release) removed only the MP3. After reload the materials panel still showed the photo, the photo kept its original node ID and clearing the prompt produced another WAV.
- MiniMax H3 generated three clips on develop and five on release. The music endpoint was a local vLLM-Omni mock. Both recomposed MP4s played to completion on their canvases. This verifies music routing and playback, not production music quality.

## Review follow-up

Canvas and patch deletion clear cached clip image plans and first frames. A shared file survives while another upload still references it. Ordinary saves cannot add reference IDs. A conflict keeps the draft visible and asks the user to copy edits before reloading. Regression tests cover the agent tool, rebuilds, empty reads, simultaneous edits and legacy clip settings.
