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

## English contract summary

Entry fills the viewport. Plugins compose pages with generic Box, Image, Card and Form components. The host defines slot placement and baseline spacing. Plugins supply the layout and artwork.

Page and AgentServer plugins share the same Box properties and defaults. Host styles override `props.style`, which overrides the corresponding top-level fields. Box.direction, align and justify control arrangement and alignment. Numeric gap is passed directly to native AntD Flex.gap in pixels. Width percentages resolve against the available parent content area. maxWidth and native marginInline=auto allow bounded content with symmetric margins. Specific dimensions and spacing belong to the plugin declaration.

Page and AgentServer plugins set the height limit and overflow behavior in `Box.props.style` using `maxHeight`, `overflowX` and `overflowY`.
Place fixed actions outside the scrollable Box so they remain accessible when the list is long.

Box.visibleFrom uses minimum widths of 576/768/992px. Hidden nodes leave the layout and stop dispatching events. Remaining nodes follow their parent alignment. Image.fit supports contain/cover. Backgrounds and images are plugin-provided resource URLs. Gateway resources use the shared resource adapter. External URLs receive no request binding values.
