---
id: B_20261223_1725_popup-surface-slot
title: 主题壁纸下弹出层随面板不透明度变透明，内容重叠看不清
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules:
  - web-ui
  - extension-webui
files:
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/src/App.css
  - jiuwenswarm/channels/web/frontend/src/applicationPlugins/ApplicationTaskControls.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/SpreadsheetPreview.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/CliAuthModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/ConfirmDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/ConnectTokenModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/MarketplacePage.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/SystemPluginConflictModal.css
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/UploadFileCreateModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/ConfirmDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/CronTaskDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/DatePicker.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/SimpleSelect.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/TimePicker.tsx
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/GoalBar/EditGoalModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/GoalBar/OverwriteGoalConfirmModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/HeartbeatPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/LoginDialog/LoginDialog.css
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/AddContentDrawer.css
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/GraphPanel.css
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/ServicesPanel.css
  - jiuwenswarm/channels/web/frontend/src/components/SkillGraphPanel/SkillGraphPanel.css
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/DocToSkillModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillOverwriteConfirmModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/SkillToasts.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/UploadSkillModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/common/ConfirmDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/AgentDetailModal.tsx
  - jiuwenswarm/channels/web/frontend/src/components/teamArea/MemberTaskList.tsx
  - jiuwenswarm/channels/web/frontend/src/features/SourceManagerModal/index.tsx
  - jiuwenswarm/channels/web/frontend/src/features/a2ui/a2ui.css
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerPage.css
  - jiuwenswarm/channels/web/frontend/src/features/groupChat/groupChat.css
  - jiuwenswarm/channels/web/frontend/src/features/rsi/styles/rsi.css
  - jiuwenswarm/channels/web/frontend/src/features/settings/SettingsPage.css
  - jiuwenswarm/channels/web/frontend/src/features/toolRevert/ToolRevertPanel.css
  - jiuwenswarm/channels/web/frontend/src/features/trajectory/TrajectoryAnalysisToolbar.module.css
  - jiuwenswarm/channels/web/frontend/src/features/trajectory/diagnosis/DiagnosisRecordSelect.module.css
  - jiuwenswarm/channels/web/frontend/src/features/webui/appearance/appearance.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/appearance/derive.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/presentation/PresentationLauncher.css
  - jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIEntryHost.css
  - jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiIframe/Iframe.css
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/extensionHost.css
  - jiuwenswarm/channels/web/frontend/src/index.css
  - jiuwenswarm/channels/web/frontend/src/styles/themes/default/light.css
  - jiuwenswarm/channels/web/frontend/tailwind.config.js
  - jiuwenswarm/channels/web/frontend/tests/fixtures/gatewayAppearanceCases.json
  - jiuwenswarm/channels/web/frontend/tests/fixtures/themedPanels.tsx
  - jiuwenswarm/channels/web/frontend/tests/personalContextSurfaces.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/popupClasses.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/popupSurfaces.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/themedPanels.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs
designs: []
design_note: 沿用 agent-gateway Extension V2 受控外观规约 S_08 已有的弹出层变量，修正各弹出层读取的变量，并把它加入 tokens 白名单，无独立 D。
---

# 主题壁纸下弹出层随面板不透明度变透明，内容重叠看不清

## 分批交付

本记录随 #17498 和 #17551 回合到 releases/0.2.12。发布分支沿用自己的遮罩、阴影、边框、颜色回退值及测试脚本。WebUI 展示提示已经使用共用 Toast，直接沿用其弹出层底色。知识页的服务和日历弹窗、设计画布的缩放菜单和删除弹窗在这个分支仍写死白色，回合时一并接入同一变量。下文中 develop 的历史截图与测试结果仅供对照，发布分支的复测结果见对应 PR。

本记录覆盖同一缺陷的两批改动。第一批包含 WebUI 配色派生、对话文字隔离、键盘选中标记和 Tailwind 组件，第二批将样式表中的弹出层迁移到相同底色。两批合入后才覆盖下文的全部场景。下文的回归数字来自拆分前的联合验证。

对齐 develop 的颜色治理改动 23d2bed71 时，第二批补充了个人上下文的添加抽屉、图谱文件树及详情浮层、技能图谱的更新时间与加载提示。这五处会盖住下层文字。个人上下文回归检查弹出层变量及其默认白色，普通卡片仍跟随面板不透明度。

拆分后分别运行 `npm run test:popup-classes`（TSX）与 `npm run test:popup-surfaces`（CSS）。两组都检查例外是否仍成立。浏览器用例继续通过 `npm run test:themed-overlay-panels` 运行。

## 现象与影响

启用带背景图的主题壁纸后，弹窗、菜单、下拉选择和提示条随“面板不透明度”一起变透明，下层文字透上来，与弹出层自己的内容重叠。
基线为 develop `d1ac5f597`。面板不透明度为 30% 时，弹出层底色的不透明度只有 0.32 或 0.38；80% 时为 0.82 或 0.88。

