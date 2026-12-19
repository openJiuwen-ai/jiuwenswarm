---
id: F_20261130_1415_swarm-replay-stage
title: Swarm 回放舞台（轨迹查看器只读协作播放）
type: F
author: zhuxiangju
modules:
- jiuwenswarm/channels/web/frontend
files:
- jiuwenswarm/channels/web/frontend/src/features/trajectory/replayTimeline.ts
- jiuwenswarm/channels/web/frontend/src/features/trajectory/replayFrame.ts
- jiuwenswarm/channels/web/frontend/src/features/trajectory/replayClock.ts
- jiuwenswarm/channels/web/frontend/src/features/trajectory/replayDetail.ts
- jiuwenswarm/channels/web/frontend/src/features/trajectory/replayInsights.ts
- jiuwenswarm/channels/web/frontend/src/features/trajectory/replayIcons.tsx
- jiuwenswarm/channels/web/frontend/src/features/trajectory/ReplayGraphTheater.tsx
- jiuwenswarm/channels/web/frontend/src/features/trajectory/ReplaySwimlaneTheater.tsx
- jiuwenswarm/channels/web/frontend/src/features/trajectory/ReplayStage.tsx
- jiuwenswarm/channels/web/frontend/src/features/trajectory/ReplayStage.module.css
- jiuwenswarm/channels/web/frontend/src/features/trajectory/TeamTrajectoryWorkspace.tsx
- jiuwenswarm/channels/web/frontend/src/features/trajectory/TrajectoryPanel.tsx
- jiuwenswarm/channels/web/frontend/src/features/trajectory/AGENTS.md
- jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
- jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
- jiuwenswarm/channels/web/frontend/package.json
- jiuwenswarm/channels/web/frontend/tests/trajectoryReplay.test.mjs
designs:
- D-20261130-1146-swarm-replay-stage
author_email: zhuxiangjv@gmail.com
---

# Swarm 回放舞台（轨迹查看器只读协作播放）

## 元信息

| 项 | 值 |
|---|---|
| 关联设计 | `D-20261130-1146-swarm-replay-stage`（`origin/docs/swarm-replay-stage` 提交 `ca1fce1ea`） |
| 实施范围 | 前端轨迹查看器 `src/features/trajectory/` 新增只读「协作播放」舞台（M1）；纯前端，不改动后端接口、WebSocket 协议与归档格式 v3 |
| 验证基线 | `npm run test:trajectory-replay` 29/29 通过；`tests/i18nLocales.test.mjs` 7/7 通过（中英文键严格对称）；既有 15 个 `test:trajectory-*` 套件中 13 个全绿，`test:trajectory-host`（20/2）与 `test:trajectory-window`（55/5）在 `upstream/develop`（`7837dd232`）基线上存在完全相同的存量失败；`npm run build` 通过；`ReplayStage.module.css` 42 项语义 token 100% 命中 `light.css`（0 缺失、0 禁用语法）；真实星型会话（`web_1a22ac4a105_197fd23c47bb`）与真实多轮点对点互审集群会话（`web_1a22f4480da_dda8bd991125`，4 成员、3 依赖任务全部还原为 `completed`、66 条有向交互）端到端实测与录屏验证通过；基线（5 轮）、点对点 Mesh 增量（5 轮）与 4 项深度打磨增强（9 轮）均已完成独立无状态「审查-修复」循环至 0 实质性 Bug 收口 |

## I-00 假设核实结论

使用 4 份投影 fixture（`standard-records.json`、`agent-loop-records.json`、`core-contract-records.json`、`behavior-edge-records.json`）以及开启 `trajectory_ui.diagnosis_enabled` 后在本机跑出的真实 Team 会话 `web_1a22ac4a105_197fd23c47bb`（leader + 4 名成员，111 条记录，经 `/api/trajectory/sessions/{id}/archive` 导出并通过既有 `readTrajectoryArchive` → `groupTrajectorySubjects` → `projectOtelTrajectory` 链路验证）：

