---
id: F_20261204_1130_duplex-error-coverage
title: 补齐全双工错误展示入口与诊断详情
type: F
author: yzdnh123
author_email: yzdnh123@gmail.com
modules:
  - jiuwenswarm/extensions/video_duplex/frontend
  - jiuwenswarm/channels/web/frontend/src/applicationPlugins
files:
  - jiuwenswarm/extensions/video_duplex/frontend/duplexFailure.ts
  - jiuwenswarm/channels/web/frontend/src/applicationPlugins/applicationFailure.ts
  - jiuwenswarm/channels/web/frontend/src/applicationPlugins/ApplicationFailureNotice.tsx
  - jiuwenswarm/extensions/video_duplex/frontend/duplexErrorDetail.ts
  - jiuwenswarm/extensions/video_duplex/frontend/duplexNoticePolicy.ts
  - jiuwenswarm/extensions/video_duplex/frontend/screenCaptureFailure.ts
  - jiuwenswarm/extensions/video_duplex/frontend/duplexReceiptLease.ts
  - jiuwenswarm/extensions/video_duplex/frontend/taskFullDuplexRuntimeStore.ts
  - jiuwenswarm/extensions/video_duplex/frontend/TaskFullDuplexRuntime.tsx
  - jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/index.tsx
  - jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/realtimeDuplexSession.ts
  - jiuwenswarm/channels/web/frontend/src/applicationPlugins/ApplicationTaskControls.tsx
  - jiuwenswarm/channels/web/frontend/src/applicationPlugins/taskProgressStore.ts
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/CompactTaskList.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/TaskPlanningPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
designs: []
design_note: 根据本次会话确认的分域状态诊断、普通用户原因说明和默认展开技术详情要求完善。
path_time: '11:30'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261204_1130_duplex-error-coverage.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: duplex-error-coverage
path_date: '2026-12-04'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261204_1130_duplex-error-coverage.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: e67d3220b3837c1e2f1a052fdf713758c9fbf47c
  migration_sha256: 12a9775649be16fa3da5c1c4ea136455c64b23f1b765344335a72b630ddcfe3c
- migration_source: .agents/agent-docs/features/F_20261204_1130_duplex-error-coverage.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: e67d3220b3837c1e2f1a052fdf713758c9fbf47c
  migration_sha256: 12a9775649be16fa3da5c1c4ea136455c64b23f1b765344335a72b630ddcfe3c
migration_source: .agents/agent-docs/features/F_20261204_1130_duplex-error-coverage.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: e67d3220b3837c1e2f1a052fdf713758c9fbf47c
migration_sha256: 12a9775649be16fa3da5c1c4ea136455c64b23f1b765344335a72b630ddcfe3c
---

# 补齐全双工错误展示

以下保留 11:30 首轮实施记录；旧字符串兼容与预格式化存储已由下方的后续迁移替代。

## 问题与实际决策

主链路已使用状态诊断，但运行时直接发布的启动错误、旧字符串格式化入口、任务卡片及任务控制失败仍存在旧展示路径，结果订阅续租失败仅记日志。

修改当前实际运行的 j6653-source 工作区，基线 b037cb2。诊断层按运行时、连接、输入、回应、播放、任务、历史、结果订阅、屏幕分别记录已观察状态；没有转移就明确说明未观察到转移。它用于解释错误，不替换已有生命周期控制，也不是强制约束所有转移的控制状态机。

所有已接入展示入口使用“状态、操作及转移、原因、影响”。原因通过中英文资源解释已知错误类别；未知错误使用所属领域的普通用户说明。服务原文、错误码和请求标识放在详情中。兼容 onError 回调的首参也是本地化摘要，第二参提供诊断文本。旧 describeDuplexError 改为相同格式，保留重复格式化保护。

运行时 publish 统一归一化直接发布的字符串错误，避免绕过 setter；新错误清除旧详情。任务失败优先展示结构化说明，即使服务缺少 error 字段也使用领域兜底。任务的 errorDetail 独立传递到 TeamTask；紧凑列表、看板卡片、任务控制失败弹层统一使用默认展开的详情组件。任务控制通过 ApplicationTaskControlError 传递插件生成的摘要和诊断，其他插件的原有错误处理不变。

