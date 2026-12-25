---
id: F_20261103_1106_app-market-containers-and-editing
title: 应用市场浏览器容器与编辑会话
type: F
author: default
author_email: default
modules: [jiuwenswarm/channels/desktop/electron, jiuwenswarm/channels/web/frontend, jiuwenswarm/extensions/app_market]
files: [jiuwenswarm/channels/desktop/electron/app_market_windows.cjs, jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx, jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPage.tsx, jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketAiRoles.tsx, jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketPanel.css]
designs: []
design_note: 用户明确授权初步本地实现，无独立设计文档。
path_time: '11:06'
path_time_note: 保留正式原稿稳定 ID 中的原分钟精度，不采用本次迁移时间。
path_date_note: 原稿固定 Git 的 id 字段明确记录原日期与分钟；来源见 migration_revision / migration_blob。
path_topic: app-market-containers-and-editing
path_date: '2026-11-03'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/app-market-implementation.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 3e714985fb0241894480516bc4249483984111bd
  migration_sha256: b0f8736c04dcaba2901561df4e329f529ff968dff3fa68192ce8121a4c73eadb
- migration_source: .agents/agent-docs/features/app-market-implementation.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 3e714985fb0241894480516bc4249483984111bd
  migration_sha256: b0f8736c04dcaba2901561df4e329f529ff968dff3fa68192ce8121a4c73eadb
migration_source: .agents/agent-docs/features/app-market-implementation.md
migration_revision: 3cfce925994b2c0743ef2ffb0abf1932752fca66
migration_blob: 3e714985fb0241894480516bc4249483984111bd
migration_sha256: b0f8736c04dcaba2901561df4e329f529ff968dff3fa68192ce8121a4c73eadb
---

# 应用市场浏览器容器与编辑会话

应用市场原入口复用聊天文件预览逻辑，受会话布局和 headless 设置影响。改为应用专属容器，避免将应用页面生命周期绑定到聊天会话。

## 最终实现与边界

- Web 使用右侧 sandbox iframe 面板，按 app_id 复用实例；收起或切走市场只隐藏，保留页面运行状态。应用需要允许 iframe 嵌入，不绕过浏览器安全策略。
- Electron 使用独立 BrowserWindow，按 app_id 复用 persist 分区。采用 WorkSwarm 图标与标题，不显示任务栏按钮；最小化后从市场恢复，不重载页面。初版按用户选择只保留独立窗口；后续“编辑”入口的局部替代见下方修订，常规“打开／恢复”仍使用独立窗口。
- 市场停止或删除成功后只关闭对应页面；停止失败保留页面，窗口清理错误不回滚已成功的服务停止。手动关闭页面不停止服务。
- 入口缓存与页面跳转分离，导航代次保护并发取消/完成；保留原生 POST 及弹出页正文、Content-Type/boundary 和 referrer。
- 浏览器容器不负责游戏存档或 NPC session 生命周期。Web 与 Electron 存储不合并；同源规则和服务端口变化限制见当前契约。

当前接口与不变量见 [S_01_app-market-browser-containers](../specs/jiuwenswarm/channels/desktop/app-market-browser-containers.md)。未新增依赖或服务端生命周期。

## 验证

最终分端实现通过独立标准审核，无阻塞发现。定向行为验证包括窗口/browser panels 19 项、前端组件/文案 24 项、桌面契约 44 项，共 87 项。用户已验证 Web 展示；本地源码启动检查确认对应进程与端口，未构建安装包。

真实任务栏分组、最小化动画、跨进程存档、真实 POST 收包和 macOS/安装包运行未作专项验证。完整开发过程与运行证据保留在工作区外，不作为提交内容。

## 2026-11-06 Web 展开布局修订

原展开按钮仅隐藏列表，仍受扩展页标题区约束，导致顶部留白。按用户要求，仅在既有展开状态下使用固定定位覆盖整个浏览器页面视口，并去掉面板外框和圆角；保留工具栏以恢复分栏、收起或关闭。复用现有 ResizeObserver 同步 iframe 边界，不修改页面实例、存储或 Electron 窗口逻辑。

验证基线为 origin/feat/app-market 的 fb39204c5；本次仅修改布局样式和契约/开发记录。`npm run test:app-market` 的 23 项组件测试通过，覆盖展开切换、隐藏/恢复、模态遮挡和页面生命周期；这些测试不验证 CSS 像素布局，尚未进行真实浏览器布局验证。

