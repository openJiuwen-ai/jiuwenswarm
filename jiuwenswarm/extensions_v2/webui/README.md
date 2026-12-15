# WebUI 插件交互

完整组件属性统一维护在 [S_17 Props 权威规约](../docs/specs/S_17_webui-component-props.md)，覆盖全部字段、默认值、嵌套结构、事件和受影响功能。
插件声明、后端校验与前端渲染都遵循该文件；变更先更新规范，再同步三端和调用方。本文保留使用示例，不另行定义属性全集。

Button 和 Text 的文案字段统一为字符串 `value`，不接受 `props.children`；适配器将 `value` 渲染为 React 子内容。节点级 `children` 仅用于允许嵌套的容器组件。

插件通过 `ops.ui.render` 发布树，并用节点上的 `events` 绑定业务动作。例如：

```python
RenderNode(
    "Button",
    {"value": "刷新"},
    events={"ui.click": {"id": "refresh", "args": {"section": "summary"}}},
)
```

这只声明视图与动作，组件是否能显示取决于宿主是否已接入对应渲染器。
插件端校验支持 21 种目录组件（含 `Avatar`、`FileTree`、`FilePreview`、`Dropdown` 与 `Icon`）。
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
`value` 和 `defaultValue` 用于初始化编辑值，合法 replace 会重新初始化草稿，
下行帧校验失败则保留当前输入。disabled、readOnly 或断连时不发送 change。

`ui.press_enter` Handler 收到 `{value}`，取按下 Enter 时的当前编辑值，允许空字符串。
它与 change 独立绑定，可以只声明 Enter；组合输入期间用于确认候选词的 Enter 不触发提交。
disabled、readOnly 或断连时不发送 Enter，每次有效提交独立发送，不等待上一次回执。

需要响应输入框点击时可绑定 `"ui.click": {"id": "city.inspect"}`，Handler 收到当前编辑值 `{value}`。
只读输入仍允许点击；禁用或断连时不发送，未绑定 click 时只保留输入框的默认点击行为。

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

选择框可以同时绑定选择、搜索和清空动作：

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

选择框默认与下拉列表等宽。在窄工具栏里可设 `popupMatchSelectWidth: false`，让列表按选项内容展开。此时 Ant Design 会关闭虚拟滚动。

三项分别发送 `{value}`、`{searchValue}` 和 `{}`，可以按需省略绑定。
多选时 select 仍发送本次选中的单个选项值。可选绑定 `"ui.change": {"id": "city.change"}`
接收完整选择值 `{value}`，包含取消选项和清空；单选为字符串或数值，清空为 null，多选/tags 为数组。
value 优先于 defaultValue；合法 replace 重新初始化选择。禁用或断连时不可操作。

组件 size 统一推荐 small/medium/large，兼容 sm/md/lg；Switch/Card 只有 small/medium，
Avatar 使用 `src` 指定图片地址，额外兼容 default 和像素数值；Icon 同样使用 small/medium/large。
Text 样式对齐 Ant Design `Typography.Text`（`type`、`strong`、`italic`、`underline`、`delete`、`code`、`mark`、`keyboard`、`disabled`、`ellipsis`）；Button 样式对齐 Ant Design `Button`（`type`、`color`、`variant`、`shape`、`size`、`danger`、`ghost`、`disabled`、`block`、`loading`、`href`、`target`、`icon`、`iconPlacement`、`aria-label`）：`color` 含 13 个预设色，`loading` 支持布尔或 `{delay}`，`href` 走 HTTP(S)/相对地址校验，`target` 需与 `href` 同时声明。纯图标按钮要求非空 `aria-label`。
Avatar 可通过 props.children 声明文本，通过 style.backgroundColor/color/fontSize 声明原生样式；颜色接受 3/4/6/8 位十六进制形式，fontSize 为 1–4096 数值像素，gap 为 0–4096。图像优先与图像失败后的文本显示由 AntD 处理；允许空头像，不接受 name，宿主不生成首字母或配色。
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
交互只通过 `events` 声明 `ui.click`、`ui.change`、`ui.press_enter`、`ui.select`、`ui.search`、`ui.clear`。
Handler 从 `payload["data"]` 读取事件数据；单个节点不再支持 action 声明。
下行帧的 schema_version 为 1。

