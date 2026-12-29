---
id: B_20261222_1604_rsi-rea-theme-background
title: 主题壁纸下 RSI 与逆向工程页面不显示背景，抽屉和全屏画布透出下层内容
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/assets/rea/step-call.png
  - jiuwenswarm/channels/web/frontend/src/assets/rea/step-enhance.png
  - jiuwenswarm/channels/web/frontend/src/assets/rea/step-install.png
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetup.css
  - jiuwenswarm/channels/web/frontend/src/features/rsi/styles/rsi.css
  - jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs
designs: []
design_note: 沿用 agent-gateway Extension V2 受控外观规约 S_08 的半透明派生，只把两个页面写死的颜色改为读取已有的表面变量，无独立 D。
---

# 主题壁纸下 RSI 与逆向工程页面不显示背景，抽屉和全屏画布透出下层内容

## 现象与影响

启用带背景图的主题壁纸（半透明模式）后，RSI 和逆向工程（REA）两个页面与其他页面不一致：

1. 逆向工程页全部不透明，看不到背景。
2. RSI 介绍页是不透明的白色，实验栏是不透明的 `#f5f5f5`。详情页的画布区比周围更白，不透明度较高的主题下几乎看不到背景。
3. RSI 的新建任务抽屉与全屏画布跟着页面一起变成半透明，下层页面的文字和节点透出来，与表单、画布内容重叠。画布上的连线也会从节点卡片里透出来。

没有启用主题时不受影响。

## 关联设计与当前契约

无独立 D。半透明派生由 agent-gateway 仓维护：`agent_gateway/extensions_v2/docs/specs/S_08_appearance.md` 第 3.2 节。本仓 `features/webui/appearance/derive.ts` 按该规约，在半透明模式下重写共用的表面变量。页面读取这些变量就会跟随主题。

本次没有修改变量清单、派生规则和默认主题文件。

## 根因与修复决策

逆向工程页的底色全部写死。RSI 页只有一部分读了变量，而且抽屉、全屏画布与页面底共用 `--color-rsi-page-bg`，于是一起变成半透明。

修复方式是按角色改读已有的共用变量，这些变量的默认值与原来的颜色相同：

| 角色 | 默认值 | 改读 | 位置 |
| --- | --- | --- | --- |
| 页面底 | `#ffffff` | `--color-surface-workspace` | `.rsi-page`、`.rsi-page--intro`、`.rea-page` |
| 页面内的整块底层 | `#ffffff` | `--color-surface-workspace-layer`，半透明模式下为透明，不与页面底叠加 | `.rsi-intro`、`.rsi-canvas-area` |
| 实验栏 | `#f5f5f5` | `--color-sidebar-surface`；悬浮时为 `--color-surface-floating` 加模糊 | `.rsi-rail`、`.rsi-rail.is-floating` |
| 实验栏任务行 | `#e6e6e6`（原为 `#e8e8e8`） | 悬停 `--color-sidebar-action-hover`，选中 `--color-conversation-active-surface`，选中后悬停 `--color-conversation-active-hover-surface` | `.rsi-rail__item`、`.rsi-rail__item--active` |
| 卡片、输入框、描边按钮 | `#ffffff` | `--color-surface-card` | `.rsi-intro__feature`、RSI 详情页的“配置信息”按钮，逆向工程的组件卡、指南卡、描边按钮、配置输入框与路径按钮 |
| 分组底 | `#fafafa` | 页面内变量 `--rea-group-surface`，在 `--color-surface-panel` 上叠一层 2% 的 `--color-surface-highlight-rgb` | `.rea-group`、`.rea-progress-card`、`.rea-prompt-chip` |
| 弹窗、抽屉、画布上的浮动元素 | `#ffffff` | `--color-surface-popover`，半透明模式下为 97% | RSI 的节点、展开按钮、缩放条、新建任务抽屉及其下拉框、产物详情、确认框；逆向工程的 4 种弹窗 |
| 全屏画布 | `#ffffff` | `--color-surface-panel-strong`，任何模式下都不透明 | `.rsi-fullscreen-canvas` |

- 分组底用渐变叠色，不用 `color-mix()`：前端最低支持 Chrome 107，`color-mix()` 从 111 起才有，不支持时整条底色失效。
- 实验栏任务行选中后悬停要单独取色，否则普通悬停色会盖过选中色，半透明主题下看起来像取消了选中。规则与会话侧栏相同。
- 默认观感唯一的变化是实验栏任务行的悬停与选中色，从 `#e8e8e8` 变为 `#e6e6e6`，与会话侧栏一致。
- 全屏画布不用 97% 的弹出层变量：它盖住的是同一张画布，3% 的透出足以看见下层节点。
  2026-12-23 起弹出层变量完全不透明，见 [B_20261223_1725](B_20261223_1725_popup-surface-slot.md)；全屏画布的底色不变。
- 进度条底纹 `.rea-progress-card__bar` 改为透明，直接露出所在卡片的底色，避免半透明颜色叠加两次。