逐个核对后共有 31 种弹出层受影响，涉及 38 行样式：

| 类别 | 种数 | 例子 |
| --- | --- | --- |
| 弹窗 | 10 | 设置页的全部弹窗、系统插件冲突、技能源管理、上传技能、编辑目标、登录 |
| 菜单和选择器 | 12 | 输入框“/”菜单、定时任务的下拉与日期时间选择、群聊与设计画布的 @ 菜单 |
| 抽屉和覆盖面板 | 3 | 工具撤销、窄窗口的群聊侧栏、插件全屏入口页 |
| 提示条和浮动工具条 | 6 | 安全警告、技能上传进度、扩展批量操作条 |

复核时又发现 7 处同类问题，一并修复：SwarmFlow 成员详情弹窗、设计画布的文本素材查看器、节点生成动态和运行按钮、插件网页的加载提示、
插件悬浮入口，以及表格预览的固定行列表头。其中文本素材查看器的遮罩是 88% 黑，30% 时变成深色底上的深色字。

对话区里的附件溢出菜单、图表菜单和 MCP 应用确认框还有另一个问题：文字跟着主题的对话文字颜色走，底色却是弹出层自己的。
主题把对话文字设成白色时，这三处是白底白字。现有主题的对话文字都是深色，没有实际遇到。

最初的 31 种里有 26 种在 0.2.10 就存在。主题也没有办法单独设置弹出层的颜色：提交 `--color-surface-popover` 时，Gateway 返回 `token not allowed`。

## 关联设计与当前契约

无独立 D。外观契约由 agent-gateway 仓维护：`agent_gateway/extensions_v2/docs/specs/S_08_appearance.md` 第 2.2 节白名单与第 3.2 节半透明派生。
第 3.2 节早已规定菜单、对话框、抽屉与提示使用 `--color-surface-popover`，不跟随面板不透明度；半透明模式下原先固定为 0.97，本次改为完全不透明。
Gateway 一侧的修复记录在 agent-gateway 仓的 `.agents/agent-docs/bugfix/extensions_v2/B_20261223_1725_popup-surface-slot.md`。

## 根因与修复决策

弹出层没有使用弹出层变量，而是写了卡片、面板或内容区的变量（`--color-surface-card`、`--color-surface-elevated`、`--color-surface-panel`、`--color-surface-content`，以及对应的 `bg-card`、`bg-panel`）。
这些变量在半透明模式下由 `derive.ts` 按面板不透明度派生。没有背景时它们与弹出层变量都是白色，所以默认界面看不出写错。

| 编号 | 决策 | 理由 |
| --- | --- | --- |
| D-1 | 全部弹出层改读 `--color-surface-popover`；Tailwind 增加对应的 `bg-popover` | 变量已存在且不跟随面板不透明度，不需要新的派生规则 |
| D-2 | 弹出层始终完全不透明：`derive.ts` 的半透明派生不再写这个变量，由主题文件的默认值或主题包给的颜色决定 | 0.97 时背后的大号深色标题仍会留下淡影，如“添加模型”弹窗顶部能看到页签文字 |
| D-3 | `--color-surface-popover` 加入主题白名单（19 个变量）；只取颜色，忽略主题给的透明度 | 主题可以给弹出层配色，但不能让它重新变透明 |
| D-4 | 原来写 `bg-card/100` 的 7 个面板改为 `bg-popover` | [B_20261202_1118](../B_20261202_1118_system-plugin-version-confirm-contrast.md) 要求它们完全不透明，这一点不变，颜色改为与其他弹出层一致 |
| D-5 | 弹出层内部有内容从下面滚过的吸顶、吸底区域改读弹出层变量；普通标题栏和操作栏去掉自己的 `bg-panel`，直接露出弹出层底色 | 只改外层时，提供商下拉的搜索框、时间选择的表头、技能批量条和技能弹窗的标题栏会露出不同的底色，还会随面板不透明度变化 |
| D-6 | 主题给的弹出层颜色太深时，宿主用已有的 `readableOn` 提亮，直到宿主主文字的对比度达到 12:1 | 弹出层里的文字颜色由宿主决定，主题不能改。给 `#191919` 时文字与底色相同，完全看不见。12:1 时次要灰字约为 3:1；浅色按原值使用 |
| D-7 | 对话时间线里的弹出层把主文字改回全局颜色（`--color-text-popover`，根节点上取主文字的值） | [B_20261221_1625](B_20261221_1625_theme-surface-slots.md) 让 `.chat-timeline` 内的主文字改读对话文字变量，不经 Portal 渲染的弹出层也跟着变了，D-6 的对比度便不成立。只有这一处改写文字变量，所以在同一处还原，不逐个组件改，也不增加主题变量 |
| D-8 | 时间选择器和轨迹刻度菜单的选中项加粗 | 原来只靠 `#f0f0f0` 的底色标记，主题把弹出层设成相近的浅灰时看不出选中了哪项。加粗与日期选择器、诊断记录下拉一致 |
| D-9 | 群聊与设计画布的 @ 菜单、轨迹诊断记录下拉、输入框“/”命令菜单的键盘活动项加 1px 内描边，颜色用 `--color-border-focus` | 这几处按回车会直接采用活动项，但原来只靠底色标记，弹出层取 `#f0f0f0` 或 `#f4f4f5` 时完全看不出来。诊断记录下拉里加粗已表示“当前打开的记录”，不能再用来表示活动项。内描边不改变尺寸，也不覆盖按钮自己的焦点外框；该颜色由宿主按强调色加深得到，在 D-6 允许的任何弹出层颜色上都不低于 3:1 |