`application.entry` 为应用范围，以当前 Web 连接为身份，不要求会话。首次访问时挂载，ready 被接受后保存浏览器访问标记，后续刷新跳过；clear 或失败关闭入口。`application.sidebar.footer`、`application.menu`、`application.menu.main`、`task.function` 与 `task.function.main` 同样使用应用范围；菜单和任务入口及其页面在空对话中可用，切换会话保持实例。应用范围槽位的 Handler 中 `ops.session_context` 为 `None`，插件应使用 `session_id=""`（或直接复用 `request.target.session_id`）且不得显式指定 `scope="session"`；旧版按会话作用域编写的 `application.menu` 插件如强依赖 `ops.session_context` 或显式 `scope="session"` 需同步迁移并重载。其余槽位默认使用真实会话，设置槽位也允许显式应用范围。文件组件与请求校验、回执见
[F_07](../docs/features/F_07_ui-contributions.md)。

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

### 品牌启动图

品牌清单中的 `brand.splash` 指向包内 `assets/` 的启动图片。省略 `brand.splashLayout` 时，宿主显示有限尺寸的图片和双语提示。归档包中的 `brand.splashProgress` 字段会被忽略。

设 `"splashLayout": "viewport"` 并让 `brand.splash` 指向自包含的 SVG，即可提供整屏画面。插件在 SVG 中决定背景、图文布局，以及是否显示等待动画。Electron 在 WebUI 启动前显示打包的素材。Web 首个 HTML 和 React 显示当前工作区已发布的品牌素材。SVG 可用 `#zh`、`#en` 选择画面语言，以 `#zh-reduced-motion`、`#en-reduced-motion` 响应系统的减少动态效果偏好。请内嵌所需素材，SVG 以图片模式加载时无法执行脚本或读取外部资源。

`brand.title` 保持双语，用于窗口和浏览器标题。`brand.splashLabel` 在整屏模式中作为双语图片描述，整屏里可见的文字由 SVG 绘制。入口首次渲染、获准工作台或错误页提交时，宿主撤下启动图。

构建桌面应用时可从品牌 ZIP 提取静态素材，供操作系统和 Electron 的启动页面使用。进入 WebUI 后，只应用当前工作区已安装、启用且成功发布的品牌。同一工作区有多个已生效的品牌时，按首次发布的安装顺序取最后一个。升级或重启保持原顺序。停用或卸载当前品牌后，显示前一个仍启用的品牌。都没有时使用 WorkSwarm 外观。通过「我的扩展」停用或卸载插件不会更改安装好的桌面应用图标。

### 首次绘制与组件事件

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

[槽位目录](../../resources/webui/slots.json)以 `id` 标识槽位，`scopes` 给出该槽位允许的作用范围。侧栏底部的 `application.sidebar.footer` 使用 `application`，输入区上方的 `conversation.input.above` 使用 `session`，进入已有会话才会挂载。目录里的 `rootComponents` 描述可用的根组件，`strictRoot` 表示必须使用列出的类型，`declarationOnly` 表示该槽位接收声明。组件与事件详见 [S_17](../docs/specs/S_17_webui-component-props.md)。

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
| `Unknown WebUI frontend field` | `frontend` 中只写 `entry`。 |
| `WebUI asset is missing or has an unsupported format` | 入口确实存在于 `assets/`，后缀是 `.js` 或 `.mjs`，路径与大小写一致。 |
| `Unsupported WebUI contributions` | 使用数字 `ui.apiVersion: 1`，`ui.items` 为数组。 |
| `Invalid WebUI slot contribution`、`Invalid WebUI slot scope` | 核对 `type: "web.slot.contribution"`、槽位 ID 及 `scope`。 |
| `Invalid WebUI slot renderer`、`settings items require the webui-tree renderer` | 给普通视图和设置项添加 `renderer: { "kind": "webui-tree" }`。菜单和分组省略 `renderer`。 |
| `invalid settings location` | 核对设置菜单、分组和设置项的 `location`，插件声明的父节点使用 `包 ID::声明 ID`。 |
| `zip must contain manifest.json at its root or below one or two unambiguous wrapper directories` | 按上述命令打包，验证包根包含 `manifest.json`。 |

