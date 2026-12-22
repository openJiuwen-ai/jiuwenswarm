---
author_note: 原稿正文及署名信息完整保留；结构化作者待核实，不在迁移时推断。
designs: null
author: null
files: []
type: F
title: WebUI 组件目录与渲染适配
design_note: 历史原稿无已登记本仓 D 声明，保留未知状态；正文方案依据保持。
legacy_id: F_01_antd-components
path_date_note: 保留原文件名、稳定 ID 或正文建档日期；无可靠创建日期时不使用修订或迁移日期。
path_topic: webui_antd-components
path_date: null
modules: []
id: F_webui_antd-components
migration_previous_sources:
- migration_source: jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_01_antd-components.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 352eb4374f1421d7579cc143b53827ea1a1480e0
  migration_sha256: 9e9ff96bb933eb94cb8568ce4825dcbd4077c93a1aa394de39ca76dbc203e4ff
- migration_source: jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_01_antd-components.md
  migration_revision: 334c7e38a8123a24ea4d74da7678aec4b58f1491
  migration_blob: c0eab40ae6feffa45b958755834fd517404ea4cf
  migration_sha256: a67392280cf1aff07208aae934cb5c7a3df0ef6a145877a0573211b58ef8d5df
migration_source: jiuwenswarm/channels/web/frontend/src/features/webui/docs/features/F_01_antd-components.md
migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
migration_blob: c0eab40ae6feffa45b958755834fd517404ea4cf
migration_sha256: a67392280cf1aff07208aae934cb5c7a3df0ef6a145877a0573211b58ef8d5df
---

# WebUI 组件目录与渲染适配

建档日期：2026-10-30。最近修订：2026-12-17。关联契约：[S_01 组件规则](../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md)。

本文说明组件目录、属性校验器与渲染适配器如何协作，以及各项设计取舍的验证依据。
插件可用的属性、默认值和事件见 [S_17 组件属性规约](../../../jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md)。
页面挂载和实例生命周期见 [F_08 前端渲染](F_extensions-v2_frontend-render.md)。

## 背景与范围

[组件目录](../../../jiuwenswarm/channels/web/frontend/src/features/webui/catalog/componentCatalog.ts) 定义插件可以声明的组件、属性和事件。
[槽位目录](../../../jiuwenswarm/resources/extensions_v2/webui/slots.json) 定义组件可以出现的位置、作用范围和根节点限制。
例如，`application.entry` 属于整个应用，`conversation.input.below` 随会话切换。
组件能否显示还取决于宿主是否注册对应的渲染适配器并挂载目标槽位。

## 方案与取舍

```mermaid
flowchart LR
    Rules[组件属性与事件规则] --> Catalog[componentCatalog]
    Rules --> Check[checkPropValue]
    Catalog --> Tests[独立规则测试]
    Check --> Tests
    Catalog --> Protocol[协议处理]
    Protocol --> Renderer[SchemaRenderer]
    Registry[组件适配器注册表] --> Renderer
    Theme[宿主主题] --> Renderer
```

组件规则描述属性类型、默认值、必填字段、事件数据和跨属性限制。`checkPropValue`
验证规则对应的数据，返回错误字符串或 `null`，不发送网络请求，也不修改渲染树。
例如 Input 的 `ui.change` 数据必须同时携带字符串 `value` 和布尔值 `isComposing`。

前端先以目录默认值初始化属性，再校验并写入插件显式提供的值。必填字段检查通过后，
组件的 `validate` 检查跨字段约束，`prepare` 对合法属性执行组件特有的转换。
节点事件通过目录中的 `events` 规则校验，适配器通过 `emit(event, data)` 触发当前节点声明的动作。

## 模块职责

| 模块 | 职责 |
| --- | --- |
| [共享组件定义](../../../jiuwenswarm/resources/extensions_v2/webui/components) | 页内插件和 AgentServer 共用的属性、事件、默认值及子节点许可 |
| `catalog/components/` | 加载共享定义，执行跨字段校验，维护其余组件的前端规则 |
| `catalog/componentCatalog.ts` | 组装组件目录 |
| `catalog/slots.ts` | 声明槽位规则与根组件约束 |
| `catalog/types.ts` | 规则类型、目录构建与一致性检查 |
| `contracts/wire.ts` | 组件事件常量和协议版本常量 |
| `protocol/checkPropValue.ts` | 单项属性与事件数据的通用校验 |
| `renderer/adapters/` | 将规范化节点映射为 React 与 Ant Design 组件 |
| `react/WebUIThemeProvider.tsx` | 将宿主语义 token 与语言设置传给 WebUI 子树 |

`checkPropValue` 中的 nodes 规则只检查数组规模，完整节点遍历、Tabs 内容组和事件绑定校验
属于协议管线的职责。协议管线同时检查槽位根组件约束，返回与输入隔离的只读规范化树。

## 渲染与外观

**浏览器能力分支合并对齐（2026-11-04）**

合并组件属性迁移后，Avatar 图片统一使用 src，不恢复 url 别名；保留文字头像、受控 style 和 gap，
并在 S_17 同步可选 src、props.children、样式白名单及空头像约束。登录示例继续由插件计算首字素和配色。
Button / Text 及其他组件沿用目标分支的新属性，浏览器声明、存储、刷新和断线清理保留原能力协议。

本次验证：前端契约 166 项、组件 166 项、客户端能力 22 项、请求上下文 4 项、面板 6 项通过；
后端共享组件向量 632 项通过，Chrome 157 协议交互和 Vite 生产打包通过。
完整相关 Python 回归中仍有工作台用量恢复测试因未注册 session.usage 失败，已在合并前共同基线复现，
不作为本次新增失败。冲突涉及的主题变量已人工核对定义；遵循本地约束，未运行 tsc、格式化或静态检查工具。
未验证 Chrome 107 与其他操作系统。

**Avatar 原生属性与插件头像（2026-11-04）**

Avatar 适配器只把 src 传给 AntD，并透传 props.children 文本、alt、gap、size、shape
及受控 style；样式中的 backgroundColor、color、fontSize 分别使用 AntD 原生 style 字段。
图像优先、图像加载失败时显示 children、文本自适应缩放与 gap 均由 AntD 自身处理。
未声明内容时使用原生空头像；alt 只描述图片，不作为显示内容。不再接受 name，宿主不提取
首字母、不做账号哈希、不选色，也不根据尺寸计算字母字号。

style 只开放 backgroundColor、color 和 fontSize。两种颜色接受 CSS 十六进制的 3、4、6、8
位形式；fontSize 接受 1–4096 的数值像素，gap 接受 0–4096 的数值像素，其他样式键被拒绝。
这些限制在前端、Gateway 与 AgentServer 同步校验。颜色直接传给 AntD，不做宿主转换或修正。

登录示例负责账号展示：trim 与 NFC 规范化后，使用 regex 的 Unicode 字素分割生成大写首字素，
并按完整名称的确定性哈希选择六色之一，通过 children 与 style 下发。色板为
`#B1E795`、`#FDBD71`、`#FE9187`、`#FDBDCE`、`#89D7D8`、`#87CEEB`，字色为白色。
插件分别声明侧栏 14px、20px 菜单头像 10px 的字号；宿主不包含登录、账号或 teammate 的展示规则。