## 2026-11-06 应用编辑会话入口

按用户确认同时支持 Web 与 Electron：卡片“编辑”复用启动和页面注册流程，待应用运行后通过既有新会话入口预填名称与源码路径，展开工具侧栏中的应用页签，不发送消息。预览关联作为 sessionStore 的本地展示状态，在正式会话创建的统一入口迁移，与一次性模型 metadata 分离。新会话路由的默认收起逻辑仅在无应用预览时执行，避免覆盖编辑入口的展开意图。

Web 复用已有 iframe；Electron 将独立窗口改为 BaseWindow 承载 WebContentsView，以便将同一原生页面移入主窗口，保持 app_id、持久分区及运行中页面状态。继续复用原导航、POST、权限、关闭和最小化逻辑，不接入会话自动化浏览器。ExpandedPanel 只新增可选附加页签插槽，应用状态与容器仍由应用市场模块负责；编辑侧栏不重复绘制市场工具栏。

验证基线为 fb39204c5 加本地候选。应用市场组件 30 项、文案 4 项、Electron 页面与浏览器注册 21 项、桌面契约 44 项、草稿/正式会话迁移 2 项通过。Web 实机验证点击编辑后进入新会话并展示2048与源码提示，放大可占满页面并恢复分栏，未发送消息或操作棋盘。iframe 层级随承载面板同步，避免被工具面板全屏层盖住；监听祖先样式变化并排除 iframe 自身样式写入，避免观察器自循环。Electron 原生冒烟验证视图挂载、尺寸与隐藏、往返独立窗口、WebContents 身份不变及销毁清理通过；证据位于工作树外 issue-evidence/app-market/edit-preview-20261106。完整 Vite 前端构建通过（存在既有大包与动态导入提示），最后的视口层级与离开市场取消跳转修正另经组件打包和回归验证；尚未进行完整桌面会话 UI、macOS 或安装包验证。编辑预览关联仅在当前前端运行期维护，刷新后从市场重新进入。

### P2 修复与编辑预览重载

标准审核发现：独立窗口手动 X 后原生页面已销毁，前端按运行实例的登记仍存在；返回原编辑会话时原视口接口仅返回 false，造成持续空白。修复复用既有 openMarketApp：编辑预览挂载前先读取实例并确保原生页面存在；只在就绪后挂载视口。已有页面复用，关闭后的页面按当前入口重建并沿用持久分区。恢复失败清除当前会话关联并提示，不新增页面查询 IPC，也不将正常隐藏的 false 误判为故障。

用户补充编辑时需频繁重载，增加顶栏刷新操作：应用模块提供动作，工具面板只增加可选通用 actions 插槽。Web 重新导航现有 iframe 至入口，Electron 新增受信 reloadMarketApp IPC 调用现有 WebContents.reload；不启动/停止服务、不新建会话、不清存储。页面内存态会重置，Web 的应用内子路径会回到入口。

本轮定向验证：应用市场组件34项、文案4项、Electron容器/注册22项、桌面契约44项、会话迁移2项，共106项通过。新增覆盖手动关闭后恢复、等待就绪后挂载、恢复失败移除关联及两端连续重载；真实Electron恢复冒烟验证手动关闭→重建→同一持久Session→两次加载完成→清理通过，证据为工作树外 native-preview-recovery-smoke.cjs / native-recovery-result.json。普通Web已实机验证编辑会话内连续点击刷新两次，应用重新加载且会话源码提示和页签保持；本轮未重跑完整构建、macOS或安装包测试。后续独立标准复审另行记录结论。

### 真实空会话、来源项目与刷新实例隔离

用户确认编辑入口应直接进入已创建但没有消息的会话，并归属应用来源会话的原项目，替代上一版最终停在新建草稿欢迎页的体验。读取市场已有 source_session，通过 projectRegistryClient 查询来源会话 metadata 与项目；当前选择的其他项目不参与归属。来源会话/项目不可读或项目已隐藏时明确失败。App 复用原本为应用插件即时创建会话的既有实现，将其更名为 ensureConversationSession，不复制 session.create/注册/迁移流程；未发送草稿随真实会话迁移。ChatPanel 仅新增通用 conversationCreated 展示参数，应用业务留在 App/市场模块，不伪造消息触发普通布局。

