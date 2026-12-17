---
id: B_20261217_0323_designer-node-label-consistency
title: 上传素材画布/mention/素材库命名不一致，且改名可与另一节点撞名
type: B
author: alexbhyeo
author_email: yeo.boon.hong@huawei.com
modules:
  - jiuwenswarm/server/runtime/designer
  - jiuwenswarm/channels/web/frontend/src/features/designer
files:
  - jiuwenswarm/common/schema/designer_graph.py
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerAssetLibraryStore.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerCanvasNodes.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerNodeUpload.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerCanvas.tsx
  - tests/unit_tests/design/test_partial_node_patch.py
  - jiuwenswarm/channels/web/frontend/tests/designerAssetLibraryStore.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/designerCanvasNodes.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/designerNodeUpload.test.mjs
designs: []
design_note: 用户直接报告两个现象（无独立 GitHub/GitCode Issue 编号），均落在 fix-8066 分支；无独立设计，范围限于节点级 label 唯一性与上传节点文件身份同步，是 [[B_20261217_0330_graph-store-windows-rename-retry]]、[[B_20261215_0710_cast-rename-duplicate-block]] 同分支下的另一独立行为面。
---

# 上传素材画布/mention/素材库命名不一致，且改名可与另一节点撞名

## 现象与根因

用户直接报告两个相关现象（均通过截图在会话中复现，未关联具体 Issue 编号）：

1. 通过画布工具栏"+"或拖拽上传同名文件（如两次上传 `dog.png`）时，画布节点、`@` mention 列表与素材库对同一份素材各自生成名称，彼此不一致；用户期望的是类似 "dog-1"/"dog-2" 的确定性去重，而不是各入口自行其是。
2. 让 Director 通过聊天把一个上传节点改名后，画布标题与 `@` mention 列表都显示新名称，但素材库面板仍显示改名前的旧名称。

根因有两层：

- **前端三条上传入口各自生成文件名，互不知晓对方的命名空间**：`designerCanvasNodes.ts` 的 `buildNodeFromLibraryAsset`、`designerNodeUpload.ts` 的 `buildUploadedDesignerNode`、`DesignerCanvas.tsx` 的 `onDrop` 处理各自决定新节点的 label/文件名，此前互不比对，也不比对画布上已有的节点 label，导致同名文件在不同入口下的去重结果不一致。
- **后端 `apply_graph_patch` 把 label 改名和"文件身份"字段分开处理**：对于 `interaction_mode == "upload"` 的节点，素材库实际读取的是 `output_ref.label` 与 `config.upload.filename`，而不是节点自身的 `label`；但聊天驱动的改名（`designer_graph_patch`）只会 patch `label` 字段，`output_ref`/`config.upload.filename` 原样保留，素材库因此继续显示旧名称。此外，`apply_graph_patch` 此前完全不检查跨节点的 label 唯一性，一次改名可以把一个节点的名字改成画布上另一个节点已占用的名字，而不会被拒绝——这与 [[B_20261215_0710_cast-rename-duplicate-block]] 修复的 cast 重名问题是同一主题（"改名撞上另一个既有名称应被拒绝"），但作用对象是节点图里的任意节点而不是角色列表，属于独立的代码路径。

## 修复决策