- 逆向工程的三张步骤图 `step-install.png`、`step-enhance.png`、`step-call.png` 四角自带白色，圆角比样式中的 20px 大，页面不再是白底后会露出来。把白角改为透明，叠在白底上与原图逐像素相同，尺寸不变。

放弃的做法：

- 只在主题开启时覆盖颜色。规则会多出一份，以后修改页面样式时容易漏改。
- 把分组底加进 `light.css` 和 `derive.ts` 的变量组。它只有逆向工程页使用，而且会改变 S_08 列出的派生范围。

## 回归证据与适用范围

环境：macOS，Node 22.23.4，基线 jiuwenswarm develop `d60c64a37`。在前端目录运行：

| 命令 | 结果 |
| --- | --- |
| `node_modules/.bin/tsc --noEmit -p .` | 0 个错误 |
| `node_modules/.bin/vite build` | 成功 |
| `npm run test:webui-components` | 546 项通过，含新增用例“RSI and reverse-engineering surfaces follow a translucent theme and keep their default look” |
| `npm run test:webui-contracts`、`test:webui-runtime`、`test:webui-renderer` | 393、31、20 项通过 |
| `npm run test:appearance-preferences`、`test:webui-input-mode-slots`、`test:secondary-sidebar` | 15、8、3 项通过 |
| `npm run test:rea-setup-progress`、`test:rea-setup-file-picker`、`test:rea-platform-visibility` | 33、6、3 项通过 |
| `npm run test:rsi-harness-preview`、`test:rsi-stage-tree` | 10、3 项通过 |
| `npm run test:rsi-presentation` | 14 项通过，4 项失败；基线代码上失败的是同样 4 项，与本次改动无关 |

新增用例用 PostCSS 解析两份样式，逐个选择器检查默认颜色与半透明模式下的不透明度，并检查实验栏各状态取用的主题颜色、悬浮实验栏的模糊，以及没有使用 `color-mix()`。在内存中模拟 13 种改错（漏掉某个弹窗、写死颜色、去掉模糊、去掉选中后悬停等），用例都会失败。

画面核对：用临时页面加载仓库里的 `RsiPage` 与 `ReaSetupPage` 组件和模拟数据，在无头 Chrome 中截图，覆盖 15 个状态：

- RSI：介绍页、详情、选中节点、产物详情、全屏画布、新建任务抽屉（下拉框展开）、删除确认、悬浮实验栏。
- 逆向工程：未安装、安装中、已就绪、说明弹窗、配置弹窗、安装确认弹窗、安装详情弹窗。

结果：

- 不启用主题时，3 个状态改动前后逐像素相同。RSI 的 6 个状态只有实验栏选中行的底色不同（每通道最多差 2），外加状态圆点的呼吸动画帧不同。逆向工程的 6 个状态各有不超过 111 个像素不同，每通道最多差 1（安装详情弹窗有 7 个像素差 2 到 5）。
- workswarm-theme 2.3.0 的六套主题下，15 个状态都能看到背景（全屏画布按设计不透明），弹窗、抽屉与画布内容清晰。截图按主题的全部变量渲染，包括要等 agent-gateway 固定提交升级后才生效的侧栏与悬停颜色。
- 用真实鼠标悬停读取实验栏的颜色：六套主题的普通悬停、选中、选中后悬停都等于主题给出的值；不启用主题时三者都是 `#e6e6e6`。

实例核对：用 WorkSwarm 0.2.10 安装包自带的后端程序，在独立的数据目录和端口上另起一份实例，网页文件只替换本次涉及的样式规则与三张步骤图，安装 workswarm-theme 2.3.0 并启用金融风格。RSI 介绍页、详情（页面自带的模拟数据）、实验栏、新建任务抽屉，以及逆向工程的未安装页，都能看到背景且内容清晰。三张步骤图的白角是在这一步发现的。

未覆盖：没有验证按 develop 完整打包的安装版；实例中只看了金融风格一套主题；没有在 Chrome 107 上实际运行，只确认不再使用 `color-mix()`。

重验条件：两个页面新增底色，或 S_08 的派生规则变化时，重跑 `test:webui-components` 并在带背景的主题下查看两个页面。

## 防错模式与资料同步

- 新页面的底色按角色读取共用表面变量，不写死颜色，也不让弹窗、抽屉和页面底共用一个变量。
- 页面内铺满的子层用 `--color-surface-workspace-layer`，避免半透明颜色叠加后变得不透明。
- S_08 与本仓组件规约不涉及变化，无需同步。

## 遗留与后续

- 状态标签、提示条、节点信息卡与介绍页插图保留原有颜色，不随主题变化。
- 实验栏的颜色能否由主题指定，取决于 agent-gateway 固定提交升级后的白名单，见 [B_20261221_1625_theme-surface-slots](B_20261221_1625_theme-surface-slots.md)。升级前实验栏按默认灰色半透明显示。