验证入口为前端组件、共享属性向量与 Gateway 登录示例测试，分别覆盖原生属性透传、图片优先与
失败后的原生 children 渲染、非法属性拒绝，以及插件内 Unicode 首字素、稳定配色和双尺寸声明。
验证结果：前端组件测试 134 项、契约测试 134 项、Gateway 与 AgentServer WebUI 事件测试
434 项全部通过，Vite 生产打包通过。重新打包并安装插件、正常重启服务后，在
`localhost:5173/chat/new` 实际页面分别验证 URL 图片与 props.children 文本模式；原标签页被
另一浏览器会话占用，验证使用同一地址的新标签页。侧栏与菜单头像分别为 32px/20px，插件下发
字号分别为 14px/10px；当前账号两处均为 T、背景 rgb(137, 215, 216)、白字，刷新后一致。
最终保留正式文本头像包，安装前后账号数据库 SHA-256 相同，现有登录会话继续有效。
遵循本地约束，未运行 tsc、格式化或静态检查工具；未验证 Chrome 107 与其他操作系统。

**普通按钮尺寸统一（2026-11-03）**

WebUI Button 的普通尺寸为 `size="medium"`（兼容 md），未指定 size 时也使用此尺寸。宿主通过 Ant Design
Button 组件 token 统一为高 32px、字号 14px、左右 padding 16px、图文间距 8px、圆角 8px，
并取消按钮的默认阴影。纯文字与图文按钮共用内边距，纯图标按钮沿用 32px 方形点击区。
小、大尺寸保留各自的尺寸语义；插件不直接配置 padding 或 CSS。Workbench 按钮辅助函数默认使用 md，
因此输入框上下方的普通操作与其余普通按钮使用同一规格。

验证：组件测试通过 69 项，Workbench 定向测试通过 7 项。独立浏览器预览使用真实 Provider 与
Button 适配器，实测普通、图文、主要、危险、ghost、禁用按钮均为高 32px、字号 14px、
左右 padding 16px、间距 8px、圆角 8px、无阴影，纯图标按钮为 32px 方形、图标为 16px。
本次未执行完整应用构建或在运行中的聊天页面复验。

**图标白名单单一维护入口（2026-11-03）**

Button 与 Dropdown 共用前端 `src/features/webui/icons/whitelist.json`，包含约 100 个 Lucide
图标及旧名称 `refresh` 的兼容别名。白名单记录协议名称与 Lucide 导出名称的对应关系，
宿主继续控制尺寸、颜色与按钮交互外观。新增图标只编辑该 JSON，不再手工修改组件枚举。

`scripts/generate-webui-icons.mjs` 校验名称、别名及已安装 Lucide 导出，生成前端静态导入表与
后端 Python 名单。生成文件随源码提交，后端运行时无需 Node 或前端源码。前端 dev/build 和
组件、契约测试自动执行生成，也可运行 `npm run generate:webui-icons`；
`npm run check:webui-icons` 检查生成结果是否过期。生成表只命名导入白名单图标，不使用全库动态索引。

验证结果：组件测试通过 69 项、契约测试通过 109 项、后端 WebUI 事件与 Workbench 测试通过 255 项。
覆盖全部白名单图标的 SVG 输出、主题颜色与尺寸、别名一致性、Button 新图标的标签与事件、
前后端名单一致性及非法名称拒绝。生成同步检查通过；本次未做完整应用构建或浏览器视觉复验。

**独立图标组件 Icon（2026-11-04）**

新增叶子组件 `Icon`，复用同一图标白名单：`name` 必填且只接受白名单名称，`size` 可选
small/medium/large（兼容 sm/md/lg，缺省 medium），不提供 `aria-label` 时按装饰图标渲染
`aria-hidden`，提供时必须非空并作为可访问名称。适配器从生成表读取 Lucide 组件，尺寸映射宿主
字号 token（small/medium/large 对应 SM/LG/XL），外观只取宿主注入的 className/style，
不开放任意 SVG、className 或 style；组件没有子节点和事件，也不作为槽位专用根组件。
协议版本不因新增组件变化。

**文字按钮与头部操作的外观边界（2026-11-03）**

聊天头部原来为所有插件 Button 注入刷新图标并隐藏标签，其他动作也会显示为刷新。
本次移除该槽位的 Button 内容覆盖，由插件显式声明 `icon="refresh"`、`iconOnly=true`
及 `variant="ghost"`；前后端同步扩展 Button 的图标白名单，Box 的槽位布局沿用现状。

`variant="ghost"` 继续映射为 Ant Design `type="text"`。主题提供器把 Button 的
`textHoverBg` 映射到 `--color-action-secondary`，与对话区原生按钮的 hover 一致；
聊天头部原生按钮及图标 Dropdown 的 hover 也使用该 token。其他 Button 变体保留库的颜色语义。
不通过重新实现原生文字按钮或向插件开放 style/className 达成外观统一。

验证结果：`test:webui-components` 通过 67 项，覆盖 refresh 图标、文字按钮标签与事件、
主题颜色更新；`test:webui-contracts` 通过 108 项；Python 的工作台轮次与 WebUI 事件测试
通过 254 项，包含头部树声明及前后端共享属性用例。
独立浏览器页加载真实组件、聊天 CSS、Tailwind 与浅色主题，确认顶部原生按钮、对话区复制按钮、
插件文字按钮、刷新图标按钮及省略号 Dropdown 的实际 hover 背景均为 `rgb(244, 244, 245)`。
当前 Chrome 聊天窗口访问授权超时，尚未在运行中的完整聊天页面复验；暗色仅有主题映射单元验证。

**轮次操作的图标入口**

Workbench 的轮次操作改用一个省略号菜单，保留刷新和详情两项业务行为。实现限定在 WebUI
组件及示例包，不修改聊天面板的槽位挂载代码。Button 新增受控的 `icon="ellipsis"` 与
`iconOnly`；纯图标模式保留 label 作为可访问名称。Dropdown 新增同名 icon 属性，由组件
直接渲染 Ant Design text 按钮，要求提供 ariaLabel；未声明 icon 的旧触发区继续使用 children。
展开状态只在组件本地保存，展开时保留浅灰背景，选择菜单项后关闭并派发一次 ui.select。

采用 Dropdown 自带图标入口，避免额外嵌套可聚焦按钮；不向插件开放任意 SVG、style 或
className。初版图标名称仅含 ellipsis，后续头部操作增加的 refresh 见上文。组件回归验证图标标签、展开/关闭、
菜单派发和禁用行为；共享属性用例由前后端共同验证。

2026-11-03 定向验证：`test:webui-components` 通过，新增纯图标 Button、Dropdown
展开/选择/关闭、禁用、断连和旧子节点触发区的回归；`test:webui-contracts` 通过 107 项。
Python 的 Workbench 轮次菜单与 WebUI 事件测试通过 252 项，覆盖前后端共享属性用例及轮次隔离。
尚未在实际聊天页面进行视觉验收。

`createComponentRendererRegistry()` 创建只读注册表。宿主组装时必须保证目录与注册表精确对应，
缺失适配器时拒绝组装；运行中找不到适配器则由实例错误边界处理，不能显示半棵可交互树。

