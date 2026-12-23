# 系统插件界面开发

先确认目标客户端支持界面扩展。当前个人版 Web 工作台加载 WebUI，企业版不挂载这套扩展。其他客户端以实际接入情况为准。

## 确定界面效果

- 用户指定的布局、配色、信息层级和交互优先。转换时保留原版的外观和操作方式。其余部分沿用所在页面的字体、间距、控件和明暗主题。
- 按所在区域的实际宽度排版，突出主要信息和常用操作。用接近实际长度的中英文检查换行、截断和文字对比度。同一区域缺少数据时避免重复提示，数据刷新时保持布局稳定。

## 选择运行方式

| 需求 | 运行域和入口 |
| --- | --- |
| 在浏览器内处理交互、保存本地偏好，或使用页面已收到的会话事件 | 独立 `webui` 包，使用 `frontend.entry` 加载 JavaScript |
| 需要查询宿主数据、调用工具或处理接入请求 | 根据所需事件选 `agentserver` 或 `gateway`，通过 Python 的 `ops.ui.render` 更新页面 |

## 选择显示位置

入口、内容和设置可以在不同位置。按下表选择槽位，到 `jiuwenswarm/resources/extensions_v2/webui/slots.json` 核对对应条目的限制。显示条件仍不明确时，再到前端 `jiuwenswarm/channels/web/frontend/src/` 搜该槽位 ID。

