---
id: B_20261222_1803_knowledge-memory-theme-background
title: 主题壁纸下知识页与记忆管理页不显示背景
type: B
author: Song Haoran
author_email: song.haoran@h-partners.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/package.json
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/GraphPanel.css
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/Intro.css
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/ServicesPanel.css
  - jiuwenswarm/channels/web/frontend/src/components/PersonalContext/index.css
  - jiuwenswarm/channels/web/frontend/src/features/memory/MemoryPage.css
  - jiuwenswarm/channels/web/frontend/src/features/memory/MemoryPage.tsx
  - jiuwenswarm/channels/web/frontend/src/features/memory/portalClipboard.ts
  - jiuwenswarm/channels/web/frontend/src/features/memory/portalDocument.ts
  - jiuwenswarm/channels/web/frontend/src/features/memory/portalSurface.ts
  - jiuwenswarm/channels/web/frontend/tests/personalContextSurfaces.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/portalSurface.test.mjs
designs: []
design_note: 沿用 agent-gateway Extension V2 受控外观规约 S_08 的半透明派生，知识页改读已有的表面变量，记忆页把同一组变量传给内嵌的 Portal 文档，无独立 D。
---

# 主题壁纸下知识页与记忆管理页不显示背景

## 现象与影响

启用带背景图的主题壁纸（半透明模式）后：

1. 「知识」的介绍页、内容采集页和图谱页整页是不透明的白色，看不到背景，调低面板不透明度也没有变化。
2. 「记忆」开启后，中间的管理界面是一整块不透明的白色，只在四周露出背景。

没有启用主题时不受影响。

## 关联设计与当前契约

无独立 D。半透明派生由 agent-gateway 仓的 `agent_gateway/extensions_v2/docs/specs/S_08_appearance.md` 第 3.2 节规定，本仓由 `features/webui/appearance/derive.ts` 实现。本次没有修改变量清单、派生规则和默认主题文件。

## 根因与修复决策

**知识页**：底色写死为 `#ffffff`，而且最多叠了三层。按角色改读共用变量，默认值与原来的颜色相同：

| 角色 | 改读 | 位置 |
| --- | --- | --- |
| 页面底 | `--color-surface-workspace` | `.pc-panel`、`.pc-intro` |
| 页面内铺满的子层 | `--color-surface-workspace-layer`，半透明模式下为透明 | `.pc-graph`、`.pc-graph__canvas-wrap`、`.pc-graph__empty--overlay`、`.pc-services` |
| 卡片 | `--color-surface-card` | `.pc-intro__feature`、`.pc-services__stat-card`、`.pc-services__categories`、`.pc-services__list`、`.pc-services__card` |
| 列表头 | 在卡片上叠 2% 的 `--color-surface-highlight-rgb`，默认仍为 `#fafafa` | `.pc-services__list-head` |

浮在图谱上的目录与详情面板、弹窗、添加内容的弹层、按钮和图标底保持白色。

**记忆页**：管理界面是同源 iframe，内容由 `JiuwenMemory` 包提供，`:root` 自带不透明的页面底和侧栏底，宿主的变量传不进去。`portalSurface.ts` 在 iframe 加载完成和宿主主题属性变化时，向 Portal 文档写入一个 `<style>`：

- 页面底透明，由 `.memory-page-frame` 的 `--color-surface-workspace` 提供底色；侧栏使用宿主的 `--color-sidebar-surface`。
- `.memory-row` 与 `.calendar-panel` 自身没有底色，靠白色页面衬托，改用宿主的 `--color-surface-card`，避免文字直接压在背景图上。
- 弹窗、输入框和提示框读 Portal 的 `--color-surface-content`，不改这个变量，所以保持不透明。
- 主题不透明、没有背景，或处于暗色模式时（Portal 只有深色文字），移除这个 `<style>`，恢复 Portal 原样。

同源与路径检查从 `portalClipboard.ts` 抽到 `portalDocument.ts`，两处共用，行为不变。

放弃的做法：

- 修改 `JiuwenMemory`。它是独立发布的包，要等新版本和依赖升级；宿主侧已有向 Portal 文档安装剪贴板兼容层的先例。
- 把 Portal 的 `--color-surface-content` 设为透明。弹窗、输入框和提示框会一起变透明。

## 回归证据与适用范围

环境：macOS，Node 22.23.4，基线 jiuwenswarm develop `d60c64a37`。在前端目录运行：

| 命令 | 结果 |
| --- | --- |
| `npx tsc --noEmit -p .`、`npx vite build` | 0 个错误，构建成功 |
| `npm run test:personal-context-surfaces` | 3 项通过（新增） |
| `node --test tests/portalSurface.test.mjs tests/portalClipboard.test.mjs` | 21 项通过，其中 `portalSurface` 新增 9 项 |
| `npm run test:webui-components` | 546 项通过 |
| `npm run test:personal-context-vision` | 24 项通过 |

`npm run test:memory-portal` 仍会失败：其中的 `tests/memoryPortal.test.mjs` 在基线代码上就无法加载，原因是测试里的 `react-i18next` 桩缺少 `initReactI18next`，并且没有定义 `import.meta.env`。本次没有修改该文件。在临时副本里补上这两处后，8 项全部通过。

实例核对：WorkSwarm 0.2.10 安装包的后端配合本分支构建的前端，使用独立数据目录和端口，启用 workswarm-theme 2.3.0 的蜂巢协同，面板不透明度 30% 与 80%。

- 知识：介绍页、内容采集、图谱（页面内构造的示例节点）、节点详情、添加内容弹层。
- 记忆：概览、仓库（一条测试记忆）、配置、新增记忆弹窗。改变不透明度后立即跟随；背景停用后恢复为 `#ffffff` 与 `#f5f5f5`。
- 背景停用时，知识页各处底色与原来相同。

未覆盖：只看了一套主题；没有验证桌面打包版；没有在 Chrome 107 上实际运行。

重验条件：升级 `JiuwenMemory` 时，核对 `.memory-row`、`.calendar-panel`、`--color-sidebar-surface` 是否仍存在。这些名字改变时，对应位置会退回没有底色或 Portal 原色，不影响功能。

## 防错模式与资料同步

- 新页面的底色按角色读取共用表面变量，铺满的子层用 `--color-surface-workspace-layer`。
- 判断页面是否透出背景时，同时检查主题默认的不透明度和用户可调的最低值 30%，并在功能已开启的状态下检查。
- S_08 与本仓组件规约不涉及变化，无需同步。

## 遗留与后续

- 不透明度 30% 时，图谱的连线在图案复杂的背景上偏淡。
- 团队版页面与轨迹分析页仍有写死的底色，不在本次范围。
