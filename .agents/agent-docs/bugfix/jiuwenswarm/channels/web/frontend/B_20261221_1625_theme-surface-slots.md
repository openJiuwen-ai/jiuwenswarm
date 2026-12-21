---
id: B_20261221_1625_theme-surface-slots
title: 主题壁纸下项目目录条透明度与输入框不一致，侧栏、悬停和对话气泡不跟随主题
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules:
  - web-ui
  - extension-webui
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ChatPanel.css
  - jiuwenswarm/channels/web/frontend/src/features/webui/appearance/appearance.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/appearance/derive.ts
  - jiuwenswarm/channels/web/frontend/src/index.css
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.css
  - jiuwenswarm/channels/web/frontend/src/styles/themes/default/light.css
  - jiuwenswarm/channels/web/frontend/tests/fixtures/gatewayAppearanceCases.json
  - jiuwenswarm/channels/web/frontend/tests/webuiComponentsReact.test.mjs
designs: []
design_note: 沿用 agent-gateway Extension V2 受控外观规约 S_08 的配色部件，只扩展其 tokens 白名单并修正样式读取的变量，无独立 D。
---

# 主题壁纸下项目目录条透明度与输入框不一致，侧栏、悬停和对话气泡不跟随主题

## 现象与影响

[openJiuwen-ai/jiuwenswarm#16466](https://github.com/openJiuwen-ai/jiuwenswarm/issues/16466)：在 WorkSwarm 0.2.10 测试版上启用带背景图的主题壁纸（半透明模式）后，以下位置与主题不协调。
数据通过 CDP 读取计算样式，主题为 workswarm-theme 的“金融风格”。

1. 新建任务时，输入框是半透明的 `rgba(255, 255, 255, 0.21)`，下方的项目目录条 `.chat-work-context-row` 和“Choose project directory”按钮却是不透明的 `rgb(244, 244, 245)`。
2. 左侧图标栏与任务列表是 `rgba(245, 245, 245, 不透明度 × 0.7)`，收起侧栏后悬停弹出的列表是 `rgba(245, 245, 245, 0.9)` 加模糊。主题只能影响透明度。
3. 任务行与设置导航的悬停底色固定为 `#e6e6e6`。选中的任务行悬停时也变成 `#e6e6e6`，选中色消失。
4. 用户气泡是不透明的 `#f3f3f3`，助手回复没有底色，对话文字只能取全局文字色，主题无法让对话与背景协调。

第 1 条在所有带背景的主题下出现。第 2～4 条要由主题设置颜色才能改善，Gateway 一侧的白名单问题见
[openJiuwen-ai/agent-gateway#1510](https://github.com/openJiuwen-ai/agent-gateway/issues/1510)。

## 关联设计与当前契约

无独立 D。外观契约由 agent-gateway 仓维护：`agent_gateway/extensions_v2/docs/specs/S_08_appearance.md` 第 2.2 节白名单、第 3.1 节助手气泡布局、第 3.2 节半透明派生与侧栏表面覆盖。
本仓 [S_01 组件规约](../../../../../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md) 的 `application.appearance` 条目引用该规约。
Gateway 一侧的修复记录、决策 D-1～D-6 和兼容说明在 agent-gateway 仓的 `.agents/agent-docs/bugfix/extensions_v2/B_20261221_1623_theme-surface-slots.md`，本文只记录浏览器一侧。

## 根因与修复决策

| 现象 | 根因 | 修复 |
| --- | --- | --- |
| 1 | `ChatPanel.css` 中项目目录条和选择按钮写死 `--color-action-secondary`，绕过了 S_08 第 3.2 节输入区托盘的 `--color-chat-composer-context-surface` | 两处改读该角色变量；没有背景时它等于原值，原版观感不变 |
| 2 | 白名单 `APPEARANCE_TOKEN_NAMES` 不含侧栏表面；半透明模式下 `derive.ts` 总是用宿主派生值覆盖侧栏表面 | 白名单与 Gateway 一致（18 个变量）；主题在 `tokens` 中给出的侧栏表面按原值覆盖派生值 |
| 3 | 白名单不含悬停变量；选中任务行的悬停与普通悬停共用 `--color-sidebar-action-hover` | 选中任务行悬停单独成规则，读新变量 `--color-conversation-active-hover-surface`，缺省等于普通悬停 |
| 4 | `index.css` 的用户气泡借用连接器图标底色 `--color-connector-tool-icon-surface`；`--color-chat-bubble-user`、`--color-chat-bubble-assistant` 已定义但没有使用；对话文字没有单独的变量 | 两种气泡改读气泡变量，`light.css` 的缺省值改为原来的 `#f3f3f3` 与 `transparent`；`.chat-timeline` 内把正文与次要文字改读 `--color-chat-message-text`、`--color-chat-message-meta`；主题设置助手回复底色时，`derive.ts` 补上内边距 `16px 20px` 与圆角 |

`light.css` 原先另有一条 `--color-chat-bubble-assistant: var(--color-surface-card)` 的旧声明，写在新声明之后，会覆盖新的缺省值。修复时把两条合并为一条 `transparent`，否则没有设置助手气泡的主题会出现卡片底色。

放弃的做法：对话文字改全局文字变量会影响设置页等其他页面，超出产品确认的范围；侧栏表面继续按派生值、只开放色相，做不出设计稿的不透明主题色侧栏。

## 回归证据与适用范围

环境：macOS，Node 22.23.4，基线 jiuwenswarm develop `0f77037c6`。在前端目录运行：

| 命令 | 结果 |
| --- | --- |
| `node_modules/.bin/tsc --noEmit -p .` | 0 个错误 |
| `npm run test:webui-components` | 537 项通过；新增“侧栏表面在半透明模式下按原值生效、助手气泡底色带来内边距与圆角”和“默认主题每个新变量只有一条声明、助手回复无气泡”两项，共享用例 `gatewayAppearanceCases.json` 与 Gateway 一致 |
| `npm run test:webui-contracts` | 393 项通过 |
| `npm run test:webui-runtime` | 31 项通过 |
| `npm run test:appearance-preferences` | 15 项通过 |
| `node --test tests/issue-regressions/issue-8525.test.mjs` | 2 项通过 |

在用户的 WorkSwarm 0.2.10 测试版上用 CDP 临时注入样式，预览了金融风格与活力焕采两套主题下的项目目录条、侧栏、悬停与气泡。修复后的前端没有打包成安装版验证。

适用范围与兼容：

- 主题不设置新变量时，各位置与改动前一致；开放的 10 个变量各自独立，都不是必填项。
- 本仓前端必须先于 agent-gateway 固定提交升级合入。旧前端遇到白名单外的变量会忽略整份外观快照，原因见 Gateway 的修复记录。
- 本仓 develop 只有浅色主题文件 `light.css`，新变量的缺省值只在其中声明。

重验条件：升级 agent-gateway 固定提交后，在真实实例中复核侧栏、悬停与对话气泡；白名单或派生规则再次变化时重跑 `test:webui-components`。

## 防错模式与资料同步

- 样式中的表面色读所在位置的角色变量（如输入区托盘的 `--color-chat-composer-context-surface`），不写死通用按钮色，否则半透明模式下会和外层不一致。
- 同一个 CSS 变量在主题文件中只声明一次。新增的回归用例会检查每个新变量只有一条声明。
- 白名单在本仓 `APPEARANCE_TOKEN_NAMES` 与 Gateway `TOKEN_NAMES` 各维护一份，由共享用例保证一致。
- 已同步：agent-gateway 仓的 S_08 与修复记录。本仓 S_01 的 `application.appearance` 条目只引用 S_08，无需修改。

## 遗留与后续

- 生成中的助手文字使用 `--color-text-chat`，未纳入对话文字变量；Markdown 标题、加粗、链接与代码沿用宿主颜色。
- 合入 agent-gateway 修复后，升级本仓的 agent-gateway 固定提交（`pyproject.toml` 与 `uv.lock`）。