结果订阅续租使用独立租约辅助逻辑：请求不重叠，失败时记录 subscribing/renewing 到 unconfirmed，持续失败只提示一次；恢复后允许报告新的失败，关闭后的迟到结果不再提示。正常关闭时 best effort 的退订失败不弹报错；遥测上传失败也不打断用户。

## 验证

- 全双工前端 Node 行为测试 215 项通过，覆盖协议错误、状态快照、兼容回调、续租失败与恢复、关闭后的迟到失败。
- 任务进度与控制、国际化检查合计 12 项通过；验证详情不混入摘要、详情更新清理、任务控制失败默认展开以及两套语言资源。
- 两个受影响页面入口 esbuild 打包通过，未运行仓库禁止的静态检查或格式化工具。
- 在运行中的 Vite 页面通过独立 Edge 会话注入受控错误：中文运行时提示、任务存储投影及默认展开的任务详情、请求标识、英文兜底正常，无页面异常。未制造真实模型、麦克风、屏幕或远程服务故障；此验证不能证明所有供应商错误语义都已准确分类。

## 后续约束

新增用户可见报错应通过结构化入口，原文只用于详情。未知状态或操作使用本地化兜底，不把内部代码标识放入普通用户说明。UI 以明确的运行生命周期为状态依据，超时不应自动解释为任务未执行或连接已断开。诊断白名单和长度限制沿用既有策略，不序列化整个 RPC 请求。

## 2026-12-04 后续迁移：以状态对象替代字符串展示协议

用户要求先完善状态图再继续修改。新增 [S_01_failure_states](../specs/jiuwenswarm/video_duplex/S_01_failure_states.md)，覆盖九个领域状态图、错误展示状态图和跨会话隔离时序图，共 11 张。图描述生命周期及错误捕获点，不宣称诊断记录层已经接管所有控制转移。

公共 applicationFailure.ts 定义版本化对象、类型判断、跨异常边界的 ApplicationFailureError 和格式化函数。ApplicationFailureNotice 在渲染时翻译对象，保留默认展开详情及技术状态/操作/原因码；状态 store 保留同一个对象并仅为按钮提示派生当前语言字符串。语言切换更新已有提示，不重新创建错误事件。

全双工回调及运行时统一改为 onFailure / setTaskFullDuplexRuntimeFailure。任务卡片直接保存 failure；failureContext 保存原服务端状态与翻译命名空间，避免 waiting_user 投影为 running 后丢失状态。控制器缺失与控制请求失败走相同对象链。修正原分类顺序，配置、能力与服务错误不会因为含 WebSocket 就退化为网络错误，结构化协议码优先于文本识别。

启动失败由 Session.start 在清理前捕获实际领域与操作：VAD 加载、播放初始化、麦克风权限、采集初始化和传输握手分别归属。运行时批次及会话归属过滤退出取消和创建会话的迟到失败；历史仍可保存旧记录，但不借用其它当前会话的状态解释失败。补齐帧编码和预览播放异常，连续帧编码失败只提示一次，成功后重置失败周期。

已删除 duplexErrorMessage.ts 与 describeDuplexError、媒体的 onError 字符串回调、旧运行时字符串 setter，以及上一轮预格式化任务展示组件。诊断提取 duplexErrorDetail.ts 和原生屏幕异常分类 screenCaptureFailure.ts 是保留的新机制边界；协议或模型回执中的技术错误原文仍保留，并不等同于旧用户展示格式。

### 当前验证

- 全双工前端 219 项通过；任务控件、任务投影和 locale 检查 12 项通过，共 231 项。状态图契约测试同时校验九个域的图中状态与代码声明一致。
- 两个受影响入口 esbuild 打包通过，未运行静态检查或格式化工具。
- 实际 Vite 页面在独立 Edge 会话验证：已显示错误在 zh/en 切换后原地更新，诊断不进入普通用户说明，默认展开详情正常，文字前缀不能绕过，无页面异常。
- 11 张 Mermaid 图逐一解析并渲染成功，并导出离线 SVG 图册 HTML。
- 仓内 TypeScript/TSX/MJS 搜索未发现旧模块、旧 formatter、旧运行时 setter、旧展示组件调用；全双工生产代码没有 onError 或 setError 字符串展示路径。
- 未制造真实供应商、屏幕和麦克风故障；设备阶段使用受控替身验证，第三方未知错误仍通过领域说明兜底。