| 假设 | 结论 | 证据 |
|---|---|---|
| A1 起止时间 | 成立 | 真实 Team 会话中 `team-leader`（137s，8 req）、`member-a`（35s，3 req）、`member-b`（19s，2 req）、`member-c`（13s，1 req）均具毫秒级 `startedAt` / `completedAt` 及工具 `timeSeconds`；3 名成员在 +127s 左右并行起步，整体跨度 162s；无结束时间的 `user` 等记录按瞬时事件处理；不触发 R-01 |
| A2 token 用量 | 成立（保留降级） | 真实会话 14/14 次模型请求均带 `usage`（`total` / `output`）；`agent-loop` 与 `behavior-edge` fixture 中 `usage` 为空，因此保留 `tokensKnown=false` 时显示「无 Token 数据」的降级 |
| A3 成员间消息 | 已升级（从工具调用路由提取） | 原始 OTLP 轨迹不含独立消息投递 span，但成员调用 `send_message`（`to` / `targets` / `to="*"`）、`group_send_message`、`verify_task`（`decision`）与 `create_task`（`depends_on` / `depended_by`）的原始工具入参中带有完整路由关系；已在 `replayTimeline.ts` 零正文拷贝提取 5 类有向交互边并在真实 4 成员点对点互审会话 `web_1a22f4480da_dda8bd991125` 中实测渲染出 10 条双向独立曲线与胶囊 |
| A4 实时窗口只读消费 | 成立（需修正传参） | `TrajectoryPanel.tsx` 已通过 `subjectViewCacheRef` 产带 checkpoint 与 v2 reducer 状态的 `subjectSnapshots`，舞台直接只读消费即可，不触碰传输逻辑 |

## 实施要点与设计偏差

