---
id: S_01_webui_plugin_host
title: WebUI 插件宿主契约
type: S
author: xiaoyao42
author_email: xiaoyao42@huawei.com
modules: [extension-webui, web-channel, web-ui]
files:
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/webui_startup.py
  - jiuwenswarm/channels/web/frontend/src/features/webui/
  - jiuwenswarm/channels/web/service_requests.py
  - jiuwenswarm/channels/web/frontend/vite.config.ts
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/
  - jiuwenswarm/channels/web/frontend/src/features/chatTimeline/
  - jiuwenswarm/extensions_v2/management/webui_package_manager.py
  - jiuwenswarm/extensions_v2/webui/
---

# WebUI 插件宿主契约

## 发布与启动

WebUI 包声明 `package.domain = "webui"`。包根包含 `manifest.json` 和 `assets/`，槽位贡献使用 `ui.apiVersion = 1`。交互包必须提供 `frontend.entry` 指向的浏览器 ESM 和同步 `register(registrar)`。仅提供静态外观且无交互项的包可省略 `frontend`。普通安装、内置安装和在线升级遵循 V2 包管理规则。

发布器在 `/webui/releases/<digest>/index.json` 保存不可变索引，记录资源清单、摘要、代次和依赖。Web 服务在读取资源时核对当前启用状态、代次、版本及文件内容。桌面启动描述只接受本次服务启动的发布。清单尚未发布时，Web 客户端向部署前缀下的 `/webui/current.json` 请求本轮描述。`Prefer: wait=15` 允许服务端等待 15 秒，204 表示仍待发布，已提交的空发布有独立索引。内置冲突先于插件执行，企业登录及专用窗口沿用各自入口。

每个应用页面只创建一套 Runtime、Registry 和 EventBus。启动阶段按同一索引和依赖顺序提前注册选中的开场、前置入口及依赖。完整发布复用未换代的激活实例，子集不撤销其他包。工作台首次取得服务配置后加载普通视图和设置，连接就绪、恢复及收到 `webui.publication.changed` 后重新检查发布。

应用启动或发布检查读取的清单都通过页内 EventBus 的两个宿主 Handler 生效。`extension.plan` 读取已发布索引，按包版本、发布的 activation 和依赖决定哪些已注册的包可以复用。显式重载、包的已发布声明或静态资源哈希改变时，发布器按依赖顺序更新目标包和直接、间接依赖者的 activation。内容、依赖都未变化的包在冷启动后沿用同一代次。读取发布索引时逐包校验，并拒绝重复包 ID。`extension.apply` 导入新模块，检查在途调用和依赖，完成本页的注册、替换和释放。更新的发布请求会取消旧计划。宿主调用这两个管理事件。插件通过 Registrar 登记业务事件。同级公共消息处理函数按发布索引中的包顺序执行，同包按登记顺序执行，模块导入完成的先后不影响顺序。

### 身份和开场

主页面 HTML 的启动描述携带当前发布的静态身份候选 `identities`。Python Web 服务直接注入该描述，Vite 开发服务在每次生成主页面时通过 `GET /webui/current.json?view=first-paint` 读取同一份描述。该请求不等待发布，响应禁止缓存。发布待定时描述为空对象或仅包含部署前缀，内置冲突时不提供身份候选。普通 `/webui/current.json` 查询保持原有语义。首屏等待画面可以在刷新时再次显示，不消耗或重置独立开场的播放机会。

`manifest.appearance` 提供静态外观，路径相对包根。动态视图用 `ops.assets.url` 取得当前包的发布地址，调用 `ops.appearance.apply` 替换指定部件。同包设置视图仅在本包外观声明已挂载时可更新外观。撤回动态值后恢复静态部件。选中整个 `identity` 后不从落选主题拼接字段。

WebUI 身份支持 `name`、`logo`、`favicon`、`sidebarLogo` 以及静音等待画面 `splash`。画面包含 `kind`（`image` 或 `html`）、`src`，以及可选的 `layout`（`center` 或 `viewport`）、双语 `label` 和 `poster`。静态名称可用双语对象或兼容字符串，动态名称为字符串。静态 `identity.appIcon` 可声明平台图标资源，宿主校验后不用于运行时外观或替换系统图标。身份持久化必须匹配原贡献的版本和激活代次。缺失的展示字段沿用宿主默认值。Gateway 的身份协议保持原有字段。

