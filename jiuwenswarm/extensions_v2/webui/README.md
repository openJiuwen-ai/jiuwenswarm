# WebUI 插件交互

完整组件属性统一维护在 [S_17 Props 权威规约](../docs/specs/S_17_webui-component-props.md)，覆盖全部字段、默认值、嵌套结构、事件和受影响功能。
插件声明、后端校验与前端渲染都遵循该文件；变更先更新规范，再同步三端和调用方。本文保留使用示例，不另行定义属性全集。

Button、Text 和 Title 的文案字段统一为 `value`，支持字符串和中英文对象，不接受 `props.children`；适配器将 `value` 渲染为 React 子内容。节点级 `children` 仅用于允许嵌套的容器组件。

插件通过 `ops.ui.render` 发布树，并用节点上的 `events` 绑定业务动作。例如：

```python
RenderNode(
    "Button",
    {"value": "刷新"},
    events={"ui.click": {"id": "refresh", "args": {"section": "summary"}}},
)
```

这只声明视图与动作，组件是否能显示取决于宿主是否已接入对应渲染器。
AgentServer 支持的组件见 S_17（含 `Avatar`、`FileTree`、`FilePreview`、`Dropdown` 与 `Icon`）。
组件字段见上述权威规约；运行和交互约束见 [组件规约](../../channels/web/frontend/src/features/webui/docs/specs/S_01_components.md)。

无边框的文字按钮使用 `type="text"`，hover 背景由宿主主题统一提供。Button、Dropdown 与 Icon 共用约 100 个 Lucide 图标及兼容别名 `refresh`，
完整名称见前端唯一维护入口：[icons/whitelist.json](../../channels/web/frontend/src/features/webui/icons/whitelist.json)；
需要纯图标按钮时省略 `value` 并设置 `icon`，同时保留非空 `aria-label` 作为可访问名称与悬停提示。
例如 `{"type": "text", "icon": "refresh", "aria-label": "刷新"}`。
聊天头部按插件声明渲染按钮，其他动作不会自动显示为刷新。

独立展示图标使用 `Icon`，`name` 只接受白名单名称，可选 `size` 与可访问名：

```python
RenderNode("Icon", {"name": "search", "size": "large", "aria-label": "搜索"})
```

省略 `aria-label` 时按装饰图标处理，不进入可访问树；`size` 使用 small/medium/large（兼容 sm/md/lg）。