如果包已安装但控件未出现，先检查当前槽位是否已挂载。浏览器控制台里的 `Invalid WebUI ready registration` 表示 `viewId` 与清单中的视图或设置项 ID 对不上。

### 会话 WebSocket 消息

在 `ui.items` 声明 `scope: "session"` 的视图 `weather`，在包入口登记首帧和会话 WS 事件。下例展示每轮 token 合计。

```js
export function register(registrar) {
  const target = { viewId: 'weather' };
  registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({
    root: { component: 'Text', props: { value: { zh: '等待读数', en: 'Waiting for usage' } } },
  }), target);

  registrar.registerWsEventHandler('chat.usage_summary', (frame, ops) => {
    const total = frame.payload.usage?.total_tokens;
    if (!Number.isSafeInteger(total) || total < 0) return;
    return ops.ui.render({ root: { component: 'Text', props: { value: String(total) } } });
  }, target);
}
```

`registerWsEventHandler(eventName, handler, { viewId })` 按完整事件名和挂载会话匹配。每个会话视图可订阅多种事件，每种登记一次。回调的 `frame` 是 Web Client 解析后的只读 WebSocket 事件帧。插件按实际协议从 `frame.payload` 读取字段。远端会话的 `frame.payload.session_id` 是带服务归属的会话键，例如 `work:web_abc`。每帧独立交给插件，同一请求 ID 下可以有多帧。宿主在首帧显示或显式清屏后，按接收顺序投递该视图挂载以来收到的会话事件。会话属于已认证的远端原生连接时，同样使用该连接。

回调可使用当前挂载的 `ops.page` 和 `ops.ui.render`。异步处理应返回 Promise，将 `ops.page.signal` 传给可取消的操作。回调结束、连接失效、切换会话、卸载或停用时，本次写权限结束。每个挂载最多容纳 64 帧等待或执行的消息，满时丢弃新到消息。