放弃的做法：提高卡片和面板的不透明度会让所有卡片一起变实，主题背景不再透出；给每个弹出层单独加规则容易再次遗漏；
让主题同时设置弹出层文字颜色可以支持深色弹出层，但边框、悬停、选中和危险按钮的颜色也要成套变化，属于深色主题，另行设计。

## 回归证据与适用范围

环境：macOS，Node 22.23.4。在前端目录运行：

| 命令 | 结果 |
| --- | --- |
| `node_modules/.bin/tsc --noEmit -p .` | 0 个错误 |
| `npm run test:popup-surfaces`（新增） | 3 项通过；对修复前的源码运行时失败，并列出旧写法 |
| `npm run test:themed-overlay-panels` | 10 项通过，经 `applyAppearance()` 以 30% 不透明度写入带透明度的弹出层颜色，对比黑白底图下的实际像素；新增成员详情弹窗、对话区内弹出层的文字颜色，以及 D-9 的活动项标记（去掉描边时失败） |
| `npm run test:webui-components` | 569 项通过，含新增的“弹出层始终不透明”“太深的颜色提亮到看得清”和共享用例 |
| `npm run test:webui-contracts`、`npm run test:webui-runtime` | 393 项、31 项通过 |
| `npm run test:group-chat`、`test:designer-mentions`、`test:trajectory-diagnosis`、`test:diagnosis-summary` | 50、10、119、7 项通过，在加入 D-9 后运行 |
| `npm run test:recommendation`、`test:slash-command-registry`、`test:slash-command-semantics`、`test:composer-draft-hydrate` | 32、39、19、11 项通过，在加入 D-9 后运行 |
| 与改动文件相关的 90 组测试脚本（加入 D-7 之前） | 62 组通过。28 组失败，在未修改的 develop 上同样失败，失败的用例名逐一相同 |

端到端：用本分支的前端构建，加上白名单含新变量的 Gateway，启动一个使用独立数据目录的实例，安装 workswarm-theme 2.3.1 并导入一个设置了 `--color-surface-popover: #fff1d6`、面板不透明度 30% 的主题。
31 种弹出层中，17 种在界面上打开（其中 7 种用模拟数据或事件触发），11 种用真实样式类复现，底色都取自主题设置的 `#fff1d6`，在 30% 与 80% 下相同。其余 3 种没有触发条件（A2UI 弹窗、窄窗口群聊侧栏、插件全屏入口页），由 `test:popup-surfaces` 检查源码。

以上是取值仍为 0.97 时的结果，不能当作最终版本的验收。改为完全不透明（D-2）并加入 D-6 后，在另一实例上启用带背景的主题重新验证：

| 验证方式 | 范围 | 结果 |
| --- | --- | --- |
| 界面上打开，主题未设置弹出层颜色，不透明度 30% | 添加模型弹窗、提供商下拉、定时任务抽屉及其下拉、技能源管理、上传技能、侧栏更多菜单、项目目录下拉、提示条等 | 底色为不透明的 `#ffffff`，同一页面的卡片为 `rgba(255, 255, 255, 0.38)` |
| 界面上打开，在外观帧里加入弹出层颜色 | 技能源管理、上传技能、添加模型、更多菜单；`#fff1d6`、`#fff1d680`、`#191919`、`rgba(25,25,25,0)`，不透明度分别取 30%、80%、100% | 浅色按原值且完全不透明；两种深色都提亮为 `#dadada`，主文字 12.6:1 |
| 在同一页面放入使用真实样式类的元素，30% | 节点错误、节点动态、运行与停止按钮、网页加载提示、悬浮入口、缩放菜单、删除节点弹窗、文本素材查看器 | 三种颜色设置下底色都等于弹出层颜色 |

