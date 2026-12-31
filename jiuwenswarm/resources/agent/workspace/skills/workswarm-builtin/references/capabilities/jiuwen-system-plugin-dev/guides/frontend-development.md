# 系统插件界面开发

先确认目标客户端支持界面扩展。当前个人版 Web 工作台加载 WebUI，企业版不挂载这套扩展。其他客户端以实际接入情况为准。

## 确定界面效果

- **新建插件**按“用户明确要求 > 宿主设计规范”确定界面。用户未指定风格时，沿用宿主同类页面的视觉风格和操作习惯。结合主题打磨字体层级、间距、配色和控件状态，让界面美观、层次分明。
- **转换或按 DSH 原版修改时**，遵循“用户明确要求 > 原版实际视觉与交互效果 > 宿主必要适配要求”。保留原版入口、布局、信息密度和视图联动。原版用图形表达的占比、趋势或差异，适配后也应一目了然。

按实际可用宽度排版，适配明暗主题和中英文，让用户看清重点、找到常用操作。刷新数据时，尽量保留阅读位置、选中项和展开状态。

## 选择运行方式

| 需求 | 运行域和入口 |
| --- | --- |
| 在浏览器内处理交互、保存本地偏好，或使用页面已收到的会话事件 | 独立 `webui` 包，使用 `frontend.entry` 加载 JavaScript |
| 需要查询宿主数据、调用工具或处理接入请求 | 根据所需事件选 `agentserver` 或 `gateway`，通过 Python 的 `ops.ui.render` 更新页面 |

## 选择显示位置