仅声明外观的插件使用槽位目录中的 `application.appearance`。本例聚焦页面交互，其他已交付接口可在[页内宿主类型](../../channels/web/frontend/src/features/webuiExtensionsV2/extensionSdkTypes.ts)中查询。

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
- 调用者的范围决定可以添加到哪里：应用作用域的视图只能给应用槽位添加，会话作用域的视图可以给本会话的会话槽位和应用槽位添加。插件不能操作其他包或其他会话的实例。
- 回复位置（`message.assistant.meta`、`conversation.turn.footer.actions`、`conversation.session.content.after`）的 `instanceKey` 必须是当前会话正在显示的助手回复的 `requestId`。设置位置（`application.settings`）的 `instanceKey` 必须是本包声明的设置项键。回复的编号不需要查询：回复位置的视图收到 `ui.ready` 时，`ops.page.instanceKey` 就是这个视图所在回复的编号。
- 不带 `target` 的请求作用于收到这次调用的实例。`target` 只表示画到哪个实例，不决定实例保留多久。`ops.page.viewId` 和 `ops.page.instanceKey` 给出这个实例的声明视图和键。
- `visibleWhen: { key, default }` 让实例跟随客户端偏好，与 `Switch` 的 `preference` 使用同一份偏好。偏好关闭时实例收起并让出显示名额，实例和最新帧保留；重新打开后直接显示最新帧。
- `clear` 只接受 `mode` 和可选的 `target`。带 `root`、`visibleWhen`、`windowRole`、额外字段的 `target`，或使用字符串 `target` 的请求都会被拒绝，已有画面保持不变。
- 新实例要占用槽位的显示名额；每个应用范围或会话最多同时保留 32 份页内插件自行添加的实例，视图在宿主给它的位置上画出的画面不计入（回复位置上按回复标识的画面属于这一类），被偏好隐藏的也计入。名额已满时 `await ops.ui.render(...)` 以错误结束，`error.code` 为 `SLOT_FULL` 或 `INSTANCE_LIMIT`；更新或清除已有实例不受名额限制。只有报错提示的记录不占名额，会给正常画面让位。
- 视图自己的画面（不传 `target`，或 `target` 就是宿主给这个视图的位置）不受名额限制：位置被后端画面占着时，它排在后面等待，位置空出来就显示。后端画面优先显示。
- 位置空出名额不会带来新的 `ui.ready`，下一次通知在位置再次出现时发出。
- 目标位置没有显示时（例如设置页还没打开，或者设置页显示的是另一项），`render` 被拒绝，`error.code` 为 `TARGET_UNMOUNTED`。插件记住这个实例，等位置出现、收到 `ui.ready` 后再提交。后端插件下发的画面不受这条限制，这是保留下来的差异。
- `ApplicationSurface` 显示的页面必须是本包发布的：可以是服务端为本包发布的资源，也可以是随本包发布到前端的页面。两类插件用同一条规则，都不能显示其他包的页面。
- 实例在自己的回调里清除自己后，宿主不再执行这次调用后续的渲染。需要同时清理其他实例时，先清理它们，最后清除自己。

插件自己的记录只保存在当前页面内存中，刷新页面后需要重新添加。删除会话或停用所属包时，宿主释放对应的实例。

### 页内插件的生效时机

工作台首次取得服务配置后加载普通页内插件。若读取失败，用户可以只重试加载插件，当前页面和草稿会保留。插件应在收到 `ui.ready` 后绘制视图。

每次启动最多自动尝试一个 `application.splash`。宿主按本轮 WebUI 声明的 `order`、包 ID、视图 ID 升序选择第一项，提前注册该包和依赖。普通阶段复用同一批已注册实例，同包的其他视图和设置项也要等配置就绪才开放。没有 WebUI 开场时，才按 Gateway 的停用和排序设置选择第一项。选定后即使加载失败、跳过或超时，也不再尝试其他开场。手动预览和主题叠加规则不变。

在当前工作台的“我的扩展”中安装、启停、重载或卸载插件后，当前窗口会重新检查已发布的清单，并在当前页面应用变化。发布版本相同时，已挂载的视图继续使用。补装依赖后，等待中的 WebUI 插件可能在后台才完成发布。发布成功时，已经上报就绪的 WebSocket 窗口会自动重读清单，无需离开当前页面。其余窗口在下次进入工作台栏目或重新打开时检查。

浏览器从完整清单确认插件已停用或卸载后，立即停止向它分发事件。多个包一起移除时，先注销使用方，再注销它依赖的包。已经开始的回调可以执行清理，但旧的 `ops` 不能再更新页面或写入存储。请使用 `ops.page.signal` 取消未完成的异步工作。重新启用插件不会恢复旧回调的权限。

### 页内表单

宿主只提供 AntD Form 能力。`Form.Item.rules` 声明字符串规则，浏览器在字段失焦和点击关联按钮时本地校验：不通过时展示 AntD 错误且不派发 `ui.click`，通过后把全部字段值放进 `ui.click.data`。`Form` 绑定 `"ui.change": {"id": "..."}` 后，任一字段变化都会向该动作发送当前全部字段值 `{ values }`，这是插件获知输入的通道。