Box 将 direction、gap、align、justify、wrap 和 flex 映射为 Ant Design Flex 属性。
Text 使用 Typography.Text，使用 `value` 提供文案，对齐 `type`、`strong`、`italic`、`underline`、`delete`、`code`、`mark`、`keyboard`、`disabled`、`ellipsis` 等属性；Button 对齐 Ant Design Button 属性并将 `ui.click` 交给节点绑定发送，断连或 disabled 时禁用。
按钮关闭中文双字自动插空格，保留插件原始标签。
Avatar、Card、Divider、Empty、Image 和 Tag 使用对应 Ant Design 组件（Avatar 使用 `src`）；Panel 只渲染内容，标题由宿主负责。
Iframe 固定使用 sandbox（脚本、表单、弹窗、模态框与下载白名单），不允许 `allow-same-origin`，并保留 referrerPolicy 限制。
加载提示为不拦截鼠标的角标，避免子资源未加载完时阻挡文档内的点击；隐藏或断连时释放浏览上下文，重新激活后重新加载。
2026-11-04 Iframe 体验调整：组件内提供适应面板和桌面宽度两种本地显示模式，默认适应面板；
桌面模式将 iframe 最小视口设为 1280px，由外层容器承载横向滚动，避免依赖跨域网页自身的滚动条。
模式切换只调整尺寸，不重建文档。重新加载按钮重建当前 src 的文档，在新标签页打开入口使用配置的 src，
不推断 iframe 内导航后的地址。加载超过 15 秒显示非阻塞提示，继续等待 load，不将超时判为失败。
这些操作仅由宿主处理，不新增组件属性或插件事件。当前实现与定向验证结果见下文验证记录。
安全取舍和兼容限制见 [F_08 的 Iframe 决策](F_extensions-v2_frontend-render.md#46-iframe-权限与点击交互)。

FileTree 使用现有实例状态端口保存滚动位置和宽度，解决目录数据 replace 后重挂载导致滚动回到顶部的问题。
组件右侧分界线支持拖拽和左右方向键，默认宽度为 240px；调整时为相邻预览保留空间，窄容器中自动收缩。
滚动和宽度只在本地保存，不增加协议字段、插件事件或服务端目录缓存；全局重挂载规则保持不变。

2026-11-23，`application.menu.main`、`task.function.main` 与 `conversation.panel.right` 改为 `keep-mounted`。这些槽位收到新帧时保留实例的整树挂载键，React 按节点协调新帧。FileTree 继续通过实例状态端口保存滚动位置和宽度。

FilePreview 保留文件标题和文本视图，在组件内部用原生 img 加载图片，不添加插件子节点。
宿主文件服务对 16 KiB 以内的文本继续返回 content；更大文本（最多 1 MiB）、图片和 PDF 返回 downloadUrl。
URL 指向从已授权文件描述符复制的受管快照，有效期为 10 分钟，并携带可信会话上下文中的用户路由信息。
原文件替换或删除不改变已签发快照；过期后重新选择文件获取新 URL。
文本 URL 按有界流读取并校验 UTF-8，HTML 仍逐字展示。
PDF 复用旧文件预览的原生 iframe 方式，不设置 sandbox，但只允许同源签名下载端点。
前端先以 `Range: bytes=0-4` 请求确认 application/pdf 响应和 `%PDF-` 文件头，拒绝重定向，
通过后让 iframe 使用原始下载 URL 加载，保留原生查看器的 Range 能力。
检查只收集前 5 字节，收到足够数据即取消读取，避免服务端忽略 Range 时下载整份文件；切换文件时中止检查。
后端也检查 PDF 文件头并沿用受管快照签发。文件头检查不保证 PDF 结构完整，最终展示仍取决于浏览器内建查看器。

[Title](../../../jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiTitle/WebUITitle.tsx) 直接渲染 Typography.Title，标题层级由插件选择，字号和间距沿用主题。
Text 的职责保持不变。

Input、Input.Password 和 TextArea 共用[输入草稿与事件处理](../../../jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiInput/useTextInput.ts)。
[Input](../../../jiuwenswarm/resources/extensions_v2/webui/components/input.json) 和 [Input.Password](../../../jiuwenswarm/resources/extensions_v2/webui/components/input-password.json) 各自完整声明属性、默认值、子节点许可和事件。
Web Client 与 AgentServer 读取对应的组件定义，修改其中一个组件的白名单不会改变另一个组件的可用属性。普通 Input 的 `autoComplete` 仍仅供页内插件和 Gateway 使用。
密码框使用 Ant Design 自带的显隐图标和状态，表单只管理字段值。插件通过 `autoFocus` 指定希望首次聚焦的输入框，宿主无需查找 DOM 或在更新时移动焦点。
[TextArea 适配器](../../../jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiTextArea/WebUITextArea.tsx) 将行数和自动高度交给 Ant Design，浏览器负责换行、粘贴和选区。
Web Client 和 AgentServer 从同一份 [TextArea 定义](../../../jiuwenswarm/resources/extensions_v2/webui/components/textarea.json) 读取属性和事件规则。

Ant Design 6.7.1 的多行输入框在组合输入结束时依次调用 `onChange` 和 `onCompositionEnd`。
适配器在后一个回调中发送最终文本，并忽略浏览器紧接着提交的相同值。这样插件只收到一次组合结束通知。
确认候选词时不派发回车事件。可编辑的 TextArea 保留原生换行，插件通过 `ui.change` 取得换行后的全文。

Ant Design 的只读输入框仍能接收焦点和回车。页内插件与 AgentServer 插件可独立绑定 `ui.press_enter`，
由插件决定如何使用当前值。只读状态继续阻止编辑和 `ui.change`，回车不会更改输入内容。

插件可能收紧输入上限，已有文本仍需完整显示，以便用户逐步删减。Input、Input.Password 和 TextArea 将 `maxLength` 原样传给 Ant Design。
前端和 AgentServer 在文本仍超过新上限时继续传递当前值，插件在保存时决定是否接受。

独立输入框在本地保留编辑值。插件需要在组件重建后恢复草稿时，使用 `value` 回填内容。
清空、只读、禁用和断连情况下的事件规则见 [S_01](../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md#接口与不变量)。

Switch 使用 Ant Design Switch 管理本地开关状态，按 checked、defaultChecked、false 的顺序初始化。
切换时为已绑定的 `ui.change` 发送 `{checked}`；未绑定事件时仍可本地切换。
disabled、loading 或断连时禁用；rebuild 槽位的合法 replace 重新初始化状态，不因初始化或更新主动派发 change。
可独立绑定 `ui.click` 接收切换后的 `{checked}`；同时绑定 change 和 click 时，一次点击依次派发两个事件。

Select 将 `popupMatchSelectWidth` 原样交给 Ant Design，保留其宽度计算和虚拟滚动规则。
Select 使用 Ant Design Select 管理本地选择值，value 优先于 defaultValue；合法 replace 重新初始化选择。
选择选项为已绑定的 `ui.select` 发送单个选项值 `{value}`，多选模式也按本次选择的选项发送。
搜索按 label 过滤，为已绑定的 `ui.search` 发送 `{searchValue}`；清空为已绑定的 `ui.clear` 发送 `{}`。
选择值变化由组件本地更新，可选 change 发送完整选择值，包含取消选项与清空；未绑定事件时保留默认操作，disabled 或断连时禁用。

TreeSelect 使用 Ant Design TreeSelect 管理本地选择值，treeData 的 key 缺省取 value，搜索按 title 过滤。
选中节点时为已绑定的 `ui.select` 发送该节点 `{value}`，为已绑定的 `ui.change` 发送整体选择值：
单选为字符串，multiple 或 treeCheckable 为数组，清空后分别为 null 与空数组。
清空动作另为已绑定的 `ui.clear` 发送 `{}`；三项分别绑定，未绑定事件时仍可本地选择，disabled 或断连时禁用。

Slider 使用 Ant Design Slider 管理本地数值，按 value、defaultValue 的顺序初始化，目录在缺省时准备合法默认值。
拖动或键盘调整的每次有效变化为已绑定的 `ui.change` 发送数值 `{value}`，不合并中间值、不等待回执。
未绑定事件时仍可本地调整；disabled 或断连时禁用，rebuild 槽位的合法 replace 重新初始化数值。

keep-mounted 槽位中，Switch、Slider 和 TreeSelect 在新帧重放受控值（包括同值），非受控默认值变化时重新初始化；默认值不变时保留本地编辑。Iframe 的 src、srcDoc 或权限变化时重新挂载文档，重置加载状态。

Tabs 使用 Ant Design Tabs 管理本地激活页，activeKey 优先于 defaultActiveKey，缺省取首个可用页签。
切换页签时为已绑定的 `ui.change` 发送 `{activeKey}`。未提供 `activeKey` 时由组件记录本地选择，提供时由服务端帧决定选中项。禁用页签和断连时不可切换。
隐藏页内容通过内容激活边界停用，其节点绑定在不可见期间释放，因此不会派发事件。
默认保留已挂载隐藏页的本地状态，destroyOnHidden 时卸载并在切回后重新初始化；页签内容计入 8 层与 512 节点预算。

Dropdown 使用 Ant Design Dropdown 渲染触发区与菜单，触发区由子节点提供，菜单项来自 `items` 数组。
点击或键盘展开由组件本地管理，不派发事件；菜单项选中时为已绑定的 `ui.select` 发送 `{key}`，
禁用项与断连时不派发。`danger` 菜单项由库渲染告警样式，`placement` 控制弹出方向。

组件的样式属性按语义区域登记。槽位宿主通过 `WebUIStyleOverrides` 按组件提供外观，渲染器将当前组件的配置作为 `hostStyle` 传入。
适配器直接声明原生样式属性，并在根节点合并插件与宿主类名。宿主内联样式优先。Box 与 Button 还可使用原生元素承接宿主布局和按钮样式。
适配器保留库组件的属性和交互语义，不复制整套控件实现。

`WebUIProvider` 内的主题提供器读取宿主 CSS 语义 token，生成 Ant Design 调色板所需的具体值，
并映射字体、字号与圆角。根元素的主题、颜色模式、class 或内联样式变化时重新读取；
缺失的 token 使用库默认值。语言设置决定库内置文案，主题与语言配置只作用于 WebUI 子树。
主题初始化保持 Provider 子树挂载，不释放已有实例或重复上报 ready。

## 页内视图的样式归属

组件目录和服务端校验复用[区域清单](../../../jiuwenswarm/resources/extensions_v2/webui/components/presentation.json)。页内渲染使用宿主选择的页内目录，服务端帧继续使用受限的样式字段和尺寸。视图用原生 `className`、`classNames` 标识目标，避免维护第二套节点标识。

视图注册时解析 CSS 文本，展开嵌套规则，限制每个选择器实际匹配的元素并为关键帧名称添加独立前缀。相对资源引用经当前激活包的资源解析器转换。目标视图的实例记录持有样式引用，最后一个引用结束时释放样式元素。弹层通过 AntD 公开的类名入口加入视图作用域，保留原生容器和定位。选择器隔离不能阻止固定定位造成的视觉覆盖。字体沿用宿主主题。

## 容器尺寸与滚动范围

Box 是插件协议中的布局容器。[适配器](../../../jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiBox/WebUIBox.tsx) 将排列和间距映射到 Ant Design Flex，
将尺寸与溢出属性写入容器样式。插件可以只让长列表滚动，将创建按钮留在列表外。Popover 负责定位气泡，列表高度由插件根据页面布局决定。

页内插件和 AgentServer 插件的页面都由浏览器渲染。两端读取[同一份 Box 定义](../../../jiuwenswarm/resources/extensions_v2/webui/components/box.json)，
避免同一布局在一个入口可用、在另一个入口被拒绝。两端分别校验尺寸和图片地址，AgentServer 只下发插件提供的属性。
浏览器补入默认值并加载背景图，图片地址必须能从浏览器访问。

**样式优先级与旧写法的日落条件**

已发布的插件依赖顶层属性，例如登录页用 `width` 限制卡片宽度，用 `backgroundImage` 指定背景。
插件可以逐项迁移到 `props.style`，未迁移的字段继续生效。两端按同一份白名单校验样式。
背景图仍交给资源适配器加载。定位、层级和任意资源样式不在开放范围内。

宿主样式优先于插件样式，插件样式优先于旧顶层属性。Ant Design Flex 会将数字间距和伸缩值写入内联样式，
因此适配器在已有同名样式时省略对应的 Flex 参数。断点隐藏仍由 `visibleFrom` 管理，以保持显示和交互状态一致。

在保留挂载的页面同时设置 `padding` 和 `paddingLeft` 后，单独移除 `paddingLeft` 可能清空左侧内边距。
相同操作在 React 原生元素和 Ant Design Flex 上均可复现。插件应统一使用简写或分项属性，宿主不在渲染后重写样式。

只有在各宿主支持等效写法、市场插件完成迁移且仍受支持的已安装版本不再依赖旧字段后，才考虑移除对应顶层样式属性。当前未设下线日期。

## 气泡触发区与正文交互

Ant Design 需要在同一元素上监听事件并测量位置。[Popover 适配器](../../../jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiPopover/WebUIPopover.tsx)
用一个容器包裹触发区内的按钮、图标或文字。正文通过[共享定义](../../../jiuwenswarm/resources/extensions_v2/webui/components/popover.json)
的 `nodes` 分支复用组件树校验和事件定位。触发方式数组只包含枚举值，不参与节点遍历。

适配器将 `open` 和 `defaultOpen` 直接传给 Ant Design。若宿主用旧的本地展开值补齐 `open`，
插件关闭气泡后再省略该属性，保留挂载的气泡就会意外重开。
侧栏收到新内容时会重建组件，插件若要在展开时刷新列表并保持气泡可见，
需要在重绘时传入 `open`。选择操作后是否关闭气泡、是否打开编辑窗，也由插件决定。

父内容停用或断连时，`disabled` 暂时隐藏气泡，Ant Design 仍可能因点击或延迟悬停而改变展开状态。
非受控时，适配器继续根据 `onOpenChange` 更新正文的交互状态，避免恢复后气泡可见但按钮无法操作。
统一渲染器在停用或断连期间释放事件绑定，插件不会收到这段时间的开关通知。
适配器使用 `fresh` 让缓存的正文及时获得交互状态，进入受控模式后清除非受控时的记录。

## 表单字段与提交

具名 Form.Item 由 Ant Design 管理当前值和校验状态。字段绑定属性来自[共享字段定义](../../../jiuwenswarm/resources/extensions_v2/webui/components/form-fields.json)，
初值和交互数据复用对应控件的取值约束。这样开关保留布尔值，多选保留数组，单选清空也不会被转换为空字符串。
控件仍可发送自身事件。需要整表草稿的插件可以订阅 Form 的 `ui.values_change`，自行判断是否保存或放弃修改。

原生表单按浏览器的提交按钮顺序处理回车。渲染器在同一实例内解析按钮关联，使用隔离的 DOM 标识，
通过提交事件的 submitter 找到对应按钮，校验成功后只发送该按钮的操作。未指定 htmlType 的既有 Button.form
继续在点击时校验。浏览器在没有提交按钮的情况下触发隐式提交时，Ant Design 仍执行校验，
但没有按钮接收字段值。宿主不额外监听回车键。

普通按钮随内容停用释放事件绑定，保留按钮本身的外观。提交和重置会直接操作表单，
且表单可能位于已隐藏的页签中，外部按钮仍可点击。因此，表单在停用期间拦截原生提交和重置，保护未保存的字段。

## 弹窗与自定义底栏

### 显隐与编辑状态

用户在编辑时点击关闭，插件可能需要保留草稿，询问是否放弃修改。因此，插件通过 `open` 控制显隐，
[Modal 适配器](../../../jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiModal/WebUIModal.tsx) 只把用户的操作通知插件。
保存失败时，插件可以保持弹窗打开并显示错误。需要二次确认时，插件可同时显示编辑窗和确认窗。

例如，编辑数据空间时，插件分别为名称 Input 和描述 TextArea 绑定 `ui.change`。
插件收到 `isComposing=false` 时记录完整字段值，点击保存时读取同一份草稿。
也可以用 Form.Item 管理这两个字段，让自定义底栏中的提交按钮关联表单，校验通过后直接接收字段值。

槽位重绘可能重建整个编辑窗。插件在重绘时用 `value` 回填最新内容。
这能恢复字段值，不能保证恢复光标和滚动位置。弹窗自身的 `destroyOnHidden` 只控制隐藏后的内容销毁。

### 底栏按钮的事件归属

默认底栏由 Ant Design 提供，弹窗接收确定和取消请求。自定义底栏中的按钮可以表示“上一步”“保存草稿”等不同操作，
每个按钮绑定自己的事件。宿主按按钮的实际位置派发，避免一次点击同时触发按钮和弹窗两个处理器。

Web Client 和 AgentServer 共用 [Modal 组件定义](../../../jiuwenswarm/resources/extensions_v2/webui/components/modal.json)。
其中 `footer` 允许组件数组。前端把数组中的节点归入 `contentGroups.footer`，交给已有的组件渲染器。
AgentServer 按同一份规则校验节点和定位事件来源。正文和底栏即使都包含一个保存按钮，也能通过各自的节点路径区分。
底栏的可选形式和事件约定见 S_17 第 4.28 节。

### 应用入口页的浮层

[应用入口页](../../../jiuwenswarm/channels/web/frontend/src/features/webui/react/WebUIEntryHost.tsx) 使用原生对话框隔离工作台。浏览器会阻止用户操作对话框外的内容，
包括 Ant Design 默认挂到 `document.body` 的下拉菜单和弹窗。入口宿主通过 `getPopupContainer` 将浮层挂到当前对话框内，
使用户可以操作浮层，同时保持工作台不可交互。其他槽位的挂载容器不变。

入口页会拦截键盘事件，因此 Ant Design 在 `window` 上注册的监听器收不到 Esc。
入口页中的弹窗需要提供可点击的退出方式。交互边界见 [S_01](../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md)。

## 验证入口

### 视图样式与组件区域

前端组件、契约、页内实例、事件、协议、运行时和渲染器测试共 1,175 项通过。用例覆盖跨视图定向渲染、重载清理、保留类名前缀、区域校验，Select、Text 和纵向 Slider 默认样式与 `styles.root` 的优先级，以及宿主 `hostStyle` 与插件类名、弹层作用域的合并。AgentServer WebUI 测试 951 项通过，使用临时目录内项目锁定的 Gateway 和 Core 源码。

Chrome 中使用两个模拟发布的页内插件、实际 WebUI 注册与实例渲染路径和模拟传输。按锁定的选择器解析器 6.1.6 验证，同名视图分别得到各自的字间距和动画名称，宿主同名按钮未匹配。`linear` 作为关键帧名称时保留同名缓动函数，动画名称的 `var()` 回退值和 `image-set()` 两类资源地址均按目标视图解析。Select、TreeSelect、Dropdown、Popover 和 Modal 的弹层根与内容区域均应用所属视图样式。释放插件后，对应的样式元素数回到零。未验证完整桌面安装包、真实 Gateway 连接或 MindAgent 登录流程。

### 标题、密码框与下拉宽度

React 18.3.1 和 Ant Design 6.7.1 下，组件、契约、事件及渲染测试共 1,075 项通过，AgentServer WebUI 测试 943 项通过。
浏览器验证使用 Chrome 159、WebUIHost、当前组件目录和模拟传输。中英文标题可切换，首次挂载输入框获得焦点，
密码显隐不发送编辑事件，按回车仅提交一次表单。选择框宽度为 180px 时，默认及显式 true 的下拉框均为 180px，
false 时长选项可撑宽下拉框，指定 340 时下拉框为 340px。
使用插件指南中的登录表单示例，进程内 WebUIRuntime 下发渲染树，Chrome 中的 Web Client 适配器构造提交请求，经测试通道送至 WebUIDispatchAdapter。
正常提交仅触发一次处理器，密码字段被改成布尔值时请求被拒绝。未覆盖真实 Gateway 连接或桌面安装包。

### 表单校验和操作分发

使用 Ant Design 6.7.1、React 18 和模拟传输，`test:webui-components` 的 523 项及 `test:webui-contracts` 的 357 项均通过。
表单用例覆盖七种字段控件、空值和初值优先级、字段与表单事件、禁用继承、提交按钮归属、重置、
失焦和提交校验、断连与重绘。运行时用例还检查越界值、无效引用和伪造的变更数据。
未绑定点击事件的提交按钮仍触发本地校验。连续发起两次提交时，AntD 将先前尚未完成的校验标记为过期，仅向最新通过校验的按钮交付字段值。
Gateway 登录使用的具名表单仍按原有按钮关联方式验证。空表单和带独立事件的输入框在 Web Client 中可用，Gateway 的独立校验器仍有原先的限制。

Chrome 159 组件验证页使用 WebUI 渲染器、运行时和模拟传输。在只有一个单行必填框且没有提交按钮时，
按回车后 WebUI 与原生 Ant Design 显示相同的必填提示，WebUI 未派发按钮事件。只关联旧版 Button.form 时，
有效输入按回车未提交，点击按钮提交一次。切换页签后，外部按钮无法提交或重置已隐藏表单的草稿。
普通按钮在停用前后外观一致，停用期间点击未派发事件。TreeSelect 保留初始禁用项并允许新增可用项，点击其他禁用项未派发变化事件。

Chrome 159 的页内测试插件在必填项为空时保存了草稿，关闭前按草稿差异决定是否确认。选择继续编辑后字段值恢复，
改回已保存值后直接关闭。浏览器还验证了单行输入回车选择首个提交按钮、点击第二个按钮、备注换行和中英文校验错误。
AgentServer 往返验证见 [F_07](F_extensions-v2_ui-contributions.md#表单交互与数据校验)。

Gateway 登录示例的登录、注册页面使用本机 Gateway 模型和校验器，保留原有点击提交行为。
MindAgent 验证仅抽取地址和登录表单及其按钮，在内存中移除额外的外观标记和未开放的输入框属性，
用 `htmlType="submit"` 代替 `submitOnEnter`，两张表单均能在校验通过后按回车提交一次。
未改动插件包，未覆盖真实 Gateway 连接、插件持久化或桌面部署。

### 列表、气泡与多行编辑

Chrome 159 分别加载页内插件和通过测试通道连接的 Python `WebUIRuntime`。两条路径使用相同的侧栏、组件声明和模拟数据。
自动化测试通过共享用例检查两端对属性与事件的接受范围，并分别验证前端交互和服务端事件定位。

| 场景 | 验证结果 |
| --- | --- |
| 容器布局 | 两端都按插件样式覆盖顶层的宽度、间距和背景图。只请求生效的背景图。设置 `display: flex` 后，容器仍随视口宽度跨过断点而隐藏和恢复。 |
| 长列表 | 在限高 180px 的列表中滚动到第 20 行后，创建按钮仍可点击，末行菜单也能打开对应的编辑窗。 |
| 气泡与菜单 | 点击入口可展开并刷新列表，点击外部可关闭。编辑和删除各自只触发一次菜单选择，未触发空间切换。 |
| 气泡受控切换 | Chrome 159 组件验证和 React 回归测试均确认，点击展开、传入 `open: false` 再省略 `open` 后气泡保持关闭。父内容停用或断连时，保留的正文按钮不派发事件。 |
| 气泡恢复交互 | 在 Chrome 159 中通过测试通道模拟断连或父内容停用，点击或悬停入口均未向插件派发事件。恢复后，已展开的气泡内点击一次按钮只派发一次操作。 |
| 编辑与保存 | 编辑窗回填多行内容。保存并重绘后，连续空行和末尾换行得到保留，清空后保存得到空字符串。 |
| 调低输入上限 | 在弹窗中将上限从 600 调至 500 后，两个输入框都保留了原有的 600 字。删除一个字后插件收到 599 字，只读框按回车仍上报 600 字。 |
| 中文输入 | 浏览器模拟组合输入时，确认候选词未触发回车事件，组合结束只上报一次最终值。 |
| 只读输入 | 单行和多行输入框都能点击。回车只通知已绑定的插件，原有文本和换行保持不变，输入字符未产生修改事件。 |

**已知限制**

- 保留挂载的页面中，插件若在内层 Dropdown 展开时直接隐藏气泡，菜单可能仍然可见，点击不会派发业务事件。
  设置 `destroyOnHidden` 可在隐藏动画结束后销毁正文和菜单，同时清除正文组件的本地状态。
- 输入框的 `maxLength` 按 UTF-16 码元计数，事件文本受 UTF-8 字节上限约束。超出协议上限时，输入框仍可显示新内容，
  插件收到的最后一次有效编辑值可能仍是旧值。普通保存按钮不会重新读取输入框。
- 验证使用模拟业务数据和浏览器组合输入事件，未覆盖系统输入法、真实 Gateway 转发或 DataSwarm 持久化。

### 弹窗、底栏与应用入口

| 验证场景 | 观察结果 |
| --- | --- |
| 普通页面的确认与取消 | 插件可在确认后保持弹窗打开或关闭。取消按钮、关闭按钮、遮罩和 Esc 均可发出取消请求。 |
| 编辑与二次确认 | 继续编辑时保留插件回填的草稿，放弃修改后恢复原值。模拟保存失败后可原地重试。 |
| 自定义底栏 | 每次点击只触发对应按钮的操作，正文和底栏的事件来源可区分。 |
| 显示与生命周期 | 按钮文字随界面语言切换。断连时弹窗隐藏，重绘或隐藏不会额外发出取消请求。 |
| 应用入口页 | Select、TreeSelect、Dropdown 的选项可点击，Modal 可点击确认和关闭。入口可清空和重新打开，工作台快捷键保持隔离。 |

浏览器验证使用 Chrome 159。编辑流程使用临时页内插件和经测试通道连接的 Python `WebUIRuntime`，
入口页使用模拟 WebSocket。验证未覆盖真实登录服务、Gateway 转发和持久化写入。

自动化回归覆盖默认底栏与自定义底栏、正文和底栏的节点定位、非法子节点拒绝以及重绘时的内容保留。

### 2026-11-03 组件接口修复

本次修复范围为 Select 整体选择事件、文本和按钮变体、行数校验、Dropdown 触发区以及尺寸别名。
Select 新增可选 `ui.change`，发送整体值，保留原有 select/search/clear 绑定；前后端共同检查模式、
选项、重复值和 maxCount。已作为初始值下发的禁用选项可保留，但不能通过事件新增禁用选项。
Text 的显式 tone 优先于 variant；primary、danger、ghost 分别映射主题主色、错误色、弱化文本色；
Button.secondary 使用 filled 外观。max_lines 只接受正整数，省略表示不限行。
Dropdown 必须在 icon 与非空 children 中选择一个触发区，避免空入口或静默丢弃子节点。
size 统一推荐 small/medium/large，兼容 sm/md/lg；Switch/Card 只支持 small/medium 两档，
Avatar 继续兼容 default 和像素数值。别名在组件准备阶段转换，后端接受相同取值。
槽位 rootComponents 的说明明确区分专用根组件许可与右侧面板的完整根白名单，允许范围保持原样。
采用兼容别名和可选事件，避免现有插件批量迁移；不通过放开任意样式解决变体问题。
验证计划：组件属性、完整渲染树、真实适配器交互及后端交互门禁回归；页面由用户手工验证。
实施状态：代码与文档已更新。前端组件、契约、事件测试共 286 项通过；后端规则测试共 291 项通过。
未运行格式化与静态检查工具；未打开浏览器，实际页面效果由用户手工验证。

`npm run test:webui-contracts` 检查属性合法与非法输入、组件事件数据、跨属性约束、
默认值准备以及目录登记范围。协议、运行时、传输和渲染器分别由
`test:webui-protocol`、`test:webui-runtime`、`test:webui-transport` 和 `test:webui-renderer` 验证。
`test:webui-components` 使用真实适配器验证布局、文本、按钮派发、Switch 状态与 change/click、
Select 选择/搜索/清空、TreeSelect 选择/整体值/清空、Slider 数值变更、Tabs 页签切换与内容重建、
Dropdown 菜单展开与 ui.select、宿主外观、主题继承和 Iframe 生命周期。
`test:webui-input` 定向验证 Input 的 click、change 与 Enter 数据、组合输入保护、禁用、草稿更新和 WebClient 传输封装。

2026-11-03 文件预览及目录交互定向验证：`test:webui-components` 通过 60 项，
包含目录展开与预览更新后的滚动恢复、拖拽与键盘调宽、节点状态隔离及移除/清空后的重置；
后端 `test_session_files.py` 与 `test_webui_events.py` 通过 252 项，Windows 下跳过符号链接和 FIFO 两项。
此前独立测试页中的图片和大文本显示正常；PDF 在带沙箱的试验分支中为空白，曾暂停 PDF 预览。
本次改用来源受限的原生 PDF iframe，实际浏览器中的显示效果尚待手工验证，不将此前空白的原因认定为已查明。
本次 `test:webui-components` 通过 65 项；`test_session_files.py` 通过 21 项，Windows 下跳过符号链接和 FIFO 两项。
回归覆盖原生 PDF iframe、来源及响应检查、有界读取与切换取消，以及可信用户路由、快照隔离、有效期和失败清理。
本次修复后 `test:webui-components` 通过 63 项；后端文件服务、Ops、组件规则、受管资源和下载端点
定向测试通过 333 项，Windows 下跳过符号链接及 FIFO 相关测试 6 项；AgentOS 受管下载分支另通过 5 项。
尚未完成完整 WebClient 跨进程及 AgentOS 部署联调。

2026-11-04 Iframe 体验调整验证：`npm run test:webui-components` 通过 78 项。
新增回归覆盖适应面板/桌面宽度切换不重建文档、外层滚动样式、同 URL 重新加载、失败后重试、
原始地址的新标签页入口，以及慢加载提示在 load、隐藏和卸载时的计时器清理。
本次使用 JSDOM 验证交互及样式规则，未操作浏览器；真实网页的滚动条、窄屏和主题显示待用户手工验证。

2026-11-04 文案字段统一：Button 和 Text 以字符串 `value` 提供文案，前后端不接受
`props.children`，也不为这次尚未发布的字段变更保留别名。适配器将 `value` 映射为 React 内容，
容器的节点级 children 不变；工作台、Token Weather 及相关示例和断言同步迁移。
Button 的 `type` 等样式属性继续按白名单校验，不通过放开未知属性解决插件渲染失败。
前端 `test:webui-components`、`test:webui-contracts`、`test:webui-events` 分别通过 80、139、93 项，
包括空文案、点击派发、children 拒绝及非法更新保留上一帧有效界面。
使用 Python 3.12 虚拟环境直接调用后端规则、树校验和序列化，133 个用例通过。
pytest 被环境缺少 `openjiuwen.core.events.ops_impl.store` 阻断，未完成后端完整回归。
未操作浏览器、未运行静态检查或完整构建；运行服务是否已加载当前源码及实际插件恢复仍待手工确认。

### 2026-11-04 Props 权威规约与三端核对

新增 S_17，逐项列出当前 21 个组件、162 个顶层 props、嵌套对象、事件数据、子节点与根限制。
功能影响清单覆盖插件视图、校验、序列化、实例与事件门禁、适配器、全部 15 个槽位及页面宿主、
主题图标、文件资源、通信转发、示例和安装副本。根目录与两端 AGENTS、S_01、开发指南和中英文插件说明均引用该规范。
后续属性变更从 S_17 开始，默认同步相关实现与调用方；当前不提供从 Markdown 自动生成实现的能力。

核对发现并修复两处已有差异：前端 Dropdown 拒绝空菜单 key；后端 Divider 拒绝两种标题来源并存和竖向标题子节点，
并补充共享非法属性用例及前后端完整树回归（包含 Tabs 内嵌场景）。

验证结果：

- 临时核对脚本确认 S_17 与两端的全部组件名、字段名和必填项一致，文档默认值与前端目录一致；
  递归比较两端属性 / 事件类型、嵌套字段、枚举与子节点许可，补齐共同默认规模限制后结果一致。
- `npm run test:webui-contracts` 通过 150 项，`npm run test:webui-components` 通过 84 项。
- Python 3.12：`test_webui_events.py -k "divider or component_cases"` 通过 9 项；
  `-k "shared_browser or dropdown"` 通过 209 项，两次均使用 `--no-cov`，不代表完整后端测试。
- 9 份维护入口和规范文档的 158 个相对链接均有效；新文件单独检查空白，Git 未暂存和暂存差异检查通过。

首次测试受沙箱子进程 / 用户日志目录权限限制，授权后重跑通过。未运行格式化、静态检查、完整构建或浏览器操作；
运行服务和已安装插件副本未在本次任务中重启或更新，页面验收由用户手工完成。

### 2026-11-04 Icon 组件

新增叶子组件 Icon，字段与 [S_17 §4.21](../../../jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md)
一致：name 必填并限定共享白名单（含 refresh 别名），size 可选 small/medium/large（兼容 sm/md/lg，缺省回退 medium），
aria-label 可选且提供时必须去空白后非空；省略标签时按装饰图标渲染 aria-hidden，提供时以 trim 后文本作为 img 名称。
组件无子节点、无事件，也不作为槽位专用根组件。适配器从生成表读取 Lucide 组件，尺寸映射宿主字号 token
（small/medium/large 对应 SM/LG/XL），外观只取宿主注入的 className/style，不开放任意 SVG、className 或 style。
catalog 规则、适配器注册、后端 COMPONENT_RULES 与共享正反用例同步更新；组件总数由 20 调整为 21。

验证结果：

- 前端按 package.json 相同的 esbuild 参数重建测试入口并直接运行测试文件（当前会话沙箱禁止测试脚本的
  子进程写入工作区缓存，原 `npm run test:webui-*` 未能直接执行）：test:webui-contracts 150 项、
  webuiComponents 19 项、webuiComponentsReact 65 项、test:webui-events 93 项、test:webui-protocol 14 项、
  test:webui-renderer 16 项通过，均为 0 失败；SVG 导入按原构建脚本的 stub 行为等价处理后验证。
- 后端 test_webui_events.py 通过 336 项，包含 4 条合法与 5 条非法 Icon 共享属性用例。
- 未运行格式化、静态检查、完整构建，也未在浏览器中做视觉验收。

### 2026-11-04 合并后插件 Props 对齐

Gateway 规则仍使用旧 Button / Text / Avatar 字段，导致新前端拒绝登录示例，
而 FS / MCP Probe 的旧排版字段也无法通过 AgentServer 当前校验。
按 S_17 将示例迁移为 Button.value、Text.type / strong / code / ellipsis、Avatar.src；
不增加旧字段别名。单行截断改用 ellipsis，多行截断没有等价属性，移除该限制并保留原有内容长度上限。

Gateway 共用组件同步新字段、尺寸别名、Select.ui.change 和 FilePreview.downloadUrl，
继续保留本域的 Form / Form.Item、Button.form、布局、Input.autoComplete、Image.fit 与富菜单能力。
前端表单名称和引用与 Gateway 统一为非空、最多 200 UTF-8 字节，规则至少声明一种校验条件。
Button.icon 从同一图标白名单生成本域规则，不跨宿主 import；Gateway 继续拒绝独立 Icon 与 Dropdown.icon。
补齐 AgentServer Dropdown 展示触发区及 Gateway Divider 标题约束，保持完整树校验一致。

验证结果：

- `npm run test:webui-contracts` 和 `npm run test:webui-components` 各通过 150 项；
  后者包含 53 条 Gateway / 浏览器共享完整树用例。React 测试有 act / useLayoutEffect 警告，退出码为 0。
- Python 3.12：Gateway Extensions V2 全目录、AgentServer test_webui_events.py、
  test_probe_example_props.py 共通过 656 项；覆盖登录 ZIP 安装及交互、共用属性和事件向量、探测面板空态 / 成功 / 失败。
- 新增 Dropdown 多触发节点、交互后代、Image 预览约束后，相关两侧定向回归 9 项通过。

未运行格式化、静态检查、完整构建或浏览器验证。未更新真实安装副本或重启服务；
修改仓库示例不会自动更新已安装插件，需按示例说明更新副本并重新加载对应宿主。

### Iframe 最小宽度（2026-11-04）

按 S_17 同步 Iframe.minWidth：有限数值 0..4096px，默认 0。宿主移除适应 / 桌面宽度切换，
URL 与内联文档使用相同的最小宽度和外层滚动规则，不根据来源类型判断布局。保留刷新、外链和固定沙箱。
容器尺寸变化只影响布局；插件 replace 仍遵循现有整树重建契约。Token Weather 详情声明 360px。

前端组件与 React 回归 214 项、插件与 Gateway 渲染回归 367 项通过，Vite 打包通过（15.75s）。
Chrome 组件预览实测容器 306px、iframe 360px、横向滚动距离 54px；恢复宽容器后两者均为 758px，
水平溢出消失。预览使用受控观测数据，未调用模型。未重载共享真实服务或更新其安装副本。

### Iframe 来源栏与真实安装验证（2026-11-04）

工具栏左侧只读展示插件声明的 src；内联文档显示完整国际化的“插件页面 / Plugin page”。
来源文字可选择复制，超长单行省略，title 保留完整值。沿用现有字体和语义色变量，
不新增插件属性或导航能力；固定沙箱、刷新、外链和 minWidth 规则保持原契约。
显示值是声明的来源，不代表跨域 iframe 内部跳转后的当前地址。

The iframe toolbar shows the configured source URL as selectable, read-only text. Inline documents show
“Plugin page” in the current interface language. Long sources truncate on one line and retain the full
value in a native tooltip. This introduces no new plugin props or navigation capability.

前端组件和 React 回归 226 项通过，Vite 打包通过（21.65s）；后端插件、工作台、事件和 Gateway
渲染定向回归 786 项通过。真实 Chrome 会话确认网页来源 https://www.weather.com.cn/ 与 1280px
最小宽度、内联详情“插件页面”与 360px 最小宽度。人工核对来源字体 13px、次级文字语义色、
可选择文字和单行省略均实际生效。截图为本次 plugin-update-200820 输出目录的
iframe-source-url.png 与 iframe-source-inline.png。本次工具操作未发起模型调用。

### 2026-11-05 MediaSurface 与应用背景

新增 Gateway 专用根组件 MediaSurface（[S_17 §4.24](../../../jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md)）与
应用级槽位 application.background（single，rootComponents=['MediaSurface']，strictRoot=true）。
槽位规则新增 strictRoot，右侧面板改用该标记表达原有的严格根约束；根专用组件列表由 normalizeTree 统一导出。
适配器按 kind 渲染图片、视频或 sandbox="allow-scripts" 的 iframe，宿主策略经 MediaSurfacePolicyContext 注入；
WebUIBackgroundHost 在 WebUIAppRoot 中全窗口底层挂载该槽位。行为契约见
[Gateway S_07](../../../jiuwenswarm/gateway/extensions_v2/docs/specs/S_07_media-surface.md)，方案与浏览器验证见
[Gateway F_10](../../../jiuwenswarm/gateway/extensions_v2/docs/features/F_10_media-surface-and-background.md)。
组件总数由 23 调整为 24；没有新增用户可见文字。

验证结果：

- test:webui-contracts 150、test:webui-protocol 14、test:webui-components 193（含 38 条新增 Gateway / 浏览器共享用例与
  5 条 MediaSurface / 背景宿主 React 用例）、test:webui-renderer 17、test:webui-runtime 19、test:webui-client 22、
  test:webui-events 93、test:webui-transport 9，均为 0 失败。
- `npm run build` 成功（tsc 与 vite build）。
- 内置浏览器验证了图片、视频、超时回退与清除；HTML 页面的双向消息、错误回退与减少动态在 Chromium 157 无头模式中验证，记录见 F_10。

应用形态组件由专用入口适配器和主窗口会话桥接承载，沙箱页面由插件提供；契约见 [S_11](../../../jiuwenswarm/gateway/extensions_v2/docs/specs/S_11_application-presentation.md)，实施和真实 DMG 验收见 [F_15](../../../jiuwenswarm/gateway/extensions_v2/docs/features/F_15_application-presentation.md)。

### 2026-12-01 Iframe 片段原地更新

片段（`#` 之后）变化的 iframe 地址不再重建文档：文档身份改用不含片段的地址，保留现有浏览上下文并更新
`src` 属性，由浏览器执行同文档导航，插件页面可监听 `hashchange` 原地刷新；路径、查询串、`srcDoc` 与
`allow` 变化仍重建；错误态下的片段变化重新进入加载态以重试，不会停在错误提示。工具栏来源文字省略片段，完整地址保留在悬停提示与外链。契约见
[S_17 §4.18](../../../jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md)与
[S_01 C-18](../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md)。

验证结果：

- `npm run test:webui-components` 通过 479 项，含新增的片段变化保持同一 iframe、不重置加载态、工具栏隐藏片段用例；
  路径变化与 `srcDoc` 变化仍重建的原有用例保持通过。
- `npx tsc -b` 通过。未运行格式化与静态检查；未在真实浏览器重验片段导航，由插件安装后手工确认。

### 2026-12-15 Checkbox

Web Client 构建时通过 `@webui-resources` 导入 [Checkbox 规则](../../../jiuwenswarm/resources/extensions_v2/webui/components/checkbox.json)，
AgentServer 运行时从 Python 包读取同一份定义。[槽位目录](../../../jiuwenswarm/resources/extensions_v2/webui/slots.json) 同步迁入该资源目录，槽位定义保持不变。
[适配器](../../../jiuwenswarm/channels/web/frontend/src/features/webui/renderer/adapters/webuiCheckbox/WebUICheckbox.tsx) 将可选标签和选中值交给 AntD，交互遵循 [S_01 C-35](../../../jiuwenswarm/channels/web/frontend/src/features/webui/docs/specs/S_01_components.md)。

2026-12-16 验证了有无标签、受控重绘、未绑定、禁用、语言切换和事件数据校验。
前端 `webui-contracts`、`webui-events`、`webui-components`、`webui-page-instances`、`webui-protocol`、
`webui-runtime`、`webui-renderer` 七组测试共 910 项通过，
Python WebUI 和插件包槽位测试共 713 项通过。Chrome 159 验证了点击与空格键操作，浏览器通过临时通道连接 Python WebUIRuntime，未经过 Gateway。