`application.splash` 是独立开场。贡献项可在 `splash` 同级声明 `startup` 列表。每项包含唯一 `id`、包内 HTML `src`、`policy`（`session`、`daily` 或 `version`），可附带 `poster` 和 `audio`。插件通过 `ops.splash.select({intent, id, enabled, sound, volume?, policy?})` 指定下次选择。音量范围为 0 至 1，默认 1。定向交互使用 `select`，初始化使用 `restore`。冲突返回 false，校验或存储失败抛错。`id: null` 仅撤销本包，`enabled: false` 保留选择并停播。

- 浏览器宿主按源保存提供者的包 ID、激活代次、选项 ID 和启用状态。插件在 `ui.ready` 中从自身设置决定播放频率、媒体和声音。自动恢复不覆盖其他包或同代的不同选择。同包换代时，首屏视图仅可接替启动检查开始后未变化的旧记录。只有完整发布生效才清理仍未变化的退役记录。发布待定、加载失败及损坏的索引不触发清理。损坏的选择只能由用户主动替换。
- 桌面应用在当前数据根下保存开场选择和插件偏好。没有已保存的有效资源时沿用桌面加载页。后续启动可根据上次发布的包代次和资源摘要，在 Web 就绪前显示已保存的等待画面或播放已选开场。媒体页在独立会话的沙箱内运行，媒体上下文提供角色、静音状态和音量。主进程与 Web 共享一次启动标识，等待下一页绘制后释放启动层。没有预置媒体时仍支持 Web 动态开场。

用户选择优先于默认排序。每次启动最多自动尝试一个开场，刷新和重连不会重播。仅声明静态外观不推迟工作台挂载。开场展示超时只结束本次播放机会。入口与开场共用的依赖按入口所需模块处理。入口模块加载成功后，独立开场模块另计 1.5 秒，不与入口的 15 秒加载时限叠加判断。开场超时不能使已就绪的入口失效。完整阶段复用同一代次在途的导入，先注册独立包。迟到模块及其依赖者只能在发布仍有效时继续注册普通功能。前置阶段不等待工作台的外观视图。

### 工作台入口

`application.entry` 默认使用原有欢迎弹层。仅 WebUI 贡献项可以显式设置 `entryMode: "beforeWorkspace"`。每次加载页面都重新选择，只有唯一候选生效。该入口单独显示，工作台、工作台连接及远程开场与外观请求在放行后启动。没有候选、多个候选或技术加载失败时进入原生工作台。业务登录失败时插件保留操作界面。首次初始化正常结束却没有渲染、清空或进入意图时按技术失败处理。入口首帧显示前保留等待画面。主动清空、首次初始化无响应、当前挂载的进入请求被取消或无法核对发布时显示重试。清空视图与等待时间均不代表完成登录。

仅当前挂载入口的 `ui.ready` 和定向交互处理函数可在调用期间使用 `await ops.workspace.enter()`。公共消息不继承此权限。进入前核对当前发布、入口与依赖代次及挂载状态。无关包变化不打断登录。核验成功即接受、撤销入口操作权限并切换工作台，不等待处理函数返回。插件自行管理业务状态，注销时先清理本包状态，再以 `ops.page.reload({path: "/chat/new"})` 刷新站内页面。宿主保留部署前缀。仅活动视图的定向点击或选择操作可请求刷新，公共消息与转发链不继承此权限。入口不授予系统认证或原生服务连接权限。

### 工作台首屏

- 工作台首次挂载浏览器插件的 `application.appearance` 视图时，`ui.ready` 的 `ops.page.workMode` 为当前工作模式。用户切换模式时，宿主按现有视图生命周期重新挂载，插件在新一轮 `ui.ready` 中提交该模式的外观。
- `application.appearance` 与 `application.background` 在入口放行时开始准备，无入口时随页面启动，与工作台配置和开场并行。放行核验、首屏和完整加载复用同一发布的索引及校验结果。核验期间收到更新须在原时限内复核；入口或依赖换代不放行，无关包更新不撤销有效入口。后续新发布优先，迟到的子集不能覆盖完整结果。
- 同一发布中的同代包共享在途导入、注册成功或失败结果；独立分支并行，依赖注册成功后才执行消费者模块。已确认失败的包及其失效依赖者不提供静态外观，纯资源包和仍在加载的声明保留。配置就绪后才开放普通视图，已入选的首屏视图不因完整加载而重挂载。
- 本地首屏准备共用 3 秒预算。空发布、只有普通视图时不为无关的外观回执增加等待。外观视图完成 `ui.ready` 后，以 Runtime 当前生效的吉祥物、品牌图标、表面背景图为准；预热和放行复用同一图片的解码，换图、卸载或等待结束时释放失效任务，不持久化整个外观。
- 同槽背景按既有视图顺序开放，不让模块下载速度改变登记顺序。实际选择仍以服务端优先和页内首次登记规则为准。只等待当前选中媒体的首画面、海报或确认无图，隐藏背景的回执不参与。清空、卸载、换源或重试后重新判断，旧结果不能放行新媒体。预算到期允许可用候选显示，仍有效的迟到贡献正常生效，不重新遮挡工作台。