加入 D-7、D-8 后，在 7 种主题设置下打开附件溢出菜单、图表菜单、轨迹刻度菜单和时间选择器，另把 MCP 确认框的真实样式类放进对话时间线。
历史消息、外观帧和轨迹入口开关只在浏览器端替换：

| 主题设置 | 结果 |
| --- | --- |
| 弹出层与对话文字都是 `#fff1d6`，30% | 主文字 15.7:1（修复前三处为 1:1） |
| 只把对话文字设成 `#ffffff`，30% | 17.6:1（修复前三处为白底白字） |
| 弹出层 `rgba(25, 25, 25, 0.5)`，80% | 提亮为 `#dadada`，12.6:1 |
| 弹出层 `#f0f0f0`，100% | 15.4:1；选中项底色与弹出层相同，靠加粗辨认 |
| 弹出层 `#fff1d680`，没有背景图 | 15.7:1 |
| 默认界面；启用主题后恢复默认 | 弹出层为 `#ffffff`、文字 `#191919`，恢复后不留主题颜色 |

加入 D-9 后，在隔离页面里挂载真实的群聊工作区、设计画布对话栏和诊断记录下拉，用模拟数据分别在默认主题和同色主题（弹出层取 `#f0f0f0`、`#f4f4f5`）下操作：
每次按方向键都只有一项带描边并随之移动，菜单宽度和行高不变；回车采用的就是带描边的那一项；鼠标点击不受影响；诊断记录下拉里当前记录加粗、活动项描边，两者可以区分。
“/”命令菜单在真实实例的输入框里打开，把这条样式规则插入页面自己的样式文件后对比：弹出层取 `#f4f4f5` 时，修复前看不出活动项，修复后描边随方向键和鼠标移动。

各设置下弹出层都完全不透明。最终版本没有重新逐一打开全部弹出层，也没有在打包的桌面版里验证。

适用范围与兼容：

- 默认界面和没有背景的主题外观不变。已有主题包不用修改。
- 本仓前端必须先于 agent-gateway 固定提交升级合入。旧前端遇到白名单外的变量会忽略整份外观快照。除 D-3 外都不依赖 Gateway，合入本仓即生效。
- 主题给弹出层配色时，逆向工程等画布上已经使用弹出层变量的节点与缩放条（`.rsi-node`、`.rsi-node__toggle`、`.rsi-zoom`）会一起变色。

重验条件：新增弹出层、修改 `derive.ts` 的派生规则或白名单时重跑以上测试；升级 agent-gateway 固定提交后，在真实实例中复核主题的弹出层颜色。

## 防错模式与资料同步

- 盖在其他内容上的浮层一律使用 `--color-surface-popover` 或 `bg-popover`，不要使用卡片、面板或内容区变量。没有背景图时两者看起来一样，要在带背景的主题下、把面板不透明度调到 30% 检查。
- `tests/popupSurfaces.test.mjs` 和 `tests/popupClasses.test.mjs` 分别扫描样式表和 `className`：同一条规则或同一个 `className` 里既脱离文档流（或带浮层阴影）、又使用跟随不透明度的变量，就会失败；把弹出层颜色与透明色混合也会失败。
  确实不是弹出层的写进例外表并注明原因。例外失效时测试会失败；以“没有组件使用”为由的例外由测试核对。
- 这项检查只看源码，不能保证没有遗漏：父元素定位、子元素上底色，内联样式，以及第三方组件都查不到，新增这类浮层时要在带背景的主题下看一眼。
- 在对话时间线内直接渲染（不经 Portal）的弹出层，要加进 `index.css` 中还原主文字颜色的那条规则。
- 已同步：agent-gateway 仓的 S_08 与修复记录，以及 B_20261202_1118、B_20261222_1604 中关于弹出层底色的说明。

## 遗留与后续

- 设置 → 系统插件还原页的吸顶按钮栏仍跟随面板不透明度，滚动时会透出下面的列表。它是页面的一部分，不属于弹出层，本次没有改。
- 智能体个人上下文和 JiuwenMate 页面的弹窗、菜单写死白色，始终不透明、不会看不清，但不跟随主题的弹出层颜色。这两处的文字、边框和输入框也都是写死的颜色，需要成套调整，另行处理。
- 弹出层颜色接近悬停灰 `#f0f0f0` 时，其他菜单的悬停高亮会变弱；默认白底下约为 1.1:1。悬停色没有开放给主题，本次只处理 D-8、D-9 列出的几处。
- 插件悬浮入口在禁用时整体半透明，旁边“需要桌面客户端”的提示没有底色，只在浏览器里遇到仅限桌面端的插件时出现，本次不改。
- 对话右侧的悬浮详情面板是常驻工作区面板，按 S_08 保持透明并带背景模糊。
- agent-gateway 的修复合入后，随本仓固定提交的例行升级（`pyproject.toml` 与 `uv.lock`）带入，不单独提 PR。