### English change note

Duplex errors now travel as versioned state snapshots instead of translated strings. Existing notices and task cards retranslate in place, preserve raw diagnostics in expanded details, and reject stale run failures. Startup failures keep the actual audio/input stage before cleanup. All existing duplex consumers have migrated and the legacy user-facing formatter/string callback paths have been removed. Provider diagnostics and text classification fallback remain for protocols that do not supply typed errors. Validation covers 231 tests, page-entry bundling, the running browser UI, and rendering all 11 diagrams; real device/provider fault coverage remains outside these controlled checks.

## 后续展示调整：原因正文与诊断分层

按用户最新要求删除影响文案及其双语资源。主提示与按钮错误提示只显示本地化原因正文，不加“原因”前缀；状态、操作及转移移到详情内，继续默认展开，技术原文和内部标识保留在详情中。数据模型、原因分类和会话隔离规则沿用前述契约。

当前验证：全双工前端 220 项、任务控件及国际化 12 项，共 232 项通过；入口打包通过。实际页面验证原因正文、详情默认展开、手动收起后隐藏状态、语言切换及无影响文案，无页面异常。11 张图继续成功渲染。

Presentation update: only the localized reason is shown in the summary, without a Reason label. State, operation and transition are inside default-open details; impact text and its locale resources have been removed. All 232 related checks and entry bundling passed, with live browser validation of collapse and language switching.

## 后续转移格式：操作结果 → 后继状态

按用户要求，详情中的转移不再重复“前态 → 后态”，而显示本次操作的结果及后继状态。保留独立的状态行和操作行。新增 result 与 transitionConfirmed 可选字段，区分明确记录后继（含确实保持原状态）和缺少后继记录；后者显示“后继状态尚未确认”，移除原“未观察到状态转移”兜底。

启动失败继续在清理前捕获前态，清理后从实际 Session 读取所属域状态，例如“设备访问未获允许 → 已停止”。没有实际后态依据时不会按计划虚构转移，例如“通信发生异常 → 后继状态尚未确认”。分类结果标签描述所报告的操作结果，不将请求异常推断为后台任务必然失败。

验证：全双工前端 221 项及公共控件、国际化 12 项，共 233 项通过；两个入口打包通过。实际浏览器验证结果指向后继的格式、原因正文、默认展开与手动折叠、语言切换，无页面异常。11 张图继续成功解析和渲染。

Transition update: details now show “operation result → successor state”. An explicit confirmation flag prevents missing observations from being mistaken for unchanged state; startup cleanup supplies the actually observed successor. All 233 related checks and entry bundling passed, with live UI validation.

## 后续修复：后继规则与回执闭合

此前 result/to 展示仍依赖调用者显式填写后态，后续完成事件没有更新错误对象。现引入 DUPLEX_FAILURE_RULES 及稳定错误 id/revision/correlation：明确的本地后态按规则记录；通信、任务控制、历史保存等真实待确认路径登记具体观察事件；缺少规则或状态记录单独标记诊断缺口，移除通用后继未确认展示。

媒体按 response_id 回填，同一次 socket_error 后的 close 事件完成原错误；ASR 失败明确回到 capturing，回应失败明确结束至 idle。历史以会话及 event_id 保存跟踪实例，原事件落盘后回填 ready。订阅恢复更新同一条原记录。任务控制失败仅查询状态，不重发控制；原生控件显示后续 controlFailure，委派调用通过 job:/call: 与状态快照确认，退出取消按实际受影响任务查询。旧回应的 confirm 不改变当前新回应的状态。

同一提示使用稳定 toast id 更新并保留用户手动折叠状态；较旧 revision、旧运行批次、已关闭的提示和已被新错误替换的记录不会重新弹出。查不到外部结果时仍保留真实等待，不能将任务执行结果猜成失败或取消。

验证记录：全双工前端 232 项及公共任务控件/国际化 12 项，共 244 项通过。新增行为覆盖规则出口、诊断缺口、回应/任务/历史关联隔离、稳定错误原地更新、丢弃旧版本及关闭后不重开。实际页面使用受控 RPC 替身验证真实 TaskFullDuplexRuntime 和 ApplicationTaskControls：一次控制超时触发一次只读状态查询，未重发变更；查询确认 cancelled 后原弹层更新。媒体确认更新保留手动折叠，无页面异常。实际服务缺少回执的结果仍需等待服务恢复；未穷举真实供应商及设备故障。