需要与服务交互的校验由插件在自己的 `ui.click` Handler 中完成，结果用 Form 之外的 `Text` 展示。replace 从新帧的 value 或 defaultValue 初始化表单字段，同名表单和初值相同的重绘也会重新初始化。未收到新帧时按当前表单处理输入。宿主不提供校验回调、字段级错误回填或提交状态跟踪，重复点击、过期结果和重试由插件处理。

```js
export function register(registrar) {
  let message;
  const draw = (ops) => ops.ui.render({ root: { component: 'Box', props: { direction: 'column' }, children: [
    ...(message ? [{ component: 'Text', props: { value: message, type: 'danger' } }] : []),
    { component: 'Form', props: { name: 'signin' }, events: { 'ui.change': { id: 'form.edit' } }, children: [
      { component: 'Form.Item', props: { name: 'account', rules: [{ required: true, message: '请输入账号' }] },
        children: [{ component: 'Input' }] },
    ] },
    { component: 'Button', props: { value: { zh: '登录', en: 'Sign in' }, form: 'signin' },
      events: { 'ui.click': { id: 'signin' } } },
  ] } });

  registrar.registerEventHandler('ui.ready', (_event, ops) => draw(ops), { viewId: 'sample' });
  registrar.registerEventHandler('ui.change', (_event, ops) => {
    if (!message) return;
    message = undefined;
    return draw(ops);
  }, { actionId: 'form.edit' });
  registrar.registerEventHandler('ui.click', async (event, ops) => {
    const accepted = await verifyAccount(event.input.data);
    if (!accepted) { message = { zh: '账号不可用', en: 'Account unavailable' }; return draw(ops); }
  }, { actionId: 'signin' });
}
```

`verifyAccount` 是插件自己的服务调用。`ui.change` 的 `event.input.data.values` 是以字段名为键的字符串对象。

### 入口登录与退出

在清单的 `frontend.entryGate` 声明入口 ID，以 `registrar.entry(id, { closeBehavior })` 登记。每轮挂载时，宿主向该入口分派一次 `ui.ready`。

- 无账号的欢迎入口可以直接调用 `await ops.entry.close()` 进入本机工作台。登录入口自行验证账号，在同一次回调中先 `await ops.entry.configureServices({ accountId, ... })`，再关闭入口。只有本机账号时可只传真实的 `accountId`。如果回调尝试了服务准备，宿主在准备成功后才交接，失败或取消会留在入口。若回调提交过入口帧，宿主等该帧显示后交接窗口。
- 当前入口包可在所属连接的失败通知、续期通知或其已挂载工作台视图的定向用户交互中调用 `await ops.entry.resetConfigureServices()`。宿主释放原工作区并重新挂载入口，插件在新的 `ui.ready` 选择恢复账号或显示表单。
- 用户在「我的扩展」中安装并启用登录插件。当前发布中只有一个包声明 `frontend.entryGate` 时，该包成为工作台入口，其原生服务在该包的当前发布代次生效。没有这样的包或有多个时，打开普通工作台。
- 选中的入口无法加载、注册、启动或显示时，宿主结束本轮入口、释放本轮服务和窗口权限，并打开本机工作台显示提示。
- 启动描述确认没有必选入口后，可选插件的加载和外观准备共用 3 秒等待时间。工作台开放后，迟到的视图可以继续显示，启动动画不会自动重播。正常显示的必选入口通过登录或插件提供的跳过流程交接工作台。

### 桌面入口窗口

已发布的登录入口可在 `frontend.entryWindows` 声明一个或多个独立窗口。键为窗口角色，使用 1–128 位字母、数字、点、下划线或连字符，以字母或数字开头。`workspace` 由宿主保留。

```json
{
  "entryGate": "account",
  "entryWindows": {
    "sign-in": { "width": 840, "height": 680, "minWidth": 640, "minHeight": 520,
      "frame": true, "controls": ["close", "minimize"] }
  }
}
```