维护图标时只编辑仓库路径 `jiuwenswarm/channels/web/frontend/src/features/webui/icons/whitelist.json`。
`icons` 将插件使用的 kebab-case 名称映射到 Lucide React 导出名，`aliases` 将旧名称映射到 `icons` 中的名称。
在前端目录运行 `npm run generate:webui-icons`，会自动生成静态导入表及后端 `icon_whitelist_generated.py`；
前端 dev/build 也会自动执行。生成文件一并提交，不手工修改；后端部署不需要 Node 或前端源码。
具体维护与检查步骤见[前端文档](../../channels/web/frontend/README.md#插件-webui-图标白名单)。

浏览器统一调用 `webui.dispatch`。宿主从已显示的实例和节点补齐请求，插件不应自己生成 node_key 或 revision：

```json
{
  "event": "ui.click",
  "session_id": "s1",
  "target": {"slot_id": "conversation.input.below", "package_id": "pkg.demo", "instance_key": "main"},
  "payload": {"node_key": "0", "revision": 3, "action_id": "refresh", "args": {"section": "summary"}, "data": {}}
}
```

服务端在触发插件 Handler 前校验实例、版本、节点、事件、动作、参数和数据。
Handler 从 `event.event_input.payload["data"]` 读取输入值，`args` 保持声明值，不接收用户编辑内容。
例如 Input 的 `ui.change` 使用 `{value, isComposing}`，Switch 使用 `{checked}`，Slider 使用 `{value}`。
`ui.ready` 通常使用空 payload，首次挂载时不要求已有实例；`application.entry` 使用 `{"reason": "first_visit"}`。

页内插件与 AgentServer 插件可用 `Title` 声明标题，用 `Input.Password` 提供密码显隐。以下示例仅在提交时发送表单值。

```python
RenderNode("Form", children=(
    RenderNode("Title", {"value": {"zh": "登录", "en": "Sign in"}, "level": 2}),
    RenderNode("Form.Item", {"name": "account"}, (RenderNode("Input", {"autoFocus": True}),)),
    RenderNode("Form.Item", {"name": "secret"}, (RenderNode("Input.Password", {"visibilityToggle": True}),)),
    RenderNode("Button", {"value": {"zh": "登录", "en": "Sign in"}, "htmlType": "submit"},
               events={"ui.click": {"id": "sign-in"}}),
))
```

密码框的掩码只影响显示。仅在提交时需要密码的插件应避免订阅输入事件和整表变化事件。
如果密码应始终保持掩码显示，请从首次渲染起设置 `visibilityToggle=False`。在保留挂载的输入框中，用户已显示密码后再关闭显隐按钮，已显示的密码仍然可见。

文本输入可这样声明：

```python
RenderNode(
    "Input",
    {"value": "北京", "ariaLabel": "城市", "allowClear": True},
    events={
        "ui.change": {"id": "city.edit"},
        "ui.press_enter": {"id": "city.submit"},
    },
)
```

`ui.change` Handler 收到组合输入过程中的草稿，以及 `isComposing=False` 的提交值。
只处理完整文本时先检查该标志；清空按钮提交空字符串。
重建组件时按 `value`、`defaultValue` 的顺序初始化草稿。保留挂载时，显式传入 `value` 可在重绘后同步编辑值。
下行帧校验失败则保留当前输入。disabled、readOnly 或断连时不发送 change。

`ui.press_enter` Handler 收到 `{value}`，取按下 Enter 时的当前编辑值，允许空字符串。
它与 change 独立绑定，可以只声明 Enter；组合输入期间用于确认候选词的 Enter 不触发提交。
页内插件和 AgentServer 插件可为只读的 Input、Input.Password 和 TextArea 绑定 `ui.press_enter`，按回车时读取当前值。
未绑定、禁用或断连时不发送。每次有效回调独立发送，不等待上一次回执。

需要响应输入框点击时可绑定 `"ui.click": {"id": "city.inspect"}`，Handler 收到当前编辑值 `{value}`。
只读输入仍允许点击；禁用或断连时不发送，未绑定 click 时只保留输入框的默认点击行为。

页内插件和 AgentServer 插件可以为 Input、Input.Password 和 TextArea 设置 `maxLength`。如果把上限改为 500，已有的 600 字仍会完整显示。
用户可以逐步删减，插件会收到每次修改后的全文。插件决定保存时是否检查长度。协议的文本字节数限制仍然生效。

下面用 `TextArea` 编辑多行描述，行数和长度上限由插件指定。
需要随内容增高时，可将 `rows` 换成 `"autoSize": {"minRows": 3, "maxRows": 6}`。

```python
RenderNode(
    "TextArea",
    {
        "value": description,
        "placeholder": {"zh": "请输入描述", "en": "Enter a description"},
        "rows": 3,
        "maxLength": 500,
        "showCount": True,
        "allowClear": True,
    },
    events={"ui.change": {"id": "description.edit"}},
)
```

可编辑时按 Enter 换行，只读时保留原文。用 `ui.change` 的 `data.value` 读取包含换行的全文，`data.isComposing` 为 false 时更新待保存的描述。
弹窗内的名称 Input 和描述 TextArea 各自绑定 change。重绘时回填草稿，取消后重新打开时传入原值。
自定义底栏的普通保存按钮只发送空对象，处理 `ui.click` 时从插件草稿读取两项值。需要统一校验时，见下文的表单示例。

页内插件和 AgentServer 插件都能使用 Checkbox。省略 `label` 时只显示复选框。下面是带文字的 AgentServer 示例。

```python
RenderNode(
    "Checkbox",
    {"label": {"zh": "选项", "en": "Option"}, "checked": False},
    events={"ui.change": {"id": "option.change"}},
)
```

点击“选项”或聚焦后按空格，插件会收到 `data.checked`。传了 `checked` 时，插件用新值重绘才会改变勾选状态。
页内插件再次收到 `ui.ready` 时也应使用当前值。省略 `checked` 时由 AntD 在本次挂载期间管理勾选。
可用 `disabled=True` 禁用。无需接收变化时省略整个 `events` 字段。

页内插件和 AgentServer 插件都可以通过 `Box.style` 设置布局。AgentServer 只接受 [Box 样式白名单](../../resources/extensions_v2/webui/components/box.json)内的字段。
下面的列表占满可用宽度，最大宽度为 640 像素。内容高度超过 180 像素时可纵向滚动。把需要始终可见的操作按钮放在该 Box 外。

```json
{
  "component": "Box",
  "props": {
    "direction": "column",
    "style": { "width": "100%", "maxWidth": 640, "marginInline": "auto", "padding": 12, "maxHeight": 180, "overflowY": "auto" }
  }
}
```

旧插件可以按字段迁移。例如，顶层 `width` 是 400，`style.width` 是 300 时，宽度取 300。宿主有同名样式时以宿主为准。
`style.backgroundImage` 填图片地址，`style.backgroundSize` 控制缩放。响应式断点 `visibleFrom` 仍写在顶层。
重绘时尽量使用同一种写法。例如需要分别调整四边的内边距时，统一使用四个分项，避免同时设置 `padding` 和 `paddingLeft`。
完整映射见 [S_17 第 4.1 节](../docs/specs/S_17_webui-component-props.md#41-box)。

页内插件和 AgentServer 插件都可以用 `Popover`。将触发按钮放在节点的 `children` 中。
`content` 可以是字符串、中英文对象或一组组件。下面的按钮点击展开，再次点击或点击外部关闭。省略 `trigger` 时默认悬停展开。

```python
RenderNode(
    "Popover",
    {
        "trigger": "click",
        "placement": "rightBottom",
        "title": {"zh": "操作", "en": "Actions"},
        "content": [
            RenderNode("Text", {"value": {"zh": "选择操作", "en": "Choose an action"}}),
            RenderNode(
                "Button",
                {"value": {"zh": "编辑", "en": "Edit"}},
                events={"ui.click": {"id": "item.edit"}},
            ),
        ],
    },
    children=(RenderNode("Button", {"value": {"zh": "更多", "en": "More"}}),),
)
```

要在打开时刷新列表或选择后关闭，请在 `props` 中传入 `open`，并在气泡节点绑定
`"events": {"ui.change": {"id": "menu.toggle"}}`。处理 `menu.toggle` 时读取 `data.open`，
在打开时刷新内容，再用请求的开关值重绘。处理 `item.edit` 时可将 `open` 设为 false，同时打开同级 Modal。
省略 `open` 时，`defaultOpen` 只决定初始状态，侧栏替换整棵树时会重新初始化。

插件负责协调入口与气泡的显示状态。要隐藏入口并收起气泡，请在同一次重绘中将气泡的 `open` 设为 false，
或移除整个 Popover 节点。仅用 CSS 隐藏外层 Box 时，气泡可能仍然可见。
在保留挂载的页面，如果插件需要在内层 Dropdown 展开时主动收起整个气泡，可在气泡上设置
`destroyOnHidden: true`，让菜单随正文一起销毁。

页内插件和 AgentServer 插件可用 `Modal` 显示弹窗。`open` 为 true 时显示，`title` 可省略或使用中英文对象，
正文放在节点的 `children` 中。默认按钮随界面语言切换。确定触发 `ui.ok`，取消、右上角关闭按钮、遮罩和 Esc
触发 `ui.cancel`，两者的 `data` 都是空对象。插件需要关闭弹窗时，重新渲染并将 `open` 设为 false 或移除该节点。
未绑定取消事件时，点击关闭按钮也不会自动关闭。`application.entry` 拦截键盘事件，入口内请提供可点击的关闭方式。

省略 `footer` 使用默认底栏，可用 `okText` 和 `cancelText` 自定义双语文字。
`confirmLoading` 会同时阻止取消，若仍允许取消，可单独设置 `okButtonProps.loading`。
要移除底栏，页内插件传 `null`，Python 插件传 `None`。要自定义按钮，将组件节点数组放入 `props.footer`。
底栏按钮各自绑定 `ui.click`，宿主不会再发送一次 `ui.ok` 或 `ui.cancel`。

需要在放弃修改前确认时，插件可以通过 Input 的 `ui.change` 保存草稿，再显示第二个 Modal。
在会重建组件的槽位中，重绘时要把最新草稿传回 Input 的 `value`。

开关可声明为：

```python
RenderNode(
    "Switch",
    {"defaultChecked": True, "ariaLabel": "启用"},
    events={"ui.change": {"id": "enabled.change"}},
)
```

Handler 从 data 读取布尔值 checked。checked 优先于 defaultChecked；合法 replace 重新初始化状态，
初始化不触发 change。disabled、loading 或断连时开关禁用；未绑定 change 时仍可本地切换。
开关也可独立绑定 `"ui.click": {"id": "enabled.inspect"}`，接收切换后的 `{checked}`。
同时绑定 change 和 click 时，一次点击依次发送 change、click；只需处理开关状态变化时绑定 change 即可。

选择框可以同时绑定选择、搜索和清空动作。长选项需要更宽的下拉列表时，可设置 `popupMatchSelectWidth` 为像素数值，或用 `False` 让列表按内容展开并关闭虚拟滚动。

```python
RenderNode(
    "Select",
    {"options": [{"value": "bj", "label": "北京"}], "showSearch": True, "allowClear": True},
    events={
        "ui.select": {"id": "city.choose"},
        "ui.search": {"id": "city.search"},
        "ui.clear": {"id": "city.clear"},
    },
)
```

三项分别发送 `{value}`、`{searchValue}` 和 `{}`，可以按需省略绑定。
多选时 select 仍发送本次选中的单个选项值。可选绑定 `"ui.change": {"id": "city.change"}`
接收完整选择值 `{value}`，包含取消选项和清空；单选为字符串或数值，清空为 null，多选/tags 为数组。
value 优先于 defaultValue；合法 replace 重新初始化选择。禁用或断连时不可操作。

组件 size 统一推荐 small/medium/large，兼容 sm/md/lg；Switch/Card 只有 small/medium，
Avatar 使用 `src` 指定图片地址，额外兼容 default 和像素数值；Icon 同样使用 small/medium/large。
Text 样式对齐 Ant Design `Typography.Text`（`type`、`strong`、`italic`、`underline`、`delete`、`code`、`mark`、`keyboard`、`disabled`、`ellipsis`）；Button 样式对齐 Ant Design `Button`（`type`、`color`、`variant`、`shape`、`size`、`danger`、`ghost`、`disabled`、`block`、`loading`、`href`、`target`、`icon`、`iconPlacement`、`aria-label`）：`color` 含 13 个预设色，`loading` 支持布尔或 `{delay}`，`href` 走 HTTP(S)/相对地址校验，`target` 需与 `href` 同时声明。纯图标按钮要求非空 `aria-label`。
Avatar 可通过 props.children 声明文本，通过 style.backgroundColor/color/fontSize 声明原生样式。AgentServer 的颜色接受 3/4/6/8 位十六进制形式，fontSize 为 1–4096 数值像素，gap 为 0–4096。图像优先与图像失败后的文本显示由 AntD 处理；允许空头像，不接受 name，宿主不生成首字母或配色。
Dropdown 必须选择 icon 或非空 children 作为触发区，不能同时提供；图标入口仍要求非空 ariaLabel。
application.menu.main 接受普通 Box/Card 组件树，页面无需 Iframe；Panel/Iframe 的专用根限制保持原样。

树选择可以分别绑定选中、整体值变化和清空：

```python
RenderNode(
    "TreeSelect",
    {"treeData": [{"value": "root", "title": "全部", "children": [{"value": "bj", "title": "北京"}]}],
     "allowClear": True},
    events={
        "ui.select": {"id": "node.choose"},
        "ui.change": {"id": "node.change"},
        "ui.clear": {"id": "node.clear"},
    },
)
```

选中节点发送该节点 `{value}`；change 发送整体选择值，单选为字符串，multiple 或 treeCheckable 为数组，
清空后分别为 null 和空数组；清空动作另外发送 `{}`。三项可按需省略绑定。
treeData 的 key 缺省取 value，搜索按 title 过滤；禁用或断连时不可操作。

滑块在拖动或键盘调整时为 `ui.change` 发送数值 `{value}`：

```python
RenderNode(
    "Slider",
    {"value": 20, "min": 0, "max": 100, "step": 1, "ariaLabel": "强度"},
    events={"ui.change": {"id": "level.change"}},
)
```

每次有效变化独立发送，不合并中间值；未绑定时仍可本地调整。
数值需落在 min/max 与 step 允许的取值上，禁用或断连时不可操作。

页签容器在切换时为 `ui.change` 发送当前激活页的 `{activeKey}`：

```python
RenderNode(
    "Tabs",
    {"items": [
        {"key": "one", "label": "概览", "children": [RenderNode("Text", {"value": "第一页"})]},
        {"key": "two", "label": "详情", "children": [RenderNode("Text", {"value": "第二页"})]},
    ]},
    events={"ui.change": {"id": "tab.change"}},
)
```

隐藏页内容不派发事件，默认保留其本地状态；destroyOnHidden 为真时切回后重新初始化。
禁用页签与断连时不可切换，页签内容同样计入层级与节点预算。

旧 action 组件与旧事件名（`ui.press`、`ui.toggle`、`ui.input`）已移除：节点只接受目录内的组件，
交互通过 `events` 声明。各组件可用的事件和数据见 [S_17 第 5 章](../docs/specs/S_17_webui-component-props.md)。
Handler 从 `payload["data"]` 读取事件数据；单个节点不再支持 action 声明。
下行帧的 schema_version 为 1。

`application.entry` 为应用范围，以当前 Web 连接为身份，不要求会话。首次访问时挂载，ready 被接受后保存浏览器访问标记，后续刷新跳过；clear 或失败关闭入口。`application.sidebar.footer`、`application.menu`、`application.menu.main`、`task.function` 与 `task.function.main` 同样使用应用范围；菜单和任务入口及其页面在空对话中可用，切换会话保持实例。`application.menu` 仅接受无 UI 声明根 `MenuItem`，在个人版（`SessionSidebar`）和 JiuwenMate 团队版（`JiuwenMateRail`）共用同一个 `ApplicationMenuProvider` 订阅与 `ApplicationSidebar` 视图；切模式不重新触发 `ui.ready`。`MenuItem` 支持可选 `appModes`（`["personal"]` / `["team"]`，缺省两端生效）、`visible`（默认 `true`；为 `false` 时仅合并策略，不占位置、不发送展示回执，可省略 `title` 与 `icon` 但已提供值仍照常校验，且 `menuPolicy` 须含至少一项有效策略字段）、`order`、`disabled`、`opensMainPage`、`menuPolicy`、`extra` 与 `ui.click`。`menuPolicy` 支持 `enableOverflow`、`maxVisible`、`orderOverrides`（`[{ builtin, order }]`）、`visibilityOverrides`（`[{ builtin, visible }]`）与 `priority`；两类数组中的 `builtin` 须各自内部唯一、非空且不含首尾空白、UTF-8 ≤ 200 字节、不得为 `__proto__`/`constructor`/`prototype`。默认关闭“更多”溢出（`enableOverflow=false`），冲突时按 `priority` 降序、同优先级按 `(packageId, instanceKey, entry.key)` 字典升序裁决；断连实例仅跳过 `visible: false` 的隐藏声明，保留 `visible: true` 覆盖。点击打开主页面时先执行宿主未保存守卫，取消不发 `ui.click`；个人版与团队版内置键及全隐藏临时“恢复默认菜单”行为见 S_17 规约。应用范围槽位的 Handler 中 `ops.session_context` 为 `None`，插件应使用 `session_id=""`（或直接复用 `request.target.session_id`）且不得显式指定 `scope="session"`；旧版按会话作用域或 `Button` 树编写的 `application.menu` 插件需同步迁移并重载。会话槽位需要真实会话，设置槽位也允许显式应用范围。文件组件与请求校验、回执见
[F_07](../docs/features/F_07_ui-contributions.md)。

## 聊天输入框的模式菜单

个人版 WebSocket 的工作和代码页面支持在集群或单 Agent 模式下添加选项。页内插件和 AgentServer 插件均可在 `ui.items` 声明 `web.slot.contribution`，指定 `slot: "conversation.input.mode.menu"`、`scope: "application"` 与 `renderer.kind: "webui-tree"`。在 `ui.ready` 中通过 `ops.ui.render` 提交以下根节点，菜单会将它放在集群与单 Agent 之间。

```json
{
  "component": "SelectItem",
  "props": {
    "label": { "zh": "分析", "en": "Analyze" },
    "value": "analyze",
    "icon": "database",
    "order": 150
  },
  "events": { "ui.change": { "id": "analysis.selection" } }
}
```

宿主保留插件定义的 `value`。如需按值识别选项，由插件自行保证业务值唯一。选中“分析”或从浏览器偏好恢复它时，页内处理函数从 `event.input.data`、AgentServer 处理函数从 `event.event_input.payload["data"]` 读取 `{value, option}`。此时 `value` 为 `"analyze"`，`option` 为上例的公开属性。用户改选单 Agent 时，原选项收到 `value: "agent"` 和对应的原生选项。重复点击已选项不会再次通知。

选择本身不修改原生执行模式。业务处理由插件决定。页内插件可按需[设置和清除动态参数](#为原生-rpc-提供动态参数)。应用级绑定会影响本页多个会话，插件主动禁用或隐藏选项前应自行清理业务状态。通知不阻塞发送，异步处理完成时间由插件管理。

## 在弹窗里保存草稿和提交表单

页内插件和 AgentServer 插件都可以组合 Form、Button 和 Modal。只需提交时，省略 Form 上的事件声明。
下面的 AgentServer 示例还需要保存草稿和关闭确认，因此显式订阅了 `ui.values_change`。

```python
initial = {"title": "", "notes": ""}
form = RenderNode(
    "Form",
    {"id": "editor", "initialValues": initial},
    children=(
        RenderNode(
            "Form.Item",
            {"name": "title", "label": {"zh": "标题", "en": "Title"}, "rules": [{"required": True}]},
            children=(RenderNode("Input"),),
        ),
        RenderNode("Form.Item", {"name": "notes"}, children=(RenderNode("TextArea"),)),
    ),
    events={"ui.values_change": {"id": "edit"}},
)
footer = [
    RenderNode(
        "Button",
        {"value": {"zh": "保存草稿", "en": "Save draft"}, "htmlType": "button"},
        events={"ui.click": {"id": "draft"}},
    ),
    RenderNode(
        "Button",
        {"value": {"zh": "提交", "en": "Submit"}, "form": "editor", "htmlType": "submit"},
        events={"ui.click": {"id": "publish"}},
    ),
]
dialog = RenderNode("Modal", {"open": True, "footer": footer}, (form,), events={"ui.cancel": {"id": "close"}})
```

- 插件按实例保存上次成功保存的值和当前草稿，两者从相同的初值开始。处理 `edit` 时用 `data.allValues` 更新草稿，无需逐字重绘。只需一个字段时可单独监听该控件的 `ui.change`。
- 点击“保存草稿”触发 `draft`，数据为 `{}`。插件保存当前草稿，即使标题为空也能保存。点击“提交”或在标题框按回车时，AntD 校验通过才发送 `publish`，`data` 直接包含标题和备注。备注框回车换行。
- 点击 × 触发 `close`，数据为 `{}`。草稿与已保存值相同就关闭，否则插件显示确认框。选择继续编辑时用当前草稿重新设置 `initialValues`。
- 重置按钮的 `ui.click` 只表示用户点击了按钮。表单位于已停用的页签时，外部按钮仍可发送点击事件，但表单会拒绝重置。若插件在点击处理器中将草稿恢复为初值，应仅在目标表单已挂载且处于活动状态时启用重置按钮。
- 插件记录本次保存的数据，成功后更新已保存值。失败时保留草稿并用字段的 `validateStatus`、`help` 显示错误。重新渲染会重新初始化表单。

订阅整表变化会在每次编辑时发送全部字段，包括密码。登录表单只绑定提交按钮即可。远端插件处理草稿时应考虑事件送达顺序，普通按钮和关闭事件不会补发字段值。

## 插件文件页面

插件通过 `ops.ui.create_resource_dir()` 获得当前插件及会话/连接专用的输出目录。
在 `async with directory:` 中完成 HTML、CSS 等文件的写入，退出上下文后调用
`ops.ui.asset_url("index.html", resource_id=directory.resource_id)`，再用 Iframe.src 渲染返回的 URL。
同目录的相对文件引用保持有效，`src={"zh": ..., "en": ...}` 按宿主语言选择页面。
插件安装包内已有文件使用 `ops.ui.asset_url("page.css")`，路径相对安装包 assets 目录；静态文件原地读取。
新帧成功投递后释放旧输出目录，失败/取消时释放新目录；完整契约见 [S_19](../docs/specs/S_19_webui-resources.md)。

阻塞写入在线程中完成时，使用公共取消等待方法，确保连续取消也不会使目录先于写入线程被删除：

```python
import asyncio
from jiuwenswarm.extensions_v2.webui.resources import complete_before_cancel

async with directory:
    await complete_before_cancel(asyncio.to_thread(write_page, directory.path))
```

操作结束后传播取消；同时发生的 I/O 异常保留为取消异常的 `__cause__`。文件路由允许沙箱内的 ES module 和相对 JSON 请求，保持原有沙箱和资源校验。

## 编写页内 WebUI 插件

本例在侧栏提供一个切换密度偏好的按钮，在真实会话的输入区上方显示一段文字，并在工作台设置页编辑同一个偏好。示例只显示和保存选项，界面布局由宿主管理。

### 1. 创建两个文件

```text
webui-quickstart/
  manifest.json
  assets/
    index.mjs
```

将以下内容保存为 `manifest.json`。包标识和版本共同标识安装包。修改已安装示例时请提高版本号，例如 `1.0.1`。

```json
{
  "schemaVersion": 1,
  "package_type": "extension",
  "package": {
    "id": "example.webui.quickstart",
    "version": "1.0.0",
    "domain": "webui"
  },
  "display": {
    "name": {
      "zh": "插件入门",
      "en": "Plugin quickstart"
    },
    "description": {
      "zh": "体验页内槽位和本地存储",
      "en": "Try page slots and local storage"
    }
  },
  "frontend": {
    "entry": "assets/index.mjs"
  },
  "ui": {
    "apiVersion": 1,
    "items": [
      {
        "type": "web.slot.contribution",
        "id": "sidebar",
        "slot": "application.sidebar.footer",
        "scope": "application",
        "renderer": {
          "kind": "webui-tree"
        }
      },
      {
        "type": "web.slot.contribution",
        "id": "conversation",
        "slot": "conversation.input.above",
        "scope": "session",
        "renderer": {
          "kind": "webui-tree"
        }
      },
      {
        "type": "web.slot.contribution",
        "id": "preferences",
        "slot": "application.settings",
        "kind": "menu",
        "title": {
          "zh": "插件入门",
          "en": "Plugin quickstart"
        },
        "icon": "image",
        "location": {}
      },
      {
        "type": "web.slot.contribution",
        "id": "display",
        "slot": "application.settings",
        "kind": "section",
        "title": {
          "zh": "显示",
          "en": "Display"
        },
        "location": {
          "menu": "example.webui.quickstart::preferences"
        }
      },
      {
        "type": "web.slot.contribution",
        "id": "density",
        "slot": "application.settings",
        "scope": "application",
        "renderer": {
          "kind": "webui-tree"
        },
        "kind": "item",
        "instanceKey": "display-density",
        "title": {
          "zh": "密度偏好",
          "en": "Density preference"
        },
        "location": {
          "menu": "example.webui.quickstart::preferences",
          "section": "example.webui.quickstart::display"
        }
      }
    ]
  }
}
```

[槽位目录](../../resources/extensions_v2/webui/slots.json)以 `id` 标识槽位，`scopes` 给出该槽位允许的作用范围。侧栏底部的 `application.sidebar.footer` 使用 `application`，输入区上方的 `conversation.input.above` 使用 `session`，进入已有会话才会挂载。目录里的 `rootComponents` 描述可用的根组件，`strictRoot` 表示必须使用列出的类型，`declarationOnly` 表示该槽位接收声明。组件与事件详见 [S_17](../docs/specs/S_17_webui-component-props.md)。

`application.settings` 的菜单和分组通过 `location` 组织，`kind: "item"` 才会挂载 WebUI 控件。设置项的 `id` 是 `density`，所以 `ui.ready` 的匹配条件写 `{ viewId: "density" }`。它的 `instanceKey` 是 `display-density`，可以在 Handler 里通过 `ops.page.instanceKey` 读取。见 [S_18 设置位置](../docs/specs/S_18_settings-location.md)。

将以下内容保存为 `assets/index.mjs`。宿主导入 ES 模块后同步调用 `register(registrar)`。视图挂载后收到 `ui.ready`，按钮通过 `actionId` 把 `ui.click` 交给同一个包的 Handler。回调中的 `ops.ui.render` 更新当前挂载位置。各个视图用同一个 `ops.localStorage` 键共享值，视图挂载时从该键读取已有值。

```js
const key = 'display.density';

function densityLabel(compact, fromSettings) {
  const zh = compact ? '紧凑' : '舒适';
  const en = compact ? 'Compact' : 'Comfortable';
  return fromSettings
    ? { zh: '设置密度：' + zh, en: 'Settings density: ' + en }
    : { zh: '侧栏密度：' + zh, en: 'Sidebar density: ' + en };
}

function toggleButton(props) {
  return { component: 'Button', props, events: { 'ui.click': { id: 'toggle-density' } } };
}

async function renderPreference(ops) {
  const compact = (await ops.localStorage.get(key)) === 'compact';
  const fromSettings = ops.page.instanceKey === 'display-density';
  const label = densityLabel(compact, fromSettings);
  if (fromSettings) {
    await ops.ui.render({
      root: {
        component: 'Box',
        children: [
          { component: 'Text', props: { value: label } },
          toggleButton({ value: { zh: '在设置切换', en: 'Toggle in settings' } }),
        ],
      },
    });
    return;
  }

  await ops.ui.render({
    root: toggleButton({
      value: compact ? { zh: '紧凑', en: 'Fit' } : { zh: '舒适', en: 'Wide' },
      'aria-label': label,
      type: 'text',
      size: 'small',
    }),
  });
}

export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_, ops) => renderPreference(ops), { viewId: 'sidebar' });
  registrar.registerEventHandler('ui.ready', (_, ops) => renderPreference(ops), { viewId: 'density' });
  registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
    root: { component: 'Text', props: { value: { zh: '插件入门 · 当前会话', en: 'Plugin quickstart · Current conversation' } } },
  }), { viewId: 'conversation' });
  registrar.registerEventHandler('ui.click', async (_, ops) => {
    const mode = await ops.localStorage.get(key);
    await ops.localStorage.set(key, mode === 'compact' ? 'comfortable' : 'compact');
    await renderPreference(ops);
  }, { actionId: 'toggle-density' });
}
```

### 2. 打包并导入

从示例目录的上一级执行下方命令。生成的 ZIP 在根目录包含 `manifest.json` 和 `assets/`。直接压缩这两项即可，无需额外的 JS 构建步骤。

```sh
cd webui-quickstart
zip -r ../webui-quickstart-1.0.0.zip manifest.json assets
```

在工作台打开「扩展 → 我的扩展」，通过「上传文件创建」导入 ZIP。如果开关处于关闭状态，启用该包。

### 3. 验证示例

1. 停留在当前栏目。侧栏显示「舒适」按钮。点击后，按钮变为「紧凑」。
2. 打开一个已创建的会话，输入区上方出现「插件入门 · 当前会话」。回到新建对话的空白页，该会话视图随会话卸载。
3. 打开「设置 → 插件入门 → 显示」。「密度偏好」显示「设置密度：紧凑」。点击「在设置切换」，它变为「设置密度：舒适」。
4. 刷新页面，侧栏按钮显示「舒适」。再打开该设置项，应看到「设置密度：舒适」。

### 常见安装错误

详情可能附有宿主校验的英文原因。下表列出本例最常碰到的原因。

| 校验原因 | 检查什么 |
| --- | --- |
| `package_type must be 'extension'`、`schemaVersion must be 1` | 示例使用 `package_type: "extension"` 和数字 `schemaVersion: 1`。 |
| `package.domain must be a nonempty string` | 将 `package.domain` 设置为 `webui`。 |
| `WebUI packages may contain browser modules only` | 清单省略 `extensions`，浏览器入口通过 `frontend.entry` 声明。 |
| `Unknown WebUI frontend field` | `frontend` 中只写 `entry` 和可选的 `services`。 |
| `WebUI asset is missing or has an unsupported format` | 入口确实存在于 `assets/`，后缀是 `.js` 或 `.mjs`，路径与大小写一致。 |
| `Unsupported WebUI contributions` | 使用数字 `ui.apiVersion: 1`，`ui.items` 为数组。 |
| `Invalid WebUI slot contribution`、`Invalid WebUI slot scope` | 核对 `type: "web.slot.contribution"`、槽位 ID 及 `scope`。 |
| `Invalid WebUI slot renderer`、`settings items require the webui-tree renderer` | 给普通视图和设置项添加 `renderer: { "kind": "webui-tree" }`。菜单和分组省略 `renderer`。 |
| `invalid settings location` | 核对设置菜单、分组和设置项的 `location`，插件声明的父节点使用 `包 ID::声明 ID`。 |
| `zip must contain manifest.json at its root or below one or two unambiguous wrapper directories` | 按上述命令打包，验证包根包含 `manifest.json`。 |

如果包已安装但控件未出现，先检查当前槽位是否已挂载。浏览器控制台里的 `Invalid WebUI ready registration` 表示 `viewId` 与清单中的视图或设置项 ID 对不上。

仅声明外观的插件使用槽位目录中的 `application.appearance`。本例聚焦页面交互，其他已交付接口可在[页内宿主类型](../../channels/web/frontend/src/features/webuiExtensionsV2/extensionSdkTypes.ts)中查询。

### 工作台外观与会话列表图标

在清单中将 `theme` 声明为 `application.appearance` 视图，将 `badge` 声明为 `conversation.list.item.suffix` 会话视图。前置图标使用 `conversation.list.item.prefix`。下例在团队会话标题后显示一个图标。

```js
registrar.view('theme', {});
registrar.registerEventHandler('ui.ready', (_, ops) => ops.appearance.apply({
  colors: { surfaces: { sidebar: { backgroundImage: 'linear-gradient(90deg, #eef2ff, #fff)' } } },
  identity: { name: '' },
  welcome: { default: { zh: '欢迎回来', en: 'Welcome back' } },
  teamMemberAvatars: [{ role: 'leader', default: ops.assets.url('assets/leader.svg') }],
}), { viewId: 'theme' });

registrar.view('badge', {});
registrar.registerEventHandler('ui.ready', ({ input }, ops) => {
  if (input.session?.mode !== 'team') return;
  return ops.ui.render({ root: { component: 'Icon', props: { name: 'check' } } });
}, { viewId: 'badge' });
```

使用 `ops.assets.url` 获取本包图片。示例中的 `assets/leader.svg` 需要随包发布。相同成员的精确配置优先于负责人角色。列表视图接收当前行摘要，不订阅会话 WebSocket 事件。摘要变化时重新收到 `ui.ready`，不绘制即可留空。字段与生命周期见[页面组合](../../channels/web/frontend/src/features/webui/docs/specs/S_03_page-composition.md#会话列表标题)。

### 在新会话中填写草稿

在 `ui.items` 中声明草稿视图。输入框下方使用 `conversation.input.below`，模型选择器左侧使用 `conversation.input.model.before`，新会话工作栏右端使用 `conversation.input.footer.actions`。工作栏没有显示时，底部操作槽位也不挂载。

```json
{
  "type": "web.slot.contribution",
  "id": "outline",
  "slot": "conversation.input.below",
  "scope": "draft",
  "renderer": { "kind": "webui-tree" }
}
```

下面的插件在用户点击按钮后填写输入框，用户可以继续编辑并自行发送。将这两个处理器放入 `register(registrar)`。

```js
registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
  root: {
    component: 'Button',
    props: { value: { zh: '列提纲', en: 'Outline' } },
    events: { 'ui.click': { id: 'fill-outline' } },
  },
}), { viewId: 'outline' });
registrar.registerEventHandler('ui.click', (_, ops) =>
  ops.conversationInput.setDraft(ops.page.locale === 'zh' ? '请列出提纲：' : 'Outline this topic: '),
  { actionId: 'fill-outline' });
```

草稿视图的 `ops.page.scope` 为 `draft`，没有会话 ID，也不能订阅会话事件。工作模式切换后，视图可在新的 `ui.ready` 中读取 `ops.page.workMode`。
仅 `conversation.input.below` 和 `conversation.input.model.before` 的草稿视图可调用 `setDraft`。它用纯文本替换全部输入内容，清空已选技能并保留附件。输入框不存在时调用不产生效果，旧视图的调用失效后会被拒绝。发送期间写入的文字仍会在该次发送成功后被清空。

### 订阅当前会话的 WebSocket 事件

在上例的 `register` 中加入以下代码。清单中的 `conversation` 是会话视图。保留它的 `ui.ready` 注册。如果要等消息到达后再显示内容，可将该回调改为空函数。成功初始化后即可接收事件，清屏和替换画面都会保留订阅。

```js
registrar.registerWsEventHandler(
  'chat.usage_summary',
  async (frame, ops) => {
    const total = frame.payload.usage?.total_tokens;
    if (!Number.isSafeInteger(total) || total < 0) return;
    await ops.ui.render({
      root: {
        component: 'Text',
        props: { value: { zh: `本轮用量：${total} token`, en: `This turn used ${total} tokens` } },
      },
    });
  },
  { viewId: 'conversation' },
);
```

同一视图对同一名称只能登记一次。宿主按完整名称精确匹配，拼写错误不会触发回调。只传 `viewId`，会话由实际挂载决定。回调收到 Web Client 解析的只读事件帧，字段以实际帧为准。示例由插件判断是否包含本轮用量。

同一视图在一个会话中挂载多次时，普通会话槽位的每个已生效实例都会收到匹配事件。对于按 `requestId` 归属的回复位置和报错位置（`message.assistant.meta`、`conversation.turn.footer.actions`、`conversation.session.content.after`、`message.error.actions`），宿主在投递前已按帧内请求 ID（依次读取 `payload.output_order.request_id`、`payload.request_id`、`payload.input_request_id`）与 `ops.page.instanceKey` 精确过滤：只有匹配当前轮次的实例会收到事件，缺失请求 ID 或属于其他轮次的帧会被直接跳过。

对普通会话槽位，若事件携带 `payload.request_id` 且只希望更新特定状态，仍可在回调开头自行判断：

```js
if (frame.payload.request_id !== ops.page.instanceKey) return;
```

每帧按 Web Client 分发顺序独立调用，后一次调用无需等待前一次完成。异步结果可能乱序返回，显示策略由插件决定。`ops` 沿用同一视图的权限。请在回调中等待写入完成，用 `ops.page.signal` 取消异步工作。回调结束、切换会话、断线、卸载或替换插件都会撤销旧调用的写权限。

Web Client 统一管理登录身份。切换账号触发重连时，旧连接上尚未投递的事件和正在执行的回调随断线失效。仍挂载的视图会继续接收新连接上属于当前会话的事件。

### 列出并定位当前会话的提问

右侧工作区的会话视图可以读取当前会话里用户的提问，并让宿主把聊天时间线定位到其中一条。在清单的 `ui.items` 中声明 `conversation.panel.right` 槽位的会话视图，根组件使用 `Panel` 或 `Iframe`：

```json
{
  "type": "web.slot.contribution",
  "id": "navigator",
  "slot": "conversation.panel.right",
  "scope": "session",
  "renderer": { "kind": "webui-tree" }
}
```

把下面的处理器放入 `register(registrar)`。`ui.ready` 读取提问并绘制列表，点击某一行时把该行的 `key` 交还给宿主：

```js
registrar.registerEventHandler('ui.ready', async (_event, ops) => {
  const queries = await ops.conversation.queries();
  await ops.ui.render({ root: {
    component: 'Panel',
    props: { title: ops.page.locale === 'zh' ? '提问' : 'Questions' },
    children: queries.map((query) => ({
      component: 'Button',
      props: { type: 'text', block: true, value: query.text },
      events: { 'ui.click': { id: 'reveal', args: { key: query.key } } },
    })),
  } });
}, { viewId: 'navigator' });

registrar.registerEventHandler('ui.click', ({ input }, ops) =>
  ops.conversation.reveal(input.args.key), { actionId: 'reveal' });
```

- `await ops.conversation.queries()` 返回当前会话已加载的全部提问，按时间顺序排列，包含尚未显示的早期历史。每项包含 `key`（时间线行标识，定位时原样回传）、`id`、`text`（空白折叠、最多 120 个字符的预览）、`timestamp`、可选的 `historyBatchSeq`（所在历史批次，缺省表示实时消息）、`attachments`（随消息发送的图片与文件数量）、`supplemental`（是否为对执行中任务的补充输入）和可选的 `active`（为 `true` 表示这是当前阅读位置对应的提问）。斜杠命令输出、心跳自动轮次、来自其他会话的后台请求和工具交付的结果不在其中。
- `await ops.conversation.reveal(key)` 让时间线滚动到该提问并短暂高亮，成功返回 `true`。`key` 不是当前会话的提问时返回 `false`，视口不变，插件应重新读取列表。提问位于尚未显示的历史批次时，宿主先把已加载的历史发布到该批次再定位，不会向服务端请求更多历史。
- 两项能力只作用于视图所在的会话，由宿主根据挂载位置决定，插件不能指定其他会话。应用视图、草稿视图，以及宿主没有提供这项能力的会话视图（例如群聊工作区）调用时抛出 `WebUI operation is unavailable in the current context`，插件应捕获并显示空态。读取失败或没有提问时不要让 `ui.ready` 抛错，否则宿主会移除该视图的内容。
- 列表较长时把行分到多个容器节点，每个容器的 `children` 不超过 100 项，整棵树不超过 512 个节点。

当前会话的提问发生变化时，宿主通过会话事件 `conversation.queries` 通知，订阅方式与会话 WebSocket 事件相同：

```js
registrar.registerWsEventHandler('conversation.queries', async (_frame, ops) => {
  const queries = await ops.conversation.queries(); // 重新读取后重绘
  await renderQuestions(ops, queries);
}, { viewId: 'navigator' });
```

回调收到 `{ type: 'event', event: 'conversation.queries', payload: { session_id, revision } }`，`revision` 在该会话每次变化时增大，可用于比较是否变化。事件由宿主在当前会话新增提问或写入历史批次时直接投递，不经过 WebSocket，也不依赖连接状态；助手回复的流式正文不触发。`ui.ready` 成功后开始投递，视图卸载或切换会话后不再投递。

阅读位置变化时宿主投递 `conversation.current_query`，`payload` 为 `{ session_id, key }`（`key` 是当前提问的行标识，没有时为 `null`）。重新读取列表即可拿到带 `active` 的提问，例如用来加长当前提问对应的横线：

```js
registrar.registerWsEventHandler('conversation.current_query', async (_frame, ops) => {
  await renderQuestions(ops, await ops.conversation.queries());
}, { viewId: 'navigator' });
```

### 为页内视图设置样式

在上例的 `register` 中注册侧栏视图，保留原有的 `ui.ready` 处理器。`styleSheet` 接收 CSS 文本。使用构建工具时也可以把 CSS 文件作为文本导入。

```js
registrar.view('sidebar', {
  styleSheet: `
    .density { border-radius: 12px; }
    .density:hover:not(:disabled) { opacity: 0.85; }
    .density-label { font-weight: 500; }
  `,
});
```

在侧栏按钮的 props 中加入 `className: 'density'` 和 `classNames: { content: 'density-label' }`。内联样式使用 `style` 和 `styles`。各组件可用的区域见 [S_17 第 2.1.1 节](../docs/specs/S_17_webui-component-props.md#211-组件样式与页内视图样式表)。从旧版迁移时，将节点的 `part` 改为对应的类名并同步更新选择器。

样式表作用于目标视图及其弹层，按视图共享，最后一个实例释放时移除。相对地址如 `url(assets/banner.png)` 从包根目录解析，文件必须随包发布。沿用宿主字体，不声明 `fonts`、`@font-face` 或 `@import`。请自行控制定位和层级，避免遮挡其他界面。

### 用 ops.ui.render 增删实例

页内插件和后端插件走同一套实例管理，区别只在消息怎么送到前端：后端插件的渲染请求经 WebSocket 下发，页内插件的渲染请求在浏览器里直接交给前端。两边的内容经过同一套校验，登记到同一份实例表。

宿主挂载槽位后，向匹配的视图发送 `ui.ready`。切换插件页面时，宿主先释放旧页面的挂载，再挂载新页面。新视图收到通知就可以立即绘制。通知本身不占显示名额，提交首帧时才建立实例。插件可以使用 `target` 在同一位置增删实例。

```js
const a = { viewId: 'inputProbe', instanceKey: 'A' };
await ops.ui.render({ target: a, root: cardA });          // 首次添加 A
await ops.ui.render({ target: a, root: updatedCardA });   // 更新同一张 A，保留原位置，不重复占名额
await ops.ui.render({ target: a, mode: 'clear' });        // 移除 A，释放名额并撤销它的按钮回调
```

实例随位置离开，这一点和后端实例相同：位置的宿主离开时（例如切换会话、关闭设置页），前端移除这个位置上的全部实例；位置再次出现时，前端再通知插件就绪，由插件重新提交它想显示的实例。所以页内插件要自己记住添加了哪些实例，并在收到 `ui.ready` 时重新提交。视图不再显示时（例如回复离开页面、切换会话），它在 `ui.ready` 里拿到的 `ops.page.signal` 会中止，插件可以用它移掉只属于这次显示的记录。

- `viewId` 必须是本包声明的视图，宿主据此确定槽位和作用域；`instanceKey` 由插件选定。同一包的两个视图可以使用相同的 `instanceKey`，它们是彼此独立的实例。在右侧面板位置，这样的两个实例是两个独立的页签，从右侧的加号列表按各自的标题打开。
- 调用者的范围决定可以添加到哪里：所有视图都可向同包的应用槽位添加实例。草稿视图还可向当前草稿添加，会话视图还可向本会话添加。插件不能操作其他包或其他会话的实例。
- 回复位置（`message.assistant.meta`、`conversation.turn.footer.actions`、`conversation.session.content.after`）的 `instanceKey` 必须是当前会话对应轮次的 `requestId`（其中 `conversation.session.content.after` 在本轮出现首批带 `requestId` 的思考、工具或助手输出时即可挂载）。报错位置（`message.error.actions`）的 `instanceKey` 必须是当前会话中出错那一轮的 `requestId`；网页端把该位置挂在出错轮次报错消息的内部右侧，报错消息不带请求 ID 时不挂载，静态历史预览中也不挂载。设置位置（`application.settings`）的 `instanceKey` 必须是本包声明的设置项键。回复的编号不需要查询：回复位置的视图收到 `ui.ready` 时，`ops.page.instanceKey` 就是这个视图所在轮次的编号。
- 不带 `target` 的请求作用于收到这次调用的实例。`target` 只表示画到哪个实例，不决定实例保留多久。`ops.page.viewId` 和 `ops.page.instanceKey` 给出这个实例的声明视图和键。
- `visibleWhen: { key, default }` 让实例跟随客户端偏好，与 `Switch` 的 `preference` 使用同一份偏好。偏好关闭时实例收起并让出显示名额，实例和最新帧保留；重新打开后直接显示最新帧。
- `clear` 只接受 `mode` 和可选的 `target`。带 `root`、`visibleWhen`、额外字段的 `target`，或使用字符串 `target` 的请求都会被拒绝，已有画面保持不变。
- 新实例要占用槽位的显示名额；应用、当前草稿和各会话分别最多同时保留 32 份页内插件自行添加的实例，视图在宿主给它的位置上画出的画面不计入（回复位置上按回复标识的画面属于这一类），被偏好隐藏的也计入。名额已满时 `await ops.ui.render(...)` 以错误结束，`error.code` 为 `SLOT_FULL` 或 `INSTANCE_LIMIT`；更新或清除已有实例不受名额限制。只有报错提示的记录不占名额，会给正常画面让位。
- 视图自己的画面（不传 `target`，或 `target` 就是宿主给这个视图的位置）不受名额限制：位置被后端画面占着时，它排在后面等待，位置空出来就显示。后端画面优先显示。
- 位置空出名额不会带来新的 `ui.ready`，下一次通知在位置再次出现时发出。
- 目标位置没有显示时（例如设置页还没打开，或者设置页显示的是另一项），`render` 被拒绝，`error.code` 为 `TARGET_UNMOUNTED`。插件记住这个实例，等位置出现、收到 `ui.ready` 后再提交。后端插件下发的画面不受这条限制，这是保留下来的差异。
- `ApplicationSurface` 显示的页面必须是本包发布的：可以是服务端为本包发布的资源，也可以是随本包发布到前端的页面。两类插件用同一条规则，都不能显示其他包的页面。
- 实例在自己的回调里清除自己后，宿主不再执行这次调用后续的渲染。需要同时清理其他实例时，先清理它们，最后清除自己。

插件自己的记录只保存在当前页面内存中，刷新页面后需要重新添加。删除会话或停用所属包时，宿主释放对应的实例。

页内插件应自行展示业务错误。除取消操作外，未捕获的处理器异常由事件总线记录到浏览器控制台。组件操作失败时保留当前画面，宿主不追加通用错误提示。`ui.ready` 失败时，宿主移除该视图在当前挂载位置绘制的内容，不保留错误占位。

### 为原生 RPC 提供动态参数

普通页内插件可以在会话视图的 `ui.ready`、交互或会话帧处理函数中设置业务参数。无需声明服务、保存凭据或自行发送消息。以下示例与[服务端周报插件](../../../examples/extensions_v2/chat_params/README.md)配合使用。用这段代码替换上文 `register` 里 `conversation` 视图的 `ui.ready` 注册。

```js
const report = ['extension_params', 'example.report'];
registrar.registerEventHandler('ui.ready', async (_, ops) => {
  await ops.requestParams.set('chat.send', report, { max_items: 3, include_summary: false });
}, { viewId: 'conversation' });
```

发出原生消息时，`params.extension_params['example.report']` 包含这两个字段。后续交互中可对同一路径再次调用 `set` 替换整个对象，或用 `await ops.requestParams.delete('chat.send', report)` 清除。服务端仍可补默认值、改写或拒绝请求。

| 写入路径 | 对应的请求字段 |
| --- | --- |
| `'a'` | `params.a` |
| `'a.b'` 或 `['a', 'b']` | `params.a.b` |
| `['a.b']` | `params['a.b']` |

例如 `await ops.requestParams.set('topic_starters.get', 'a.b', 1)` 只影响该方法。Web Client 在真正发送时读取有效值，包括排队后发送的消息。WS 保留 JSON 类型，HTTP 按原有路由放入请求体或查询串。GET 的对象编码为 JSON 字符串，空值 `null` 省略。接收端是否支持自定义字段需逐个接口核对。参数可能出现在 URL 或被其他插件读取，请勿写入密钥。

会话视图仅影响本会话，应用视图对指定方法跨会话生效。写入的视图或实例卸载、包失活、断连和客户端上下文切换时清除。需要恢复时，由插件在新的有效处理函数中重新设置。不能覆盖原生字段。其他插件已占用的路径和父子重叠路径会被拒绝。路径和大小限制详见[宿主契约](../../../.agents/agent-docs/specs/jiuwenswarm/channels/web/S_01_webui_plugin_host.md#原生-rpc-的动态参数)。

### 单次 HTTP 服务请求

个人版桌面窗口和本机浏览器中的页内插件可在 `frontend.services` 声明服务。插件决定设备地址、凭据和调用时机，宿主只按本包当前发布的声明发送请求。

以下是 `manifest.json` 的 `frontend` 部分。旧清单请将 `nativeServices` 改名为 `services` 后重新打包，不要同时填写两个字段。只支持 HTTP 服务声明。

```json
{
  "entry": "assets/index.js",
  "services": {
    "device": {
      "http": { "transport": "https", "port": 443, "routes": ["/health", "/api/"] },
      "requestBindings": [
        { "phase": "http", "in": "header", "name": "Authorization", "auth": "token", "path": "/api/" }
      ]
    }
  }
}
```

```js
const probe = await ops.services.request('device', { host, method: 'GET', path: '/health', auth: {} });
const result = await ops.services.request('device', {
  host, method: 'POST', path: '/api/action', auth: { token }, body: { action }, signal,
});
```

- 声明需要 ESM 入口，每包最多 16 个服务。协议为 `http` 或 `https`，端口为 1–65535，`routes` 为 1–32 个路径前缀。每个服务最多 32 条绑定。每个服务只接受 `http` 和可选的 `requestBindings`，绑定的 `phase` 必须为 `"http"`。
- `host` 只传主机名或 IP。`method` 支持 GET、HEAD、POST、PUT、PATCH、DELETE。`path` 可含查询串，按解码后的路径前缀匹配。请求体可选，按 JSON 编码。`auth` 必须恰好包含本次命中绑定的键，无绑定时传 `{}`。宿主将非空字符串写入指定的 `header`、`query` 或 JSON 对象的顶层 `body` 字段，覆盖同名值。同一位置的同名字段不得绑定到重叠路径，请求头名称不区分大小写。不可绑定 Host、Cookie、传输控制或代理请求头。凭据不得写入日志或错误文案。
- 在已挂载视图的处理器内等待结果，包括工作台前入口。公共消息不继承此权限。可传 `AbortSignal` 取消等待。处理器返回、视图卸载、进入工作台导致入口失效或发布代次失效时，旧结果不再交付。已送达服务的操作无法撤回，宿主不重试。
- 返回 `{status, body}`，包括上游的 401、404 等状态。正文按 JSON 解析，非 JSON 返回文本，空正文返回 `null`。宿主不跟随重定向，不转发浏览器 Cookie 或上游响应头。Web 接入层拒绝声明外的请求时抛出 `NATIVE_SERVICE_DENIED`，服务不可达时抛出 `NATIVE_SERVICE_UNAVAILABLE`。同源插件共享页面的信任边界，包身份和激活代次用于校验发布状态。

### 启动、身份与进入工作台

纯资源包可省略 `frontend`，在清单根部声明非空 `appearance`，资源路径从 `assets/` 开始。带有交互项的包仍需提供 ESM 入口。外观按部件选择，同一包的动态部件覆盖静态默认值，撤回动态部件后恢复默认值。设置视图可以在本包的 `application.appearance` 挂载期间调用 `ops.appearance.apply`。

`application.appearance` 与 `application.background` 在允许进入工作台时开始准备，不等工作台配置。入口核验过的发布也用于完整加载，除非此后有更新。独立包并行准备，依赖注册成功后才执行使用它的模块。同一发布内的各阶段复用同一激活代次的导入及注册结果，包括失败。注册失败或依赖不可用的包不再提供静态外观；纯资源包和仍在加载的声明不因此失效。

本地首屏准备与开场并行，最多等待 3 秒。无外观和背景的空发布或普通菜单不额外等待服务外观回执。首屏图片预热和放行共用当前图片的解码，不等已替换的图片。背景按视图顺序开放，不以下载快慢选择；服务端帧优先，页内实例仍按首次登记顺序显示。只等当前选中媒体的第一张画面、海报或确定无图的结果，不等隐藏背景的回执。清空或换源后重新判断。超时不取消仍有效的贡献，迟到结果不得抢占已显示的页内背景。

静态 `appearance.identity.name` 使用 `{zh, en}`，兼容字符串。空字符串表示隐藏名称。动态 `ops.appearance.apply` 的名称仍是单条字符串。每种语言最多 32 个 Unicode 码点。身份还支持 `logo`、`favicon`、`sidebarLogo` 和静音等待画面 `splash`。等待画面声明 `kind`（`image` 或 `html`）、`src`，可选 `poster`、`layout`（`center` 或 `viewport`）及 `label: {zh, en}`。缺省展示值取自宿主默认值，资源始终从实际提供它的包读取。等待画面保留到下一页或媒体的画面、封面可见。

静态 `identity.appIcon` 可声明 `macos`、`windows` 和 `linux` 平台的 ICNS、ICO 和 PNG 资源。WorkSwarm 校验这些资源，桌面安装包仍使用自带的应用名称和系统图标。产品发行方负责自定义安装标识、系统图标、数据目录及首次启动的原生画面。内置 WebUI 插件的交付方式见[随应用交付系统插件](../../../docs/zh/extension/内置系统插件.md)。

`application.entry` 默认使用欢迎弹层。WebUI 贡献项可声明 `entryMode: "beforeWorkspace"`。只有唯一候选生效。首次 `ui.ready` 结束后既无画面、又未申请进入且未清空视图，按初始化失败处理，打开原生工作台。等待入口首帧期间保留等待画面。主动 `clear`、首次初始化未响应、当前挂载的进入请求被取消或无法核对发布时显示重试界面。已正常显示的登录页不限制业务等待时间。

仅当前入口挂载的 `ui.ready` 或定向交互可以调用 `await ops.workspace.enter()`。核验当前发布、入口及依赖代次成功时立即放行，入口 Ops 随即失效。后续回调异常或不返回都不会逆转结果。需要记住业务选择时，插件在本次激活中持有决定，并在已进入工作台的视图 `ui.ready` 落盘。退出时先清除插件保存的状态，再由仍有效的定向 `ui.click` 或 `ui.select` 回调调用 `ops.page.reload({path: "/chat/new"})`。路径必须为站内路由，宿主添加部署前缀。公共消息、后台回调、失效挂载均无刷新权限。

在 `application.splash` 贡献项的 `splash` 同级声明 `startup: [{id: "intro", src: "assets/boot/index.html", policy: "daily"}]`，可附同包 `audio`、`poster`。播放设置由插件管理。用户定向选择调用 `await ops.splash.select({intent: "select", id: "intro", enabled: true, sound: false, volume: 0.6})`。初始化时使用 `intent: "restore"`，不得替换仍有效的用户选择。音量取 0 至 1，默认 1；可选策略 `policy` 取 `session`、`daily` 或 `version`。返回 `true` 表示已接受，`false` 表示选择冲突，持久化或校验失败会抛错。插件应保留上次有效设置，处理失败并提供重试。`id: null` 撤销本包的开场，`enabled: false` 保留选中项并关闭自动播放。浏览器宿主按源保存提供者、激活代次、选项 ID 和开关。插件在本包保存主题、声音、音量和频率设置，并在开场视图的 `ui.ready` 中决定是否播放、提交哪项媒体。桌面主进程另存离线播放所需的参数。停用、卸载及换代撤销旧代次。重新启用后插件可按当前声明重新申请恢复。

入口和开场共用的依赖只加载一次，优先供入口使用。入口模块加载成功后，独立开场模块另有 1.5 秒加载时间，不占用入口的 15 秒加载时限。开场模块超时不会使已就绪的入口失效，本次也不补播。完整加载沿用同一激活代次的模块导入，独立插件先行可用。迟到模块在仍有效时注册普通视图和依赖它的插件。停用或换代后，旧模块返回不会恢复旧激活。

桌面离线 HTML 通过 MediaSurface 的 `start` 消息读取 `context.role`（`splash` 或 `background`）、`context.muted`、`context.volume`、界面语和减少动态效果偏好。不要重复播放由宿主管理的独立音轨。纯浏览器通过现有 `ui.ready` 提交媒体视图。桌面首次读取插件偏好时可迁入当前浏览器源仍可见的旧值。提交成功后才移除旧键，删除标记阻止旧键再次生效。

包内的 HTML 页面（等待画面、`startup` 开场和 `kind: "html"` 的媒体页面）可以运行脚本，但不能发起网络请求；脚本、样式、图片、字体和音视频只能引用同一个包目录里的文件，图片还可以用 `data:` 地址；不能使用内嵌框架、Worker 和 `blob:` 地址。

### 页内插件的生效时机

工作台首次取得服务配置后加载普通页内插件。若读取失败，用户可以只重试加载插件，当前页面和草稿会保留。插件应在收到 `ui.ready` 后绘制视图。

每次启动最多自动尝试一个 `application.splash`。宿主优先使用已选的提供者，否则按本轮 WebUI 声明的 `order`、包 ID、视图 ID 升序选择第一项，提前注册该包和依赖。普通阶段复用同一批已注册实例，同包的其他视图和设置项也要等配置就绪才开放。没有 WebUI 开场时，才按 Gateway 的停用和排序设置选择第一项。选定后即使加载失败、跳过或超时，也不再尝试其他开场。手动预览和主题叠加规则不变。

在“我的扩展”中安装、启停、重载或卸载插件后，当前窗口会重新检查已发布的清单，并在当前页面应用变化。发布版本相同时，已挂载的视图继续使用。

选择“卸载并启用其他版本”时，只有确认新选的版本生效后才会删除原版。关闭或卸载仍被其他插件使用的版本时，系统会提示先关闭哪个插件。还原系统插件存档时，后台重新检查依赖并发布还原后的选择，已打开的页面重连后自动更新。

普通 WebUI 插件首次安装默认开启，`manifest.json` 不需要填写 `enable`。用户的开关保存在安装记录中。插件只能依赖同属 `webui` 域的插件。启动、安装或重新开启时，宿主版本不满足要求、依赖缺失、依赖未开启、依赖版本不符或循环依赖都会触发[冲突提示](../docs/designs/system-plugin-conflict-detection.md)。选择关闭后，即使补齐依赖也要手动开启。升级时放弃有冲突的新版本，原来运行的旧版仍可使用。

从插件市场安装或选择已安装的版本时，宿主会核对清单里的插件 ID 和版本。只要有一个包与所选插件或版本不符，整批都不会安装。检查通过后，宿主先发布被依赖的插件，按请求顺序返回每项结果。

只有已选中且版本兼容的依赖正在加载时，宿主才在后台等它发布。发布成功时，已经上报就绪的 WebSocket 窗口会自动重读清单，无需离开当前页面。其余窗口在下次进入工作台栏目或重新打开时检查。

企业版不加载 WebUI 插件。切换版本时，个人版的 WebUI 安装记录和未完成的操作会保留，切回个人版后再检查。企业版仍正常检查后端插件。

浏览器从完整清单确认插件已停用或卸载后，立即停止向它分发事件。多个包一起移除时，先注销使用方，再注销它依赖的包。已经开始的回调可以执行清理，但旧的 `ops` 不能再更新页面或写入存储。请使用 `ops.page.signal` 取消未完成的异步工作。重新启用插件不会恢复旧回调的权限。

### 页内插件的本地存储

页内 Handler 通过 `ops.localStorage.get(key)`、`set(key, value)` 和 `delete(key)` 异步访问本包的数据。浏览器按源隔离，桌面应用按数据根隔离，切换端口后仍可读取。请勿在此保存凭据。入口、设置页和其他槽位共享本包的键；无需 Gateway 连接。未写入的键返回 `undefined`，已保存的 JSON `null` 原样返回。写入采用最后一次成功保存的值，失败时 Promise 拒绝。键须为非空白字符串，最多 128 个 UTF-8 字节；JSON 值最多 64 KiB，嵌套深度最多 8 层。数据归属由宿主从活动包确定。Gateway 插件继续使用其独立的包与网关实例范围，通过 `ops.client.local_storage.set/delete` 投递命令。

页内插件可通过清单声明 `application.settings` 菜单、分组和设置项。宿主合并目录并挂载所属插件；处理控件事件及保存值由插件决定，参见 [S_18 设置位置](../docs/specs/S_18_settings-location.md)。