English: executable failure rules and correlated follow-up observations now close the original diagnostic record. Confirmation states have explicit receipt/query exits, while missing instrumentation is reported as a diagnostic gap. Stable notice identity prevents duplicates and respects dismissal. A controlled browser integration verified one failed mutation followed by one read-only query and in-place cancellation confirmation. The related suite has 244 passing checks; real-provider fault coverage remains bounded by available receipts.

## 2026-12-09：静默处理空输入与可恢复通知

按用户要求，本轮忽略此前列出的两个剩余展示出口。新增 duplexNoticePolicy，只有明确的无人声、无有效音频、空输入缓冲或识别输入过短才静默，不创建用户可见失败对象；保留 realtime_input_notice_suppressed 诊断。真实权限、鉴权、配额、服务、网络、设备及音频格式错误优先保留提示，未知 ASR 错误不按空输入处理。语音服务的 empty_audio 语义可参考[官方错误说明](https://docs.volcengine.com/docs/doubao-voice/error-query-new?lang=en)，不推测供应商数字错误码。

空输入释放本轮识别等待并回到 capturing，允许已排队结果继续发送；旧输入回执及正在采集的新一轮输入不会被误清理，现有回应或播放不会被取消。启动确认前收到空输入不拒绝握手，也不取消真正的启动确认超时；静默事件不污染后续真实故障的原因缓存。

已无活动回应的取消回执静默。已有回应导致的冲突继续沿用有上限的恢复策略，恢复期间不弹错，耗尽本轮重试预算后只提示一次。明确的屏幕选择取消或选择超时静默并保留诊断；含糊的 Permission denied、系统策略或设备失败仍提示，只在 getDisplayMedia 阶段应用选择器规则。

验证：全双工前端 241 项、公共任务控件和国际化 12 项，共 253 项通过；两个受影响入口 esbuild 打包通过。覆盖空输入队列释放、新旧输入隔离、恢复预算与去重、回应结束、启动确认、真实故障保留及选屏分类。当前页面服务未运行，未进行本轮浏览器页面复测；未制造真实供应商或设备故障。未运行静态检查或格式化工具。

English: explicit empty-input outcomes and recoverable response conflicts are now quiet while diagnostics remain available. Hard faults take precedence over empty-input matching. Cleanup preserves active/newer turns and lets queued work resume; exhausted recovery reports once. Explicit screen-picker cancellation is quiet, while ambiguous permission denial stays visible. All 253 related checks and both entry bundles passed; the stopped page service prevented a new browser check.

## 2026-12-09：按状态与操作生成具体原因摘要

此前状态机只充分参与详情，主摘要仍按通用 FailureCode 选择固定领域句，导致已知操作和确定结果被泛化。现为所有状态规则登记的操作补齐双语专属说明：未知根因也指出识别、音频播放、首帧、编码、任务控制、历史保存或订阅等具体环节；已知原因结合操作解释，不向用户暴露内部操作标识。未登记操作继续保留领域兜底，不编造根因。

DuplexFailureState 捕获受控 reasonKey，识别缺少服务地址/密钥/模型、麦克风权限/不存在/不可读、浏览器音频能力、图像能力、启动超时、服务密钥拒绝、额度不足/频率限制、音色及音频格式等具体语义。结构化硬故障优先，诊断文本只映射已知语义。实时模型相关建议限制在媒体服务域，避免把后台任务服务的额度错误解释成实时语音额度不足。

明确的任务 failed 显示执行失败；重复调用保护和结果播报重试耗尽分别说明停止提交或停止自动播报，不暗示后台任务失败。控制超时不建议重发变更。确认更新按同一失败记录的 revision/resolution 和后继状态显示已取消、已完成、连接就绪/关闭、历史保存成功、订阅恢复/停止，不继续停留在等待文案；原原因和技术诊断仍在详情。未更改静默策略与此前暂缓的两个出口。

验证：全双工前端 249 项、公共任务控件及国际化 12 项，共 261 项通过。新增覆盖所有登记操作的未知原因双语回退、具体设备/配置原因、明确任务失败与控制待确认、重试耗尽、硬故障优先、媒体/后台服务建议隔离，以及确认更新不遗留等待文案。两个入口 esbuild 打包通过，未运行静态检查或格式化工具。独立 Edge 会话在当前运行的 Vite 页面验证实际运行时提示：地址缺失、中文切英文、原因正文不含请求标识、默认展开详情、控制超时原地更新为已取消，以及明确任务执行失败；无页面异常。真实供应商及物理设备故障未逐一触发。

English: summaries now use operation-specific bilingual explanations and controlled semantic reason keys, with confirmed outcomes taking precedence over ambiguous wording. Task execution failure, pending control results and exhausted announcement retries are distinguished. Correlated confirmations update the original summary without discarding diagnostic history. All 261 related checks and both entry bundles passed. The running Vite UI was verified in Edge for language changes, specific configuration guidance, expanded diagnostics, cancellation confirmation and terminal task failure; real-provider and physical-device fault coverage remains limited.

## 2026-12-09：修复分类依据与音频细分的三处遗漏

复核额外样例发现：完整诊断字符串中的 request_id=trace-401 会触发鉴权分类，通用 invalid_request_error 先于 HTTP status=401 返回参数分类，且 parameter/unsupported 会阻止音频格式原因细分。新增三组回归在修复前复现，原有通过测试并未覆盖这些组合。

新增 duplexErrorFacts，原因分类与静默判断共用受控原因字段；诊断编号及已格式化字符串中的已知上下文字段不参与分类，原始详情继续保留。裸数字不再作为文本 HTTP 状态，明确 HTTP/status/code 才有该语义。HTTP 401/403/429/5xx 及明确结构化硬故障优先于通用参数封装。音频格式、无效 Base64、采样率不支持可细分 unknown/parameter/unsupported，仍保留真实鉴权、额度、服务及连接故障的优先级。同步防止空音频的诊断编号导致静默规则误判，不改变用户要求保留的其余展示结构。

验证：全双工前端 253 项及公共任务控件、任务投影、多模态配置、国际化 117 项，共 370 项通过；两个页面入口 esbuild 打包通过。新增覆盖对象/已格式化字符串/带引号编号，顶层和嵌套 HTTP 状态、数字供应商码、HTTP 文本与通用参数码的组合，以及音频细分双语与硬故障保护。当前 Vite 页面中以实际媒体事件入口注入受控回执，验证编号只在详情、401 鉴权提示、音频格式中英文及空音频静默，无页面异常。未制造真实供应商或物理设备故障，未运行格式化或静态检查。恢复提示的常驻错误样式及此前约定的两个出口不在本次范围内。

English: cause classification and quiet-input policy now share whitelisted facts, excluding diagnostic IDs while retaining them in details. Explicit HTTP hard failures outrank generic request envelopes. Audio format details refine generic parameter/capability failures without hiding hard faults. All 370 related checks and both entry bundles passed, with controlled media-event verification in the running browser UI.

## 2026-12-09：提交前调整与目标分支适配

按用户最新要求，详情默认收起，手动展开后同一记录确认更新保留展开状态；历史记录中的默认展开验证仅对应当时版本。提交以最新 develop 和 releases/0.2.11 为基线，沿用上游 realtimeDuplexSession.ts 共享模块与 qwenOmniSession.ts 兼容导出，保留 vLLM-Omni 的握手、服务端工具、播放确认、音频采样率及可选密钥配置，不携带此前未合入的模型目录提交。

本次 PR 关联 GitCode #8043，范围为错误提示与配置反馈完善；未把真实供应商故障或该 Issue 的全部触发条件验证完成作为结论。适配后的 develop 分支全双工测试 258 项、公共控件/配置/国际化 119 项通过，Vite 生产打包通过。

English: details are now initially collapsed, and confirmation updates preserve manual expansion. Target-branch adaptation retains the upstream shared session module and vLLM-Omni support, including optional credentials. The PR relates to GitCode #8043 without claiming exhaustive reproduction of the issue. The develop candidate passed 377 checks and a Vite production build.

提交前验证补充：develop 与 releases/0.2.11 两个独立工作区各通过 377 项相关测试及 Vite 生产打包；详情默认收起，手动展开状态由同一错误记录保留。