- 窗口尺寸为 320–4096 的整数。最小值不得超过默认尺寸。Electron 在目标显示器的可用工作区内调整初始尺寸和最小值，并居中建窗。`frame` 决定是否使用系统边框及标题栏。`controls` 是可执行的操作列表，支持 `close`、`quit`、`minimize`、`toggleMaximize`、`toggleFullscreen`，每项最多出现一次。空列表停用入口操作。Electron 在 macOS 和 Windows 按声明配置系统窗控。Linux 的系统标题栏由窗口管理器决定，Electron 仍校验入口 IPC 和系统关窗事件。
- 由 `ui.ready` 驱动的入口可用 `ops.ui.render({ root, windowRole: 'sign-in' })` 选择窗口。入口帧提交后，宿主才呈现所选窗口。首帧省略 `windowRole` 时使用宿主窗口。`windowRole` 只作用于入口自身的帧，不能与 `target` 同时给出，`clear` 请求也不接受它；这样的请求整次被拒绝，已有画面保持不变。
- 已挂载的入口动作可调用 `ops.entry.present(role)` 切换窗口。切换保留同一网页实例。`ops.entry.window()` 返回当前角色，首次选窗前角色为 `null`，普通浏览器及未声明独立窗口的入口返回 `undefined`。浏览器在当前标签页展示入口。
- `ops.entry.control(action)` 使用当前窗口声明中的操作。使用宿主窗口的入口可调用 `close` 和 `quit`。系统关窗和 `close` 按 `closeBehavior` 处理。默认 `host` 沿用宿主策略，macOS 隐藏窗口，Windows 使用用户的关窗偏好。`hide` 隐藏，`close` 关闭当前窗口，`quit` 退出应用。`control('quit')` 在被允许时直接退出应用。切窗进行期间不可操作。macOS 显式关闭后可从 Dock 重新打开。
- 每个角色都必须声明四个尺寸、`frame` 和 `controls`。
- 用 `ops.entry.credentialSupport()` 查询系统保护的凭据存储能力，返回 `{ supported, platform? }`。macOS 在真正读取或保存密码时检查钥匙串权限，首次绘制和账号列表可在钥匙串未授权时使用。凭据按当前包和插件指定的服务 `scope` 保存。首次绘制可用 `ops.entry.credentials({ operation: 'list', scope })` 列出账号和 `hasPassword`。活动入口动作还可用 `ops.entry.credentials({ operation, scope, account, ... })` 读取（`read`）、保存（`save`）或删除（`forget`）。保存账号时省略 `password` 会移除该账号的旧密码。这些入口权限随退场、整页导航或换包结束。

### 客户工作台的原生服务

入口包在 `frontend.nativeServices` 中按服务 ID 声明权限。`local` 声明 `transport: "local"`，连接本机 Gateway。远端 WebSocket 声明 `transport: "ws"` 或 `"wss"`，默认端口为 19000，路径为 `/ws`。只提供 HTTP 的远端仅声明 `http` 端点。普通本机和仅安装展示插件的工作台仍使用 Gateway 原有的 HTTP 和 `/ws`。

`http` 为远端服务声明一个 HTTP 端点，可与 `/ws` 并存或取代它：`transport`（`http` 或 `https`）、`port` 和 1–32 条不重复的路径前缀 `routes`。`requestBindings` 的每一项为 `{ phase, in, auth, name }`，再加上选择请求的字段。`phase` 为 `ws` 时，`in` 取 `header` 或 `query`，取 `params` 时用 `method` 指定方法。`phase` 为 `http` 时，`in` 取 `header`、`query` 或 `body`，并用 `path` 指定 `routes` 内的前缀。`auth` 是连接 `auth` 记录中凭据的键，`name` 是写入的字段名。`local` 只能声明 `ws` 阶段的绑定。一个包最多声明 16 个服务，每个服务最多 32 条绑定，同一阶段、位置、字段和选择条件下不能重复。绑定需要的键缺失时，该请求被拒绝。