修复复审新增的刷新 P2：在真正调用 Web/native 重载前，使用既有 hasAppMarketView 核对 app_id 与 instanceId；过期关联直接拒绝并提示，不能重载同应用的新实例。未新增 IPC 或替代事实源。

本轮验证：市场组件40项通过（含Web/Electron旧实例刷新拒绝、原项目与work_mode选择、来源删除/项目缺失/隐藏的失败分支）；文案4项、草稿迁移2项通过。ChatPanel 定向行为测试验证真实空会话使用底部输入框，消息数组仍为空。已有原生恢复/重载22项、桌面契约44项代码前提未变，沿用上一轮证据。组件测试打包包含当前市场代码；ChatPanel/App以既有buildTopicStarterModelHandoff构建并定向测试，无tsc/格式化。

实机普通Web点击2048编辑，进入真实 /chat/web_1a1b01ebdd3_452df446f662，普通会话标题与底部输入框出现，应用在右栏。后端核对来源与新会话 project_id 均为 default，work_mode均为work；新会话 history.jsonl 为0字节，未发AI消息或操作游戏。该原应用未属于2048命名项目，因此非默认项目场景使用定向替身验证。完整最终Vite构建、完整Electron会话UI、macOS/安装包仍未重验。


### 固定编辑会话与取消交接（2026-11-06）

用户新增每个应用固定编辑会话的要求。本轮替代前述每次创建和 new 草稿迁移路径，删除前端来源项目解析 helper 与不再使用的预览迁移改动。应用市场私有 AppEditorSessions 按应用串行处理查找/创建/绑定；清单新增可缺省的 editor_session_id、editor_create_token，重新发布保留。通过注入的 Core client 和既有 fetch_agent_unary 获取会话/项目、创建会话，Gateway 不导入 Core runtime 或访问用户会话文件。正常恢复不依赖来源；仅 NOT_FOUND 重建，临时错误保留绑定。清单原子替换并传播保存错误，创建期间应用删除不会复活清单。创建令牌用于同一 Core 进程内超时重试；它不是跨 Core 重启的事务日志，极端创建成功但绑定未落盘并同时 Core 重启的情况仍可能留下未绑定空会话。

前端直接等待持久会话结果，再走既有会话恢复链，首次预填未发送编辑输入，之后不覆盖草稿/历史。复审 P2 的根因路径已移除：不再进入 new/改写当前项目；市场意图撤销后忽略结果，恢复队列在执行前及 session.switch 后再次校验 canActivate，避免晚到响应强制切页。后台完成但未展示的会话保持已绑定，下次点击恢复。

定向验证：市场组件 40 项（含实际 App 编辑回调结合挂载市场的 Web/Electron 离开取消、旧会话草稿保留）、文案 4 项、后端编辑绑定/发布/运行/配置 34 项通过。首次 Python 测试使用系统默认编码导致既有中文 HTML 夹具失败，设置 PYTHONUTF8=1 后通过；未修改该既有用例。后续实机和独立审核另行补充。

用户补充预览关闭后缺少恢复入口。标题栏通用 headerActions 插槽承载市场私有 AppMarketEditorAction，按 app_market.list 的持久 editor_session_id 识别关联（页面刷新同样有效），恢复已有实例或先启动，复用与市场相同的 openAppMarketView，不创建会话。关闭展示关联不影响持久绑定；普通会话无按钮。新增5项两端恢复、停服启动和取消/无关联测试通过，市场组件共45项。实机已验证两次市场编辑回到同一 web_1a1b03d91fe_ee3fe288ee20，项目2048，未发送消息。

最终普通 Web 实机验证：刷新已绑定编辑会话后标题栏按钮仍出现；点击恢复预览，点击页签关闭后按钮仍保留，再次点击恢复同一会话的2048预览。持久清单绑定与后端 metadata 项目 proj_eb670372（2048）一致，历史无消息。截图留在工作树外 editor-preview-reopen.png。服务来源均为 feat/app-market 的 fb39204c5 加本地候选；前端5173、Gateway19000/19001、AgentServer18092，沿用源码虚拟环境。


### 首次编辑提示交接 P2 修复（2026-11-06）

