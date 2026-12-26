---
id: B_20261225_1542_rea-transition-steps-parallel
title: 并行安装的阶段切换全局清扫误收尾其它组件运行中步骤与未注册 stage 所属步骤
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules: [gateway/channel_manager/web]
files:
  - jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py
  - tests/unit_tests/gateway/test_rea_setup_handlers.py
designs: []
design_note: 局部缺陷修复，无独立设计；清扫语义按"组件级并行、作业级顺序"收窄，复用既有步骤状态机，不改变 RPC 与前端契约。
---

# 并行安装的阶段切换全局清扫误收尾其它组件运行中步骤与未注册 stage 所属步骤

## 现象与影响

基线为 upstream/develop 的 2fa2861f1b（2026-12-25）。增强安装多组件并行
（common/rea_setup.py:5254 `ThreadPoolExecutor(max_workers=min(4, len(ready_ids)))`，
java/jadx/adb/apktool 无前置依赖时默认并行）时，任一组件切换阶段都会触发
`_transition_steps` 末尾的全局清扫——把 job 里**所有**其它 running 步骤标成
succeeded：

1. 组件 A 从 download 切到 verify 的瞬间，组件 B 正在跑的 download 步骤被
   标成 succeeded（实际仍在下载），进度面板失真；并行期间互踩持续发生；
2. 未注册 stage（`node_runtime_download` rea_setup.py:5732、
   `base_snapshot` :5786，不在 aliases 也不是 component_* 步骤）到达时
   `target=None`，清扫条件 `step is not target` 恒真 → 全清：受管 Node.js
   下载期间（可达数分钟）`node_npx` 步骤已被标成 succeeded；
3. 组件失败时 `failed/skipped` 分支提前 return 不收尾本组件前序步骤——旧表
   现里"中间阶段显示 succeeded"其实依赖其它组件清扫的误伤，拆掉误伤后此
   分支必须自己收尾。

受害：进度面板与最终结果里的步骤状态错误（web 前端 750ms 轮询
`rea.setup.progress` 直接渲染 steps）。

## 根因

`_transition_steps`（rea_setup_handlers.py:198）的全局清扫
`for step in steps: if step is not target and running → succeeded` 隐含
"整个 job 任意时刻只有一个 running 步骤"的顺序假设。该假设在 base 流程
（单线程顺序）成立，在增强安装并行组件场景不成立；且 `target=None`
（未注册 stage）时清扫照样全量执行。`_JOB_LOCK` 只保数据一致，不保这层
语义。

## 修复决策

按"组件级并行、作业级顺序"收窄清扫语义，最小 diff：

1. 组件 stage 切换：保留既有同组件前序步骤收尾（steps[:target_index] 段），
   新增仅收尾**作业级**（非 component_ 前缀）running 步骤——
   enhanced_plan 这类作业级阶段仍被正确收尾（既有单测
   test_transition_steps_marks_running_and_completed_phases 钉死该行为）；
   其它组件的 running 步骤一律不碰；
2. 作业级 stage 切换（base 流程）：仅在 target 命中注册步骤时清扫 running
   步骤（顺序假设成立）；未注册 stage 是所属步骤的延伸，不再提前收尾；
3. `failed/skipped` 分支补本组件自己的收尾：running → succeeded（跑过）、
   pending → skipped（没跑到），然后才标末步 failed/skipped；其它组件不动。

## 测试与验证

新增 4 用例（红绿双向）：

1. `test_parallel_transition_keeps_other_components_running`：基线红（A 切
   verify 时 B 的 download 被误标 succeeded）→ 修复后绿；
2. `test_unregistered_stage_does_not_finalize_running_step`：基线红
   （node_runtime_download 到达即把 node_npx 标 succeeded）→ 修复后绿；
3. `test_failed_component_finalizes_only_its_own_steps`：基线红（失败组件
   前序步骤停留 running/pending）→ 修复后绿（running→succeeded、
   pending→skipped、末步 failed、B 组件不受影响）；
4. `test_sequential_flow_still_finalizes_previous_stage`：守卫，基线即绿
   （顺序流注册阶段切换仍收尾上一阶段）。

全文件回归 30 passed（26 既有 + 4 新，含
test_transition_steps_marks_running_and_completed_phases 与
test_parallel_component_progress_never_moves_backwards 既有行为钉）。
真机证据：两树同脚本驱动真实 `_transition_steps` 走并行交错/未注册 stage/
组件失败/顺序守卫四个场景的步骤状态矩阵，装置在
`output/缺陷检视/复现/jiuwenswarm-pr-rea-transition-steps/`。