| 主题 | 实际做法与设计对照 |
|---|---|
| 签名修正（偏差 1） | 设计草案为 `buildReplayTimeline(groups)`。实际实现为 `buildReplayTimeline(groups, snapshots, { eventRecords? })`：直接消费宿主已算好的 `subjectSnapshots`（避免重投影丢失 checkpoint 与 v2 状态），并扫描 `eventRecords` 中的 `member_spawned` 生命周期 span 为未发起模型请求的静默成员（如 `member-d`）补齐初始泳道与创建时间 `spawnedMs` |
| 按泳道判空（偏差 2） | 无模型记录但存在生命周期 span 的成员保留在 `lanes` 中并显示为 `idle`，不因单个泳道无时间信息而置灰整个舞台；仅当全局没有任何带时间戳的活动时 `hasTiming=false` 并置灰入口 |
| 纯函数隔离 | `replayTimeline.ts`、`replayFrame.ts`、`replayClock.ts`、`replayDetail.ts` 均不依赖 React、CSS module 或浏览器 API，由新增的 `npm run test:trajectory-replay` 独立打包测试 |
| as-of 投影与不变量 | `deriveReplayFrame(timeline, playheadMs)` 为纯函数，前进/后退拖动到同一时刻输出一致（INV-1）；`playheadMs` 越界及 `NaN` 钳制到 `[0, totalMs]`（INV-2）；成员一旦出现错误活动，其后所有播放头保持 `error` 终态（INV-3）；每泳道建立 `WeakMap` 索引并二分查找，活动流限最近 8 条 |
| 播放时钟 | `advancePlayhead` / `seekPlayhead` 通过入参 `deltaWallMs` 注入时间；支持 `1× / 2× / 5× / 10×` 倍速、超过 5s 的空档跳过空闲、到达终点自动暂停；页面隐藏时暂停且不补播丢失时间 |
| 隐私默认（D-05） | 时间线与帧读模型仅保留活动类别、工具名（剥离 `·` 后的参数）与状态，不含提示词与推理正文；底部「显示详情」开关与右侧成员洞察卡中的「输入 / 输出」抽屉均默认关闭/折叠，用户主动展开后才通过 `replayDetail.ts`（`replayDetailText` / `replayMemberIO`）按当前播放时刻 `playheadMs` 只读截取对应输入、思考与已返回的输出（不提前泄漏未来步骤结果） |
| 最小侵入接入 | 仅在 `TeamTrajectoryWorkspace.tsx` 新增可选 `replayStage` prop（+5 行），并在 `TrajectoryPanel.tsx` 用 `useMemo` 传入只读 `{ sessionKey, snapshots, eventRecords }`；舞台打开时通过 `createPortal(..., document.body)` 以全屏影院剧场浮层渲染，不改 `TrajectoryPanel` 传输逻辑与静态归档复现 |
| 现代编辑风双视图舞台与可插拔渲染器 | 对标 Apple / Claude 现代浅色编辑风设计，完全遵循 `frontend/AGENTS.md` 约束，100% 复用宿主 `var(--color-*)` / `var(--effect-*)` 语义 token（0 硬编码色值、无 `--dsw-*` 暗黑霓虹覆盖、Chrome 107 兼容）。顶栏采用 3 区排版（左侧标题与实时态势旁白、居中 macOS 风格分段切换器「协作图谱 \| 时间泳道」、右侧带极简细线图标的 4 项 KPI）：1）默认**协作图谱**（`ReplayGraphTheater`）：浅灰微点阵画布、Leader→Specialist 像素对齐平滑贝塞尔流光曲线与浮动任务徽章、Bento 成员卡片（全名无截断、角色与加入时间、活动进度条、Token 占比/步数/活跃时长与内嵌 6px 个人微时间轴），底部附同步时间标尺与并发度 Sparkline；2）**时间泳道**（`ReplaySwimlaneTheater`）：支持一键「聚焦协作期」缩放消除前置单 Leader 空白段，全览模式以「待编排 · +时间 加入」柔化轨替代死白；3）`replayIcons.tsx` 按工具类别映射极简细线图标（终端、任务清单、文档、检索、星芒等）；4）右侧边栏新增**成员洞察遥测卡**（活跃耗时、Token 占比、推理/工具次数、已调用工具胶囊），任务卡片支持点击直接跳转到最新状态流转时刻，活动流支持按选中成员过滤 |
| 多轮无状态审查收口（5 轮，共修复 28 项实质性 Bug） | 经历 5 轮全新无状态只读子代理审查与修复（R1: 14 → R2: 7 → R3: 6 → R4: 1 → R5: 0 实质性 Bug）：修复入口按钮 CSS 类名失配、图谱 60fps 布局回流抖动、事件流聚焦状态竞态、运行中/聚焦步/带推理无输出步 I/O 错配与空串短路、任务完成时间超出 `totalMs` 与同毫秒状态倒退、合成 `failedTurnCells` 缺失错误活动、书签针被父轨道指针捕获吞掉、Esc 穿透宿主诊断选区与 `Tab` 焦点陷阱、矮视口右侧边栏溢出裁切、窄屏图谱卡片挤压、末端瞬时标记右缘裁切、实时流 `totalMs` 缩小时播放头未同步 clamp，以及 `summarizeLaneTelemetry` `WeakMap` O(log A) 索引优化与关闭态轻量短路检测 |
| 点对点交互边与自适应 Mesh / Hub 拓扑（增量增强 + 5 轮无状态审查修复 27 项 Bug） | 在不改变后端协议与归档 v3 的前提下，通过纯函数 `extractInteractions` 从 `send_message`、`group_send_message`（含参数截断/缺省兜底）、`verify_task`、`create_task(depends_on)`（含内联 `member` 对象）的路由字段提取 `message` / `broadcast` / `handoff` / `review_pass` / `review_reject` 5 类有向交互边（严守 D-05 隐私边界，过滤失败工具调用，维护按时刻回溯的任务所有权历史 `assigneeAt`、首轮完成交接因果与歧义名称哨兵）。`ReplayGraphTheater` 升级为自适应双拓扑：3–5 节点且存在点对点/交接/评审交互时自动切换为**网状协作（Mesh）**环形/菱形布局，6+ 节点默认星型并支持 2 列外环中庭 Mesh 切换，右上角提供一键切换；双向边采用右手垂直偏移二次贝塞尔曲线（Hub 右通道、Mesh 纵轴与外列中庭通道均做非对称 `t` 防胶囊碰撞与 `min-width: min-content` 防窄屏塌缩）、Chrome 107 兼容的每类型 `currentColor` SVG `<marker>` 箭头、`key={geom.d}` 流光粒子，以及带 `aria-label` 与 `:focus-visible` 的可点击中点胶囊。本增量历经 5 轮全新无状态审查收口（R1: 12 → R2: 9 → R3: 5 → R4: 1 → R5: 0 实质性 Bug） |
| 4 项深度打磨增强（9 轮无状态审查修复 28 项 Bug 至 0） | 针对审视出的 4 项实质性体验与工程短板完成纯前端升级：1）**任务看板工具调用兜底与严格评审计票策略**（`replayTimeline.ts`）：`collectToolTaskEvents` 为缺失 OTLP `task_*` span 的任务（如真实会话中的 `perf-final`）从已落定的非报错 `create_task*` / `claim_task` / `member_complete_task` / `verify_task*` 恢复流转并在 `[startedAt-2s, endAbs+2s]` 与同 `assignee` 条件下与 OTLP 1-to-1 去重；`collectReviewPolicy` 完整对齐 OpenJiuwen 的结构化 `reviewer` 对象数组、`update_task(reviewer: [])` 清除与 `reviewer: null` 保留、多评审投票计票（优先 `rawOutputDetail` 结构化多池 JSON，次选文本计票，兜底同轮最新投票与 `inspector` 数值评分均值 `>= 0.85` 判定、同轮 `fail→pass` 重投及 `maxTallyReviewers`），`tasks` 作为任务完成/认领时刻唯一事实源，`running` 状态工具调用一律不触发任务完成或交接；2）**`O(E log K)` 交互边帧索引**（`replayFrame.ts`）：为每个有向点对建立 `WeakMap` 预索引与二分检索，6,000 条交互单帧投影 ~6ms；3）**按需点对点对话线程（`A ⇄ B`）**（`replayDetail.ts`、`ReplayStage.tsx`）：点击图谱交互胶囊或泳道交互标记点打开对话线程卡，支持「双向 \| 单向」切换、实时流稳定键 `interactionStableKey`、抗 retention 漂移的绝对 epoch `ceilingAbsMs` 与默认折叠/未来消息体隐藏（D-05）；4）**选中聚焦淡化与泳道交互标记点**（`ReplayGraphTheater.tsx`、`ReplaySwimlaneTheater.tsx`）：选中成员或检视边时自动高亮相关节点/连线并淡化无关项（点击空白复位），泳道轨道渲染归并后的可点击菱形交互标记点。历经 9 轮无状态审查收口（R1: 8 → R2: 4 → R3: 1 → R4: 1 → R5: 4 → R6: 3 → R7: 3 → R8: 4 → R9: 0 实质性 Bug） |
| 文案与主题 | 复现/回放与本功能在文案上区分，UI 使用「播放 / 协作播放」（`trajectory.replay.*` 中英文键一一对应，`i18nLocales.test.mjs` 通过）；`ReplayStage.module.css` 100% 使用宿主 `--color-*` / `--effect-*` 语义主题变量，0 处硬编码色值与 `color-mix()`，本目录新增文件无 Huawei copyright 头 |

