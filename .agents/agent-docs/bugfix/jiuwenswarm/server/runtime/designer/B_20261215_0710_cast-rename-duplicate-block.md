---
id: B_20261215_0710_cast-rename-duplicate-block
title: 聊天改名产生重名角色，mention 折叠丢角色
type: B
author: alexbhyeo
author_email: yeo.boon.hong@huawei.com
modules:
  - jiuwenswarm/server/runtime/designer
files:
  - jiuwenswarm/server/runtime/designer/story_edit.py
  - tests/unit_tests/design/test_story_edit.py
designs: []
design_note: 直接修复 Issue 15016（GitCode 8066），无独立设计；范围仅限 revise_cast 的重名校验时机。同一 fix-8066 分支下，节点级重名拦截、上传节点文件身份同步与前端素材命名统一见 [[B_20261217_0323_designer-node-label-consistency]]，graph_store 的 Windows 落盘重试见 [[B_20261217_0330_graph-store-windows-rename-retry]]。
---

# 聊天改名产生重名角色，mention 折叠丢角色

## 现象与根因

[Issue #15016](https://github.com/openJiuwen-ai/jiuwenswarm/issues/15016)（GitCode #8066）报告：在 Designer 画布里让 Director 把一个角色改名为另一个角色已占用的名字后，`@` mention 列表按 label 折叠选项，两个同名角色只剩一个可被引用，另一个在 mention 里静默丢失。

根因在 `revise_cast`：`designer_story_edit` 把编辑意图交给对话模型重写整份 cast，`_merge_cast` 按 `id` 合并后直接写回图，期间没有任何名字唯一性校验，模型可以把一个角色的名字改成与另一个角色相同。

第一版修复（`b18e22856`）在 `_merge_cast` 之后、写回图之前新增 `_duplicate_cast_name`，对合并后的整份名单检查重名，一旦发现立即拒绝整次编辑。但该检查覆盖面过大：它检查的是"合并后名单里是否存在重名"，而不是"本次编辑是否新引入了重名"。`script_analysis.characters` 的其它写入路径（Director 初始分析、`orchestration._merge_analysed_cast` 等）都不保证名字唯一，图里本来就可能存在重名；这种状态下，任何与改名无关的 story-wide 编辑都会被这个分支一并拒绝，错误本身却与模型是否在瞎改名字无关——重名图从此连正常编辑都做不了。

## 修复决策

`_duplicate_cast_name`（返回首个重名，不区分来源）改为 `_duplicate_cast_names`（返回全部重名的 casefold → 原始显示名映射）。`revise_cast` 分别对编辑前的 `characters` 和 `_merge_cast` 之后的 `merged` 各算一次重名集合，取差集：只有 `merged` 中出现了**原名单里没有的新重名**才抛错并拒绝整次编辑；原图里已经存在、且这次编辑没有波及的重名不再挡路。

这保持了 #15016 的拦截能力（改名撞上另一个角色的名字仍然被拒，图不落盘），同时不再把"图里历史遗留的重名"和"本次编辑是否在瞎改名字"混为一谈。

## 验证

单元测试（`tests/unit_tests/design/test_story_edit.py`，经本次修改的 23 项全部通过）：

- `test_story_edit_blocks_a_cast_rename_that_duplicates_another_characters_name`：#15016 原回归用例，改名撞车仍被拒绝，图不落盘。
- 新增 `test_story_edit_allows_a_name_unrelated_edit_despite_a_pre_existing_duplicate`：图中已有两个同名角色，发起与名字无关的编辑，断言编辑成功且原有重名原样保留。

真实服务联调（本地运行的真实 agent server + gateway，经 `designer.workspace.session.create` 走生产代码路径创建真实 Designer 会话/图，直接触发真实运行中的 `designer_story_edit` 工具，非 mock）：

- 图中预先存在两个同名角色"店员"，发起与名字无关的台词编辑（"早上好"→"你好"）：编辑成功落盘，重名原样保留，未被误报拦截。
- 另一张图无预先重名，让 Director 把"老板"改名为已存在的"店员"：仍被正确拒绝（`名称 "店员" 已被另一个角色使用...`），图未被修改。

验证用临时会话、图与 team workspace 已清理，未留存于本地数据目录。
