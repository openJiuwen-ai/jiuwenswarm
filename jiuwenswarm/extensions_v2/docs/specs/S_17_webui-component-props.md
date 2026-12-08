# WebUI 组件 Props 权威规约

| 项目 | 约定 |
| --- | --- |
| 维护范围 | 插件侧声明、AgentServer / Gateway 后端校验、Web 前端校验与渲染 |
| 最近修订 | 2026-12-09 |
| 适用协议 | `webui-tree`，`schema_version=1`；本文件修订不等于自动升级 wire 版本 |
| 相关设计与验证记录 | [F_01 组件目录与渲染适配](../../../channels/web/frontend/src/features/webui/docs/features/F_01_antd-components.md) |
| 相邻行为契约 | [S_01 组件运行与交互](../../../channels/web/frontend/src/features/webui/docs/specs/S_01_components.md) |

**P-01：本文件是 WebUI 组件属性的唯一权威规范。** 插件构造渲染树、后端接受渲染与交互、前端解析和显示节点，都必须遵循本文件。
Ant Design 文档、示例插件、前后端规则表和已经安装的插件副本都不能独立定义另一套属性。
远程树由所属服务校验并发布，WebUI 再校验和渲染。页内插件的树在 WebUI 校验与渲染。

当前字段表覆盖前端组件目录（包括 Icon、Form、Form.Item、MediaSurface、FileImport、ApplicationSurface）。
AgentServer 支持其中的 21 个组件。Gateway 使用独立校验器，支持 Form / Form.Item、MediaSurface、FileImport、Button.form、
Box 扩展布局、Input.autoComplete、Image.fit、Dropdown 富菜单及 ApplicationSurface。

以下声明仅供 WebUI 域的浏览器插件使用。浏览器校验这些声明，并在拥有该视图的插件里执行交互。

| 组件 | 页内专属声明 |
| --- | --- |
| Modal、Checkbox | 弹框及其 `ui.cancel` 事件、复选框及其节点的 `ui.change` |
| Box、Text、Button | `Box.backgroundColor`、`Text.heading`、`Button.iconSrc` |
| Input | `passwordIcons`、`autoFocus` |
| Form | `submitOnEnter`、`ui.change` |

Gateway 与 AgentServer 共同支持的属性使用相同名称和语义；宿主支持范围不同不代表可以恢复旧版 Button、Text 或 Avatar 属性。
本文是人工维护的规范，当前没有从本文自动生成规则的能力。修改本文后，开发者或编码代理必须按第 7 章完成实现、调用方和验证同步；只改本文不代表运行行为已经改变。

## 1. 三端职责与维护顺序

| 端 | 必须遵循的内容 | 实现位置 |
| --- | --- | --- |
| 插件侧 | 组件名、字段名、类型、必填项、嵌套结构、事件声明；不得向宿主传 React 组件或任意 HTML 属性 | `RenderNode`、插件视图构造函数、事件 Handler 和安装包 |
| 后端 | 同样的属性与事件规则；在登记实例、分配有效版本和执行 Handler 前校验 | `component_rules.py`、`schema.py`、`action_validation.py` |
| 前端 | 同样的规则和默认值；按规范映射组件，并且只发送节点已声明的事件 | `catalog`、`protocol`、`renderer`、`runtime`、页面宿主 |

后续增加、删除、重命名 props 或改变类型、枚举、默认值、事件数据时，必须遵循以下顺序：

1. 先修改本文件的字段表、组件约束和相关功能清单。写明旧写法如何迁移，是否保留别名。
2. 按第 6、7 章核对三端实现；新增组件还要登记目录、渲染器和测试。
3. 更新仓库中的示例、共享用例及用户文档，核对已安装插件是否需要更新副本或重装。
4. 运行与改动相关的验证，并在 F_01 记录范围、结果和未完成项。未验证的运行环境不能写成已生效。

**P-02：当用户要求“修改权威文件”时，默认包含实现同步。** 用户明确要求只改文档时除外。
实现与本文不一致时，应修正实现或明确登记尚未完成的同步项，不能为了让现有代码通过而偷偷修改规范。

## 2. 通用规则

### 2.1 节点、props 与 children

节点只允许 `component`、`props`、`children`、`events`。`component` 大小写敏感，必须使用第 4 章中的名称。
**P-03：所有 props 对象和嵌套结构均不接受表外字段。** 没有明确允许 `null` 的字段，不得用 `null` 代替省略。

| 字段 | 内容 |
| --- | --- |
| `component` | 已登记组件名，例如 `Button` |
| `props` | 组件字段表规定的对象；省略表示空对象，仍须满足必填项 |
| 节点级 `children` | 子组件节点数组，只用于允许嵌套的组件 |
| `events` | 第 5 章允许的事件绑定；不声明时省略，声明时必须为非空对象 |

`Button.value` 和 `Text.value` 是文案；二者不接受 `props.children`、`label` 或节点子组件。
`Tag.props.children`、`Divider.props.children`、`Avatar.props.children` 是各自声明的字符串属性，继续保留。
`Tabs.props.items[].children` 是页签内容节点，`TreeSelect` / `FileTree` 数据项里的 children 是各自的数据子项，不能混为一类。

Python `RenderNode.children=()` 是模型默认值，序列化时省略；直接构造 JSON 时，叶子组件应省略节点级 children，不能传 `children: []`。
不接受任意 `className`、`style`、`onClick`、`srcdoc` 或 ReactNode；Avatar 仅开放第 4.19 节登记的三个 style 字段。
宿主的 `appearance`、主题 token、连接状态和本地交互状态也不是插件 props。

### 2.2 基础类型、尺寸与默认值

| 类型或记号 | 约束 |
| --- | --- |
| `string` | 合法 Unicode；默认不超过 UTF-8 16 KiB；空字符串是否有效由组件约束决定 |
| `LocalizedText` | string 或完整 `{zh: string, en: string}`；客户端按当前界面语言选择，各语言分别受文本上限约束 |
| `LocalizedText` | string 或 `{zh: string, en: string}`；两项必填、无额外键，每项最多 16 KiB，随宿主界面语言切换 |
| `number` | 有限数值，不接受 NaN、Infinity 或布尔值 |
| `integer` | 满足表中范围的整数，不接受布尔值 |
| `boolean` | 只接受 true / false |
| `T[]` | 同类型数组，默认每个数组不超过 100 项；对象默认不超过 100 个字段 |
| `Size` | 推荐 `small / medium / large`；兼容 `sm / md / lg`，前端准备阶段转换为推荐值 |
| `CompactSize` | `small / medium / sm / md`；Switch、Card 不接受 large / lg |
| `InputVariant` | `outlined / borderless / filled / underlined` |
| `InputStatus` | `error / warning`；省略表示正常 |
| `OptionValue` | 非空字符串或有限数值；同一 Select 的选项值类型必须相同 |
| `Selection` | 单选为 OptionValue 或 null；多选 / tags 为 OptionValue 数组 |
| `TreeSelection` | 单选为字符串或 null；多选 / 勾选为字符串数组 |
| `IconName` | [图标白名单](../../../channels/web/frontend/src/features/webui/icons/whitelist.json) 的 icons 键和 aliases 键，包括 refresh |
| `ButtonColor` | default / primary / danger，以及 blue / purple / cyan / green / magenta / pink / red / orange / yellow / volcano / geekblue / lime / gold |
| URL | 相对宿主地址或 HTTP(S) 地址；不接受 javascript、data、file 等协议；Iframe、MediaSurface 另有更严格规则 |

属性表中的“默认值”只列目录明确补入的值。“—”表示目录不补值，不表示强制传 null；组件自己的显示回退在表后说明。
**P-04：`value` 优先于 `defaultValue`，`checked` 优先于 `defaultChecked`。** 显式空字符串、false、null 和空数组不得被真值判断误当成缺省。

通用规模限制：整帧不超过 256 KiB，组件树不超过 8 层 / 512 个节点；props 嵌套不超过 24 层。
Tabs 隐藏页签的节点也计入整树预算。更小的组件字段限制优先。

### 2.3 子节点和槽位

| 组件 | 节点级 children | 限制 |
| --- | --- | --- |
| Box、Card、Modal | 允许 | 普通子组件；Modal 在对话框内部渲染子树 |
| Panel | 必须非空 | 只能作为树根；不能嵌套其他专用根组件 |
| Divider | 允许 | 只能包含 Text；不能同时提供 props.children；vertical 时不能包含非空标题 |
| Dropdown | 与 icon 二选一 | 自定义触发区恰有一个展示型子树；Gateway 只支持此方式，其他宿主提供 icon 时不得再提供子节点 |
| Form | 必须非空 | Gateway 与 WebUI 本地页面使用。仅包含 Form.Item，禁止嵌套 Form |
| Form.Item | 必须一个 | Gateway 与 WebUI 本地页面使用。位于 Form 内，包含一个无上行事件声明的 Input |
| MediaSurface | 不允许 | Gateway 应用背景使用；只能作为树根 |
| ApplicationSurface | 不允许 | Gateway 应用形态与 WebUI 域（浏览器里运行的页内包）使用；只能作为 application.presentation 的树根 |
| Tabs | 不允许 | 内容必须放在 items[].children |
| 其余已实现组件 | 不允许 | 包括 Button、Text、Iframe、文件组件和媒体组件 |

Panel / Iframe 只能作为允许其使用的槽位的树根。
`conversation.panel.right` 的根白名单为 Panel / Iframe，二者的 title 同时作为右侧页签名称，可选的 icon 作为页签图标。
`application.menu.main` 和 `task.function.main` 允许 Iframe 专用根，也允许普通组件树。
`application.menu`、`application.menu.main`、`task.function` 与 `task.function.main` 使用应用作用域，按当前 Web 连接隔离，不携带 `session_id`；
空对话也可挂载，切换会话不重新挂载入口、不改变实例归属或关闭已打开的页面。入口与页面共享包和实例标识。
在应用作用域槽位的 Handler 中 `ops.session_context` 为 `None`，插件构造 `RenderTarget` 时应传 `session_id=""`（或直接复用 `request.target.session_id`）且不得声明 `scope="session"`；此前按会话作用域编写并强依赖 `ops.session_context` 或显式 `scope="session"` 的 `application.menu` 插件需移除会话依赖并重载/重装。
切到聊天时，当前应用范围页面仅隐藏、保留实例与 iframe；返回同一入口不重建页面。
MediaSurface 只能作为 Gateway 槽位 `application.background`、`application.splash` 的树根，这两个槽位也只接受 MediaSurface 根。
其他挂载位置和作用域见 [catalog/slots.ts](../../../channels/web/frontend/src/features/webui/catalog/slots.ts)、[后端 constants.py](../../webui/constants.py) 与 [F_07 槽位与交互](../features/F_07_ui-contributions.md)。
槽位容量、页面导航和插件启停由宿主控制。Button.openPanel 仅表达显式点击后的同包、同会话面板打开意图，不绕过槽位声明、实例存在和生命周期校验。

### 2.4 渲染实例的显示条件

`UiRenderInput.visible_when` 是可选的仅关键字参数，与 root 同级，不属于任何组件 props。replace 帧的可选 `visible_when` 使用 PreferenceBinding；缺省表示该实例始终可见。只接受 key/default，key 去空白非空且最多 128 UTF-8 字节，default 为布尔值；不能声明包身份，实际命名空间来自可信 target.package_id，绑定要求该身份非空。wire 不接受 null；clear 请求不允许附带显示条件。

显示条件与每次 replace 一起完整替换，省略即移除之前的条件；后端快照、下行预算、失败回滚均包含它。客户端按实例身份保存，不按标题或包内槽位猜测实例。宿主依据该条件控制外层展示：right 对应 Tab，普通槽位对应实例容器；内部组件不感知此条件。隐藏移除容器和浏览上下文，保留运行时实例和后台观测。当前选中项隐藏后回到已有原生页签，重新开启不自动选中，也不改变用户手动关闭页签的状态。设置开关可独立保留，不自动隐藏同包所有贡献。

已隐藏的源或目标不能产生打开面板请求。存储读取失败由实例错误边界呈现，不当作关闭偏好。客户端偏好控制显示统一使用实例级 visible_when；Box 和 Iframe 均不接受 visibleWhen 属性，也不保留组件级显示偏好的别名。Box.visibleFrom 继续按响应式断点控制子树活动状态。