独立标准审核覆盖37项候选，确认一项P2：运行中应用首次编辑连点，或取消首次进入后重入，首次 created:true 响应因意图取消而被丢弃，后续 created:false 不预填源码提示。此次按应用合并前端在途 Promise；请求成功时先初始化新会话自身的草稿，再独立判断是否导航。无需新增后端字段、RPC、持久事务或提示交接协议。仅在 created:true 且该会话尚无 ChatRuntime 时预填并建立 runtime；已有 runtime（包括主动清空输入）不覆盖。取消不触碰当前会话/新任务草稿，但保留目标会话的本地输入供重入。请求无论成功失败均移出 Map，重试可以重新发起。

本轮在修改前先核对并打开既有源码 Web：feat/app-market 基线 fb39204c5，5173/19000/19001/18092 监听进程均来自同一工作树和 .venv。fetch/ff-only 确认远端无更新。修复后市场组件51项通过，新增6项覆盖Web/Electron实组件连点合并、取消完成后重入、其他草稿隔离、已有/主动清空草稿保留、失败后重试，使用真实 chatStore 和实际 App 回调。独立审核结论仅适用前一候选；本轮修复尚未独立复审，未提交/推送。

## 2026-11-24 已安装应用导航与资源采样修订

应用广场排在我的应用之前，默认进入我的应用。点击运行中卡片复用现有应用页面，卡片菜单提供查看详情。详情页等待打开结果，失败时保留当前位置供重试，成功后回到列表。卡片显示描述首段，详情展示后续段落、引用和 HTTPS 来源。两个固定页签使用各自的测试 ID。

Electron 本机读数与服务端应用内存分别按各自的请求结果更新。若等两路一起返回，服务端超时会延后本机读数和告警。桌面应用内存采样随市场订阅启停，普通 Web 共用一次服务端资源请求。

Windows 下运行 `npm run test:app-market`，86 项通过。组件测试覆盖服务端采样挂起期间本机告警继续更新、详情页打开失败后成功重试及固定页签定位。Electron IPC 与服务端请求使用替身，未进行真实窗口联调。

## 2026-11-25 页面留白、页签回主页与 AI 角色排版修订

应用市场列表页保留「应用」页头，并补充副标题「Swarm 应用的管理和监控」（参考技能页）。AppMarketPage 继续根据详情与运行页状态控制页头：进入应用详情或打开运行中的应用页面时收起页头，回到列表（包括再次点击「我的应用」）后恢复。AppMarketPanel 通过 onDetailChange 与 onApplicationOpenChange 上报两种页面状态。详情页同步去掉最外层卡片的描边、圆角和底色，内容直接铺在页面上，避免详情与列表之间再套一层框。

「我的应用」页签在已选中时不再空操作：点击会收起运行中的应用面板（Web iframe 与 Electron 视图只隐藏、不关闭，服务继续运行），同时退出展开态和详情；切换到「应用广场」仍按原逻辑收起。

详情页 AI 角色改为按组自适应：列数取组内角色数并封顶 4 列，窄屏由 auto-fit 自动降列，同行卡片等高；team 组增加边框与中性底色容器，角色卡片标签行增加「团队」标记并保留「队长」，agent 组不显示团队标记。

验证：Windows 前端 `npm run test:app-market` 92 项通过（rebase 到 develop 后基线 90 项；新增 2 项覆盖 AI 角色列数/标记与运行页隐藏页头，改写页面页头和页签收起断言）。组件测试只验证行为与内联样式属性，未运行 tsc、ESLint、Prettier，未做真实浏览器像素级布局或 Electron 实机验证。

## 2026-11-26 应用广场与我的应用搜索、来源筛选

参考技能页在应用市场工具栏增加一个共用搜索框（`ui/PageToolbarSearch`），两个页签使用同一关键字。我的应用是本地清单，按应用名称和描述直接过滤，不发请求；应用广场由 Hub 分页返回，因此通过既有 `app_market.market_list` 的 `query` 参数做服务端搜索，后端无需改动。

广场输入按 300ms 防抖合并请求，关键字实际变化时回到第 1 页；用 `appliedMarketQuery` 记录已生效关键字，清除关键字或在同一关键字下重新进入页签不会重置页码。结果为空且有关键字时显示「没有匹配项」，无关键字时保留原有空列表文案。搜索框位于 `!detailOpen` 区域内，进入详情或运行中的应用页面时随工具栏一起隐藏。

