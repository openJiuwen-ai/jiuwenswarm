---
id: B_20261215_1940_connector-register-connect-background
title: 连接器保存同步等待 connect 阻塞界面，感知"保存不起"
type: B
author: joker320
author_email: 1289657568@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/stores/connectorStore.ts
  - jiuwenswarm/channels/web/frontend/tests/connectorStoreDetailCache.test.mjs
designs: []
design_note: 复用 connect() 既有状态机把 registerCustom 的自动连接后台化的局部修复，无独立设计。
---

# 连接器保存后 connect 后台化修复记录

## 现象与影响

社区 issue #8191：新建/编辑自定义连接器点确认后，按钮长时间停在"创建中"且吞点击，页面像卡死，用户感知"保存不起"而反复点击或放弃保存。触发实证两次（child-agent.log）：2026-12-10 command=`npx` 空参数、2026-12-11 `npx -y` 无包名——register_custom 落盘 12ms 即返回 ok=True，connect 的 stdio 握手 60 秒后才 TimeoutError，期间注册页确认按钮全程不可用。

## 关联设计与当前契约

无独立 D。connectorStore 现行契约：registerCustom 成功后自动连接复用 connect() 状态机（同步段置 busyMap→占位卡显示"连接中"；connect_failed 写 error 态+红 Toast，#8356；preserveFailureState 防轮询冲掉失败态，#8380）；保存成功后必须失效 detail 缓存（B_20261215_0852）。本修复不改变上述契约，只把 connect 从保存路径的 await 链移到后台。

## 根因与修复决策

根因：registerCustom 在 `await register_custom`（仅落盘、秒回）后又同步 `await get().connect(name)`。connect 耗时取决于服务器类型——stdio 握手超时最长 60s（npx 首次下载包合法可能超一分钟，后端超时不能缩）、CLI OAuth hold-open 最长 10min——期间注册页确认按钮一直"创建中"。

修复决策：保存路径只 await register_custom；connect 以 `void get().connect(name, { silentSuccess: true })` 进后台，即时反馈由"返回列表页 + 占位卡连接中"承担（connect() 同步段随即置 busyMap，卡片无缝显示"连接中"）。connect() 增加 options.silentSuccess 抑制其自带成功 Toast，registerCustom 在 .then() 里按后台结果统一弹一条绿 Toast：connected→已创建/已更新并连接成功；等授权/凭证（秒回但未连上）→已创建/已保存成功（编辑与创建共用本 action，四键按 isEdit 区分，#8214）；connect_failed/cancelled→不弹绿（失败已有红 Toast+error 态"重试"，取消是用户主动行为）。同时把 B_20261215_0852 的 invalidateDetail 挪到保存成功后同步调用——缓存失效本就不该依赖连接结果，后台化后也不能等它。

拒绝备选：① 保留同步 await 但缩短超时——stdio 首次下载包合法需要 60s，超时后按钮状态与真实连接结果脱节；② 保存时不弹 Toast、由 connect() 自己弹——快连场景"连接成功"缺上下文、丢"已创建"语义，失败场景则完全没有注册本身成功的提示。

English: registerCustom now only awaits the register_custom RPC and runs the follow-up connect in the background (silentSuccess suppresses connect()'s own toast); a single green toast is emitted once the outcome is known — created/updated-and-connected, created/updated (pending auth, keys chosen by isEdit per #8214), or none on failure/cancel. Detail-cache invalidation fires synchronously right after save.

## 回归证据与适用范围

基线：!12410（三连修）与 !12416（编辑文案 isEdit）均已合入 develop，本分支已 rebase 到其上、只保留一笔提交——#8191 的失败语义依赖 #8356 的 connect_failed 红 Toast 与 #8380 的 preserveFailureState/全状态列表。

用户桌面实测 2026-12-14 三场景通过：stdio `npx -y` 60s 超时场景保存秒回不卡（A✓）；http 快连场景只弹一条完整绿 Toast、不被第二条"连接成功"顶掉（B✓）；编辑场景同样秒回（C✓）。自动化回归：silentRefresh 10/10、friendlyErrors 5/5、detail-cache 2/2、edit-toast 2/2——detail-cache 测试补 waitForBackgroundToast、edit-toast 测试补 flushBackgroundConnect 适配 Toast 异步化；edit-toast 的 connect_failed 期望按 #8191 语义从"弹绿（mcpUpdated/mcpCreated）"改为"不弹绿 + error 态在场"。

适用范围：仅 registerCustom（新建/编辑两入口共用）；卡片"连接"按钮与待连接队列 connectNext 续跑链不传 silentSuccess，行为不变。编辑场景文案已按 isEdit 适配四键（updated/updatedAndConnected，#8214 已合入后 rebase 融合）。

## 防错模式与资料同步

"保存成功回调里 await 长耗时操作"的模式易犯：register_custom 秒回掩盖了 connect 的分钟级耗时。约束：注册/编辑保存路径只 await 落盘类操作，长连接/授权一律后台化并由状态机（busyMap/error 态）展示进度。silentSuccess 是对"操作方自弹成功 Toast"惯例的显式豁免，新增调用方时按"上层是否统一按最终结果弹"判断是否传入。本文档登记于顶层 INDEX 与 bugfix/INDEX 的 frontend 模块段（ID 升序末尾）。

## 遗留与后续

- connect() 的 connected 分支也会调 invalidateDetail，与保存后的同步失效幂等无害；未来统一缓存路径时可收敛。
- !12416 合入 develop 时保留的"编辑保存失败仍弹绿 Toast"行为被本修复按 #8191 语义收敛为不弹绿（失败反馈走红 Toast + error 态）；edit-toast 测试期望已同步更新。
