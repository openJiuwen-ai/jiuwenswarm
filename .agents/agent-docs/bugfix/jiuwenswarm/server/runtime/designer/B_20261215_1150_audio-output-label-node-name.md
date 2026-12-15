---
id: B_20261215_1150_audio-output-label-node-name
title: 设计模式 BGM 节点在画布与素材库中的名称不一致
type: B
author: "BarakeelFanseuKamhoua"
author_email: padacobarak@gmail.com
modules:
  - jiuwenswarm/server/runtime/designer
files:
  - jiuwenswarm/server/runtime/designer/handlers/audio_nodes.py
  - jiuwenswarm/server/runtime/designer/node_agent.py
  - tests/unit_tests/design/test_music_generation.py
  - tests/unit_tests/design/test_compose_supplied_music.py
  - tests/unit_tests/design/test_user_references.py
  - jiuwenswarm/channels/web/frontend/tests/designerMentions.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/designerMaterials.test.mjs
designs: []
design_note: 只把音频产出的 output_ref.label 对齐为画布节点名，并保持按 uri 文件名识别占位/用户参考的既有语义，无独立设计文档。
---

# 设计模式 BGM 节点在画布与素材库中的名称不一致

## 现象与根因

[Issue #8294](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8294)：画布上 BGM 节点标题和 `@` 引用列表显示语义名称（如 `BGM: 钢琴版晨光`），"当前画布"素材库里的同一条生成音频却显示内部文件名 `designer_music_run_1580d7...`。

根因在 `audio_nodes._audio_result`：它通过 `file_output_ref` 把 `output_ref.label` 设成实际文件 basename（`designer_music_{run_id}_{node_id}...`），而图像、视频、成片等产出由节点 agent 写入语义标签。前端素材列表（`designerMaterials.materialsFromRefs`）优先使用 `ref.label`，于是只有音频节点把内部文件名暴露给了用户。另有一个耦合点：`node_agent.call_music_model` 用 `ref.label` 判断静音占位（`placeholder_silent` token），不能只改 label 而不改这里。

## 修复

- `handlers/audio_nodes.py`：新增 `_node_label(node)`，`_audio_result(path, message, node_label=...)` 在节点有画布名称时把 `output_ref.label` 设为该名称，否则回退文件 basename；生成（含裁剪后发布）、静音占位、用户音频参考三条产出路径都传入节点 `label`。
- `node_agent.py`：`call_music_model` 改用 `ref["uri"]` 的文件名判断 `music_placeholder`，不再依赖 `label`。
- compose 的 BGM 收集本来就走 uri/路径（`_collect_role_audio_paths`、`is_silent_music_placeholder(path)`、`is_generated_music(path)`），不受 label 变化影响。

## 契约

生成音频节点的 `output_ref.label` 与画布节点名一致：素材库列表、`@` 引用菜单/引用附录、节点标题显示同一名称；实际文件路径与下载扩展名仍由 `uri` 决定。静音占位与用户音频参考的识别只依据文件名 token，与 `label` 无关；节点无 label 时（如旧测试夹具或未命名节点）保持原 basename 行为。旧画布上已生成的记录保留旧 label，重跑该 BGM 节点后更新为新契约。

## 验证

- 后端：`pytest tests/unit_tests/design/{test_music_generation,test_audio_locks,test_compose_supplied_music}.py -q --no-cov` 63 passed；`test_user_references.py -k music` 通过。新增用例覆盖：带节点名的生成 BGM 与静音占位以节点名为 label（且占位仍按 uri 识别并返回 `music_placeholder`）、带节点名的用户音频参考拷贝、带画布名 label 的 BGM 仍被成片识别为 supplied music、带画布名 label 的静音占位仍不成曲；另在 `test_music_handler_copies_user_audio` 补充了带节点名的二次断言。
- 前端：`npm run test:designer-mentions` 7/7、`npm run test:designer-materials` 7/7（新增「音乐节点 @ 引用保留画布名并映射到 node_id/输出路径」「生成音频以画布名出现在素材列表」用例）。
- 实机（MiniMax H3 实例 7366，`develop-BGMnameFix` 构建）：同一画布重载后素材库显示旧文件的 `designer_music_run_1fa943096672_n_music.wav`（问题复现），画布与 `@` 菜单为 `Room Tone (mechanical only)`；重跑 `n_music` 后素材库、图节点 `output_ref.label` 与 `@` 引用菜单都变为 `Room Tone (mechanical only)`；随后重跑引用该音频节点的 `n_compose`，成片成功产出 `designer_compose_run_1fa943096672_d9adfd57_bgm.mp4`，说明带画布名 label 的 BGM 仍被成片引用并混入。