## 聊天输入框的模式选择

聊天面板从应用级槽位 `conversation.input.mode.menu` 收集两个域的 `SelectItem`。浏览器保存扩展项的稳定实例地址，原生执行模式仍由会话状态管理。新建会话或刷新后，只有匹配且可用的实例能恢复选中；用户手动选择原生项会清除该偏好，即使底层模式没有改变。当前已选实例被禁用、隐藏或移除时显示原生模式。选择通知见 [S_17](../../../../../../jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md)。通知回执不参与选择决策。

## 原生 RPC 的动态参数

工作台页内插件在已挂载的 `session` 或 `application` 视图处理函数中使用 `await ops.requestParams.set(method, path, value)` 和 `await ops.requestParams.delete(method, path)`。操作成功表示已更新本页内存。插件决定业务值和生效条件，操作本身不发请求，不写入偏好、历史或排队任务。草稿、工作台前置入口、关闭通知、公共消息和已结束的回调没有写入权限。

1. **目标与取值。** `method` 按完整 RPC 名匹配，不接受通配符。路径相对 `params`，字符串按点分段，数组按字面键寻址。最多 8 段，拒绝空段、首尾空白、控制字符、非法 Unicode 和原型相关键。中间节点为普通对象，数组只作为值使用。宿主复制有限 JSON 值，`null` 是值。每个方法在同一作用范围内合并后的附加参数最多 16 KiB UTF-8 JSON，顶层字段的值从深度 0 起最多 8 层。
2. **归属与冲突。** 包身份来自视图激活实例。会话绑定只匹配原生请求的同一 `session_id`，应用绑定覆盖本页该方法的所有会话及无会话请求。同一激活实例可在相同范围更新或删除自己的精确路径，删除不存在的路径无副作用。重叠范围内其他写入者的同名目标、父子路径冲突均以 `BINDING_CONFLICT` 拒绝。无效输入、超限或冲突保留旧值。协议、身份、路由、模型及聊天控制等保留字段即使缺省也不能写入。原生叶子键和非对象祖先优先，冲突的附加项不写入，其他键独立组装。
3. **发送与释放。** WS 请求、WS 单向发送和 HTTP RPC 在等待连接前确定上下文，在实际发送时取该上下文的当前值。HTTP 按原有 REST 映射发送 JSON 或查询参数，GET 的对象及数组序列化为 JSON 字符串，`null` 省略。原有请求头、`request_context`、超时和流式回执语义不变。写入时绑定的视图或实例生命周期结束、包失活、断连、重连或 Gateway 客户端上下文失效时清除相应值。旧调用不能写入新上下文。已经发出的请求不受后续更改影响。
4. **聊天。** `chat.send` 的 `extension_params` 按命名空间写入对象，禁止替换整个集合。合入原生集合后若超过 16 KiB，保留原生集合。挂接、回答、激活确认、显式补充、内部来源和空查询恢复等控制请求不追加参数。用户文本、服务端处理范围和最终校验见 [S_24](../../extensions_v2/S_24_chat-params.md)。其他方法是否接受及消费附加字段由对应的服务端契约决定。

