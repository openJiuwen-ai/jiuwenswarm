# 插件页面布局配置

application.entry 提供整个视口的承载区域。插件使用通用 Box、Image、Card 和 Form 组合页面；没有登录专用布局组件，也不需要额外引入 AntD Layout/Grid/Splitter。

## 尺寸与排列

页内插件和 AgentServer 插件使用相同的 Box 属性和默认值。各属性的取值范围见 [S_17 第 4.1 节](../../../../../../../../extensions_v2/docs/specs/S_17_webui-component-props.md#41-box)。

Box 默认使用弹性布局，顶层 `direction`、`align` 和 `justify` 决定排列与对齐。插件也可在 `props.style` 中设置
`flexDirection`、`alignItems` 和 `justifyContent`。同一项以宿主外观优先，其次是插件的 `style`，最后是顶层属性。

百分比宽度相对于父容器的可用内容宽度计算。设置 `width="100%"`、`maxWidth` 和 `marginInline="auto"` 时，
内容在窄容器中占满可用宽度，在宽容器中保持最大宽度并水平居中。

## 滚动区域

页内插件和 AgentServer 插件通过 Box 的 `props.style` 设置滚动区域。
`style.maxHeight` 限制容器高度，百分比高度需要父容器有可计算的高度。
当内容高于容器时，`style.overflowY="auto"` 允许纵向滚动。内容宽于容器时，`style.overflowX="auto"` 允许横向滚动。

插件通过子节点的位置决定滚动范围。标题、列表、操作区并列时，只给列表所在的 Box 设置高度上限和滚动属性，
滚动列表就不会移动标题和操作区。

## 响应式显示与图片

低于 `visibleFrom` 指定的视口宽度时，Box 不占布局空间，子树停止派发事件。其余子节点按父容器的对齐方式重新排列。

Box 的背景图默认居中且不重复。`style.backgroundSize` 优先于顶层 `backgroundFit`，`Image.fit` 控制独立图片缩放。
`contain` 保留完整图片，`cover` 填满区域并裁切超出部分。插件提供图片地址，浏览器通过通用资源适配器加载受保护的 Gateway 资源。
外部图片请求不携带宿主的请求绑定值。

## 宿主区域与品牌

页内插件在 `application.appearance` 声明视图，调用 `ops.appearance.apply` 按部件设置或撤回外观。资源使用本包的 `ops.assets.url`。同一部件整体替换，卸载后释放。Gateway 快照仍按 Gateway 原有协议接收。

- `colors.surfaces` 可按 `sidebar`（导航栏与会话侧栏）和 `newConversation`（新会话）分别配置背景。允许字符串属性 `backgroundColor`、`backgroundImage`、`backgroundSize`、`backgroundPosition`、`backgroundRepeat`。图片支持单个本包 URL、原生渐变或 none。不能通过 CSS 变量或其他间接方式加载图片。
- 页内插件可以把品牌名 `identity.name`、欢迎语 `welcome.default` 和 `welcome.modes` 中的文字设为空字符串，为空的部分不显示；都为空时整行不显示。未设置时使用品牌名称及当前模式的欢迎语。品牌名为空时，启动页和浏览器标签也不显示名字。高亮规则不变：`highlight` 默认只给品牌名上色，`highlightScope` 为 `line` 时整行上色。服务端下发的外观仍要求这些文字至少有一个字符。
- `mascot.src` 是静态图。`hoverSrc` 与 `hoverMs` 成对提供，时长为 500 至 30000 毫秒的整数。`playOn` 默认为 `hover`，设为 `enter` 时，欢迎区域每次变为可见触发一次播放。若动静图地址不同，入场播放先等待静态图解码，动图加载完成后开始计算 `hoverMs`，到期切回静态图。插件如需无缝衔接，应使用与动图末帧一致的静态图。
- `replyAvatar` 支持 default、generating、done、error、question、cancelled。`subagentAvatar` 支持 default、running、done、error、cancelled。`teamMemberAvatars` 为数组，每项支持 default、running、done、error、question、cancelled、restarting、dormant、shutdown。各状态对应图片地址，未配置时依次使用同一项的 default 和原生展示。
- 团队头像优先匹配精确 `memberId`，其次匹配 `role: "leader"`。同一项最多指定其中一种，同一标识或角色不得重复。两者都省略的项组成普通队员头像池，按成员 ID 稳定分配。负责人、用户、人类成员、CLI 和专家不参与池分配。头像只影响展示。静态历史使用记录自身的身份：负责人 ID、任务素材和 @成员 名册都取自它所属的会话，未指定会话时不从当前打开的会话读取。

## 会话列表标题

页内插件通过 `conversation.list.item.prefix`、`conversation.list.item.suffix` 分别在标题前后提供图标。每处至多显示一个实例，随该行挂载和释放。短标题后紧跟后置图标，空间不足时标题单行截断，原生状态和操作区域靠右。无贡献时不占位。槽位只接收 Icon 和显式设置 `preview: false` 的 Image，不接受事件。

槽位属于页内会话视图。每次挂载时，`ui.ready` 的 `input.session` 提供当前行的只读摘要，包含 `sessionId`、`projectId`、`type`、`mode`、可选的 `workMode`、`pinned`、`scheduled` 和 `processing`。当前运行态或会话列表数据任一标记正在处理时，`processing` 为真。摘要变化后释放旧实例并重新通知。列表行可以属于未打开的会话，因此不向服务端逐行通知就绪，也不允许通过列表视图注册会话 WebSocket 事件。

## English contract summary

Page plugins contribute workspace backgrounds, optional brand and welcome text, mascot playback and status portraits through `application.appearance`. A page plugin may leave the brand name or the welcome text empty; an empty part is not shown, and an empty brand name is also left out of the splash layer and the tab title. Removing a contribution restores the underlying appearance. A portrait changes only the image displayed for an existing state.

For `mascot.playOn: "enter"` with distinct image URLs, the host decodes the still before showing the animation. The `hoverMs` timer starts when the animation loads. The host returns to the still when the timer expires. For a seamless transition, supply a still that matches the last animation frame.

The conversation list offers one non-interactive Icon or Image before and after the title. A page view receives the row summary in `input.session` on `ui.ready`. Changing the summary replaces the mount. List views do not receive session WebSocket events or send server ready requests.

Entry fills the viewport. Plugins compose pages with generic Box, Image, Card and Form components. The host defines slot placement and baseline spacing. Plugins supply the layout and artwork.

Page and AgentServer plugins share the same Box properties and defaults. Host styles override `props.style`, which overrides the corresponding top-level fields. Box.direction, align and justify control arrangement and alignment. Numeric gap is passed directly to native AntD Flex.gap in pixels. Width percentages resolve against the available parent content area. maxWidth and native marginInline=auto allow bounded content with symmetric margins. Specific dimensions and spacing belong to the plugin declaration.

Page and AgentServer plugins set the height limit and overflow behavior in `Box.props.style` using `maxHeight`, `overflowX` and `overflowY`.
Place fixed actions outside the scrollable Box so they remain accessible when the list is long.

Box.visibleFrom uses minimum widths of 576/768/992px. Hidden nodes leave the layout and stop dispatching events. Remaining nodes follow their parent alignment. Image.fit supports contain/cover. Backgrounds and images are plugin-provided resource URLs. Gateway resources use the shared resource adapter. External URLs receive no request binding values.
