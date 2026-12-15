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

- `user_references.py`：新增 `remove_user_references(graph, ref_ids=...)`，从 `metadata.user_references` 移除指定参考，重排存活参考节点/边/配置引用（`inputs`、`user_reference_ids`、`character_source_reference`），重建规范参考节点并刷新 Brief 参考名单。新增 `reconcile_user_reference_removals(graph, previous)` 在保存时对比前后元数据自动应用删除；新增 `user_reference_ids_for_node_ids` 供补丁层把 `n_ref_*` 节点删除映射为参考 id。
- `graph_store.py`：`save_graph` 在 `reapply_user_reference_routes` 前调用 `reconcile_user_reference_removals`，已删除的参考不会被重新挂回。
- `handlers/audio_nodes.py`：`MusicNodeHandler.execute` 仅在节点提示词为空时复用上传音频参考；存在提示词时按提示词调用音乐生成。
- `design/context.py`、`gateway_adapter/designer_adapter.py`：应用 graph patch 前把对参考节点的删除转成 `remove_user_references`，并从补丁待删列表过滤参考节点 id，避免误删重新编号后的存活参考节点。
- `agents/swarm/assembly.py`：规则 6 允许在用户明确要求时通过 `designer_graph_patch` 的 `remove_node_ids` 删除 `n_ref_*` 节点。
- `designerStore.ts`：`removeNodes` 本地同步清理被删参考节点的 `metadata.user_references`、`metadata.user_reference_nodes` 与 Brief `user_reference_ids`，且不把参考节点 id 记入隐藏节点集合。

## 契约

- `metadata.user_references` 仍是用户参考的唯一事实源；删除参考节点即从该列表移除并规范化存活参考，保存/重载不会再挂回。
- BGM 节点无提示词时默认行为保持不变（复用上传音频参考）；节点存在提示词时生成新音乐。
- 删除多个参考中的任意一个时，存活参考节点按规范重新编号，所有指向参考节点的边和配置引用同步更新。

## 验证

- 后端：`pytest tests/unit_tests/design/{test_user_references,test_music_generation,test_compose_supplied_music,test_designer_foundation,test_media_settings}.py -q --no-cov` 在 `develop` 分支 129 项通过（使用同步后的 `uv.lock` 依赖），`releases/0.2.11` 分支 128 项通过。新增用例覆盖：清理用户音频参考元数据/节点/Brief 槽位、删除首个参考后存活参考重编号及边更新、保存图时删除参考不被重新挂载、graph patch 删除参考不误删重编号后的存活节点、BGM 提示词覆盖全局音频参考生成新音乐。
- 前端：`npm run test:designer-store-save` 7/7（新增「删除参考节点清理其元数据与 Brief reference id」）、`npm run test:designer-materials` 6/6；`npm run test:designer-mentions` develop 7/7、0.2.11 6/6；两分支 `npm run build` 均通过。
- 实机（MiniMax H3 实例 7366，分别以 `develop-UserAudioRefFix` 与 `UserAudioRefFix-0.2.11` 构建运行）：打开含 `bgm-15s.mp3` 参考的画布，初始画布参考节点与素材面板均显示上传音频；未填提示词重新生成仍复用上传音频（字节一致，保持默认契约）；通过节点工具栏写入提示词后重新生成得到新的 `designer_music_run_1fa943096672_n_music.wav`；手动删除参考节点并确认后，`metadata.user_references`、`user_reference_nodes`、参考节点/边、Brief `user_reference_ids` 与素材面板上传音频项全部清除，重载后仍保持删除；清空提示词再次生成仍得到新音乐而非上传音频拷贝。两分支探针 10 项检查全部通过。