本接口不修改 Gateway 的客户端声明或插件的独立服务请求，也不改变可调用的 RPC 和访问权限。使用示例见[页内插件开发指南](../../../../../../jiuwenswarm/extensions_v2/webui/README.md#为原生-rpc-提供动态参数)。

## 单次 HTTP 服务请求

WebUI 插件在 `manifest.json` 的 `frontend.services` 中按 ID 声明服务。每个服务只包含 `http` 和可选的 `requestBindings`，绑定只接受 `phase: "http"`。发布器校验协议、端口、路径前缀和绑定目标后向发布索引写入 `services`。未声明服务的插件不受影响。不接受旧字段 `nativeServices`，不声明长连接或错误映射。

个人版桌面窗口和本机浏览器中，已挂载视图的处理函数可调用 `await ops.services.request(serviceId, request)`，包括工作台前入口。前端只从发布索引提取服务名，包 ID、版本、激活代次来自当前视图。公共消息不继承请求权限；处理函数结束后不能再发起请求，处理函数结束、视图卸载或调用取消后不交付迟到结果。

请求由同源的 Python Web 接口 `POST /ws/webui-service/requests` 转发，不依赖 Gateway 连接。Web 服务在发送前和交付结果前核对已提交的发布及桌面启动会话，网络访问期间不持有发布锁。只对命中路径写入本次凭据，未绑定的查询字段保持原样；不登记连接、不保存凭据、不跟随重定向、不自动重试。已到达设备的操作无法撤回。

设备状态码作为数据传递，宿主请求成功时返回 HTTP 200 和 `X-WebUI-Service-Response`，插件收到 `{ status, body }`，由插件判断业务结果。宿主拒绝或转发失败与设备状态码分开处理。同源插件共享页面信任边界。声明示例及参数限制见[插件开发指南](../../../../../../jiuwenswarm/extensions_v2/webui/README.md#单次-http-服务请求)。

## 会话提问与时间线定位

个人版聊天页的宿主向 `conversation.panel.right` 槽位的页内会话视图提供 `ops.conversation`；其他宿主挂载的视图不提供。两项能力都只作用于调用它的视图所在的会话，宿主以 `ops.page.sessionId` 为唯一依据，插件不能指定其他会话。

1. **读取提问。** `await ops.conversation.queries()` 返回当前会话已加载的全部用户提问，按消息顺序排列，包含尚未发布到时间线的历史批次。每项为 `{ key, id, text, timestamp, historyBatchSeq?, attachments, supplemental, active? }`：`key` 等于该提问在时间线中的行标识；`text` 为空白折叠并截断到 120 个字符的预览；`historyBatchSeq` 缺省表示实时消息；`attachments` 为随消息发送的图片与文件数量；`supplemental` 表示它是对执行中任务的补充输入；`active` 为 true 表示它是当前阅读位置对应的提问（时间线里最后一个位于视口上沿以下的提问），没有对应的提问时各项都不带该字段。收录规则与时间线一致：斜杠命令输出、心跳自动轮次、跨会话后台请求、A2UI 客户端事件、仅用于恢复任务进度的记录以及工具交付的结果不属于提问。
2. **定位。** `await ops.conversation.reveal(key)` 让当前会话的时间线滚动到 `key` 对应的行并短暂高亮，成功返回 `true`。`key` 不是当前会话的提问时返回 `false`，视口与历史发布进度都不变。目标行位于尚未发布的已加载历史批次时，宿主先按单批发布的节奏把历史发布到该批次，再滚动。定位只改变历史发布进度、视口位置和一个短暂的高亮状态，不修改消息或会话事实，也不触发向服务端抓取更多历史。
3. **作用域与失败语义。** 应用视图、草稿视图以及宿主未提供该能力的会话视图调用任一方法时抛出 `WebUI operation is unavailable in the current context`，与其他宿主能力一致。处理器结束后 `ops` 失效，沿用现有规则。

宿主通过既有会话事件通道投递两种合成帧，插件都用 `registrar.registerWsEventHandler(name, handler, { viewId })` 订阅，投递规则与真实会话帧相同，区别在于：帧由宿主产生，不经过 WebSocket，也不依赖连接状态；`ui.ready` 成功后开始投递，视图卸载或切换会话后停止。

- `conversation.queries`：当前会话的提问集合变化（新增用户提问或写入历史批次）时投递，助手回复的流式正文增量不触发；`payload` 为 `{ session_id, revision }`，`revision` 在该会话每次变化时增大。
- `conversation.current_query`：当前阅读位置对应的提问变化时投递；`payload` 为 `{ session_id, key }`，`key` 是该提问的行标识，没有对应的提问时为 `null`。插件应重新调用 `ops.conversation.queries()` 读取带 `active` 的列表。

使用示例见[插件开发指南](../../../../../../jiuwenswarm/extensions_v2/webui/README.md#列出并定位当前会话的提问)。