入口回调使用 `ops.entry.configureServices({ accountId, local?, remote, visible, defaultConnection }, { signal? })` 准备本次工作区。声明凭据绑定的本机服务需要 `local: { auth }`。远端每项为 `{ id, host, accountId, auth }`。凭据键来自该服务的绑定，值为非空字符串。`visible` 指定可见来源及顺序，其中包含 `defaultConnection`。宿主在首次登记前拒绝重复或未声明的 ID，工作区激活时打开常驻连接。

入口也可使用 `ops.entry.configureServices({ accountId })` 进入普通本机 Gateway。即使清单里声明了仅供 `ops.services.request` 调用的 HTTP 服务（如 IAM），也可独立使用这种简式配置，无须登记服务连接。若 `local` 声明了凭据绑定，须在完整配置中提供对应的 `local.auth`。

若本次工作区需要在本机会话使用远端模型，入口在同一次回调中完成 `configureServices` 后调用 `await ops.entry.importModels(serviceId)`，再关闭入口。来源是插件选择的可见远端 WebSocket 服务，且 `local` 须在清单中声明并在本次工作区可见。后端通过这次登记的连接读取设备目录，将可调用的模型配置保存到本机。模型凭据在后端处理，插件收到 `{ imported, failed }` 两个计数，分别表示写入成功和失败的行数。目录展示仍由 `models.list` 提供，模型的实际导入由这次明确调用触发。成功导入的模型可以在本机工作区中选择。重试会更新同一来源、账号和模型 ID 对应的本机条目。

远端服务通过当前登记主机转发其私网模型时，入口可调用 `ops.entry.importModels(serviceId, { apiBaseHostPolicy: 'connectionHostForPrivateIpv4' })`。宿主对模型 API 地址中的私网 IPv4 主机（`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`）应用当前服务的登记主机，沿用原协议、端口和路径。此选项仅作用于本次导入。回环地址沿用导入的既有规则，公网模型地址按目录配置写入。

工作区缓存按入口包、入口账号及实际配置的服务隔离。远端的归属包括服务 ID、远端账号和连接端点（协议、主机与端口）。复用同一服务 ID 切换端点时，新工作区读取自己的缓存。退出或替换工作区时撤销其登记，并清除归属于该工作区及其各服务的浏览器缓存。普通页面卸载时撤销该页面的登记，保留带归属的缓存以供刷新恢复。

已有本机会话和项目使用原始 ID，远端使用 `<serviceId>:<rawId>`，发往服务时还原为原始 ID。例如 `work:web_abc` 发给 `work` 的会话 ID 为 `web_abc`。首页、`/chat` 和普通新建按默认服务进入；显式草稿 `/chat/new` 选择本机，`/chat/new/work` 选择 `work`，刷新保留选择。宿主在恢复历史项和缓存前核对入口包和账号。其他账号的历史项回到本账号默认页，新标签打开的无标记地址按当前账号权限加载。

本机和远端均使用同版本 Swarm 协议。`models.list` 提供模型、模型组与活动模型，选择模型或组时提交结构化 `model_selection`。历史按 `history.get` 和 `history.message` 的游标连续读取。品牌可在 `brand.sourceAppearance` 按包和来源 ID 配置图标及文字，本机来源为 `workswarm.builtin/local`。

#### 选择哪些失败需要续期

在所属服务中声明可选的 `errorMappings`。例如一个以文件 HTTP 401 表示凭据过期的服务可声明：

```json
{
  "transport": "ws",
  "http": { "transport": "https", "port": 443, "routes": ["/files/"] },
  "errorMappings": [{ "source": "http.status", "code": 401, "to": "authRejected" }]
}
```