| 位置 | 槽位 |
| --- | --- |
| 会话标题后、顶部操作区 | `conversation.header.title.after`、`conversation.header.actions`。可放入口，不能据此认定支持新增会话标签页 |
| 回复信息、每轮操作区 | `message.assistant.meta`、`conversation.turn.footer.actions` |
| 会话输入框上方、下方、模型选择器前 | `conversation.input.above`、`conversation.input.below`、`conversation.input.model.before` |
| 会话右侧 | `conversation.panel.right`。宿主组件用 `Panel` 作根并提供正文。嵌入网页直接用 `Iframe` 作根。两者都只能放在根节点，不能相互嵌套 |
| 左侧主导航及内容页 | `application.menu` 和 `application.menu.main` 分别声明，使用同一包、同一实例键。内容页可用普通组件树或 `Iframe` |
| 聊天输入框的模式菜单 | `conversation.input.mode.menu` 使用应用级 `ModeItem`。在 AgentServer 成员中声明选项，选中后普通 WebSocket 提问会携带 `chat_mode_option.package_id` 和 `chat_mode_option.instance_key`。Gateway 成员应仅消费属于本插件的标记。 |
| 任务模式菜单及内容页 | `task.mode.menu` 以 `ModeItem` 为根，点击后打开同包、同实例键的 `task.mode.main` |
| 应用入口、侧栏底部 | `application.entry`、`application.sidebar.footer` |
| 设置 | [`application.settings`](#接入设置页)，菜单、分组和设置项分别声明 |
| 背景、开场、桌面形态 | 参见[应用外观](gateway-development.md#应用外观) |

没有同名槽位时，再查已有槽位能否承载所需组件。例如在已挂载的会话视图中渲染 `Modal`，设置 `open: true` 和 `centered: true` 即可居中显示。收到 `ui.cancel` 或 `ui.ok` 后由插件更新开关状态。页面内的 `Tabs` 只能切换插件自己的内容。

组件属性和事件可从前端 `src/features/webui/catalog/componentCatalog.ts` 或 `jiuwenswarm/resources/extensions_v2/webui/components/` 中对应的定义查到。后端组件树校验报错时，按报错字段定位 `jiuwenswarm/extensions_v2/webui/` 下的 `schema.py` 或 `component_rules.py`。

## 接入设置页

在 `ui.items` 中单独声明 `web.slot.contribution`，槽位用 `application.settings`。设置项用 `kind: "item"`、`renderer.kind: "webui-tree"`。有双语 `title` 时宿主绘制标题，插件只渲染控件。

- **放在哪里。** `location` 填宿主的菜单和分组 ID。例如“设置 → 常规 → 显示设置”用 `{"menu":"general","section":"display"}`。其他位置查前端 `src/features/settings/modules/*/definition.ts`。需要独立分组时先声明 `kind: "section"`，再让设置项指向它。
- **对谁生效。** 跨会话通用的设置用 `scope: "application"`。收到 `ui.ready` 时按宿主给出的目标渲染，无需当前会话。声明规则见 `jiuwenswarm/extensions_v2/webui/settings.py`。
- **控制整块界面显隐。** 给 `Switch.props.preference` 绑定 `{"key":"visible","default":true}`，不同时传 `checked` 或 `defaultChecked`。受控视图每次渲染都用相同绑定，Python 用 `UiRenderInput.visible_when`，前端用 `visibleWhen`。宿主按插件在当前浏览器保存偏好。设置项本身不要跟着隐藏。
- **改变内容或行为。** 用 `ui.change` 等事件接收新值，按所需范围保存并更新受影响的视图。显隐绑定只控制整个视图是否显示。

## 独立前端插件

从模板的 `manifest.json` 保留包信息、双语展示信息和需要的 `ui` 项。将 `package.domain` 改为 `"webui"`，移除 `extensions` 和 Python 目录。顶层添加 `"frontend": {"entry": "assets/index.mjs"}`。入口为 `assets/` 内的 `.js` 或 `.mjs` 文件，其他页面资源也放在该目录。

例如在输入框上方显示一行文字。将下面的对象放入 `ui.items`。`scope` 对应槽位允许的作用范围。

```json
{
  "type": "web.slot.contribution",
  "id": "summary",
  "slot": "conversation.input.above",
  "scope": "session",
  "renderer": {"kind": "webui-tree"}
}
```

在 `assets/index.mjs` 同步导出 `register`。`viewId` 对应上面的 `id`，页面挂载后由宿主传入当前视图的操作接口。

```js
export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
    root: { component: 'Text', props: { value: { zh: '会话摘要', en: 'Conversation summary' } } },
  }), { viewId: 'summary' });
}
```

点击事件通过 `{ actionId: 'details' }` 匹配组件声明的动作。使用 `registerWsEventHandler` 订阅会话消息时，`viewId` 必须指向 `session` 视图。`ops.localStorage` 保存当前浏览器中本插件的数据。

接口见前端 `src/features/webuiExtensionsV2/extensionSdkTypes.ts`，注册逻辑见同目录的 `webuiRegistry.ts`。包校验入口为 `jiuwenswarm/extensions_v2/management/webui_package_manager.py` 的 `read_webui_package`。

## 后端渲染

1. 在 `ui.items` 声明槽位。参照[模板处理函数](../templates/system-plugin/plugin/extension.py)，收到 `ui.ready` 后渲染最新状态。会话目标使用 `session_id`，应用目标使用宿主提供的连接。忽略指定给其他包的通知。
2. 数据变化时，保持 `slot_id`、`package_id` 和 `instance_key` 稳定，更新同一视图。数据先到时保存最新值，等槽位就绪再发送。
3. 在 `events` 声明动作，如 `{"ui.click":{"id":"details"}}`。处理函数核对目标和 `payload["action_id"]`，从 `payload["data"]` 读取输入。检查 `ops.ui.render` 的返回状态，失败时保留错误信息，避免把渲染失败当成操作成功。

打开右侧面板时，`Button.props.openPanel` 引用同一会话、同一包内的面板 `instance_key`。按钮的 `ui.click` 动作 ID 用于选择处理函数。面板可提前渲染或点击时渲染，前端收到成功回执时必须能找到目标实例。

## 嵌入网页

`Iframe` 的 `srcDoc` 适合内联预览。依赖独立来源或存储时，使用 `src` 加载允许嵌入的 HTTP(S) 页面。按需声明 `props.permissions`，遵守浏览器的来源和沙箱限制。
