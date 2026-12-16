---
id: B_20261215_1021_design-audio-preview-rerun-playback
title: 设计模式音频预览：重跑换源时丢失播放点击或误恢复播放
type: B
author: "BarakeelFanseuKamhoua"
author_email: padacobarak@gmail.com
modules:
  - jiuwenswarm/channels/web/frontend/src/features/designer
files:
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerAssetUrl.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/nodes/designerNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/nodes/DesignerAudioPreview.tsx
  - jiuwenswarm/channels/web/frontend/tests/designerAudioPreview.test.mjs
designs: []
design_note: 只调整媒体节点缓存键状态机和音频预览播放意图的清理时机，不改动画布布局、节点生成链路和互斥播放仲裁。
---

# 设计模式音频预览：重跑换源时丢失播放点击或误恢复播放

现象（Issue #8144）：重新生成结束后点击音频节点的播放按钮偶尔没有反应，过一会儿再点一次才正常播放。音频节点由 `DesignerAudioPreview` 渲染，`<audio key={src}>` 在 `src` 的缓存键（`&t=<completed_at>`）变化时会整体重挂：正在进行的播放被暂停、进度归零，刚落在旧元素上的那一击播放点击随元素一起被丢弃。早先的草稿在首次加载时也把迟到的 run 快照（`completed_at`）当作重跑完成立即换键，于是页面打开约两秒后元素在用户点击后立刻重挂，正是问题里「过一会儿才正常」的来源。

根因：`useNodeMediaVersion` 无法区分「首屏补上的生产记录」和「真正重跑后的新产物」，并且播放意图只存在被重挂的旧 `<audio>` 实例上；此外，独占播放（`bindDesignerExclusivePlayback` 在另一节点开始播放时调用 `item.pause()`）触发的暂停没有被当作「用户已不想听」处理，带着残留意图的新元素会在换源重挂后抢回播放。

修复：`designerAssetUrl.ts` 的 `nextDesignerMediaVersion` 对同一 `uri` 首次看到的 `completed_at` 只记录为基线、不换键（避免首屏快照引发重挂），之后的完成才 bump 缓存键；状态新增 `active`，由 `designerNodes.tsx` 的 `useNodeActive` 从 run store 取 `nodeStates[id].status` 的 `pending`/`running` 传入——节点在 `uri` 已存在时进入活动状态即「武装」基线，使画布从磁盘重载（图里声明了 `output_ref` 但没有 run 状态）后再重跑时，第一个到达的 `completed_at` 也会 bump 而不是被吞成基线。`DesignerAudioPreview.tsx` 用 `wantPlayRef` 跨 `src` 替换保留播放意图，在 `canplay` 或 `readyState >= 2` 时续播，`ended` 与 `play()` 失败时清空；`onPause` 只在元素仍挂载且仍是当前元素（外部暂停，例如互斥播放被其它节点抢占）时清空意图，换源移除元素引起的暂停不清空，避免重挂后的新元素抢回播放。

契约：缓存键只在「同一 `uri` 的后续完成」或「活动状态节点在无基线情况下完成」时 bump；首屏快照与重载基线不触发重挂。播放意图仅在用户点击播放、主动暂停、播放结束、`play()` 失败或被外部独占播放暂停时改变；元素因 `src` 替换而重挂不算用户操作，旧音轨已自然播完（`ended`）时新音轨也不会自动起播。

验证：`node --test tests/designerAudioPreview.test.mjs` 6/6 通过（含「无 run 状态重载后重跑完成必须 bump」「外部暂停后换源不再续播」两条回归用例），`tsc --noEmit` 与 `npm run build` 通过。真实画布（MiniMax H3 实例 7366，音频节点 `n_music`，12 秒音轨，mock BGM 后端）：重载画布后立即点击播放，`src` 始终无 `t` 参数，6 秒采样内 `paused` 恒为 false、进度从 0.24 连续增长到 6.22、无归零（未修复版本约 4.4 秒处被暂停归零）；播放中触发生成，5.5 秒后完成时 `src` 追加 `t=<completed_at>`，新元素触发 `canplay`/`play`，进度继续增长（修复前点击会随重挂丢失）；播放中由外部 `pause()`（模拟另一节点开始播放时的互斥暂停）后再生成，完成换源仍保持暂停且不再调用 `play()`（修复前会抢回播放）。
