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

- Backend checks passed on both branches (298 per branch with `--asyncio-mode=auto`). Regression cases cover repeated removal, edits to a survivor in the same patch, scene routing after portrait deletion, stale full saves, layout-only saves and music prompt precedence.
- 前端：`npm run test:designer-store-save` 7/7（新增「删除参考节点清理其元数据与 Brief reference id」）、`npm run test:designer-materials` 6/6；`npm run test:designer-mentions` develop 7/7、0.2.11 6/6；两分支 `npm run build` 均通过。
- 实机（MiniMax H3 实例 7366，分别以 `develop-UserAudioRefFix` 与 `UserAudioRefFix-0.2.11` 构建运行）：打开含 `bgm-15s.mp3` 参考的画布，初始画布参考节点与素材面板均显示上传音频；未填提示词重新生成仍复用上传音频（字节一致，保持默认契约）；通过节点工具栏写入提示词后重新生成得到新的 `designer_music_run_1fa943096672_n_music.wav`；手动删除参考节点并确认后，`metadata.user_references`、`user_reference_nodes`、参考节点/边、Brief `user_reference_ids` 与素材面板上传音频项全部清除，重载后仍保持删除；清空提示词再次生成仍得到新音乐而非上传音频拷贝。两分支探针 10 项检查全部通过。