在浏览器里运行的页内包通过 `ops.ui.render({ root, target?, visibleWhen, windowRole? })` 传入同一个 PreferenceBinding，字段名为 `visibleWhen`；校验规则与上表相同，命名空间取目标所属的包。`target` 与 `visibleWhen` 可以单独或同时给出；`clear` 请求只接受 `mode` 与可选的 `target`，携带 `visibleWhen`、`root` 或 `windowRole` 时整次请求被拒绝，已有帧保持不变。`windowRole` 只为调用入口自身的帧选择窗口，不能与 `target` 同时给出；这样的请求同样整次被拒绝，已有帧保持不变。页内实例的登记、名额与清理规则见 [WebUI 插件交互](../webui/README.md#用-opsuirender-增删实例)。

### 2.5 右侧面板的阶段唤起条件

`UiRenderInput.open_when` 是可选的仅关键字参数，与 `root`、`visible_when` 同级，不属于任何组件 props。仅允许 `target.slot_id == "conversation.panel.right"` 且 `target.package_id` 非空的 `replace` 帧携带；其他槽位、`clear` 请求或 wire 传 `null` 均以 `SCHEMA_ERROR` 拒绝。缺省表示该贡献只能由用户从右侧加号添加、由同包 `Button.openPanel` 显式打开或由前端宿主编程调用打开。

`open_when` 须为长度 `1..16` 的字符串序列（wire 为非空字符串数组）；每项去首尾空白后非空、最多 128 UTF-8 字节、不含孤立代理项，且只接受以下标准阶段 token：

- `file`：当前会话收到实时 `chat.file` 新文件产出；
- `tool.call:<pattern>`：当前会话收到实时 `chat.tool_call`；
- `tool.done:<pattern>`：当前会话收到实时 `chat.tool_result` 且 `success == true`；
- `subagent:<pattern>`：当前会话实时创建或首次上报子智能体；
- `mode:<mode>`：当前会话实时切换到 `<mode>`（`<mode>` 为 `[A-Za-z0-9_-]+`）。

其中 `<pattern>` 为 `*` 或 `[A-Za-z0-9_.:/-]+\*?`（仅支持末尾 `*` 前缀通配，不允许中间通配符）。工具与子智能体匹配同时比对原始名称、归一化蛇形名称及剥离 `__` / `.` / `:` / `/` 前缀后的短名。

`open_when` 与每次 `replace` 一起完整替换，省略即移除之前的声明；服务端保存去首尾空白后的不可变元组快照，计入整帧 256 KiB 预算，投递失败时随实例回滚，状态依赖自动重绘（`_StateRenderSource`）时保留。前端仅从实时 WebSocket 事件采集信号，初次 `ui.ready` 发现与 HTTP 历史回放不触发打开；同一会话内每个 `panelId` 仅在右侧页签宿主实际挂入页签后记为已自动打开一次，用户手动关闭后同会话不再重复强弹；会话处于禁用自动唤起态（如 `auto_harness` 模式）或实例被 `visible_when` 隐藏期间到达的信号均推进截止序号，恢复启用或重新开启偏好时不追溯旧信号；已打开或本次刚唤起的页签命中 `tool.done:*` 或 `file` 时，宿主向该包定向重发 `ui.ready` 刷新。

### 2.6 重渲染策略与本地状态

`application.menu.main`、`task.function.main` 与 `conversation.panel.right` 使用 `keep-mounted`，实例存活期内新帧保留仍然匹配的组件。其余槽位默认按新帧重建。非受控初始值通常在组件挂载时生效；Switch、Slider、TreeSelect 的默认值变化时重新初始化，默认值不变时保留本地编辑，新帧中的受控值会重新应用。Iframe 来源或权限变化时重新挂载文档。独立 Input 的跨帧重置条件见 [Input](#44-input)。需要由服务端决定跨帧值时，使用受控属性（例如 Tabs.activeKey）并处理对应事件。

### 2.5 如何读属性表的“来源与实现”

| 标记 | 插件传入的值如何生效 | 示例 |
| --- | --- | --- |
| AntD 原生 | 前端把值交给 AntD 的同名属性，保留原义。协议可以限制可传的值或设置默认值。 | `Button.shape="round"` 直接交给 AntD Button 的 `shape`。 |
| 适配转发 | 最终使用 AntD 已有能力，但 WebUI 会改名、转换值、构造 React 节点，或先结合宿主状态求出实际值。 | `Button.iconSrc` 的图片地址转为 AntD `icon` 节点。按钮的 `disabled` 与 AntD 同名，实际值还受连接和关联表单状态影响。 |
| WebUI 新增 | 该字段的含义由 WebUI 定义。表中写明由哪个宿主能力处理，例如直接设置 CSS、打开面板或控制应用窗口。 | `Button.form` 按名称关联表单并在提交时执行校验。`ApplicationSurface.mode` 选择原生窗口或应用内悬浮容器。 |

归属按字段在该组件中的实际用途判断。同名字段在不同组件里可能不同。插件可以用的字段、枚举和值类型以本规约为准。连接状态属于宿主上下文，后端推送视图传入实例的实际连接状态，本地前端插件视图在该处传入 `true`。[后端推送视图](../../../channels/web/frontend/src/features/webui/react/WebUIInstanceView.tsx) · [本地插件视图](../../../channels/web/frontend/src/features/webuiExtensionsV2/WebUIExtensionView.tsx)

## 3. 嵌套数据结构

以下对象同样拒绝表外字段。带“必填”的字段必须存在。

| 结构 | 全部字段 | 附加约束 | 来源与实现 |
| --- | --- | --- | --- |
| `ButtonLoading` | delay: number（可选） | Button.loading 可为 boolean 或此对象；当前没有要求 delay 非负或为整数 | AntD 原生，`delay` 直接用于 `Button.loading.delay`。 |
| `PreferenceBinding` | key: string（必填，<=128 UTF-8 字节）；default: boolean（必填） | key 去空白后非空；包身份由宿主提供，偏好只作用于当前客户端、同包所有会话 | WebUI 新增，宿主按包和 `key` 读写客户端偏好，未保存时使用 `default`。 |
| `SelectOption` | value: OptionValue（必填）；label: LocalizedText（必填）；disabled: boolean | values 唯一，不能混合字符串和数值；tags 的 value 必须为字符串 | AntD 原生字段 `value`、`disabled`。`label` 适配转发，先选当前语言再传给选项。 |
| `TreeOption` | value: string（必填）；title: string（必填）；key: string；disabled / disableCheckbox / selectable / checkable: boolean；children: TreeOption[] | value / 实际 key 非空且全树唯一；省略 key 时取 value；最多 8 层 / 512 项 | AntD 原生字段 `value`、`title`、`disabled`、`disableCheckbox`、`selectable`、`checkable`。`key` 和 `children` 适配转发，宿主递归整理子树，未给 `key` 时取 `value`。 |
| `TabItem` | key: string（必填）；label: string（必填）；disabled: boolean；children: RenderNode[] | key 非空且唯一；内容节点按普通树遍历、定位和计数 | AntD 原生字段 `key`。`label`、`disabled`、`children` 适配转发，分别生成标签节点、合并连接状态、渲染页签内容树。 |
| `DropdownItem` | key: string（必填）；label: string / RenderNode[]（必填）；type: item；disabled / danger: boolean | key 去空白后非空且唯一；label 字符串去空白后非空，节点数组非空。type 与节点数组仅在 Gateway 支持；items 非空 | AntD 菜单项原生字段 `type`、`key`、`disabled`、`danger`。`label` 适配转发，文字或展示树转为菜单项的 React 节点。 |
| `DropdownDivider` | type: divider（必填）；key: string | Gateway 分隔项；显式 key 去空白后非空且与普通项一起检查唯一性；不可选择 | AntD 菜单项原生字段 `type`、`key`，作为分隔项传入 `Dropdown.menu.items`。 |
| `DropdownAlign` | points: string[]（必填）；offset: number[] | Gateway 定位；points 恰有两个 tl/tc/tr/cl/cc/cr/bl/bc/br 锚点；offset 提供时恰有两个 -128..128px 偏移 | AntD 原生，`points` 与 `offset` 随 `Dropdown.align` 原样传入。 |
| `FormRule` | required: boolean；min / max: integer >= 0；pattern / message: string | 至少包含 required/min/max/pattern 之一；min <= max；pattern 为有效正则；提供 message 时去空白后非空 |
| `FileTreeNode` | key / title / path: string（必填）；kind: file / directory（必填）；children: FileTreeNode[]；loaded / truncated: boolean | key 非空且唯一，path 唯一；目录数据最多 8 层 / 512 项；file 不接受 children / loaded / truncated；loaded=false 时不得提供 children | `key` 沿用 AntD Tree 节点键。`title`、`children` 适配转发为标题节点和子树。`path`、`kind`、`loaded`、`truncated` 是 WebUI 新增的文件数据，宿主据此校验路径、区分文件和目录、处理展开与截断。 |
| `PreviewFile` | name / path: string（必填）；mimeType / content / downloadUrl: string；size: integer >= 0 | name 去空白后非空；至少提供 content 或 downloadUrl；downloadUrl 遵循 URL 规则 | WebUI 新增的文件描述。宿主读取 `name`、`path`、`mimeType`、`content`、`downloadUrl` 选择、加载或更新预览。`size` 是可声明的文件元数据。 |
| `ImagePreview` | src: string（必填） | 预览原图地址，遵循 URL 规则 | 适配转发，宿主解析资源地址，将结果传给 AntD `Image.preview.src`。 |
| `EventBinding` | id: string（必填）；args: JSON 对象 | id 去空白后非空且 <= 200 UTF-8 字节；args 省略补 {}，不可为 null，序列化后 <= 8 KiB | WebUI 新增，`id` 指定插件动作，`args` 随事件送达处理函数。 |

文件 path 必须是工作区相对路径：用 `/` 分隔，不能以 `/` 开头，不能含反斜杠、冒号、NUL、空段、`.` 或 `..`。
FileTree 子项路径必须以父目录路径加 `/` 为前缀。
`PreviewFile.content` 即使表示文件正文，也仍受单字段 16 KiB 限制；大正文应由受管 downloadUrl 提供。

## 4. 组件属性完整清单

本章各表列出该组件的全部顶层 props，并按第 2.5 节标明每个字段的来源和实现。对象和数组中各字段的处理见第 3 章及组件表。新增字段或改变转发方式时，一并更新对应行。
“必填”不包含子节点要求，子节点另见第 2.3 节。第 5 章列出事件 data 的完整结构。

### 4.1 Box

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `direction` | `row` / `column` | 否 | `"row"` | 子节点排列方向 | 适配转发，`column` 转为 `Flex.vertical=true`，`row` 为 `false` |
| `gap` | `none` / `sm` / `md` / `lg` / number >= 0 | 否 | `"md"` | 子节点间距档位；数值为 Gateway 页面使用的 px 间距 | 适配转发，数字原样传入 `Flex.gap`，四档依次转为 `0 / small / middle / large` |
| `align` | `stretch` / `start` / `center` / `end` / `baseline` | 否 | `"stretch"` | 交叉轴对齐 | 适配转发，`start / end` 转为 `Flex.align` 的 `flex-start / flex-end`，其余原值 |
| `justify` | `start` / `center` / `end` / `between` / `around` / `evenly` | 否 | `"start"` | 主轴对齐 | 适配转发，映射到 `Flex.justify` 的 `flex-*`、`space-*` 或 `center` |
| `wrap` | boolean | 否 | `false` | 允许换行 | AntD 原生 |
| `flex` | number（>= 0，<= 1000） | 否 | — | 弹性伸缩权重 | AntD 原生 |
| `width` / `height` | number / px / % / auto | 否 | — | Gateway 页面宽高 | WebUI 新增，宿主分别写入 `style.width / height` |
| `minHeight` / `maxWidth` | number / px / % | 否 | — | Gateway 页面尺寸边界，不接受 auto | WebUI 新增，宿主分别写入 `style.minHeight / maxWidth` |
| `marginInline` | number / px / % / auto | 否 | — | Gateway 页面行内外边距 | WebUI 新增，宿主写入 `style.marginInline` |
| `padding` | none / sm / md / lg | 否 | — | Gateway 页面主题内边距 | WebUI 新增，宿主将档位转为主题间距并写入 `style.padding` |
| `backgroundImage` | string | 否 | — | Gateway 页面背景图片 URL | WebUI 新增，宿主解析素材 URL，写入 CSS `background-image` |
| `backgroundColor` | string | 否 | — | 6 位十六进制背景色 | WebUI 新增，宿主写入 `style.backgroundColor` |
| `backgroundFit` | cover / contain | 否 | — | Gateway 背景适配；显示回退 cover | WebUI 新增，有背景图时由宿主设置 CSS `background-size` |
| `visibleFrom` | sm / md / lg | 否 | — | Gateway 最小显示宽度，分别为 576 / 768 / 992px | WebUI 新增，宿主按断点控制容器显示及子树的交互 |

表中 Flex 属性对应标准布局。宿主外观选择原生 `div` 时只应用容器样式，不传入 Flex 布局属性。
允许普通子节点，不声明事件。gap 与 size 是不同枚举，不得把 medium 写入 gap。
尺寸与 marginInline 的数值和 px 值为 0..4096，百分比为 0..100%；背景地址遵循 URL 规则。
Box 的外观通过登记的颜色、背景图片和布局属性表达，主题样式由宿主提供。
按客户端偏好隐藏整项贡献使用第 2.4 节的实例级显示条件。
低于 visibleFrom 断点时隐藏并停用子树交互，保留已挂载内容的本地状态。

### 4.2 Text

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `value` | LocalizedText | 否 | — | 文本内容，完整中英文值跟随界面语言切换 | 适配转发，按界面语言选取文本，作为 `Typography.Text / Title` 的子内容 |
| `type` | `secondary` / `success` / `warning` / `danger` | 否 | — | 语义文字颜色；省略使用普通文字 | AntD 原生 |
| `size` | Size | 否 | — | 组件尺寸 | WebUI 新增，宿主将档位换算为主题字号，写入 `style.fontSize` |
| `heading` | 1 / 2 / 3 / 4 / 5 | 否 | — | 标题级别，采用宿主对应的标题字号和语义 | 适配转发，改用 `Typography.Title` 并传入 `level` |
| `strong` | boolean | 否 | — | 加粗 | AntD 原生，仅传给 `Typography.Text`，标题分支不读取此项 |
| `italic` | boolean | 否 | — | 斜体 | AntD 原生 |
| `underline` | boolean | 否 | — | 下划线 | AntD 原生 |
| `delete` | boolean | 否 | — | 删除线 | AntD 原生 |
| `code` | boolean | 否 | — | 代码样式 | AntD 原生 |
| `mark` | boolean | 否 | — | 高亮标记 | AntD 原生 |
| `keyboard` | boolean | 否 | — | 键盘按键样式 | AntD 原生 |
| `disabled` | boolean | 否 | — | 禁用文字样式 | AntD 原生 |
| `ellipsis` | boolean | 否 | — | 单行省略 | AntD 原生 |

省略 value 显示空文案，字号显示回退 medium；不接受任何 children 或事件。宿主 appearance.style 在适配器中最后覆盖排版样式。
天气等业务状态通过普通 Text.value 的本地化符号与文案、Text.type 的语义色表达；状态分级由插件负责，不新增专用组件或属性。

### 4.3 Button

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `value` | LocalizedText | 否 | — | 按钮文案，完整中英文值跟随界面语言切换 | 适配转发，按界面语言选取文本，作为按钮子内容 |
| `type` | `default` / `primary` / `dashed` / `link` / `text` | 否 | — | 组件类型 | AntD 原生 |
| `color` | ButtonColor | 否 | — | 语义颜色 | 适配转发，显式值原样传入 `color`，只给非 `solid` 的 `variant` 时补 `default` |
| `variant` | `outlined` / `dashed` / `solid` / `filled` / `text` / `link` | 否 | — | 外观样式 | 适配转发，显式值原样传入 `variant`，只给 `color` 时按按钮类型补值 |
| `shape` | `default` / `circle` / `round` / `square` | 否 | — | 形状 | AntD 原生 |
| `size` | Size | 否 | — | 组件尺寸 | 适配转发，标准档原样传入 `size`，短写先按第 2.2 节转换 |
| `danger` | boolean | 否 | — | 危险操作样式 | AntD 原生 |
| `ghost` | boolean | 否 | — | 幽灵按钮 | AntD 原生 |
| `disabled` | boolean | 否 | — | 禁用组件 | 适配转发，显式禁用、视图断连或关联表单不可提交时传入 `disabled=true` |
| `block` | boolean | 否 | — | 占满容器宽度 | AntD 原生 |
| `loading` | boolean / ButtonLoading | 否 | — | 加载状态，或延迟显示加载态的对象 | AntD 原生 |
| `href` | string | 否 | — | 链接地址，遵循 URL 规则 | AntD 原生 |
| `target` | `_self` / `_blank` | 否 | — | 链接打开位置 | AntD 原生，有 `href` 时同值传入 `Button.target` |
| `icon` | IconName | 否 | — | 白名单图标名 | 适配转发，宿主将白名单名称转为图标节点传给 `Button.icon` |
| `iconSrc` | string | 否 | — | 图片图标 URL，与 `icon` 二选一 | 适配转发，宿主解析图片地址，将图片节点传给 `Button.icon` |
| `iconPlacement` | `start` / `end` | 否 | — | 图标在文案前或后 | AntD 原生 |
| `aria-label` | LocalizedText | 否 | — | 纯图标按钮必需的无障碍名称 | 适配转发，按界面语言取文案并去除首尾空白，再设置 `aria-label` |
| `form` | string，最多 200 UTF-8 字节 | 否 | — | 同一实例的 Form.name（Gateway 或 WebUI 本地页面），去空白后非空 | WebUI 新增，宿主按名称找到表单，校验后随 `ui.click` 发送字段值。表单开启 `submitOnEnter` 时还会关联 HTML 表单 ID |
| `openPanel` | string，最多 128 UTF-8 字节 | 否 | — | 同包右侧面板的实例 key | WebUI 新增，宿主在点击事件被接受后打开目标面板 |

表中 AntD 属性对应标准按钮。宿主外观选择原生 HTML `button` 时，只设置按钮内容、表单关联、禁用状态、交互和无障碍等 HTML 属性。
字号显示回退 medium。按钮有图标且 value 去空白后为空时，必须提供非空 aria-label；target 只能与 href 一起提供。图片图标以 16px 方框等比显示。loading.delay 当前只要求有限数值。支持 ui.click；加载、禁用或断连时不能派发。
form 引用必须有效；点击时先校验表单，成功后直接发送字段值，失败时展示本地错误并且不发送事件。
普通按钮始终发送空 data。表单能力不改变 value、type、variant 或无障碍属性的名称。
`openPanel` 遵循 `^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`。用户点击且 `ui.click` 返回明确的 `accepted` 回执后，当前客户端可以打开并选中目标，此时源实例和 `conversation.panel.right` 中已渲染的目标都须保持挂载且活动。目标包取自可信源实例。会话范围源使用源实例的会话，application 范围源使用宿主当前会话。没有当前会话、收到普通渲染帧、失败回执、未知回执或交互已失效时，不切换页签。显式再次打开可恢复本客户端关闭的插件 Tab。关闭或隐藏 Tab 会释放 iframe 浏览上下文，后台观测继续运行。

### 4.4 Input

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `disabled` | boolean | 否 | — | 禁用组件 | 适配转发，与当前视图的连接状态合并后传入 `disabled` |
| `ariaLabel` | LocalizedText | 否 | — | 无障碍名称 | 适配转发，按界面语言选取文本，传入 `aria-label` |
| `size` | Size | 否 | `"medium"` | 组件尺寸 | 适配转发，标准档原样传入 `size`，短写先按第 2.2 节转换 |
| `variant` | InputVariant | 否 | `"outlined"` | 外观样式 | AntD 原生 |
| `status` | InputStatus | 否 | — | 组件状态 | AntD 原生 |
| `value` | string | 否 | — | 当前输入文本 | 适配转发，宿主同步独立输入框的草稿或使用表单字段状态，再传给 `Input.value` |
| `defaultValue` | string | 否 | `""` | 初始值；value 优先 | 适配转发，初始化宿主草稿或 `Form.Item.initialValue`，最终用 `Input.value` 展示 |
| `placeholder` | string | 否 | — | 未输入或未选择时的提示 | AntD 原生 |
| `maxLength` | integer（>= 0） | 否 | — | 最大 UTF-16 长度，含初始值与事件值 | AntD 原生 |
| `allowClear` | boolean | 否 | — | 允许清空 | AntD 原生 |
| `showCount` | boolean | 否 | — | 显示字符计数 | AntD 原生 |
| `type` | `text` / `email` / `tel` / `url` / `password` | 否 | `"text"` | 输入类型 | AntD 原生，原值传入 `Input.type`，指定密码图标时使用 `Input.Password` |
| `passwordIcons` | { visible: URL, hidden: URL } | 否 | — | 密码显隐图标，随当前显示状态切换 | 适配转发，两张图片地址转为 `Input.Password.iconRender` 回调 |
| `readOnly` | boolean | 否 | — | 只读；仍允许 ui.click | AntD 原生 |
| `autoComplete` | string | 否 | — | Gateway / WebUI 本地页面的自动填充提示 | AntD 原生 |
| `autoFocus` | boolean | 否 | false | 挂载时将焦点移到此输入框 | AntD 原生 |

初始化 value / defaultValue 和事件值均不得超过 maxLength，长度按 UTF-16 计算。支持 ui.click、ui.change、ui.press_enter；readOnly 仅允许 click。输入法组合期间标识 isComposing，组合提交不重复发送 Enter；未绑定 change 也允许本地编辑。
`passwordIcons` 仅适用于密码输入框。密码显隐保留在当前视图，使用宿主提供的中英文无障碍名称。

在保留组件树的槽位中，同一位置的独立 Input 在 `ariaLabel`、`type`、生效的 `defaultValue` 或事件绑定变更时重新初始化。未提供 `value` 时，仅更新 `placeholder` 等展示属性会保留草稿。绑定参数的对象字段顺序不影响判断。由 Form.Item 管理的 Input 使用表单本身的草稿规则。

独立 Input 在输入法组合期间保留正在编辑的文本。组合期间收到的 `value` 不覆盖草稿，组合结束后收到的新帧会应用显式 `value`。同一 `value` 在新帧中重复下发时也会同步到输入框。

### 4.5 Switch

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `checked` | boolean | 否 | — | 当前开关状态 | 适配转发，新帧同步宿主维护的开关值，再传入 `Switch.checked` |
| `defaultChecked` | boolean | 否 | `false` | 初始开关状态；checked 优先 | 适配转发，初始化宿主维护的开关值，再传入 `Switch.checked` |
| `loading` | boolean | 否 | — | 加载状态 | AntD 原生 |
| `disabled` | boolean | 否 | — | 禁用组件 | 适配转发，与加载、视图连接状态合并后传入 `Switch.disabled` |
| `ariaLabel` | LocalizedText | 否 | — | 无障碍名称 | 适配转发，按界面语言选取文本，传入 `aria-label` |
| `size` | CompactSize | 否 | `"medium"` | 组件尺寸 | 适配转发，标准档原样传入 `size`，短写先按第 2.2 节转换 |
| `checkedChildren` | string | 否 | — | 开启状态文案 | AntD 原生 |
| `unCheckedChildren` | string | 否 | — | 关闭状态文案 | AntD 原生 |
| `preference` | PreferenceBinding | 否 | — | 宿主管理的客户端布尔偏好，与 checked / defaultChecked 互斥；读写成功后同步 checked，默认使用绑定的 default | WebUI 新增，宿主按包读写客户端偏好，用结果驱动 `Switch.checked` |

checked 优先于 defaultChecked。支持 ui.click、ui.change，初始化不派发；加载、禁用或断连时不能操作。仅支持 CompactSize。
客户端偏好仅用于界面显示；持久化失败保留旧值并显示本地化错误，不保存敏感配置。

### 4.6 Select

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `disabled` | boolean | 否 | — | 禁用组件 | 适配转发，与当前视图的连接状态合并后传入 `disabled` |
| `ariaLabel` | LocalizedText | 否 | — | 无障碍名称 | 适配转发，按界面语言选取文本，传入 `aria-label` |
| `size` | Size | 否 | `"medium"` | 组件尺寸 | 适配转发，标准档原样传入 `size`，短写先按第 2.2 节转换 |
| `variant` | InputVariant | 否 | `"outlined"` | 外观样式 | AntD 原生 |
| `status` | InputStatus | 否 | — | 组件状态 | AntD 原生 |
| `options` | SelectOption[] | 是 | — | 可选项 | 适配转发，保留选项值和禁用位，将 `label` 换成当前语言的文本后传给 `Select.options` |
| `value` | Selection | 否 | — | 当前选择，结构由 mode 决定 | 适配转发，宿主把新帧的选择同步到本地状态，再传入 `Select.value` |
| `defaultValue` | Selection | 否 | — | 初始选择，结构由 mode 决定 | 适配转发，宿主用它初始化或恢复本地选择，再传入 `Select.value` |
| `placeholder` | string | 否 | — | 未输入或未选择时的提示 | AntD 原生 |
| `allowClear` | boolean | 否 | — | 允许清空 | AntD 原生 |
| `mode` | `multiple` / `tags` | 否 | — | 省略为单选；multiple 多选，tags 允许新标签 | AntD 原生 |
| `maxCount` | integer（>= 1） | 否 | — | 多选或 tags 的最大选择数 | AntD 原生 |
| `maxTagCount` | integer（>= 0） / `responsive` | 否 | — | 显示标签数量或自适应标签数量 | AntD 原生 |
| `popupMatchSelectWidth` | boolean / number | 否 | `true`（AntD） | 默认下拉列表与选择框等宽。设为 `false` 时列表可按选项内容展开，同时关闭虚拟滚动。数值指定列表宽度（px），选择框宽度仍是下限。 | AntD 原生 |
| `showSearch` | boolean | 否 | — | 允许搜索 | 适配转发，开启时传入按 `label` 搜索及派发 `ui.search` 的配置，关闭时传 `false` |

options 的 value 非空、唯一且同类型；tags 仅接受字符串，允许创建非空新值。单选 value / defaultValue 为标量或 null，多选 / tags 必须为无重复数组，且不超过 maxCount。未提供 showSearch 时，准备阶段按是否声明 mode 决定。支持 ui.select、ui.change、ui.search、ui.clear，门禁见第 5 章。

Select 默认宽度为 180px，最大宽度为容器的 100%；宿主外观样式可覆盖这两个值。

保留组件树时，新帧中的显式 `value` 会同步到 Select。省略 `value` 时，保留仍符合新帧的选择和有效自定义标签，多选按 `maxCount` 保留靠前的值。原有选择全部失效或数据形态与模式不符时，回退到新帧的 `defaultValue`，未设置时清空。已经清空的同模式选择继续保持为空。应用新帧不派发选择事件。

### 4.7 TreeSelect

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `disabled` | boolean | 否 | — | 禁用组件 | 适配转发，与当前视图的连接状态合并后传入 `disabled` |
| `ariaLabel` | string | 否 | — | 无障碍名称 | 适配转发，将字符串改名传入 `aria-label` |
| `size` | Size | 否 | `"medium"` | 组件尺寸 | 适配转发，标准档原样传入 `size`，短写先按第 2.2 节转换 |
| `variant` | InputVariant | 否 | `"outlined"` | 外观样式 | AntD 原生 |
| `status` | InputStatus | 否 | — | 组件状态 | AntD 原生 |
| `treeData` | TreeOption[] | 是 | — | 树数据 | 适配转发，宿主递归用 `value` 补齐省略的 `key` 后传入 `TreeSelect.treeData` |
| `value` | TreeSelection | 否 | — | 当前选择，结构由有效多选模式决定 | 适配转发，宿主把新帧的选择同步到本地状态，再传入 `TreeSelect.value` |
| `defaultValue` | TreeSelection | 否 | — | 初始选择，结构由有效多选模式决定 | 适配转发，宿主用它初始化或重设本地选择，再传入 `TreeSelect.value` |
| `placeholder` | string | 否 | — | 未输入或未选择时的提示 | AntD 原生 |
| `allowClear` | boolean | 否 | — | 允许清空 | AntD 原生 |
| `multiple` | boolean | 否 | — | 允许多选 | 适配转发，按 `treeCheckable` 和 `multiple` 合成有效多选状态，传入 `TreeSelect.multiple` |
| `treeCheckable` | boolean | 否 | — | 使用复选框并启用多选 | AntD 原生 |
| `showCheckedStrategy` | `SHOW_CHILD` / `SHOW_PARENT` / `SHOW_ALL` | 否 | `"SHOW_CHILD"` | 勾选结果展示策略 | 适配转发，将协议枚举映射为 `TreeSelect.SHOW_CHILD / SHOW_PARENT / SHOW_ALL` |
| `showSearch` | boolean | 否 | — | 允许搜索 | 适配转发，显式布尔值同值传给 `TreeSelect.showSearch`，省略时由宿主按有效多选状态计算 |
| `treeDefaultExpandAll` | boolean | 否 | — | 初始展开全部节点 | AntD 原生 |
| `treeDefaultExpandedKeys` | string[] | 否 | — | 初始展开节点 key 列表 | AntD 原生 |
| `maxTagCount` | integer（>= 0） | 否 | — | 最多显示的标签数 | AntD 原生 |

value / 实际 key 在全树非空且唯一，省略 key 时使用 value。准备阶段按 treeCheckable 或 multiple 决定有效多选；treeCheckable=true 与 multiple=false 冲突。showSearch 缺省跟随有效多选。单选值为字符串或 null，多选值为无重复字符串数组；值须存在。treeDefaultExpandedKeys 唯一且存在，不能与 treeDefaultExpandAll=true 同时提供非空展开列表。最多 8 层 / 512 项。支持 ui.select、ui.change、ui.clear。

### 4.8 Slider

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `min` | number | 否 | `0` | 下界 | AntD 原生 |
| `max` | number | 否 | `100` | 上界 | AntD 原生 |
| `step` | number | 否 | `1` | 步长 | AntD 原生 |
| `value` | number | 否 | — | 当前数值 | 适配转发，宿主将协议值同步到本地数值状态，再传 `Slider.value` |
| `defaultValue` | number | 否 | — | 初始值；value 优先 | 适配转发，初始化本地数值，再传 `Slider.value` |
| `disabled` | boolean | 否 | — | 禁用组件 | 适配转发，与渲染实例的连接状态合并，再传 `Slider.disabled` |
| `ariaLabel` | string | 否 | — | 无障碍名称 | 适配转发，传 `Slider.ariaLabelForHandle` |
| `marks` | `Record<string, string>` | 否 | — | 数值位置到标签文案的映射 | AntD 原生 |
| `dots` | boolean | 否 | `false` | 只允许边界与 marks 候选 | AntD 原生，同值传 `Slider.dots`，WebUI 另校验初始值、当前值及事件的候选范围 |
| `included` | boolean | 否 | `true` | 显示已选区间 | AntD 原生 |
| `reverse` | boolean | 否 | `false` | 反向显示 | AntD 原生 |
| `orientation` | `horizontal` / `vertical` | 否 | `"horizontal"` | 方向 | AntD 原生，同值传入，垂直时宿主另设最小高度 |

要求 max > min、step > 0 且能整除区间（容差 1e-7）。marks 的 key 必须表示区间内的有限数值，数值意义不能重复。dots=true 时只能取 min / max / marks，否则按步长。未提供 defaultValue 时，准备阶段选择最接近 0 的合法候选，同距选较小值。value / defaultValue / ui.change 均检查合法候选。

### 4.9 Tabs

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `items` | TabItem[] | 是 | — | 页签及其内容子树 | 适配转发，标签与内容子树渲染成 React 节点，单项禁用状态结合实例连接状态后传 `Tabs.items` |
| `activeKey` | string | 否 | — | 当前激活页签 key | AntD 原生，提供时直接控制 `Tabs.activeKey` |
| `defaultActiveKey` | string | 否 | — | 初始激活页签 key | 适配转发，初始化宿主选中状态，再传 `Tabs.activeKey` |
| `type` | `line` / `card` | 否 | `"line"` | 页签样式 | AntD 原生 |
| `tabPlacement` | `top` / `end` / `start` / `bottom` | 否 | `"top"` | 页签栏位置 | AntD 原生 |
| `size` | Size | 否 | `"medium"` | 组件尺寸 | 适配转发，尺寸别名展开后传 `Tabs.size` |
| `centered` | boolean | 否 | `false` | 页签栏居中 | AntD 原生 |
| `destroyOnHidden` | boolean | 否 | `false` | 销毁隐藏页签内容 | AntD 原生 |
| `ariaLabel` | string | 否 | — | 无障碍名称 | 适配转发，改名传 `Tabs` 的 `aria-label` |

items.key 非空且唯一；activeKey / defaultActiveKey 必须存在且未禁用。提供 activeKey 时，用户点击派发 ui.change，选中项随服务端帧更新。未提供 activeKey 时，适配器保留仍可用的本地选中项；初始化未指定默认项或当前项被删除、禁用时，回退到首个可用项，无可用项时不激活。应用新帧和自动回退均不派发 ui.change。内容只放 items[].children，包含隐藏内容的整树一起校验和计数。

### 4.10 Empty

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `image` | string | 否 | — | default / simple 内置图或合法 URL | 适配转发，内置名称映射到 `Empty.PRESENTED_IMAGE_DEFAULT` 或 `Empty.PRESENTED_IMAGE_SIMPLE`，URL 原样传 `Empty.image` |
| `description` | string | 否 | — | 空态描述 | AntD 原生 |

image 只接受 default、simple 或合法 URL；不接受子节点或事件。省略文案与图片时采用适配器 / Ant Design 空态显示。

### 4.11 Image

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `src` | string | 是 | — | 资源地址，遵循 URL 规则 | 适配转发，宿主解析资源地址，受管资源加载后以对象 URL 传 `Image.src` |
| `alt` | string | 否 | — | 资源替代文本 | AntD 原生 |
| `width` | number / string | 否 | — | 宽度，取值规则见表后 | AntD 原生 |
| `height` | number / string | 否 | — | 高度，取值规则见表后 | AntD 原生 |
| `fallback` | string | 否 | — | 加载失败时的替代图片 URL | 适配转发，与主图相同的资源解析，结果传 `Image.fallback` |
| `preview` | boolean / ImagePreview | 否 | `true` | 启用预览，或指定原图地址 | 适配转发，布尔值原样传入，对象中的 `src` 经过资源解析再传 `Image.preview` |
| `fit` | contain / cover | 否 | — | Gateway 页面图片适配方式 | WebUI 新增，写入图片的 CSS `object-fit` |

src、fallback、preview.src 均检查 URL。width / height 可为 0..4096 的数值、auto、非负数字 px（<=4096）或百分比（<=100）；数字字符串允许小数，不接受任意 CSS 表达式。无子节点或业务事件，图片预览由本地组件处理。

### 4.12 Divider

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `children` | string | 否 | — | 字符串文案；不是节点级 children | AntD 原生，提供时原样作为 `Divider.children` |
| `orientation` | `horizontal` / `vertical` | 否 | `"horizontal"` | 方向 | AntD 原生 |
| `variant` | `solid` / `dashed` / `dotted` | 否 | `"solid"` | 外观样式 | AntD 原生 |
| `titlePlacement` | `start` / `center` / `end` | 否 | `"center"` | 标题沿分隔线的位置 | 适配转发，水平时传 `Divider.titlePlacement`，垂直时省略 |
| `plain` | boolean | 否 | `false` | 普通文字标题样式 | AntD 原生 |
| `size` | Size | 否 | — | 组件尺寸 | 适配转发，展开尺寸别名，水平时传 `Divider.size`，垂直时省略 |

允许 Text 子节点，或 props.children 字符串标题，二者互斥。orientation=vertical 时不能提供非空字符串标题或任何标题节点。size 未补目录默认值。无事件。

### 4.13 Card

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `title` | string | 否 | — | 标题 | AntD 原生 |
| `extra` | string | 否 | — | 卡片右上角字符串文案 | AntD 原生 |
| `cover` | string | 否 | — | 封面图片 URL | 适配转发，URL 转成 `<img>` 节点作为 `Card.cover` |
| `hoverable` | boolean | 否 | `false` | 悬浮反馈 | AntD 原生 |
| `size` | CompactSize | 否 | `"medium"` | 组件尺寸 | 适配转发，展开 `sm`、`md` 后传 `Card.size` |
| `variant` | `outlined` / `borderless` | 否 | `"outlined"` | 外观样式 | AntD 原生 |

cover 必须为合法 URL。允许普通子节点，无业务事件；extra 只接受字符串，不接受任意 ReactNode。仅支持 CompactSize。

### 4.14 Tag

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `children` | string | 否 | — | 字符串文案；不是节点级 children | AntD 原生 |
| `color` | `default` / `success` / `processing` / `warning` / `error` | 否 | — | 语义颜色 | AntD 原生 |
| `variant` | `filled` / `solid` / `outlined` | 否 | `"filled"` | 外观样式 | AntD 原生 |
| `disabled` | boolean | 否 | `false` | 禁用组件 | AntD 原生 |
| `href` | string | 否 | — | 链接地址，遵循 URL 规则 | AntD 原生 |
| `target` | `_self` / `_blank` | 否 | `"_self"` | 链接打开位置 | 适配转发，有 `href` 时传 `Tag.target`，`_blank` 同时设置链接安全属性 `rel` |

文案仍使用 props.children，不能改为 value。href 遵循 URL 规则；缺少 href 时 target 不映射为链接。不接受节点级子节点或业务事件。

### 4.15 Panel

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `title` | string（<= 200 UTF-8 字节） | 是 | — | 宿主页签名称，去空白后必须非空 | WebUI 新增，工作台读取并显示为面板页签名称 |
| `icon` | IconName | 否 | — | 宿主页签图标；省略时使用宿主默认插件图标，未知名称按非法属性拒绝 | WebUI 新增，工作台按白名单名称显示面板页签图标 |

只允许作为具备专用根许可的树根，必须有非空节点 children；不能嵌套 Panel / Iframe。title 用于宿主页签名称，icon 只影响宿主渲染的页签图标，不改写节点内容。无事件。

### 4.16 FileTree

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `treeData` | FileTreeNode[] | 是 | — | 树数据 | 适配转发，文件记录转成带标题、图标和叶节点标记的 `Tree.treeData` |
| `selectedKey` | string / null | 否 | — | 选中文件 key；null 表示无选择 | 适配转发，选中文件 key 或 null 转成 `Tree.selectedKeys` 数组 |
| `expandedKeys` | string[]（最多 100 项） | 否 | — | 已展开的目录 key 列表 | 适配转发，保留当前树中的目录 key，再传 `Tree.expandedKeys` |
| `disabled` | boolean | 否 | — | 禁用组件 | 适配转发，结合实例连接、内容活跃和请求状态传 `Tree.disabled` |
| `ariaLabel` | string | 否 | — | 无障碍名称 | WebUI 新增，设置外层文件树区域的 `aria-label` |
| `emptyText` | string | 否 | — | 空内容提示 | WebUI 新增，目录为空时由宿主显示 |
| `message` | string | 否 | — | 状态补充说明 | WebUI 新增，由宿主显示状态说明，错误、读取失败或截断提示优先 |
| `status` | `ready` / `unavailable` / `unsupported` / `error` | 否 | — | 组件状态 | WebUI 新增，控制显示树、不可用提示或错误提示 |
| `truncated` | boolean | 否 | — | 整体目录结果被截断 | WebUI 新增，由宿主显示截断提示 |
| `readFailed` | boolean | 否 | — | 目录读取失败标记 | WebUI 新增，由宿主显示读取失败提示 |

treeData 遵循第 3 章的路径、父子目录与预算约束。selectedKey 只能指向 file 或为 null，expandedKeys 必须唯一且全部指向 directory。status 省略按 ready 处理；未提供受控展开 / 选择值时由适配器保留本地交互状态。支持 ui.select、ui.change，disabled 或非 ready 时禁止操作。

### 4.17 FilePreview

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `file` | PreviewFile / null | 是 | — | 文件信息；null 表示当前无文件 | WebUI 新增，宿主按文件类型选择文本、图片或 PDF 预览 |
| `emptyText` | string | 否 | — | 空内容提示 | WebUI 新增，无文件时由宿主显示 |
| `status` | `ready` / `missing` / `unsupported` / `too_large` / `forbidden` / `unavailable` / `error` | 否 | — | 组件状态 | WebUI 新增，决定显示预览内容或相应的状态提示 |

file=null 表示无文件；非空对象至少提供 content 或 downloadUrl，name 去空白后非空，path 遵循相对路径规则。文本、图片、PDF 通过受管资源预览，HTML 只作文本显示。内部 PDF iframe 不等于通用 Iframe。无子节点或业务事件。

### 4.18 Iframe

在允许 Iframe 作为根节点的槽位（例如 AgentServer 插件的 `conversation.panel.right`）里，用 `src` 加载网页或插件资源，或用 `srcDoc` 预览内联 HTML。两者必填其一，同时提供 `title`。Iframe 无子节点或业务事件。

#### 默认支持

- 两种输入都默认开放脚本、表单提交、弹窗、模态对话框和下载。弹窗继承沙盒，浏览器仍会应用各项功能本身的使用条件。
- 在启用宿主文档隔离的内置 Personal Web 中，`src` 指向与工作台不同来源的 HTTP(S) 网页时，宿主添加 `allow-same-origin`，让网页保留自己的来源，可使用自己的 `localStorage` 和 `IndexedDB`。来源由浏览器按协议、主机和端口判断。由 WorkSwarm 启动、由插件启动或已部署的网页遵循同一规则。
- `srcDoc`、宿主同源的 URL 和未启用宿主文档隔离的入口使用基本沙盒，文档在不透明来源中运行。加载到带有更严格沙盒响应头的宿主文件或插件资源时，浏览器继续执行该响应的隔离规则。

#### 通过 `permissions` 申请

`src` 可以按实例声明浏览器支持的能力名，例如 `fullscreen`（全屏）、`camera`（摄像头）、`microphone`（麦克风）、`clipboard-write`（剪贴板写入）和 `autoplay`（自动播放）。每项只填一个名称。宿主校验名称格式，按首次出现的顺序去重，再生成 iframe 的 `allow` 属性。省略字段或传空列表时，浏览器使用默认策略。浏览器忽略无法识别的名称。 [Permissions Policy](https://www.w3.org/TR/permissions-policy/)

声明只开放申请资格。网页照常调用自己的浏览器 API。摄像头和麦克风还要求页面保留可用的来源、处于安全上下文，并获得浏览器或桌面宿主的设备权限。全屏等能力也受浏览器的用户操作要求和上层策略约束。

当 WorkSwarm 的 Electron 主窗口通过内置 Personal Web 服务加载工作台时，保留自身来源的跨源 V2 iframe 可以申请摄像头或麦克风。宿主核对 iframe 已声明所需设备，再在授权弹窗中显示请求来源和所需设备。缺少对应声明时直接拒绝。如果有多个 iframe 加载同一地址，Electron 无法区分由哪一个发起请求，候选实例都须声明此次请求的设备。选择「允许本次」只批准当前请求。选择「拒绝」或关闭对话框会拒绝请求，设备使用仍受浏览器策略和操作系统授权约束。

FrontendOnly 模式通过 `file://` 加载本地前端，V2 iframe 使用基础沙盒并以不透明来源运行。此模式下，即使 `permissions` 声明了 `camera` 或 `microphone`，设备请求也会被拒绝，Electron 不会显示授权弹窗。

#### 组件边界

- 宿主忽略 `srcDoc` 上的 `permissions`，内联 HTML 照常预览。基本沙盒中的文档无法使用 `localStorage`、`IndexedDB` 等依赖正常来源的存储，也无法通过声明权限启用摄像头或麦克风。
- iframe 的原始 `sandbox` 和 `allow` 属性由宿主生成。插件不能通过 `permissions` 修改沙盒、访问工作台 DOM 或存储、导航工作台顶层页面，或让弹窗脱离沙盒。内置 Personal Web 通过 HTTP 响应头阻止嵌入工作台和登录回调，宿主文件的来源隔离也覆盖重定向及嵌套加载。
- 被嵌入网页可以用响应头禁止自身被嵌入。它的限制与浏览器、用户和操作系统的权限决定都会继续生效。

#### JSON 示例

用 `src` 加载会议网页并申请摄像头、麦克风和全屏。把示例 URL 换成实际允许嵌入的网页地址。

```json
{
  "component": "Iframe",
  "props": {
    "title": "会议室",
    "src": "https://meeting.example.com/room/demo",
    "permissions": ["camera", "microphone", "fullscreen"]
  }
}
```

用 `srcDoc` 预览插件生成的 HTML。

```json
{
  "component": "Iframe",
  "props": {
    "title": "处理结果",
    "srcDoc": "<!doctype html><html lang='zh-CN'><body><p>处理完成。</p></body></html>"
  }
}
```

#### 属性与渲染

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `src` | LocalizedText | 与 srcDoc 二选一 | — | 网页或插件资源地址；每种语言分别遵循本组件的严格 URL 规则 | WebUI 新增，宿主按语言选择并解析资源地址，交给 HTML `iframe.src` |
| `srcDoc` | LocalizedText | 与 src 二选一 | — | 插件生成的完整 HTML 文档，每种语言最长 16 KiB，去空白后非空 | WebUI 新增，宿主按语言选择 HTML，交给 `iframe.srcDoc` |
| `title` | LocalizedText（每种语言 <= 200 UTF-8 字节） | 是 | — | 页面名称 / 右侧页签名称，各语言去空白后必须非空 | WebUI 新增，本地化后用于嵌入文档的标题和工作台页签 |
| `minWidth` | number（>= 0，<= 4096） | 否 | `0` | iframe 文档的最小宽度，单位 px；容器不足此宽度时由宿主外层提供横向滚动 | WebUI 新增，宿主设置 HTML iframe 的 CSS `min-width` |
| `icon` | IconName | 否 | — | 右侧页签图标；省略时使用宿主默认插件图标，未知名称按非法属性拒绝 | WebUI 新增，工作台按白名单名称显示页签图标 |
| `permissions` | string[] | 否 | — | `src` 页面申请的浏览器能力。每项为单个非空名称，只含 ASCII 字母、数字、`-`、`_`、`.`。`srcDoc` 忽略该字段 | WebUI 新增，URL 模式下宿主去重并生成 HTML iframe 的 `allow` |

URL 额外拒绝控制字符、反斜杠、三斜杠开头、凭据、无效 authority 与端口。宿主基本沙盒为 `allow-scripts allow-forms allow-popups allow-modals allow-downloads`。

iframe 宽度取容器可用宽度与 `minWidth` 中较大者。URL 和内联文档采用相同规则，不提供适应 / 桌面宽度切换。容器尺寸变化只调整布局。Iframe 仅在 active 且 connected 时创建，隐藏和断连时卸载。地址、文档和标题独立按宿主语言选择，语言映射必须完整。切换文档或有效 `allow` 时重建 iframe，插件发送 replace 遵循整树重建契约。仅片段（`#` 之后）变化的 `src` 视为同一文档：宿主保留现有 iframe 浏览上下文并交由浏览器执行同文档导航，插件页面可监听 `hashchange` 原地更新内容，不重建文档；正常加载的文档不清空加载状态，错误态下重新进入加载态以重试新地址。

`icon` 只设置宿主渲染的页签图标。

The built-in Personal Web server isolates host documents. On that entry point, the host adds `allow-same-origin` when `src` resolves to an HTTP(S) URL with an origin different from the host's. Applications can use storage for their own origin regardless of how they are launched or deployed. Same-origin URLs, inline documents, and deployments without host document isolation use the base sandbox. Host document response policies apply across redirects and nested frames.

URL-backed documents may request browser features using `permissions`. Each entry is a nonempty feature name containing only ASCII letters, digits, `-`, `_`, or `.`. The host emits each distinct name once in the iframe's `allow` attribute, preserving first occurrence order. If the list is omitted or empty, the host omits `allow` and the browser applies its default policy. The host ignores `permissions` on inline documents and applies the base sandbox. The browser ignores unrecognized features. Origin, inherited policies, and user consent still apply.

When the WorkSwarm Electron main window loads the workbench from the built-in Personal Web server, a cross-origin V2 iframe that retains its own origin can request access to the camera or microphone. The host checks that the iframe declared the requested devices before showing the requesting origin and devices in the permission dialog. Missing declarations cause immediate denial. When several iframes load the same address, Electron cannot distinguish the requester, so every candidate must declare the requested devices. “Allow once” approves the current request. Denying or closing the dialog rejects it. Browser policy and operating system permissions still apply.

FrontendOnly mode loads the local frontend through `file://`. V2 iframes use the base sandbox and run with opaque origins. Camera and microphone requests are denied without an Electron permission dialog, even when `permissions` includes `camera` or `microphone`.

以 `/extension-assets/` 开头的插件资源地址由宿主按配置的 Gateway API 基址解析；保留基址的路径前缀。没有显式 API 基址时保持同源相对地址。Electron FrontendOnly 的 file:// 页面使用桌面注入的 HTTP(S) API 基址；普通宿主相对网页和外部绝对地址保持原语义。iframe、来源展示和打开外链使用同一解析后的地址。

插件文件 URL 的部署基址由宿主统一解析，前端不按文件所在后端进程查浏览器能力清单。HTML 继续通过原生 iframe URL 加载，保留相对 CSS 引用。

宿主工具栏提供手动刷新和 URL 模式下的外链按钮，加载超过 15 秒时提示慢加载。工具栏只读展示来源。URL 文档显示初始加载的实际地址（插件资源为解析后的 Gateway 地址），展示时省略 `#` 及其后的片段；打开外链使用完整地址。内联文档显示随宿主语言切换的“插件页面 / Plugin page”。来源文字可选择复制，超出可用宽度时单行省略，悬停显示完整值。iframe 内部跳转不会更新工具栏的来源。


### 4.19 Avatar

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `src` | string | 否 | — | 头像 URL；不接受旧字段 url | 适配转发，宿主解析资源地址，受管资源加载后以对象 URL 传 `Avatar.src` |
| `children` | string | 否 | — | 原样显示的头像文本；不是节点级 children | AntD 原生 |
| `alt` | string | 否 | — | 资源替代文本 | AntD 原生 |
| `gap` | number（>= 0，<= 4096） | 否 | — | AntD 文本缩放时的左右间距，单位 px | AntD 原生 |
| `style` | object | 否 | — | 只接受 backgroundColor、color、fontSize | 适配转发，合并插件允许的样式与宿主外观，再传 `Avatar.style` |
| `style.backgroundColor` / `style.color` | string | 否 | — | 3 / 4 / 6 / 8 位十六进制 CSS 颜色 | AntD 原生，同名 CSS 值进入 `Avatar.style`，同键宿主外观优先 |
| `style.fontSize` | number（>= 1，<= 4096） | 否 | — | 数值像素字号 | AntD 原生，数值原样进入 `Avatar.style.fontSize`，同键宿主外观优先 |
| `size` | `small` / `medium` / `large` / `sm` / `md` / `lg` / `default` / number（>= 1，<= 4096） | 否 | `"medium"` | 标准尺寸、default 别名或像素数值 | 适配转发，尺寸别名展开后，`medium` 转成 `Avatar.size` 的 `default`，像素值原样传入 |
| `shape` | `circle` / `square` | 否 | `"circle"` | 形状 | AntD 原生 |

src 显式提供时须为非空合法 URL；允许仅有文本或空头像。图片优先，图片失败后的 children 显示、文本缩放和 gap 使用 AntD 原生行为。
alt 只描述图片，不作为显示文本；宿主不从账号名推导首字素、配色或字号，相关展示由插件声明。
style 不接受其他键，宿主 appearance.style 最后覆盖组件样式。size 的 default 别名映射为 medium，
数值只要求有限且在 1..4096，不额外要求整数。无节点级 children 或事件。

### 4.20 Dropdown

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `items` | (DropdownItem / DropdownDivider)[] | 是 | — | 菜单项；分隔项仅在 Gateway 支持 | 适配转发，转成 `Dropdown.menu.items`，普通项的文案或子树包装成 React 标签，分隔项原样保留 |
| `trigger` | `click` / `hover` | 否 | `"click"` | 展开触发方式 | 适配转发，单个值转成 `Dropdown.trigger` 数组 |
| `placement` | bottomLeft / bottomRight / topLeft / topRight；Gateway 另支持 top / bottom / left / leftTop / leftBottom / right / rightTop / rightBottom | 否 | `"topLeft"` | 菜单弹出位置 | AntD 原生 |
| `disabled` | boolean | 否 | `false` | 禁用组件 | 适配转发，与实例连接状态合并后传 `Dropdown.disabled`，并控制触发区及展开状态 |
| `ariaLabel` | string | 否 | — | 图标触发区必需的无障碍名称 | WebUI 新增，作为触发元素的 `aria-label`，图标按钮也用作文案提示 |
| `icon` | IconName | 否 | — | 作为触发区的白名单图标，与非空节点 children 二选一 | WebUI 新增，WebUI 按白名单生成图标按钮，作为下拉菜单的触发元素 |
| `align` | DropdownAlign | 否 | — | Gateway 菜单锚点与偏移 | AntD 原生 |
| `autoFocus` | boolean | 否 | — | Gateway 菜单自动聚焦；显示回退 false | AntD 原生 |
| `destroyOnHidden` | boolean | 否 | — | Gateway 菜单隐藏时销毁 | AntD 原生 |
| `styles` | {root?: {width?: number}} | 否 | — | Gateway 菜单宽度，0..4096px；不接受其他样式字段 | AntD 原生 |

items 必须非空，key 非空且唯一，label 去空白后非空。非空节点 children 与 icon 必须且只能提供一种；icon 模式要求非空 ariaLabel。支持 ui.select，仅允许选择有效未禁用项；菜单开关为本地状态。
Gateway 仅支持展示型触发子树，不接受 icon。展示子树和菜单 label 节点数组只允许 Box、Text、Avatar、Image、Tag，
不接受事件或交互组件，Image 必须显式 preview=false。节点数组按普通树计入深度和节点预算；分隔项不可选择。

### 4.21 Icon

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `name` | IconName | 是 | — | 白名单图标名 | WebUI 新增，从宿主白名单选择 Lucide 图标组件 |
| `size` | Size | 否 | — | 组件尺寸 | WebUI 新增，按宿主主题字号计算像素值，传给 Lucide 图标 |
| `aria-label` | string | 否 | — | 提供时去空白后必须非空；省略时作为装饰图标 | WebUI 新增，宿主用标签设置 SVG 的无障碍名称与角色，省略时标为装饰图标 |

名称使用共享白名单。size 省略时显示回退 medium；提供 aria-label 时以其去空白后的值作为 img 名称，省略时 aria-hidden。无子节点或事件，不接受任意 SVG、CSS 类或样式。

### 4.22 Form（Gateway / WebUI 本地页面）

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `name` | string，最多 200 UTF-8 字节 | 是 | — | 去空白后非空，同一实例内唯一 | 适配转发，宿主用原名关联按钮，传给 AntD `Form.name` 时加上实例标识 |
| `layout` | vertical / horizontal / inline | 否 | — | 显示回退 vertical | AntD 原生 |
| `disabled` | boolean | 否 | — | 禁用表单输入和关联的提交按钮 | 适配转发，宿主合并连接状态和内容是否处于活动状态，传给 `Form.disabled`，并据此决定关联按钮能否提交 |
| `ariaLabel` | string | 否 | — | 无障碍名称 | 适配转发，作为 `Form` 根元素的 `aria-label` |
| `requiredMark` | boolean | 否 | — | false 隐藏必填星号，不改变必填校验 | AntD 原生 |
| `submitOnEnter` | boolean | 否 | false | 当前树须恰有一个引用此 Form 的 Button，绑定 ui.click 且无 href。输入框回车触发同一按钮并执行相同字段校验；输入法选词期间继续编辑 | WebUI 新增，宿主生成 HTML 表单 ID，把关联按钮绑定为该表单的提交按钮 |

仅允许非空 Form.Item 子节点，不允许嵌套 Form。可绑定 `ui.change`：任一字段变化后，宿主向该动作发送当前全部字段值 `{ values }`（字段名为键、字符串为值）；这是页内插件获知表单输入的唯一通道。
隐藏页签和暂时停用保留字段值；各域表单在断连、replace、clear、实例释放或内容实际销毁时重新初始化。
默认在失焦及 Button.form 确认时按 Form.Item.rules 本地校验；校验不通过时展示 AntD 错误且不派发 `ui.click`，通过后字段值随 `ui.click.data` 派发。

### 4.23 Form.Item（Gateway / WebUI 本地页面）

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `name` | string，最多 200 UTF-8 字节 | 是 | — | 去空白后非空，同一 Form 内唯一；按字面解释，不接受 __proto__ / constructor / prototype | 适配转发，字符串包装为单段字段路径 `[name]`，传给 `Form.Item.name` |
| `label` | string | 否 | — | 字段标签 | AntD 原生 |
| `rules` | FormRule[] | 否 | — | 字符串校验规则，不接受函数和自定义 validator |

必须位于 Form 内且恰有一个 Input 子节点，Input 不得声明上行事件。初始值取 Input.value、Input.defaultValue 或空字符串。规则未提供 `message` 时显示 AntD 按界面语言的默认文案；`pattern` 的默认文案会原样显示正则，声明 `pattern` 时应同时声明 `message`。

#### WebUI 本地表单的编排边界

宿主只提供 AntD Form 能力，编排写在插件里。插件用 `Form.Item.rules` 声明规则、用 `Form` 的 `ui.change` 取得输入、用 `Button.form` 的 `ui.click` 取得通过本地校验的字段值。需要与服务交互的校验（例如账号或密码被服务端拒绝）由插件在 `ui.click` Handler 中完成，并用 Form 之外的一行 Text 展示结果。宿主不提供字段级错误回填、校验回调、`validateTrigger` 透传或提交状态跟踪；重复点击、过期结果与重试由插件处理。

replace 会从新帧的值重新初始化表单，包括同名表单和未改变初值的字段。允许保留的外层视图在新帧上重新绑定按钮。一次输入法组合中的键入和选词按当前控件处理，当前帧内的宿主重渲染不会重建表单。

### 4.24 MediaSurface（Gateway、WebUI）

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `kind` | `image` / `video` / `html` | 是 | — | 内容类型 | WebUI 新增，宿主据此选择图片、视频或沙箱页面 |
| `src` | string | 是 | — | 内容地址，遵循表后的素材地址规则 | WebUI 新增，宿主把素材地址交给 `img`、`video` 或沙箱 `iframe`，HTML 分支会附上实例通信令牌 |
| `title` | string（<= 200 UTF-8 字节） | 是 | — | 内容名称，去空白后必须非空；用作 iframe 标题 | WebUI 新增，HTML 分支写入 `iframe.title` |
| `poster` | string | 否 | — | 封面与回退图片，遵循素材地址规则 | WebUI 新增，宿主用作视频 `poster` 或独立的封面图片 |
| `fit` | `cover` / `contain` | 否 | `"cover"` | 图片、视频与封面的适配方式 | WebUI 新增，宿主设置媒体和封面的 CSS `object-fit` |
| `position` | `center` / `top` / `bottom` / `left` / `right` | 否 | `"center"` | 图片、视频与封面的对齐位置 | WebUI 新增，宿主设置媒体和封面的 CSS `object-position` |
| `loop` | boolean | 否 | `true` | 视频循环播放 | WebUI 新增，宿主结合当前槽位的循环播放策略设置 `video.loop` |
| `muted` | boolean | 否 | `true` | 视频静音；宿主可强制静音 | WebUI 新增，宿主结合静音策略设置 `video.muted` |
| `dim` | number（0..0.9） | 否 | `0` | 暗化遮罩的不透明度 | WebUI 新增，宿主用此值设置暗色遮罩的不透明度 |
| `blur` | number（0..40） | 否 | `0` | 模糊半径（px） | WebUI 新增，宿主在媒体上方绘制 CSS 背景模糊层 |
| `opacity` | number（0.1..1） | 否 | `1` | 整体不透明度 | WebUI 新增，宿主设置媒体容器的 CSS `opacity` |

素材地址规则：只接受以 `/extension-assets/` 开头的站内路径，通常由 `ops.ui.asset_url` 生成。
前缀后至少有包 ID、代次与文件三段；每段非空，解码后不得为 `.` / `..`，不得包含 `/`、反斜杠或控制字符。
路径只允许 RFC 3986 路径字符，`%` 后必须是两位十六进制且解码结果为合法 UTF-8；可带查询串与片段；
整串只允许除空格与反斜杠外的可打印 ASCII 字符。

只允许作为 `application.background`、`application.splash` 的树根，无子节点或事件。HTML 内容固定在 sandbox="allow-scripts" 的 iframe 中运行，
不含 allow-same-origin，插件不可覆盖。fit、position 不作用于 HTML 内容。
输入、焦点、静音、就绪超时、减少动态和与页面的消息协议是宿主行为，不是 props，见
[Gateway 媒体容器规约 S_07](../../../gateway/extensions_v2/docs/specs/S_07_media-surface.md)。

### 4.25 FileImport（Gateway）

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `label` | LocalizedText | 是 | — | 按钮文字与无障碍名称；字符串或 zh/en 每项去空白后非空、1..200 UTF-8 字节，按客户端语言显示 | 适配转发，按当前语言取文案，作为 AntD `Button.children` |
| `accept` | string[]（1..16 项） | 否 | — | 允许的文件后缀，每项形如 `.zip`：`.` 后 1..16 个字母、数字、`.`、`_`、`-`，首字符为字母或数字；不得重复（忽略大小写） | WebUI 新增，宿主把后缀列表用逗号连接后写入原生文件输入框的 `accept` |
| `multiple` | boolean | 否 | `false` | 一次选择多个文件 | WebUI 新增，宿主用它控制原生文件输入框的 `multiple`，选目录时也启用多文件选择 |
| `directory` | boolean | 否 | `false` | 选择一个目录并导入其中全部文件；为 true 时不得同时设置 `accept` 或 `multiple` | WebUI 新增，宿主给原生文件输入框开启目录选择 |
| `disabled` | boolean | 否 | `false` | 禁止选择 | 适配转发，插件禁用、断连、上传服务不可用或正在上传时，宿主设置 AntD `Button.disabled` |

无子节点。用户点击后由宿主打开系统文件选择，把选中内容经导入凭据写入包数据目录，再派发 `ui.change`。
文件清单的校验、传输、大小上限与插件收到的数据见
[Gateway 应用级设置页规约 S_10](../../../gateway/extensions_v2/docs/specs/S_10_application-settings.md) 第 6 节；
上传进度与错误提示是宿主行为，不是 props。

### 4.26 ApplicationSurface（Gateway 应用形态与页内包）

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `title` | LocalizedText | 是 | — | 形态入口及窗口无障碍名称；每种语言去空白非空、最多 200 UTF-8 字节 | WebUI 新增，宿主按当前语言取标题，供形态入口和容器使用 |
| `src` | string | 是 | — | 当前包、当前激活代次的受管 HTML 素材地址；只允许本包发布的页面，包括服务端发布的 `/extension-assets/` 路径和随页内包发布的页面 | WebUI 新增，宿主解析包内资源地址，在形态容器的沙箱中加载该页面 |
| `mode` | `desktop` / `overlay` | 否 | `desktop` | desktop 使用透明原生窗口；overlay 使用应用内悬浮容器，浏览器与桌面客户端均可使用 | WebUI 新增，宿主选择透明桌面窗口或应用内悬浮容器 |
| `autoStart` | boolean | 否 | `false` | 实例挂载后按 mode 直接显示，不进入形态切换菜单；desktop 仍要求桌面客户端 | WebUI 新增，宿主管理形态挂载后自动打开或注册到切换菜单的行为 |
| `width` | integer，160..960 | 否 | 360 | 初始承载容器宽度，CSS px | WebUI 新增，宿主创建形态容器时使用的初始宽度 |
| `height` | integer，120..960 | 否 | 440 | 初始承载容器高度，CSS px | WebUI 新增，宿主创建形态容器时使用的初始高度 |
| `config` | JSON 对象 | 否 | `{}` | 插件自有展示配置；只接受有限、可序列化 JSON，最多 16 KiB | WebUI 新增，宿主把配置交给形态页面，由插件解释其中的字段 |

只能作为 `application.presentation` 的树根，Gateway 应用形态与页内包均可使用；不接受 children 或上行 events。
页面运行在不具备同源身份的脚本沙箱中，布局、素材映射、动画及展示状态由插件负责。
宿主提供会话数据和限定动作，协议见独立 agent-gateway 仓库的 [S_11](https://gitcode.com/openJiuwen/agent-gateway/blob/develop/agent_gateway/extensions_v2/docs/specs/S_11_application-presentation.md)。

desktop 在页面 ready 后收起主工作台；overlay 保留工作台，覆盖应用内容区，不受会话和设置页滚动容器限制。一个连接同时只激活一个形态。
mode 或 src 更新结束当前形态，autoStart=true 时按新声明显示；config 更新保留页面。autoStart=true 随挂载显示，停用、卸载或断线时关闭，应用重载后重新显示。
手动关闭后普通更新不再次打开；可从插件设置、显式启动入口、重新启用插件或重载应用恢复。自动启动不替换已有活动形态，容量占用时提示用户关闭后重新启用。

插件通过受控 Switch.checked / ui.change 管理显示状态，在后端用 ops.ui.render 发布 autoStart=true 的形态或 CLEAR。DELIVERED 只表示渲染帧已下发，打开失败通过 ui.closed 通知插件；visible_when 仅控制挂载条件。
容器关闭时，宿主通过 webui.dispatch 上报 ui.closed，携带 reason、revision 和 presentation_id。Gateway 校验连接、包、实例、版本和容器序号后通知插件；插件更新显示状态、设置页并决定是否 CLEAR 候选声明。

desktop 页面可通过形态协议申请通用窗口过渡。宿主仅提供当前工作台画面、局部坐标及窗口交接，
插件决定过渡的绘制与时长；画面仅在当前窗口代次内使用，不进入 Gateway、存储或会话状态。
该能力不增加组件 props，消息、生命周期与限制统一由上述形态协议定义。
该组件不在 AgentServer 提供；既有 Iframe、MediaSurface 的接口不变。

### 4.27 Modal（WebUI 页内插件）

浏览器插件声明弹框的标题、可见状态和内容。WebUI 渲染已注册的子组件，客户按钮沿用既有动作和表单契约。

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `open` | boolean | 是 | — | 插件发布新树控制打开或关闭 | AntD 原生 |
| `title` | LocalizedText | 是 | — | 每种语言均须有非空标题，用作弹框的无障碍名称 | 适配转发，按当前语言取文案后传给 `Modal.title` |
| `closable` | boolean | 否 | — | 默认允许显示关闭按钮 | 适配转发，连接可用、已绑定 `ui.cancel` 且允许关闭时，宿主传入含本地化 `aria-label` 的 `Modal.closable` 配置，否则传 `false` |
| `keyboard` | boolean | 否 | — | 默认允许用 Esc 请求关闭 | 适配转发，宿主结合连接状态和 `ui.cancel` 绑定设置 `Modal.keyboard` |

关闭图标和 Esc 触发当前 Modal 绑定的 `ui.cancel`。浏览器按当前视图所属的包和声明的动作 ID 调用本地 Handler。遮罩点击不关闭；默认底部按钮不渲染。插件可让子 Button 的 ui.click 指向同一取消动作，也可用 Button.form 提交框内表单。Modal 关闭时销毁框内控件，下次打开从插件声明的值初始化。Tab 切换沿用 Ant Design Modal 的默认行为。关闭后，Ant Design 将焦点还给仍挂载的原触发控件。入口可以保留窗口和弹框外壳。每次发布 replace 帧都会重新初始化内部表单并绑定当前帧的操作。

### 4.28 Checkbox（WebUI 页内插件）

| 属性 | 类型 | 必填 | 默认值 | 含义 | 来源与实现 |
| --- | --- | --- | --- | --- | --- |
| `label` | LocalizedText | 是 | — | 复选框文案 | 适配转发，按当前语言取文案，作为 AntD `Checkbox.children` |
| `checked` | boolean | 否 | — | 插件控制选中状态，省略时未选中 | AntD 原生 |
| `disabled` | boolean | 否 | — | 插件可禁用复选框，省略时按连接状态决定 | 适配转发，插件禁用或连接不可用时，宿主设置 `Checkbox.disabled` |

宿主渲染 Ant Design Checkbox，键盘和辅助技术沿用原生复选框语义。改变状态时向当前节点已绑定的 `ui.change` 发送 `{checked: boolean}`。视图发布新树后采用其声明的选中值。

### 4.29 WebUI 页内视图的样式和字体

WebUI 域的 view / entry 在注册对象上声明 `styleSheet` 字符串（最多 65536 个字符），可同时声明最多 16 个 `fonts: [{family, src, weight}]`。每个字体的 src 必须是本包本次发行清单内的 WOFF2 路径，weight 为 1 至 1000 的整数，同一 family 允许多个不同字重。宿主在首次渲染前加载声明的字体；更换视图或卸载时释放该次挂载的样式表和字体。CSS 用 `font-family:var(--webui-font-harmony)` 引用名为 harmony 的字体。

在该视图的 JSON 树中，Box、Text、Image、Icon、Form、Form.Item、Input、Button、Checkbox 和 Modal 可在与 component 同级的位置声明 `part`。part 与字体 family 均使用 `[a-z][a-z0-9-]{0,63}`。例如 `{"component":"Button","part":"submit","props":{"value":"确认"}}` 可用 `.webui-part-submit` 设置外观。宿主解析普通选择器及 `@media`、`@supports` 内的规则，将每个选择器的目标元素限制在该次挂载根或后代，并排除嵌套的独立视图。Modal portal 共用挂载标识。支持 Chromium 107。Modal 的 part 位于 portal 根，样式用 `:scope.webui-part-dialog .ant-modal-container` 一类的选择器。每次挂载拥有独立字体名。远程树沿用原协议，节点含 part 或 styleSheet 均过不了校验。

## 5. 事件、状态与错误

**P-05：事件名放在节点的 events，不是 props。** 只有下表列出的组件事件可以绑定；其余组件不得声明事件。
对象 data 的字段按下表完整校验，不接受额外字段。

**P-06：宿主组件只做 AntD 透传和事件路由，编排写在插件。** 宿主不为某个插件在组件上增加专用回调、字段级结果回填或提交状态；
插件通过组件事件（例如 `Form` 的 `ui.change`、`Button.form` 的 `ui.click`）取得输入，自行完成服务交互、错误展示与重试。
新增组件能力前先确认 AntD 已有属性或事件是否已覆盖，保持克制。

| 组件 | 事件 | data 全部字段 | 门禁 |
| --- | --- | --- | --- |
| Modal | ui.cancel | {} | open 为 true，已绑定动作，closable 或 keyboard 启用。只分发给该节点绑定的视图和动作 |
| Form | ui.change | values: {字段名: string}（必填） | 仅 WebUI 页内插件。节点已绑定，表单未 disabled，连接有效；每次字段变化发送当前全部字段值，挂载和提交校验不派发 |
| Button | ui.click | 普通按钮为 {}；Gateway / WebUI 本地表单按钮为 {字段名: string} | 节点已绑定，未 disabled / loading，连接有效；表单按钮还须关联 Form 的 rules 校验通过，字段集合与引用 Form 完全一致 |
| Input | ui.click | value: string（必填） | 当前编辑值；readOnly 仍允许 click |
| Input | ui.change | value: string、isComposing: boolean（均必填） | readOnly 禁止；maxLength 按 UTF-16 长度检查；组合输入期间标识为 true |
| Input | ui.press_enter | value: string（必填） | readOnly 和输入法组合期间不派发 |
| Switch | ui.click、ui.change | checked: boolean（必填） | loading / disabled 禁止；初始化不派发 |
| Select | ui.select | value: OptionValue（必填） | 本次单个选项；普通模式不得选择禁用项；tags 允许非空新字符串 |
| Select | ui.change | value: Selection（必填） | 整体选择；检查 mode、重复值和 maxCount；清为 null 需 allowClear；初始禁用值可保留但不能通过事件新增 |
| Select | ui.search | searchValue: string（必填） | showSearch 有效时发送，允许空串 |
| Select | ui.clear | {} | allowClear 有效时发送 |
| TreeSelect | ui.select | value: string（必填） | 本次单项；节点必须可选或可勾选且未禁用 |
| TreeSelect | ui.change | value: TreeSelection（必填） | 整体选择，必须匹配 multiple / treeCheckable；值唯一且有效 |
| TreeSelect | ui.clear | {} | allowClear 有效时发送 |
| Slider | ui.change | value: number（必填） | 检查区间、步长或 dots 候选；每次有效变更独立发送 |
| Tabs | ui.change | activeKey: string（必填） | 必须对应已存在且未禁用的页签 |
| Dropdown | ui.select | key: string（必填） | 对应已存在且未禁用的菜单项；本地展开 / 关闭不派发业务事件 |
| FileTree | ui.select | key: string（必填） | 已存在的 file；disabled 或非 ready 时禁止 |
| FileTree | ui.change | key: string、expanded: boolean（必填）；expandedKeys: string[]（可选） | key 必须是 directory；完整 expandedKeys 唯一且全为目录，是否含 key 必须与 expanded 一致 |
| FileImport | ui.change | upload_id: string（必填，32 位小写十六进制） | 未 disabled；凭据须属于当前连接、实例与节点且全部文件已接收；Handler 收到宿主替换后的数据（S_10 第 6.4 节） |

普通交互 payload 必须包含 revision、node_key、action_id、args、data，并匹配当前实例已声明的事件和参数。
只有当前代次已显示、渲染成功且连接有效的节点可以派发；非法更新不会替换上一帧有效界面。
`ui.ready` 是宿主挂载确认，不是组件事件：一般发送空 payload；application.entry 可发送 `{"reason":"first_visit"}`。
版本、显示确认、断连及状态隔离的完整规则见 S_01 和 F_08，本文不另建一套运行时协议。

| 失败 | 结果 |
| --- | --- |
| 未知组件、未知 props、缺必填、类型或依赖约束错误 | 后端拒绝整棵树并返回 SCHEMA_ERROR；前端同样拒绝非法帧 |
| 插件仍传 url、label 等已删除字段 | 按未知 props 处理，不静默丢弃，也不自动猜测替代字段 |
| 事件未声明、data 错误、禁用节点或不允许的选项 | invalid_action / SCHEMA_ERROR，业务 Handler 不执行 |
| 实例不存在或 revision 过期 | inactive 或 stale / TARGET_INACTIVE |
| AgentServer 启动失败或 SDK 接口缺失 | 属于运行环境故障，不能通过放宽 props 校验处理 |

## 6. 涉及功能与源码入口

本章列出 props 变化可能影响的实际功能；维护时按变化范围检查，不要求每次修改所有文件。
新增引用此协议的功能时，必须同时把入口补入本章。

### 6.1 按职责检查

| 功能 | 主要入口 | 需要同步的内容 |
| --- | --- | --- |
| 插件渲染树与 wire 序列化 | [models.py](../../webui/models.py)：RenderNode、node_to_payload、_content_to_payload | 字段结构、嵌套节点、事件声明；不能序列化掉应报错的旧字段 |
| 插件 API 与业务视图 | [webui 导出](../../webui/__init__.py)、[工作台视图](../../examples/webui_workbench_v2/webui_workbench_v2/views.py)、[Token Weather](../../examples/token_weather_glass/token_weather_glass/extension.py) | 公开名称、构造函数、helper、事件 Handler 与示例输出 |
| 后端属性与事件数据校验 | [component_rules.py](../../webui/component_rules.py)：COMPONENT_RULES、validate_props、validate_event_data | 完整字段、类型、枚举、必填、依赖约束和事件语义 |
| Gateway 页面校验与示例 | [Gateway WebUI](../../../gateway/extensions_v2/webui)、[登录示例](../../examples/auth_login_demo/auth_login_demo/views.py) | 共用组件的新 props、Gateway 表单与菜单扩展、字段集合及应用级资源 |
| 整树、根节点和规模校验 | [schema.py](../../webui/schema.py)：validate_request、validate_root、_validate_node、_validate_events；[constants.py](../../webui/constants.py) | children、Tabs 内容遍历、专用根、预算和错误码 |
| 已发布实例、版本与事件门禁 | [registry.py](../../webui/registry.py)、[action_validation.py](../../webui/action_validation.py)：validate_upstream、_find_node | 快照、节点路径、版本、action / args / data 核对 |
| 后端渲染、清空和连接释放 | [runtime.py](../../webui/runtime.py)、[render_core.py](../../webui/core_handlers/render_core.py)、[action_core.py](../../webui/core_handlers/action_core.py) | 在何处拒绝、是否发布、旧实例与断连清理 |
| 贡献发现与页面标题 | [contributions.py](../../webui/contributions.py)、[useWebUIPanels.tsx](../../../channels/web/frontend/src/features/webui/react/useWebUIPanels.tsx) | title、跨会话稳定的 panelId、支持的 renderer / 根类型、实例与槽位映射 |
| Gateway 转发 | [webui_handlers.py](../../../gateway/channel_manager/web/webui_handlers.py)、[transport.py](../../webui/transport.py)、[adapter.py](../../webui/adapter.py) | webui.dispatch、下行帧与错误转发；通常不解释组件 props，不能另加字段映射 |
| 前端目录与默认值 | [componentCatalog.ts](../../../channels/web/frontend/src/features/webui/catalog/componentCatalog.ts)、[catalog/types.ts](../../../channels/web/frontend/src/features/webui/catalog/types.ts)、[catalog/components](../../../channels/web/frontend/src/features/webui/catalog/components) | 白名单、字段类型、required、defaults、validate、prepare、validateEvent |
| 前端解析、规范化与不可变快照 | [protocol](../../../channels/web/frontend/src/features/webui/protocol)：checkPropValue、normalizeTree、process；[contracts](../../../channels/web/frontend/src/features/webui/contracts) | 共享声明与后端采用相同的类型、子节点规则和默认值；页内专属声明由浏览器校验 |
| 渲染器与全部组件适配器 | [SchemaRenderer.tsx](../../../channels/web/frontend/src/features/webui/renderer/SchemaRenderer.tsx)、[validate.ts](../../../channels/web/frontend/src/features/webui/renderer/validate.ts)、[componentRegistry.ts](../../../channels/web/frontend/src/features/webui/renderer/adapters/componentRegistry.ts) | 登记组件与规则完全匹配、props 到 React / Ant Design 的映射 |
| 交互、状态与显示确认 | [createWebUIRuntime.ts](../../../channels/web/frontend/src/features/webui/runtime/createWebUIRuntime.ts)、[componentState.ts](../../../channels/web/frontend/src/features/webui/renderer/componentState.ts)、[WebUIInstanceView.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIInstanceView.tsx) | 回调失效、replace / clear、连接、显示确认及状态隔离 |
| 通信与页面 Provider | [webClientTransport.ts](../../../channels/web/frontend/src/features/webui/transport/webClientTransport.ts)、[createWebUIAppRuntime.ts](../../../channels/web/frontend/src/features/webui/assembly/createWebUIAppRuntime.ts)、[WebUIProvider.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIProvider.tsx) | 帧订阅与事件封装；不得根据组件增加另一套网络请求通道 |
| 图标白名单 | [icons/whitelist.json](../../../channels/web/frontend/src/features/webui/icons/whitelist.json)、[generate-webui-icons.mjs](../../../channels/web/frontend/scripts/generate-webui-icons.mjs) | 图标内容仍只改白名单；生成前端名称 / 导入与后端枚举，本文不重复全部图标名 |
| 主题、宿主外观与语言 | [WebUIThemeProvider.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIThemeProvider.tsx)、[renderer/types.ts](../../../channels/web/frontend/src/features/webui/renderer/types.ts)、[zh / en locales](../../../channels/web/frontend/src/i18n/locales) | 尺寸、样式映射、aria、提示与宿主覆盖；不能变为任意插件 style |
| 文件目录、预览和受管资源 | [fileResources.ts](../../../channels/web/frontend/src/features/webui/renderer/fileResources.ts)、[session 文件能力](../../handler_ops)；FileTree / FilePreview 适配器 | 路径、状态、downloadUrl、MIME、安全读取、资源过期与取消 |
| 插件安装、重载和启停 | [management/registry.py](../../management/registry.py)、[config.py](../../config.py)、[安装脚本](../../../../scripts/install_workbench_plugin.py) | 安装副本、包版本、旧字段迁移；reload 不读取原 ZIP 或 examples |

### 6.2 按组件检查显示功能

| 组件 | 前端规则文件 | 适配器目录 / 功能 | 插件或宿主调用场景 |
| --- | --- | --- | --- |
| Box | basic.ts | webuiBox：行列布局、间距与宿主覆盖 | 工作台组合视图、Token Weather、用户菜单布局 |
| Text | basic.ts | webuiText：文案、语义色与排版 | 工作台文字、Token Weather、Tabs / Divider 内容 |
| Button | basic.ts | webuiButton：标签、图标、链接、loading、点击 | 侧栏入口、任务入口、聊天头部、轮次用量与操作、登录 / 登出视图 |
| Input | input.ts | webuiInput：编辑、输入法组合、Enter | 插件输入与参数编辑 |
| Switch | switch.ts | webuiSwitch：开关状态与 click / change | 插件设置与工作台切换 |
| Select | select.ts | webuiSelect：选择、tags、搜索与清空 | 插件选项与整体选择更新 |
| TreeSelect | treeSelect.ts | webuiTreeSelect：树形选择 / 勾选 | 分层选项、节点权限与展开 |
| Slider | slider.ts | webuiSlider：数值和 marks | 插件参数滑块 |
| Tabs | tabs.ts | webuiTabs：页签内容与激活 | 插件内部页签；区别于右侧宿主页签 |
| Empty | empty.ts | webuiEmpty：空态图片与描述 | 空列表、无数据提示 |
| Avatar | avatar.ts | webuiAvatar：src 图片、children 文本、受控 style、尺寸与形状 | 首次欢迎页、Workbench 和登录示例的侧栏用户菜单 |
| Image | image.ts | webuiImage：图片、fallback 与预览 | 插件图片与大图预览 |
| Divider | divider.ts | webuiDivider：标题和方向 | 插件内容分段 |
| Modal | basic.ts | webuiModal：AntD 受控弹框、焦点管理、定向取消 | 插件弹框 |
| Form / Form.Item | form.ts | webuiForm：AntD 表单、失焦与提交校验、Enter 提交、`ui.change` 字段快照 | 页内插件的登录、改密码等表单；Gateway 登录示例 |
| Card | card.ts | webuiCard：标题、封面与内容 | 欢迎页、插件内容卡片 |
| Tag | tag.ts | webuiTag：文案、状态色和链接 | 工作台标签、状态标识 |
| Panel | panel.ts | webuiPanel：专用根容器；title / icon 供宿主页签使用 | ToolPanel / ExpandedPanel 的插件页签、工作区文件页签 |
| FileTree | fileTree.ts | webuiFileTree：目录选择、展开、宽度及滚动恢复 | 工作区目录、Session Workspace Ops、文件预览联动 |
| FilePreview | filePreview.ts | webuiFilePreview：文本、图片、PDF 与状态 | 受管文件下载 / 预览；内部 PDF iframe 不等于通用 Iframe 节点 |
| Iframe | iframe.ts | webuiIframe：固定沙箱、活跃生命周期、最小宽度与刷新；title / icon 供宿主页签使用 | 右侧网页预览、侧栏主页面、任务主页面 |
| Dropdown | dropdown.ts | webuiDropdown：图标或自定义触发区、菜单选择 | 侧栏用户菜单、轮次菜单 |
| Icon | icon.ts | webuiIcon：白名单、尺寸与无障碍 | 独立装饰 / 语义图标 |
| MediaSurface | mediaSurface.ts | webuiMediaSurface：图片、视频、沙箱页面、封面回退与消息协议 | 外观插件的应用背景 |
| FileImport | fileImport.ts | webuiFileImport：系统文件选择、经导入凭据上传、进度与错误提示 | 外观插件导入主题与恢复备份 |
| ApplicationSurface | applicationSurface.ts | webuiApplicationSurface 与 presentation：原生形态入口、受控会话桥接与沙箱 | Gateway 应用形态插件、WebUI 域页内包 |

上述规则文件均位于前端 catalog/components，适配器目录均位于 renderer/adapters。
修改专用根组件 title、生命周期或布局时，要同时核对这些入口；修改某个普通文案字段不要求重写网关和所有宿主。

### 6.3 页面宿主与全部槽位

| 功能 / 槽位 | 页面与宿主入口 | props 变化时关注 |
| --- | --- | --- |
| 首次欢迎页：application.entry | [WebUIAppRoot.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIAppRoot.tsx)、[WebUIEntryHost.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIEntryHost.tsx) | Avatar、Card、Button、首次显示与关闭 |
| 侧栏菜单与用户入口：application.menu、application.sidebar.footer | [SessionSidebar/index.tsx](../../../channels/web/frontend/src/components/SessionSidebar/index.tsx) | 应用作用域、按钮、头像、Dropdown 触发区与菜单 |
| 任务功能入口：task.function | [ConversationSidebar.tsx](../../../channels/web/frontend/src/multi-session/sidebar/ConversationSidebar.tsx) | 入口组件、导航及应用作用域 |
| 菜单 / 任务主页面：application.menu.main、task.function.main | [App.tsx](../../../channels/web/frontend/src/App.tsx)、[WebUINavigation.tsx](../../../channels/web/frontend/src/features/webui/react/WebUINavigation.tsx)：WebUINavigationHost / WebUIPageHost | 普通树与 Iframe 专用根、页面切换 |
| 右侧页签：conversation.panel.right | [ToolPanel/index.tsx](../../../channels/web/frontend/src/components/ToolPanel/index.tsx)、[ExpandedPanel.tsx](../../../channels/web/frontend/src/components/teamArea/ExpandedPanel.tsx)、[useWebUIPanels.tsx](../../../channels/web/frontend/src/features/webui/react/useWebUIPanels.tsx)、[useWebUIPluginPanelTabs.tsx](../../../channels/web/frontend/src/features/webui/react/useWebUIPluginPanelTabs.tsx)、[WebUIPluginPanelHome.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIPluginPanelHome.tsx)、[panelNavigation.ts](../../../channels/web/frontend/src/features/webui/client/panelNavigation.ts)、[hostPanelSignals.ts](../../../channels/web/frontend/src/features/webui/client/hostPanelSignals.ts) | Panel / Iframe 的 title 与 icon、实例级 visible_when 与 open_when、加号空白页签、选择后原地转插件页、宿主打开队列与同会话去重、页签关闭与相邻回退、空态、贡献消失裁剪、滚动与隐藏生命周期 |
| 聊天标题和操作：conversation.header.title.after、conversation.header.actions | [ChatPanel/index.tsx](../../../channels/web/frontend/src/components/ChatPanel/index.tsx) | 文案、图标、Button 与 Dropdown |
| 聊天输入区：conversation.input.above、conversation.input.below | [ChatPanel/index.tsx](../../../channels/web/frontend/src/components/ChatPanel/index.tsx) | 输入、选择、禁用、草稿和局部布局 |
| 输入区工作栏右端（仅草稿）：conversation.input.footer.actions | [InputArea.tsx](../../../channels/web/frontend/src/components/ChatPanel/InputArea.tsx) | Select / Button 的尺寸与禁用、42px 工作栏内的对齐、右端布局 |
| 消息与轮次：message.assistant.meta、conversation.turn.footer.actions、conversation.session.content.after | [MessageItem.tsx](../../../channels/web/frontend/src/components/ChatPanel/MessageItem.tsx) | 消息归属、轮次操作、状态与事件参数 |
| 设置页：application.settings | [SettingsPageLayout.tsx](../../../channels/web/frontend/src/features/settings/SettingsPageLayout.tsx) | 表单组件、共享布局与滚动 |
| 扩展设置（Gateway 包经共享目录，S_18） | [usePluginSettings.tsx](../../../channels/web/frontend/src/features/settings/registry/usePluginSettings.tsx) | 插件菜单按 location 合成，例如排在“扩展”之后；表单组件、FileImport、共享布局与滚动 |
| 应用背景：application.background（Gateway） | [WebUIAppRoot.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIAppRoot.tsx)、[WebUIBackgroundHost.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIBackgroundHost.tsx) | MediaSurface 根、全窗口底层、不接收输入、宿主策略 |
| 启动开场：application.splash（Gateway） | [WebUISplashGate.tsx](../../../channels/web/frontend/src/features/webui/react/WebUISplashGate.tsx)、[splash/](../../../channels/web/frontend/src/features/webui/splash) | MediaSurface 根、开场层、时限与跳过、登录入口推迟 |
| 应用形态：application.presentation（Gateway 应用形态、WebUI 域页内包） | [presentation/](../../../channels/web/frontend/src/features/webui/presentation)、[Electron](../../../channels/desktop/electron/application_presentation.cjs) | ApplicationSurface 根、会话状态与动作、透明窗口、插件释放后恢复 |

普通槽位通过 [WebUIHost.tsx](../../../channels/web/frontend/src/features/webui/react/WebUIHost.tsx) 挂载实例；
右侧页签由 useWebUIPanels 管理，二者共用 WebUIInstanceView 和运行时的挂载租约。
宿主 React props（如 appearance、layout、active）不属于第 4 章的插件 props，不可直接下发到渲染树。

## 7. 变更同步与验收

### 7.1 按变更类型执行

以下同步项适用于支持该能力的域。WebUI 页内专属字段和事件由浏览器校验和执行。

| 变更 | 必须同步 |
| --- | --- |
| 新增 / 删除 / 重命名普通 props | 本文、后端规则、前端目录、适配器、相关插件视图、共享正反用例和说明 |
| 修改对象 / 数组结构 | 同上，另核对递归遍历、序列化、节点路径与大小限制 |
| 修改默认值或 size / variant 语义 | 前端 defaults / prepare 与适配器回退、后端等价的缺省校验、主题和受影响宿主 |
| 修改事件及 data | 插件 Handler、两端事件规则、action_validation、适配器 emit、runtime 门禁及共享事件用例 |
| 新增 / 删除组件 | componentCatalog、componentRegistry、后端 COMPONENT_RULES、子节点 / 根限制、组件数量与示例 |
| 改动 Panel / Iframe / MediaSurface 的根规则、title 或 icon | 两端槽位与整树规则、useWebUIPanels、右侧加号空白页签、页面导航、右侧宿主与背景宿主 |
| 修改图标集合 | 图标白名单与生成产物、图标引用方；本文只在 IconName 规则变化时修订 |
| 不兼容变更 | 明确协议版本 / 兼容策略，更新插件安装副本并重新加载或重装；不能只升级前端 |

已有明确决策：Avatar 使用 src，不保留 url；Button / Text 文案使用 value，不保留 props.children；
Button 不使用旧 label，按钮样式 default 对应 type="default"，不能写 variant="default"。
Text 的 tone / weight / monospace 分别迁移为 type / strong / code；type 不提供 neutral 或 info，普通文字省略 type。
max_lines=1 迁移为 ellipsis=true；多行截断没有对应属性，移除该限制并保留业务已有的内容长度限制。
页内专属的 `Input.shape`、`Input.statusForValue`、`Form.disableSubmitWhenInvalid`、`Form.validateOnChangeAfterSubmit` 与 view / entry 的 `forms` 校验回调已删除，不保留别名：
使用这些声明的已安装插件（bird.workbench 1.0.21 及更早）整棵树被浏览器拒绝，必须与宿主一同升级到通过 `Form` 的 `ui.change` 编排校验的版本。
不得因为 Ant Design 或其他组件也叫 children / label / src，就擅自把所有组件字段统一改名。

已安装插件是独立文件副本。修改仓库 examples、重新安装 Python 依赖或仅执行 reload，都不会把新源码复制到旧安装包。
应先更新正确包 ID / 版本的安装副本或重新打包安装，再 reload 对应包；确认实例和新渲染帧使用新规则。
用户菜单已统一由 webui.workbench-v2 的 user-menu 实例承载，无需另安装 webui.user-menu。
头像使用 src，菜单提供个人资料演示选择和退出登录，登录按钮使用 value；通过工作台源码和安装副本统一维护。

### 7.2 验证入口与完成条件

| 范围 | 验证入口 |
| --- | --- |
| 共享组件字段、类型、必填、枚举 | [webuiComponentCases.json](../../../channels/web/frontend/tests/fixtures/webuiComponentCases.json)、test:webui-contracts；Python test_webui_events.py |
| WebUI 页内专属声明与交互 | [webuiBrowserExtensionCases.json](../../../channels/web/frontend/tests/fixtures/webuiBrowserExtensionCases.json)、test:webui-contracts、test:webui-components；Python test_webui_events.py 验证后端拒绝页内声明 |
| 共享事件数据和门禁 | [webuiEventCases.json](../../../channels/web/frontend/tests/fixtures/webuiEventCases.json)、test:webui-events；后端事件与实例测试 |
| 完整树、子节点与递归内容 | test:webui-components、test:webui-protocol；后端 validate_root 回归 |
| 实际适配器、主题、显示与交互 | test:webui-components、test:webui-renderer；浏览器实际验证另行记录 |
| 版本、断连、释放与通信 | test:webui-runtime、test:webui-transport；后端 test_webui_runtime.py / test_application_slots.py |
| 插件示例与安装副本 | test_workbench_turn_actions.py、test_token_weather_glass.py、包安装查询与实际渲染结果 |
| Gateway 共用字段与页面树 | [test_gateway_ui_render.py](../../../../tests/unit_tests/gateway/extensions_v2/test_gateway_ui_render.py)、webuiGatewayCases.json；复用 webuiComponentCases.json / webuiEventCases.json 中宿主共同支持的部分 |
| 登录与探测示例 | [test_login_example.py](../../../../tests/unit_tests/gateway/extensions_v2/test_login_example.py)、[test_probe_example_props.py](../../../../tests/unit_tests/extensions_v2/webui/test_probe_example_props.py)；实际安装 ZIP 与空态、成功、失败面板树 |

后端测试入口位于 [tests/unit_tests/extensions_v2/webui](../../../../tests/unit_tests/extensions_v2/webui)，前端命令以 package.json 为准。
只运行受影响的功能测试，遵守仓库不运行格式化 / 静态检查的约束；用户选择手工页面验收时，不擅自进行桌面操作。

完成同步需确认：本文与三端字段一致；新增字段确实被适配器消费；旧字段按约定兼容或拒绝；
合法、非法及适用的状态切换已验证；示例和安装副本的更新方式明确；实际未执行项已记录。
当前尚无机器自动保证本文与所有实现逐项一致，不能把维护约定表述成已具备生成或自动迁移能力。