入口、内容和设置可以分开。先读[目标版本](source-reading.md#选择源码版本)的 `jiuwenswarm/resources/extensions_v2/webui/slots.json`，按显示位置、作用范围、容量和根组件限制选槽位。AgentServer 插件看带 `agentServer` 的条目，作用范围不明确时查 `jiuwenswarm/extensions_v2/webui/constants.py` 中的 `SLOT_SPECS`。

在原生聊天输入框的模式菜单中新增选项时，使用应用级槽位 `conversation.input.mode.menu`，在 `ui.ready` 中提交 `SelectItem` 根节点。插件提供 `label`、`value`，可用 `order` 指定顺序。通过 `ui.change` 的 `data.value` 和 `data.option` 判断当前选择。原生执行模式保持独立，业务处理与请求参数由插件决定。示例见 `jiuwenswarm/extensions_v2/webui/README.md` 的“聊天输入框的模式菜单”。

菜单和内容页分开声明时，用同一包和实例键关联。设置项见[接入设置页](#接入设置页)，应用外观见[Gateway 指南](gateway-development.md#应用外观)。

**同一插件的不同位置可以采用不同的渲染方式。** 常用入口、表单等可用宿主组件。组件难以表达所需的布局、图形或联动时，检查槽位是否支持[嵌入网页](#嵌入网页)。`agentserver` 插件也可以在支持的槽位展示包内网页。

组件属性和事件查 `jiuwenswarm/resources/extensions_v2/webui/components/` 下的对应定义或前端 `src/features/webui/catalog/componentCatalog.ts`。显示条件不清楚时，到 `jiuwenswarm/channels/web/frontend/src/` 搜槽位 ID。后端组件校验报错时，按字段查 `jiuwenswarm/extensions_v2/webui/` 下的 `schema.py` 或 `component_rules.py`。

## 复用与构建前端

在原版许可范围内优先复用原版前端，将依赖 DSH 的注册、事件和数据访问改接宿主接口。**无法整体复用时，优先保留兼容的部分**，包括组件、布局、CSS、图标、SVG、数据模型和交互逻辑。只重写无法复用的部分，仍按原版效果实现。

复杂界面不要默认简化成单文件 HTML。原版有多个页面、复杂图表、联动视图、虚拟列表、动态布局或大量交互组件时，优先评估保留原版前端工程。按职责组织数据获取与转换、页面布局、视觉样式、图表组件、状态管理和交互事件，拆分方式由实际复杂度决定。

开发时可选用适合项目的构建工具。将构建产物和运行所需资源放入插件的 `assets/`，按包内路径引用。前端工程和构建依赖留在交付目录外。

## 接入设置页

在 `ui.items` 中单独声明 `web.slot.contribution`，槽位用 `application.settings`。设置项用 `kind: "item"`、`renderer.kind: "webui-tree"`。有双语 `title` 时宿主绘制标题，插件只渲染控件。

- **放在哪里。** `location` 填宿主的菜单和分组 ID。例如“设置 → 常规 → 显示设置”用 `{"menu":"general","section":"display"}`。其他位置查前端 `src/features/settings/modules/*/definition.ts`。需要独立分组时先声明 `kind: "section"`，再让设置项指向它。
- **对谁生效。** 跨会话通用的设置用 `scope: "application"`。收到 `ui.ready` 时按宿主给出的目标渲染，无需当前会话。声明规则见 `jiuwenswarm/extensions_v2/webui/settings.py`。
- **控制整块界面显隐。** 给 `Switch.props.preference` 绑定 `{"key":"visible","default":true}`，不同时传 `checked` 或 `defaultChecked`。受控视图每次渲染都用相同绑定，Python 用 `UiRenderInput.visible_when`，前端用 `visibleWhen`。宿主按插件在当前浏览器保存偏好。设置项本身不要跟着隐藏。
- **改变内容或行为。** 用 `ui.change` 等事件接收新值，按所需范围保存并更新受影响的视图。显隐绑定只控制整个视图是否显示。

## 独立前端插件

从模板的 `manifest.json` 保留包信息、双语展示信息和需要的 `ui` 项。将 `package.domain` 改为 `"webui"`，移除 `extensions` 和 Python 目录。顶层添加 `"frontend": {"entry": "assets/index.mjs"}`。入口为 `assets/` 内的 `.js` 或 `.mjs` 文件，其他页面资源也放在该目录。

在 `ui.items` 中声明视图，普通槽位需显式填写允许的 `scope`。例如，以下视图作用于当前会话。

```json
{
  "type": "web.slot.contribution",
  "id": "summary",
  "slot": "conversation.input.above",
  "scope": "session",
  "renderer": {"kind": "webui-tree"}
}
```

入口模块同步导出 `register`，注册时的 `viewId` 与上面的 `id` 一致。

```js
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
    root: { component: 'Text', props: { value: { zh: '会话摘要', en: 'Conversation summary' } } },
  }), { viewId: 'summary' });
}
```

点击事件通过 `{ actionId: 'details' }` 匹配组件声明的动作。使用 `registerWsEventHandler` 订阅会话消息时，`viewId` 必须指向 `session` 视图。`ops.localStorage` 保存当前浏览器中本插件的数据。

原生请求需要附带业务值时，在已挂载的视图处理函数中使用 `await ops.requestParams.set('chat.send', ['extension_params', 'example.report'], { max_items: 3 })`。数组保留命名空间中的点，字符串路径 `'a.b'` 表示嵌套字段。对相同方法和路径调用 `delete` 清除。会话值应在 `session` 视图中设置，`application` 视图会影响本页所有会话。绑定随视图或连接上下文结束而清除。不要传凭据。其他 RPC 需单独确认服务端支持，详见 `jiuwenswarm/extensions_v2/webui/README.md` 的“为原生 RPC 提供动态参数”。

接口见前端 `src/features/webuiExtensionsV2/extensionSdkTypes.ts`，注册逻辑见同目录的 `webuiRegistry.ts`。包校验入口为 `jiuwenswarm/extensions_v2/management/webui_package_manager.py` 的 `read_webui_package`。

## 后端渲染

1. 在 `ui.items` 声明槽位。参照[模板处理函数](../templates/system-plugin/plugin/extension.py)，收到 `ui.ready` 后渲染最新状态。会话目标使用 `session_id`，应用目标使用宿主提供的连接。忽略指定给其他包的通知。
2. 数据变化时，保持 `slot_id`、`package_id` 和 `instance_key` 稳定，更新同一视图。数据先到时保存最新值，等槽位就绪再发送。
3. 在 `events` 声明动作，如 `{"ui.click":{"id":"details"}}`。处理函数核对目标和 `payload["action_id"]`，从 `payload["data"]` 读取输入。检查 `ops.ui.render` 的返回状态，失败时保留错误信息，避免把渲染失败当成操作成功。

打开右侧面板时，`Button.props.openPanel` 引用同一会话、同一包内的面板 `instance_key`。按钮的 `ui.click` 动作 ID 用于选择处理函数。面板可提前渲染或点击时渲染，前端收到成功回执时必须能找到目标实例。

## 嵌入网页

在支持的槽位用 `Iframe` 作根组件，提供 `title`。`srcDoc` 适合内联预览，`src` 用于加载包内网页或允许嵌入的 HTTP(S) 页面，两者选一。嵌入页需自行适配宿主主题和语言，按需声明 `props.permissions`，遵守来源和沙箱限制。

AgentServer 插件可将页面和静态资源放在 `assets/`。例如，`await ops.ui.asset_url("index.html")` 返回包内 `assets/index.html` 的访问地址，可直接用作 `src`。需要动态生成文件时，查目标版本 `jiuwenswarm/extensions_v2/webui/resources.py` 中的资源发布和释放规则。