「我的应用」另增加来源筛选（`AppMarketSourceFilter`，复用技能面板的 `FilterDropdown`），选项为全部应用、Hub 应用、本地应用，只在「我的应用」页签显示。Hub 应用转为本地后 `source` 为 `local`，缺失 `source` 按清单默认值视为本地，因此「本地应用」取非 `hub` 的补集。筛选与搜索叠加生效；筛选或搜索任一激活且结果为空时显示「没有匹配项」。

验证：Windows 前端 `npm run test:app-market` 92 项通过（基线 88 项），新增 4 项覆盖我的应用本地过滤、无匹配文案与清除恢复，广场三次连续输入只发一次请求并回到第 1 页、参数为去空格后的 `query`，来源筛选三态切换与广场页签隐藏，以及来源筛选与搜索叠加后的空结果文案。组件测试未运行 tsc、ESLint、Prettier，未做真实浏览器像素级布局或连接真实 Hub 的端到端验证。

补充：中途 `releases/0.2.10` 前进到 `0b32282f3`（NPC 队伍修复），本分支已 rebase 到该提交；测试在该基线上重跑通过。

## 2026-11-26 应用页布局调整

基于 `03ae14423`，应用页复用技能页的 `PageToolbar` 和下划线页签，左侧放应用广场和我的应用，右侧放搜索框。资源监控与刷新移至列表页头。根据用户确认，撤掉来源筛选，我的应用统一展示各来源应用。两个页签继续共用搜索关键字，分别在本地清单与服务端广场中匹配。

Windows 上 `npm run test:app-market` 90 项通过，覆盖页头与工具栏结构、两种来源共用搜索、广场防抖分页和重复点击页签收起应用预览。使用模拟应用数据在 Chrome 1440px 与 920px 两种视口核对了两个页签的工具栏对齐。本轮未做 Electron 实机验证。

## 2026-11-26 编辑会话技能引导与侧栏定位

应用卡片「编辑」的中英文草稿增加 `workswarm-app-builder` 引导。成功进入新会话后，支持项目列表的侧栏按会话归属切换工作模式并展开项目。列表渲染目标条目后滚动定位，侧栏隐藏时延迟到可见后。编辑导航取消时不触发展开或定位。

以 `releases/0.2.10` 的 `f3e7c9ea0` 为基线。Windows 上 `npm run test:app-market` 90 项通过，覆盖中英文草稿、项目展开、跨模式加载、保持已展开状态及取消导航。JSDOM 冒烟检查挂载实际会话侧栏，确认异步加载后目标条目选中，并在侧栏可见时调用滚动。未进行真实 Web 或 Electron 界面联调。

## 2026-12-01 默认页签改为应用广场

原决策（见 2026-11-24 节）为「应用广场排在我的应用之前，默认进入我的应用」，本次按 issue #7438 的体验反馈修订：应用页默认打开「我的应用」与技能、插件页默认打开广场/市场不一致，用户进入应用页时应先看到应用广场。本次只把 `AppMarketPanel` 的初始页签由 `all` 改为 `market`；页签顺序、我的应用内容和「再次点击已选中页签收起运行页面」的行为不变，安装或重装完成后仍按原逻辑回到我的应用。当前契约见 [S_01 应用市场分端展示契约](../specs/jiuwenswarm/channels/desktop/app-market-browser-containers.md)。

验证：在 `releases/0.2.10` 基线运行 `npm run test:app-market`，96 项通过；默认页签用例使用带 `total` 和 `items` 的广场响应，校验默认选中广场、广场卡片实际渲染可见，并断言切换到「我的应用」后才展示本地应用卡片。`develop` 基线的同一修复未在该分支执行测试。未运行全量前端测试、tsc、ESLint 或 Prettier，未做真实浏览器与 Hub 端到端联调。


## 2026-12-22 应用详情与会话 MCP 选择

个人版在现有应用详情选择角色默认 MCP，复用本机清单和已共享应用。仅以市场验证的实例身份继承，避免按项目猜测来源。普通聊天按原 MCP 选择流程加载运行实例，避免写入临时端口。后端选择与撤销、前端多选与既有开关共四个定向用例通过。未做真实模型端到端验证。