## 验证记录

| 验证 ID | 结果 | 说明 |
|---|---|---|
| SRS-V-01 | 通过 | `test:trajectory-replay` 验证 3 成员区间、瞬时事件、工具名剥离参数、输入不修改、Team 生命周期 span 静默泳道 |
| SRS-V-02 | 通过 | `test:trajectory-replay` 验证开始前全 idle、运行中状态与活动、结束后 settled、出错成员终态保持（INV-3） |
| SRS-V-03 | 通过 | `test:trajectory-replay` 验证前进/回退一致性（INV-1）、越界与 `NaN` 钳制（INV-2）、活动流上限与排序 |
| SRS-V-04 | 通过 | `test:trajectory-replay` 验证 1/2/5/10 倍速推进、长空档跳过、短空档不跳过、终点自动暂停与重播、拖动保态 |
| SRS-V-05 | 通过 | 单测验证 fixture 一致性；Playwright 实测在实时 Team 会话与导入 `team_archive.zip` 后均可正常打开并推进至 162s（`466,343 tok`） |
| SRS-V-06 | 通过 | 单测 + 真实页面 DOM 断言：默认 `trajectory-replay-detail` 数量为 0，勾选「显示详情」后渲染 4 条活动摘录 |
| SRS-V-07 | 通过 | 中英文键严格对称、`tests/i18nLocales.test.mjs` 7/7 通过；`ReplayStage.module.css` 0 硬编码色值与 0 `--dsw-*` 覆盖；页面实测无缺失 key |
| SRS-V-08 | 通过 | 既有 13 个 `test:trajectory-*` 套件全绿；`test:trajectory-host`（20/2）与 `test:trajectory-window`（55/5）已在 `upstream/develop` 基线确认属存量失败；`npm run build` 通过 |

## 遗留与边界

- **M2 暂缓**：单文件 HTML 导出按设计 D-04 留待后续独立设计，本次不包含。
- **大规模会话压测**：已对每泳道建立预排序与二分索引，尚未在接近 `MAX_TRAJECTORY_ARCHIVE_RECORDS = 200_000` 上限的合成归档上实测单帧耗时。
- **中英文用户文档**：待上游 RFC issue 确认入口命名与实验开关策略后按需补充。