来源与原码按类型精确匹配。WebSocket 握手用 `ws.handshake` 和 HTTP 整数状态，异常关闭用 `ws.close` 和上游整数关闭码。失败响应 `ok: false` 的 `code` 对应 `ws.response`，`chat.error` 的 `payload.code` 对应 `ws.event`，两者都是字符串。已登记服务的文件 HTTP 失败用 `http.status`。同一服务的同一来源和原码只能声明一次，`to` 使用 WebUI 标识符。

在包中订阅 `extension.message`，匹配 `{ sourcePackageId: "workswarm.builtin", name: "webui.service.failed" }`。宿主向当前入口包交付 `{ serviceId, origin, source, rawCode?, mappedCode? }`。无原码时省略 `rawCode`，未配置或未命中映射时省略 `mappedCode`。上游失败的 `origin` 为 `upstream`；文件保留 HTTP 状态及正文，失败 RPC 按原请求 ID 返回，`chat.error` 保留原事件。宿主自身拒绝的 `origin` 为 `host`。`host.connection` 表示登记已失效，宿主停止使用旧登记；`host.request` 只结束该请求。插件可显示错误、让用户稍后重试，或调用 reset 回入口重新登记。

明确映射到 `authRejected` 时，宿主按该连接已确认的凭据版本判断是否需要续期。需要新凭据时，它向所属入口包发送同来源的 `webui.service.authRejected`，载荷为 `{ serviceId, phase, source, rawCode }`。在此回调中调用 `await ops.entry.updateServiceAuth(serviceId, auth)` 整体替换凭据，键集合与登记时一致。同连接共享在途续期；旧版本的迟到拒绝使用已经更新的凭据。成功更新后，每笔被拒文件请求最多重发一次，每条被拒套接字最多重连一次。插件负责按业务协议判定账号失效并决定何时回入口。宿主收到服务原码 `authRejected` 时也只按清单映射处理。

插件在自己的视图、入口和服务失败回调中可用 `await ops.services.request(serviceId, { host, method, path, body?, auth, signal? })` 访问声明的 HTTP 路径。本次凭据只用于这一笔请求。返回 `{ status, body }`，正文为 JSON、文本或空响应的 `null`。HTTP 200 正文中的业务失败由调用插件解释。宿主拒绝时抛出带 `code` 的错误，网络不可达或超时返回 `NATIVE_SERVICE_UNAVAILABLE`。

草稿视图用 `ops.conversation.services()` 读取 `{ visible, current }`。`visible` 是工作区展示的来源及其顺序，`current` 是当前草稿的运行位置，本机为 `local`。`await ops.conversation.setService(serviceId)` 把草稿改到另一可见位置。宿主重新挂载视图，由该位置的 WorkSwarm 处理 `session.create`、聊天请求和文件访问。选择当前位置时保留原草稿，选择不可见的位置会报错。其他作用域的 `services()` 返回 `undefined`。插件可以在 `conversation.input.footer.actions` 等草稿槽位提供切换界面。


### 页内插件的本地存储

页内 Handler 通过 `ops.localStorage.get(key)`、`set(key, value)` 和 `delete(key)` 异步访问当前浏览器内本包的数据。入口、设置页和其他槽位共享本包的键；无需 Gateway 连接。未写入的键返回 `undefined`，已保存的 JSON `null` 原样返回。写入采用最后一次成功保存的值，失败时 Promise 拒绝。键须为非空白字符串，最多 128 个 UTF-8 字节；JSON 值最多 64 KiB，嵌套深度最多 8 层。数据归属由宿主从活动包确定。Gateway 插件继续使用其独立的包与网关实例范围，通过 `ops.client.local_storage.set/delete` 投递命令。

页内插件可通过清单声明 `application.settings` 菜单、分组和设置项。宿主合并目录并挂载所属插件；处理控件事件及保存值由插件决定，参见 [S_18 设置位置](../docs/specs/S_18_settings-location.md)。
