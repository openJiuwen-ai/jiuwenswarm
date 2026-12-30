# WebUI 组件规则规约

最近修订：2026-12-19。关联实现：[F_01](../features/F_01_antd-components.md)、[F_02](../features/F_02_client-capabilities.md)。

## 范围与适用条件

本规约定义组件目录的属性和事件数据规则，以及插件端的渲染与交互校验契约。
宿主负责插槽位置、基础留白、主题与生命周期；插件通过已开放的 AntD 组件属性及原生布局属性声明具体页面样式。宿主负责通用白名单校验和属性适配，不增加登录页面专用的样式分支。
目录登记与页面渲染是独立职责；登记规则不等于已启用对应组件或槽位。

[组件目录](../../catalog/componentCatalog.ts) 列出前端可识别的组件。[渲染注册表](../../renderer/adapters/componentRegistry.ts) 为每个组件指定适配器。
各端支持范围、属性、默认值及事件数据以 [S_17 组件属性规约](../../../../../../../../extensions_v2/docs/specs/S_17_webui-component-props.md) 为准。

槽位目录包含应用范围的 `application.entry`、`application.sidebar.footer`、`application.menu`、`application.menu.main`、`application.background`、`application.splash`、`application.appearance`、`task.function`、`task.function.main`、`conversation.input.mode.menu`、`task.mode.menu` 与 `task.mode.main`；
各槽位的作用域和容量见[槽位目录](../../../../../../../../resources/extensions_v2/webui/slots.json)。会话列表前后图标的上下文见[页面组合](S_03_page-composition.md#会话列表标题)。

## 表单、菜单与应用插槽

- 页内插件和 AgentServer 共用 Box 的属性定义。前端补入缺省值时保留显式传入的 `0` 和 `false`。
  低于 `visibleFrom` 指定的视口宽度时，容器退出布局，子树停止派发事件。尺寸、滚动与背景图行为见 [S_03 页面布局](S_03_page-composition.md)。
- Image.fit 支持 contain/cover，preview=false 可用于 Logo 和宣传图。背景图和内容图均由插件提供 URL，不内置登录图片或官网样式。
- Avatar 使用 props.children 声明原样显示的文本；src 传给 AntD，alt 只作为图片描述，gap、size、shape 使用原生行为。
  AgentServer 下发的 style 只接受 backgroundColor、color（3/4/6/8 位 CSS 十六进制颜色）和 fontSize（1–4096 的数值像素）；gap 接受 0–4096。
  图像优先、加载失败后的 children 显示及文本缩放由 AntD 处理；允许空头像，不再接受 name。
  首字母、配色、字色和字号由插件声明，宿主不推导账号展示。显式 src 仍须为合法的非空资源地址。
- Title 使用原生标题层级，显示本地化的 `value`。Text 保持普通文本语义。
- Input 和 Input.Password 在挂载时将 `autoFocus` 交给 React。密码显隐由 Ant Design 在当前组件内管理，切换显隐不触发字段编辑或表单提交。
- Input.autoComplete 为可选字符串，直接传给 AntD Input 的原生自动填充属性；插件可声明 off，但浏览器密码管理器可以忽略此偏好，宿主不承诺禁止保存密码弹窗。
- Form 可匿名、可空，禁止嵌套。若提供标识，同一实例内按 `id ?? name` 唯一关联。无名 Form.Item 仅负责布局，可包含多个节点。
  具名 Form.Item 必须位于 Form 内，同一表单中的字段名按单段字面值解释且不得重复，每项直接绑定一个[支持的控件](../../../../../../../../resources/extensions_v2/webui/components/form-fields.json)。
  每张表单的具名字段总数受协议对象的键数上限约束。未编辑时也提交当前已注册字段的初值，保留空字符串、布尔值、数值、单选空值和多选数组。
  表单和偏好存储不能同时控制 Switch。字段初值依次取 Form.initialValues、Form.Item.initialValue 和控件初值。字段未显式设置的尺寸、外观和禁用状态沿用表单设置。
- Form 在保留的隐藏页签或暂时停用的内容中保留字段值；断连、replace、clear、实例结束或 destroyOnHidden 导致实际销毁时重新初始化。
- WebUI 表单默认在字段失焦时执行本地校验。`validateTrigger` 控制自动校验时机，设为 `false` 仍会在提交时校验。字段标记与校验规则分开配置。
  绑定 `ui.values_change` 的表单发送 `{changedValues, allValues}`，只接受与整表数据一致的非空变更。初始化和重置不派发此事件。控件事件可独立绑定。
- Button.form 引用同一实例中的表单。提交与重置按钮省略引用时使用所在表单，匿名表单只支持内部关联。
  `htmlType="submit"` 使用浏览器提交顺序，校验成功后只有实际提交按钮发送 `ui.click`，数据为按字段名平铺的值。禁用表单不可提交。
  浏览器触发无提交按钮的隐式提交时，Ant Design 执行本地校验，不派发按钮事件。停用表单拒绝外部提交和重置。
  声明 form 并省略 htmlType 的按钮只在点击时校验提交。普通按钮和重置按钮发送空对象，重置恢复初值。链接按钮不能声明 form 或 htmlType。
- Dropdown.items 的普通菜单项声明唯一非空 key、label，可选 type=item 和 disabled；分隔项使用 AntD 原生 type=divider，可选 key。所有显式 key 唯一；禁用项及分隔项不接受点击事件。触发器使用 icon 或一棵展示型 children 内容，不接受嵌套交互组件；触发子树中的 Image 必须由插件显式设置 preview=false。展开/收起在本地处理，可点击菜单项发送 ui.select.data.key。
  label 接受非空字符串或非空展示节点数组，复用 Box、Text、Avatar、Image、Tag；节点数组与触发内容使用相同的校验和树规模限制，不接受嵌套交互或图片预览。插件可组合头像与正文 Text，正文颜色由主题决定。
  autoFocus 为可选布尔值，遵循 AntD 默认 false；鼠标展开不主动聚焦菜单项，键盘交互沿用 AntD 行为。styles.root.width 接受 0–4096 的数值（px），直接传给 AntD；具体菜单宽度由插件声明，例如 200。
  可选 destroyOnHidden 直接传给 AntD；插件可声明 true，在关闭时销毁菜单，重新展开时不保留先前的焦点高亮。
  可选 placement 使用 AntD 的 12 种非 Center 方位；可选 align 复用其锚点对齐，points 为两个 tl/tc/tr/cl/cc/cr/bl/bc/br，依次指定菜单与触发器的锚点，offset 为可选的两个有界数值（-128 到 128px）。
  右上方示例为 placement=topLeft、align.points=[bl,tr]、align.offset=[0,0]，将菜单左下角对齐头像触发器右上角。上述字段直接传给 AntD，不增加位置别名或自定义定位算法。
- `application.entry` 在首次访问时发送欢迎页的 `ui.ready`。宿主持续接收入口内容，收到有效渲染帧时显示入口，
  收到 `clear` 时关闭，后续有效帧可再次打开。渲染失败时保留全屏错误视图。
  - 入口占满视口，插件通过 Box 控制内容宽度、背景和留白。
  - 入口内的下拉菜单、气泡和弹窗挂载在当前原生对话框内，可以接收点击和焦点。
  - 入口打开时，原生对话框与 `inert` 阻止用户操作工作台。入口拦截键盘事件，内层 Modal 无法通过 Esc 请求取消。
- application.sidebar.footer 是应用级 list 槽位，不依赖聊天 session；最多显示 3 个实例，优先显示有效帧，在左侧图标栏底部排列，每个实例最大宽度与侧栏一致、最大高度为 48px，超出内容由实例自身裁剪，宿主为底部保留 12px 间距。侧栏导航区高度不足时独立滚动，footer 位于该滚动区之外，始终完整显示。
- conversation.input.model.before 是 list 槽位，位于输入框下方工具栏的模型选择器左侧；已有会话使用 session 范围，尚未创建会话的新任务首页使用 draft 范围；横向排列、最多显示 3 个实例，优先显示有效帧，超出宽度由槽位容器裁剪以避免挤压模型名与发送按钮。录音态通过 CSS 隐藏容器，不卸载槽位实例。
- application.menu 是应用级 list 槽位，只接受 MenuItem 根（槽位规则 strictRoot），由常驻 `ApplicationMenuProvider` 统一订阅并按 `appMode`（`personal` / `team`）解析，交由共享 `ApplicationSidebar`（个人版 `SessionSidebar`、团队版 `JiuwenMateRail`）与原生导航项按 `order` 排序并计算可见与溢出区（“更多”菜单）。`MenuItem` 支持可选 `appModes`（非空不重复数组，元素限 `personal`、`team`，缺省两端生效）、`visible`（默认 `true`；为 `false` 时纯策略模式，不占位、不发送展示回执，可省略 `title`/`icon` 但已提供值仍照常校验，且 `menuPolicy` 须含至少一项有效策略字段）、`menuPolicy`（含 `enableOverflow`、`maxVisible`、`orderOverrides`、`visibilityOverrides: [{ builtin, visible }]` 与 `priority`，两类数组内部各自独立去重，断连仅跳过 `visible: false` 的隐藏声明，保留 `visible: true` 覆盖）以及旧版 `applicationPlugins` 免受显隐覆盖保护。解析先过滤 `appModes`，再校验 `visible !== false` 项的标题与图标（无效项不污染 `menuPolicy`），然后按 `priority` 降序及 `(packageId, instanceKey, entry.key)` 升序合并策略，最后排除 `visible === false`。主栏插件项在主栏提交后确认展示，溢出项仅在 `<AnchoredMenu>` 打开并提交后确认展示；点击启用项打开主页面时先执行宿主守卫（`onOpenPage` 返回 `false` 表示取消且不派发 `ui.click`），接受后在同一点击内打开 `application.menu.main` 并派发已声明的 `ui.click`。当前菜单插件被清除、偏好关闭、模式不匹配或改为 `visible: false` 时，由 `useApplicationMenu` 按 `webUIInstanceKey({ ...target, slotId: 'application.menu' })` 清理（含个人版后台 `.is-hidden` 保活页；移入“更多”、短暂断连及 `task.*` 页面不受影响）；全隐藏且存在策略隐藏内置项时显示“恢复默认菜单 / Restore default menu”临时恢复。
- `conversation.input.mode.menu` 是聊天输入框的应用级列表槽位，只接受无头 `SelectItem`。个人版 WebSocket 的工作和代码页面在可写的单 Agent 或集群会话中提供该入口。欢迎页和会话页共用聊天面板的挂载。宿主按 `order` 升序排列，集群为 100、单 Agent 为 200、插件缺省为 300、可选的 PTC 为 400。同序时原生项优先，插件按稳定实例地址排序。选中插件项保留会话、执行模式与已选技能，原生模式切换失败时保留原选择。事件数据与通知范围见 [S_17](../../../../../../../../extensions_v2/docs/specs/S_17_webui-component-props.md)。
- task.mode.menu 是应用级 list 槽位，只接受 ModeItem 根（槽位规则 strictRoot），位于任务侧边栏顶部模式切换下拉菜单的内置模式项（工作 / Code / 设计 / ACP）下方并与之平级，不设分割线。宿主直接复用内置模式项的 DOM 与样式渲染图标、标题、副标题与右侧勾选态，顶部触发器同步显示当前选中的模式标题；点击启用项后收起菜单、按标准 `webui.dispatch` 派发 `ui.click`（若节点声明）。ModeItem 的 `openPage` 默认为 true，以同包同 `instanceKey` 打开应用级 `task.mode.main` 主页面（保留左侧会话栏）；`openPage: false` 时宿主保持该模式选中并留在原生聊天页，不打开 `task.mode.main`。
- task.mode.main 是应用级 single 槽位（`keep-mounted`），与 `task.function.main` 一致，允许 Iframe 专用根与普通组件树。主页面沿用左侧会话栏；在自定义模式主页面点击“新建任务”或“定时任务”时重载当前插件页面而不离开该模式。主侧栏与 peek 侧栏共享同一份 `task.mode.menu` 挂载和模式项，WebUI 域插件的本地视图也只挂载一次，折叠侧栏悬停展开不会重复派发 `ui.ready`；已匹配到当前目标后若对应 ModeItem 消失，主页面关闭（原生聊天的自定义模式同时清除选中）并回到会话列表。Iframe 根在主页面中隐藏宿主工具栏以铺满工作区。
- application.background 是 Gateway 应用级单实例槽位，只接受 MediaSurface 根（槽位规则 strictRoot）。WebUIBackgroundHost 在应用根部全窗口底层挂载该槽位，不接收输入与焦点；宿主策略与消息协议见 [Gateway S_07](../../../../../../../../gateway/extensions_v2/docs/specs/S_07_media-surface.md)。
- `application.splash` 只接受 MediaSurface 根，由 WebUISplashGate 播放。每个启动标识最多自动尝试一次，门控开放前 `application.entry` 对话框不弹出。优先使用本轮 WebUI 发布清单，按 `order`、包 ID、视图 ID 升序选取第一项。只有未选中 WebUI 开场时才使用 Gateway 的有效提供者列表，保留停用、自定义顺序和无自定义时的配色优先规则，只取第一项。原有手动预览与主题规则不变。
- 页面已有本轮索引地址时直接读取其声明。否则 `/extension-splash/hint` 的 `webuiCandidates` 只决定是否等待发布，明确无候选不等待，未知最多等待 3 秒，有候选的发现与准备阶段总计最多 30 秒。候选不授权加载未发布资源。选定前发布通知使旧查询失效，选定后失败、跳过、超时均结束本轮开场。选中包和依赖按发布顺序提前注册，同一激活的普通视图与设置项等配置就绪再开放，不重复注册。
- application.appearance 只用于声明外观提供者，不渲染内容：WebUISplashGate 的外观准备挂载它并发送不指定包的 `ui.ready`，各包在回执前用 `ops.appearance.apply` 提交外观部件。快照格式、主页品牌位置与首帧记录见 agent-gateway 的 Extension V2 规约 S_08、S_09（EXTV2-GW-16，F_16）。
- Gateway 包的设置与 AgentServer 包共用 application.settings 与设置目录（S_18、Gateway S_10 第 2 节），没有单独的设置槽位。FileImport 由宿主注入的导入服务（WebUIUploadContext）取得凭据并上传，完成后派发 `ui.change` 的 `upload_id`；没有导入服务时禁用。`webui.download` 由应用根交给桌面保存对话框或下载链接。见 [Gateway S_10](../../../../../../../../gateway/extensions_v2/docs/specs/S_10_application-settings.md)。

### English contract summary

The host owns slot placement, baseline spacing, theme and lifecycle. Plugins declare page presentation through the exposed AntD and native layout properties; the renderer performs generic validation and adaptation without login-specific styling branches.

Avatar passes props.children text, alt, gap, size, shape and controlled style directly to AntD, using src for images. AntD owns image priority, children rendering after image failure and text scaling. Empty avatars are allowed; name is rejected. AgentServer style accepts only backgroundColor/color in 3-, 4-, 6- or 8-digit CSS hexadecimal notation, and numeric fontSize from 1 to 4096 pixels; gap is numeric from 0 to 4096. Plugins provide initials, colors and typography. An explicit src must be a valid, nonempty resource address.

Title renders a localized heading. Input and Input.Password pass autoFocus to React on mount. Toggling password visibility leaves the field value unchanged.

Input.autoComplete is an optional string passed directly to AntD Input. Plugins may declare off; browser password managers can override this preference, so it does not guarantee suppression of browser credential prompts.

Dropdown menu entries support native AntD disabled and type=item properties; dividers use type=divider with an optional key. Explicit keys must be unique. Disabled entries and dividers cannot dispatch actions. A label is a nonempty string or an array of display nodes (Box, Text, Avatar, Image, Tag), using the same validation and tree limits as the trigger; interactive content and image previews are prohibited. Plugins can compose an avatar and regular theme-colored Text. Optional autoFocus follows AntD's false default and preserves native keyboard behavior. Optional destroyOnHidden maps directly to AntD; true destroys the menu on close so reopening does not retain its previous focus highlight. Optional styles.root.width passes a 0–4096 pixel number directly to AntD; plugins choose the actual width, such as 200.

A named Form.Item binds one control. Form preserves typed values while mounted and resets them on disconnect, replacement or disposal. Individual controls may emit events alongside the optional Form event `ui.values_change`. Native submission validates locally and sends the successful submitter's `ui.click` with flat field values. An explicit Button.form reference resolves to `id ?? name` within this rendering instance. Omitting htmlType on a linked button keeps click-only validation. Ordinary and reset buttons send empty data.

Dropdown declares key/label items, opens locally, and sends the selected key through ui.select. The trigger uses either icon or one display-only child subtree. Images in its trigger subtree must explicitly set preview=false. Optional placement and align use native AntD positioning, with two anchor points and optional offsets bounded to -128..128px. The entry consumer survives clear and uses native modal focus isolation. The sidebar footer is application scoped, accepts at most three vertically arranged contributions without a chat session, prioritizes delivered frames over error-only records, caps each at the sidebar width and 48px high with its own clipping, and leaves 12px at the bottom. The rail navigation scrolls independently when vertical space is tight; the footer sits outside that scroll area and always renders in full.

Box supports bounded dimensions, spacing, backgrounds and responsive visibility. Host overrides take priority over the allowed `props.style` fields, which take priority over corresponding top-level properties. Its gap accepts none/sm/md/lg or a finite nonnegative number passed directly to AntD Flex.gap in pixels. marginInline accepts auto, bounded nonnegative numbers or px/% values and maps directly to native CSS. Image.fit supports contain/cover. Entry content fills the viewport; plugins compose split or centered pages without a login-specific layout component. See [page layout properties](S_03_page-composition.md).

## 接口与不变量

槽位重渲染策略影响 replace 语义：`application.menu.main`、`task.function.main`、`task.mode.main` 与 `conversation.panel.right` 使用 `keep-mounted`，实例存活期内新帧保留仍然匹配的组件；其余槽位默认整树重建。下文“合法 replace 重新初始化/重置”的通用规则适用于 rebuild 槽位。`keep-mounted` 中的独立 Input、Input.Password 和 TextArea 按 [S_17](../../../../../../../../extensions_v2/docs/specs/S_17_webui-component-props.md#44-input) 判断字段是否变化。需要由服务端决定跨帧值时，使用受控属性并处理对应事件。

- C-01：`createCatalog` 拒绝重复组件、重复槽位、未声明的默认属性和白名单之外的组件事件。
- C-02：组件事件白名单为 ui.click、ui.change、ui.values_change、ui.press_enter、ui.search、ui.clear、ui.select、ui.ok、ui.cancel。
  组件只能声明自身规则中的事件，不因事件名在白名单中就自动支持该事件。
- C-03：`checkPropValue(rule, value, limits, depth?)` 校验单项属性或事件数据，合法时返回 `null`，
  非法时返回字符串；它不执行组件 `validate`、`prepare`，也不发送请求。
- C-04：object 规则拒绝未知或缺失的必填字段，array、record 和递归规则执行类型、
  列表长度、文本字节和深度限制；nodes 规则只检查数组规模，完整子树校验由节点遍历器负责。
- C-05：节点遍历器在属性类型及必填校验通过后调用组件 `validate` 处理跨字段限制，
  再由 `prepare` 在合法属性上补充默认值。
- C-06：组件协议版本常量为 1。普通上行交互使用 C-08 定义的 payload，不接受扁平交互字段。
- C-07：插件节点的 `events` 为非空事件映射，每项只接受 `id` 和可选对象 `args`；省略 args 表示 `{}`，
  显式 null 被拒绝。旧 `action` 字段已移除，前后端均拒绝该字段。
- C-08：普通 `webui.dispatch` 请求的 payload 只接受 `node_key`、`revision`、`action_id`、`args`、`data` 五个字段。
  node_key 定位当前下发树，revision 为正整数且等于当前实例版本，事件、动作和参数必须匹配该节点声明。
  data 按组件事件规则校验；禁用组件、非法选项、Slider 非步进值等在业务 Handler 前被拒绝。
- C-09：`ui.ready` 通常使用空 payload，`application.entry` 接受 `{"reason": "first_visit"}`，均不要求实例已登记。普通交互在目标不存在时返回 `inactive/TARGET_INACTIVE`，
  版本不符返回 `stale/TARGET_INACTIVE`，动作或数据非法返回 `invalid_action/SCHEMA_ERROR`。
  适配器校验目标包的槽位贡献；包、实例、会话身份不做字符串强制转换。
  同一宿主切换目标时，先释放旧挂载，再登记新挂载，随后才向匹配的插件发送 `ui.ready`。页内视图可以立即提交首帧。
  Runtime 按槽位挂载记录校验页内绘制目标。视图地址只用于区分自身画面和插件新增实例，不授予绘制权限。
  除只接收会话行摘要的列表图标槽位外，已挂载的页内会话视图在 `ui.ready` 成功后可通过 [registerWsEventHandler](../../../../../../../../extensions_v2/webui/README.md#订阅当前会话的-websocket-事件) 接收当前会话的 WebSocket 事件。订阅随挂载生效，不依赖实例首帧，清屏和替换内容不撤销订阅。
  订阅按事件名和会话 ID 匹配。连接断开时，旧连接的待投递事件失效，正在执行的回调失去写权限。仍挂载的视图在重连后沿用原订阅。
- C-10：插件 registry 保留已下发树的只读快照，后续原始字典修改不改变已声明事件。
  门禁只保证进入事件链时有效，不锁住 Handler 的整个执行期。
- C-11：独立前端协议管线只接受 events 节点，拒绝 action 和未知节点字段；规范化树与输入隔离并递归冻结。
  事件 args 支持有规模限制的 JSON 对象，省略时补为 `{}`。
- C-12：Tabs 的内容节点使用与普通子节点相同的遍历器和预算，路径形如 `0.items.1.children.0`。
  Panel/Iframe 只能作为目录允许槽位的根节点，右侧面板根组件必须匹配其 `rootComponents`。
  其余槽位的 rootComponents 只声明可用的专用根组件，普通 Box/Card 等仍可作为根；
  application.menu.main、task.function.main 和 task.mode.main 均接受普通组件树。
- C-13：交互绑定同时关联挂载句柄、实例、localFrameId 与节点。只有当前代次已确认显示、
  渲染成功且连接有效时才能发送。禁用或加载中的控件不能发送交互。禁用表单中显式启用的字段仍可触发表单变化。
  内容停用期间普通按钮保留原有外观，统一渲染器释放其事件绑定。关联表单的提交和重置按钮同时停用，避免触发表单操作。
  Input、Input.Password 和 TextArea 的 ui.click 携带当前编辑值 `{value}`；只读时允许 ui.click，禁止 ui.change。
- C-14：replace、clear、断连、渲染失败或所属消费者释放均使旧节点绑定失效。
  同 revision 重建也分配新的 localFrameId；旧显示确认和失败反馈不能作用于新代次。
- C-15：每次合法组件回调独立发送，包括值相同且前一个请求未完成的回调。
  等待回执期间绑定或代次失效时返回 `stale` 并保留已收到的回执，不表示服务端副作用已撤销。
- C-16：组件及语义区域采用 [S_17 第 2.1.1 节](../../../../../../../../extensions_v2/docs/specs/S_17_webui-component-props.md#211-组件样式与页内视图样式表) 的样式属性。组件根节点合并类名，宿主外观优先于同名内联属性。
  页内视图的 CSS 归目标视图所有。声明实例与动态实例共享样式，隐藏但保留挂载时继续生效，最后一个实例释放或插件停用后移除。弹层沿用原生挂载容器。Popover 的 `className` 和 `style` 用于触发容器，弹层外观使用 `classNames` 和 `styles`。
  Box/Button 的 unstyled 外观使用原生元素，Button 仍保留禁用、可访问标签与事件派发语义。
- C-17：WebUI 主题配置仅作用于 Provider 子树，使用宿主语义 token 和语言设置；
  Button 逐字显示插件标签，不自动在两个中文字之间添加空格。
  普通尺寸使用 `size="medium"`（兼容 md，也为未指定时的尺寸）：高 32px、字号 14px、左右 padding 16px、
  图文间距 8px、圆角 8px；纯图标为 32px 方形点击区。按钮无默认阴影，尺寸由宿主主题统一配置。
  Button 的可选 icon 从[图标白名单](../../icons/whitelist.json)选择，例如 `search`、`file-text`、`refresh-cw`；
  旧名称 `refresh` 保留为兼容别名。纯图标按钮（声明 `icon` 且省略 `value`）要求非空 `aria-label`
  作为可访问名称及悬停提示；`type="text"` 使用无边框的 text 按钮，hover 背景使用宿主的
  `--color-action-secondary`。聊天头部保留插件声明的文字、图标和变体，不为所有按钮注入刷新图标。
- C-18：Iframe 仅在内容激活且连接有效时持有浏览上下文；隐藏或断连时卸载 iframe，
  重新激活或文档地址改变后重新加载，不保留旧文档；仅片段（`#` 之后）变化的地址保持浏览上下文，
  由浏览器执行同文档导航，插件页面可监听 hashchange 原地更新。
  相对路径与 HTTP(S) 来源均使用不含 `allow-same-origin` 的固定 sandbox；加载提示不覆盖整页、不拦截鼠标。
  插件通过 minWidth 声明最小视口宽度，默认为 0；容器较窄时由外层横向滚动容器承载，
  不再提供宽度模式切换，容器尺寸变化不重建文档；replace 仍整树重建。重新加载操作重建当前文档；新标签页入口打开配置的 src 并隔离 opener。
  加载 15 秒后显示非阻塞慢加载提示，继续接受 load；超时不等同加载失败，load 不证明远端业务可用。
- C-19：Input、Input.Password 和 TextArea 只为已绑定的 ui.change 派发 `{value, isComposing}`；组合输入结束发送一次提交值，
  其后浏览器重复的同值提交不再派发。未绑定 change 时允许本地编辑；disabled、readOnly 和断连时不派发。
  草稿重置遵循所在槽位的重绘策略。拒绝的更新保留当前草稿，清空发送空字符串。
  `maxLength` 由插件指定并交给原生控件处理，前端不据此过滤初始文本或编辑事件。
- C-20：Input、Input.Password 和 TextArea 仅在声明 ui.press_enter 时将 Enter 回调派发为 `{value}`，value 取当前编辑值，允许空字符串。
  只读时仍可接收已绑定的回车事件。禁用、断连、组合输入中、原生事件标记 isComposing 或 keyCode 为 229 时不派发。
  Enter 与 change 分别绑定，每次有效回调独立发送，不等待前一请求完成。可编辑的 TextArea 保留原生换行。
- C-21：Switch 的 checked 优先于 defaultChecked，均未指定时初始化为 false；初始化和合法 replace 不派发事件。
  本地切换仅为已绑定的 ui.change 发送布尔值 `{checked}`；未绑定时仍可切换，disabled、loading 和断连时禁用。
  ui.click 独立绑定并携带切换后的 `{checked}`；同时绑定两项时，点击先派发 change，再派发 click。
- C-22：Select 的 `popupMatchSelectWidth` 只控制下拉列表的宽度匹配与虚拟滚动行为，选择框本身的宽度不变。
  Select 的 ui.select 发送本次选择的单个选项值 `{value}`，ui.search 发送 `{searchValue}`，ui.clear 发送 `{}`。
  可选 ui.change 发送完整选择值 `{value}`，单选为字符串或数值，多选/tags 为数组，清空后分别为 null 和空数组。
  四项分别绑定，取消选项也发送 change；未绑定事件时仍可本地操作。disabled 或断连时禁用。
  change 检查模式、选项、重复值和 maxCount；禁用选项只能保留下发的初始选择，不能通过事件新增。
  初始化与合法 replace 不派发事件，合法 replace 重新初始化选择，非法更新保留当前选择。
- C-23：TreeSelect 的 ui.select 发送本次选中节点的单个 `{value}`；ui.change 发送整体选择值，
  单选为字符串，multiple 或 treeCheckable 为数组，清空后分别为 null 与空数组；ui.clear 发送 `{}`。
  三项分别绑定，未绑定事件时仍可本地选择。disabled 或断连时禁用；初始化与合法 replace 不派发事件。
  节点 key 缺省取 value，搜索按 title 过滤。普通点选检查 selectable；treeCheckable 模式检查 checkable 和 disableCheckbox，两者均拒绝新增 disabled 节点，整体选择允许保留初始禁用值。
- C-24：Slider 的 ui.change 发送数值 `{value}`，拖动与键盘调整的每次有效变化都独立派发，不合并、不等待回执。
  仅在已绑定时派发；未绑定时仍可本地调整。初始化与合法 replace 不派发事件，disabled 或断连时禁用。
  数值需满足 min/max 以及 step（或 dots/marks）允许的取值。
- C-25：Tabs 仅在绑定 ui.change 时发送用户选择的 `{activeKey}`，隐藏页内容不派发其他事件。传入 `activeKey` 时，显示由服务端帧决定。未传入时，即使未绑定事件也可本地切换，本地选中项失效后回退到首个可用页签。
  禁用页签和断连时不可切换。初始化、应用新帧与自动回退均不派发事件。
  默认保留已挂载的隐藏页内容状态，destroyOnHidden 时切回后重新初始化。
- C-26：Dropdown 的触发区由子节点提供，点击或键盘展开不派发事件；菜单项选中时只为已绑定的 `ui.select` 发送 `{key}`，
  key 必须存在于 `items` 且菜单项未禁用；初始化与合法 replace 不派发事件。`items` 为空、key 重复或 label 为空时规则拒绝。
  可选 icon 与 Button 共用图标白名单（例如 `ellipsis`、`settings`），改用组件内置的纯图标 text 按钮，此时必须提供非空 ariaLabel，
  icon 与非空 children 必须且只能提供一个，空触发区或两种来源同时存在时前后端拒绝整棵树。
  展开时保留背景；选择可用项后关闭，禁用或断连时关闭且不可展开。
- C-27：FilePreview 的 file 可为 null；非空时 name/path 必填，content 与 downloadUrl 至少提供一个。
  downloadUrl 接受相对路径或 HTTP(S) URL，文本正文优先使用 content。文本 URL 的读取上限为 1 MiB，
  读取失败或内容不受支持时显示原有状态提示；切换文件时中止旧文本请求。
  图片和 PDF 分别由组件内部的原生 img/iframe 加载，不属于插件子节点。
  PDF 只接受带 token 的同源 `/file-api/download` 地址；先以 `Range: bytes=0-4` 检查响应类型为 application/pdf、
  正文以 `%PDF-` 开头，并拒绝重定向，通过后以 inline=1 创建不带 sandbox 的 PDF iframe。
  检查读取有界且切换文件时中止；该分支不改变通用 Iframe 的固定沙箱规则。
  HTML 仍按文本显示，不执行。内嵌 content 继续受通用单字段 16 KiB 预算约束。
- C-28：FileTree 在同一挂载实例中按节点保存展开、选中、滚动位置及本地宽度，合法 replace 后恢复。
  右侧分界线支持拖拽和左右方向键，调整宽度不派发插件事件；宿主外观参数仍优先。
  节点移除或类型改变时丢弃状态；clear、断连或消费者更换时沿用实例状态端口的重置规则。
- C-29：尺寸统一推荐 small/medium/large，sm/md/lg 为兼容别名并在前端准备阶段转换。
  Switch/Card 只有 small/medium 两档；Avatar 使用 `src` 指定图片地址，还接受 default（medium 的别名）与原有像素数值。
- C-30：Button 和 Text 的文案统一使用字符串 `value`，不接受 `props.children` 或节点子组件；宿主将 `value` 映射为 React 子内容。
  Text 样式对齐 Ant Design `Typography.Text`（`type`、`strong`、`italic`、`underline`、`delete`、`code`、`mark`、`keyboard`、`disabled`、`ellipsis`）；宿主 `hostStyle.style` 最后覆盖外观。
  Button 文案使用 `value`，样式对齐 Ant Design `Button` 属性（`type`、`color`、`variant`、`shape`、`size`、`danger`、`ghost`、`disabled`、`block`、`loading`、`href`、`target`、`icon`、`iconPlacement`、`aria-label`）：`color` 使用 Ant Design 预设色，`loading` 支持布尔或 `{delay}`，`href` 走 HTTP(S)/相对地址校验，`target` 需与 `href` 同时声明；纯图标按钮要求非空 `aria-label`。
- C-31：Icon 是叶子组件，只接受图标白名单中的 `name`（含 `refresh` 兼容别名），不声明子节点与事件。
  `size` 可选 small/medium/large，兼容 sm/md/lg，缺省 medium；省略 `aria-label` 时按装饰图标渲染 `aria-hidden`，
  提供时必须非空并作为可访问名称。宿主不接受白名单外的名称、任意 SVG、className 或 style。
- C-32：Box 的 `props.style` 优先于对应的顶层属性，宿主外观优先于插件样式。移除同名覆盖字段后按当前顶层属性渲染。
  `visibleFrom` 在顶层控制响应式隐藏和交互停用，插件样式不能解除断点限制。
- C-33：Switch.preference 与实例级 visible_when 使用 `{key, default}` 布尔偏好绑定；key 为非空、UTF-8
  最长 128 字节的字符串，default 必须为布尔值。可信 target.packageId 与 key 共同隔离当前客户端持久偏好。
  Switch.preference 与 checked/defaultChecked 互斥，关闭时 Switch 本身始终保留。
  实例级 visible_when 与 root 同级，由槽位宿主控制容器或 Tab，内部组件不参与；规则见主责 S_17 §2.4。
  Box 不接受 visibleWhen，visibleFrom 的响应式断点行为保持不变。
  成功持久化后更新同客户端所有挂载及同源标签页；失败保留旧值并显示本地化保存错误。
  未声明绑定时保持原有行为。此存储只用于客户端界面偏好，不提供账号同步或敏感配置存储。
- C-34：声明为 `LocalizedText` 的文案遵循同一语言选择规则，包括 Popover 的标题与文本正文、TextArea 的提示与名称。
  TextArea 的编辑值和默认值始终为普通字符串，切换语言时不翻译输入内容。
  宿主按当前界面语言选择：zh 及其地区变体使用 zh，其余沿用宿主的 en 分支；普通字符串保持逐字显示。
  语言切换即时更新文字，不重建实例、不派发业务事件，不改变开关状态或包级偏好。
  纯图标 Button 的两种语言标签均须非空；无障碍标签和显示标签使用同一选定语言。
- C-35：Checkbox 省略 label 时只显示复选框，提供时按界面语言显示文字。
  独立使用时，传入 checked 以插件最新帧为准，省略时由 AntD 管理当前挂载期间的勾选状态。
  禁用或断连时不可操作。仅为绑定的 ui.change 发送用户操作后的布尔值，未绑定不额外禁用。
  页内视图随界面语言重新挂载时，插件在 ui.ready 中决定重新绘制的值。
- C-36：插件通过 `open` 控制 Modal 的显隐。用户操作只触发已绑定的回调，弹窗不会自行关闭。
  - 默认按钮触发 Modal 的 `ui.ok` 或 `ui.cancel`。自定义底栏按钮只触发自己的 `ui.click`。
  - 父内容停用或连接断开时，弹窗隐藏，正文和底栏停止交互。重绘、隐藏和卸载均不触发确定或取消。
  - 显示条件恢复后按插件当前声明渲染。组件重建与状态保留遵循所在槽位的规则。
- C-37：Popover 将触发区与正文分开渲染。触发区中的子节点共享一个定位元素，正文各节点保留各自的交互绑定。
  - 有 `open` 时，触发开关只请求插件更新；省略时，当前挂载的气泡自行响应开关。重绘遵循所在槽位的规则。
  - 父内容停用或断连期间隐藏气泡。气泡隐藏时，正文停止派发事件，触发区仍受上级活动状态约束。

例如 Input 的 `ui.change` 接受 `{value: "北京", isComposing: false}`，
缺少 `isComposing` 或传入额外字段时，事件数据规则返回错误。
Select 与 TreeSelect 的 ui.change 用于承载整体选择值，ui.select 仍表示本次选择的单个选项。

## 限制与验证入口

规模限制复用 [`protocol/limits.ts`](../../protocol/limits.ts)；组件特有约束以目录源码为准，
例如 TreeSelect 限制 8 层与 512 项，Image 尺寸由组件规则限制。
事件 data 中的文本按单字段 UTF-8 字节数校验，默认上限为 16 KiB；
包含 action_id、args、data、node_key 和 revision 的完整 payload 序列化后按 maxFrameBytes 校验，默认上限为 256 KiB。
前后端校验完整组件树，包括 Tabs 页签、Modal 自定义底栏和 Popover 正文。隐藏的节点也计入整树的深度与节点数量限制。
Panel、Iframe、MediaSurface、ApplicationSurface、SelectItem、ModeItem 和 MenuItem 只能作为允许它们的槽位根节点。
`application.entry`、`application.sidebar.footer`、`application.menu`、`application.menu.main`、`application.background`、`application.splash`、`application.appearance`、`task.function`、`task.function.main`、`conversation.input.mode.menu`、`task.mode.menu` 与 `task.mode.main` 使用 application 范围，以当前 Web 连接为身份，不要求会话。
`application.settings` 默认 session，允许按声明显式使用 application；两种范围的实例和挂载所有权隔离，
清理会话不清理应用范围设置。其他槽位使用 session 范围。设置菜单、分类、位置及实例准入见
[设置 location 规约](../../../../../../../../extensions_v2/docs/specs/S_18_settings-location.md)。

验证入口为 `npm run test:webui-contracts`、`npm run test:webui-protocol`、
`npm run test:webui-runtime`、`npm run test:webui-events`、`npm run test:webui-renderer`
和 `npm run test:webui-components`。

## 显式打开右侧面板

页内插件的槽位声明、事件注册和完整可打包示例见[插件入门](../../../../../../../../extensions_v2/webui/README.md#编写页内-webui-插件)。

Iframe.src、srcDoc、title 的完整多语言规则和 Button.openPanel 字段以 [S_17](../../../../../../../../extensions_v2/docs/specs/S_17_webui-component-props.md) 为准。Button 继续使用 ui.click；明确成功回执后，客户端依据可信源实例派生同包右侧目标。会话范围源使用源实例的会话；application 范围源使用宿主当前会话，没有当前会话时不导航。失活源实例、未渲染目标和拒绝/未知回执不触发导航。后台 replace 不产生导航意图，关闭的插件 Tab 仅在用户显式再次打开时恢复。

Inline iframe documents and their tab titles follow the host language. An accepted explicit button action opens only a live panel owned by the same plugin and session on the calling client. Ordinary render updates never select or reopen a tab.
