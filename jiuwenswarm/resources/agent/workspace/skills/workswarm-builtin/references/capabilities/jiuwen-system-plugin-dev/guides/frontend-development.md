# 系统插件界面开发

先确认目标客户端支持界面扩展。当前个人版 Web 工作台加载 WebUI，企业版不挂载这套扩展。其他客户端以实际接入情况为准。

## 选择运行方式

| 需求 | 运行域和入口 |
| --- | --- |
| 在浏览器内处理交互、保存本地偏好，或使用页面已收到的会话事件 | 独立 `webui` 包，使用 `frontend.entry` 加载 JavaScript |
| 需要查询宿主数据、调用工具或处理接入请求 | 根据所需事件选 `agentserver` 或 `gateway`，通过 Python 的 `ops.ui.render` 更新页面 |

## 选择显示位置

从 `jiuwenswarm/resources/extensions_v2/webui/slots.json` 查槽位 ID、`scopes`、数量和根组件限制。组件属性与事件见 `jiuwenswarm/channels/web/frontend/src/features/webui/` 下的 `catalog/componentCatalog.ts` 和 `catalog/components/`。

| 位置 | 槽位 |
| --- | --- |
| 会话输入框上方、下方 | `conversation.input.above`、`conversation.input.below` |
| 会话右侧 | `conversation.panel.right`，根组件为 `Panel` 或 `Iframe` |
| 应用菜单及内容 | `application.menu`、`application.menu.main`，后者使用 `Iframe` |
| 应用入口、侧栏底部、设置 | `application.entry`、`application.sidebar.footer`、`application.settings`。设置项另需声明类型和位置 |
| 背景、开场、桌面形态 | 参见[应用外观](gateway-development.md#应用外观) |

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
3. 组件有交互时，在 `events` 声明动作，如 `{"ui.click":{"id":"details"}}`。处理函数按目标与 `payload.action_id` 区分操作，从 `payload.data` 读取输入。

## 嵌入网页

`Iframe` 的 `srcDoc` 适合内联预览。依赖独立来源或存储时，使用 `src` 加载允许嵌入的 HTTP(S) 页面。按需声明 `props.permissions`，遵守浏览器的来源和沙箱限制。