- **前端**：在 `designerAssetLibraryStore.ts` 新增通用的 `uniqueAssetFilename(filename, existingNames)`，对已占用名称（大小写不敏感）在扩展名前追加 `-1`、`-2`... 直到不冲突；`designerCanvasNodes.ts`、`designerNodeUpload.ts`、`DesignerCanvas.tsx` 的三条上传路径统一改为调用它，且 `existingNames` 传入画布上全部节点的 label，使去重结果在三条入口下一致，并与画布本身的既有命名互斥。
- **后端**：
  - 新增 `_node_label_groups(nodes)`，返回合并后节点列表中所有重名（大小写折叠、去空白）节点组的 casefold → `(显示名, {node_id, ...})` 映射，只保留成员数 >= 2 的组。`apply_graph_patch` 对 patch 前、patch 后的节点列表分别计算一次，对 patch 后出现的每个重名组，只有当其成员 id 集合里出现了 patch 前同名组没有的**新 id**（`ids - pre_existing_groups.get(key, ("", set()))[1]`）才拒绝整次编辑；仅靠 label 的 casefold key 是否"之前就存在"来判断是不够的——这个 key-diff 版本在首次实现时放过了"图里已有两个节点共享某 label，第三个节点改名加入该 label"的场景（因为该 key 在 `pre_existing` 里已经存在），经检视发现并改为现在的 id-集合成员判断，与 `story_edit.py` 侧 `_cast_name_groups` 的方案完全对称。patch 同时把冲突节点删除（`remove_node_ids`）的组合允许通过，因为去重后已无冲突。
  - 新增 `_sync_upload_label(merged, item)`：当 patch 命中 `label` 字段、合并后节点的 `config.interaction_mode == "upload"`，且调用方本次没有显式携带自己的 `output_ref`/`config.upload.filename` 时，把新 label 同步写入 `output_ref.label` 与 `config.upload.filename`；对 `interaction_mode == "generate"` 的节点（label 是语义名称，如"角色1：狐狸"，与文件身份无关）跳过同步，保留其 `output_ref.label` 代表的真实产出文件名不变。

## 验证

单元测试（`tests/unit_tests/design/test_partial_node_patch.py`，23 项全部通过）：

- `test_rename_blocked_when_it_duplicates_another_nodes_label` / `test_rename_blocked_when_two_upserts_in_one_patch_collide`：改名撞上画布另一节点名，或同一 patch 内两个新节点互相撞名，均被拒绝且图不落盘。
- `test_rename_to_a_unique_label_still_works`：改成唯一名称仍正常生效。
- `test_pre_existing_duplicate_labels_do_not_block_an_unrelated_edit`：图中已有两个同名节点（历史遗留）时，与改名无关的编辑不受影响。
- `test_rename_blocked_when_a_third_node_joins_an_already_duplicate_label`：图中已有两个同名节点（label 均为 "x"）时，第三个节点经 `upsert_nodes` 改名加入该 label 仍被拒绝——复现并回归了 `_node_label_groups` 从 key-diff 改为 id-集合成员判断所要防住的场景，与 [[B_20261215_0710_cast-rename-duplicate-block]] 里 `test_story_edit_blocks_a_third_character_joining_an_already_duplicate_name` 对称。
- `test_removing_the_colliding_node_in_the_same_patch_is_allowed`：同一 patch 内改名撞车 + 删除被撞节点，组合后无冲突，允许通过。
- `test_renaming_an_upload_node_also_renames_its_output_ref_and_upload_filename`：上传节点改名后，`output_ref.label` 与 `config.upload.filename` 跟随同步。
- `test_renaming_a_generated_node_does_not_touch_its_output_filename`：生成节点改名不影响其 `output_ref.label` 所代表的实际产出文件名。
- `test_renaming_an_upload_node_respects_an_explicit_output_ref_in_the_same_patch`：调用方在同一 patch 中显式携带了自己的 `output_ref` 时，自动同步不覆盖该值。

前端测试（Node 测试运行器）：

- `npm run test:designer-canvas-nodes`：23/23（含新增 `buildNodeFromLibraryAsset dedupes against canvas labels, not just other library assets`）。
- `npm run test:designer-asset-library`：5/5（`uniqueAssetFilename` 的首次命名、同名追加序号、序号已被占用时继续递增、大小写不敏感、无扩展名文件名四类场景）。
- `npm run test:designer-node-upload`：10/10（含新增 `buildUploadedDesignerNode dedupes the name against every existing canvas label`）。

均为本次会话重新执行后的实测结果，非历史记录复述。
