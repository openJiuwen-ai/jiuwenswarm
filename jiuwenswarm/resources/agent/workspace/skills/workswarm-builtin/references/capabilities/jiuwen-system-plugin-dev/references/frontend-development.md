# 前端系统插件开发

涉及页面、入口、嵌入网页、背景或桌面形态时，按当前需要阅读本文件对应小节。先确定用户实际看到的位置和操作路径，再选择槽位与组件；“能渲染一个页面”不等于产品体验已经还原。

本文中的槽位和 props 仅帮助快速入门，文档可能滞后。实现时必须以目标版本的 `catalog/slots.ts`、组件目录、后端 `SLOT_SPECS` 和直接测试为准；书面规约入口是 Swarm 的 `jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md`。

## 1. 先找已有能力

| 用户需要 | 优先参考 |
| --- | --- |
| 会话侧栏、上下文和执行过程 | 上下文驾驶舱，AgentServer 的事件与 `ops.session` |
| 团队、成员、任务与依赖图 | 团队协作可视化，Core 的 `team.monitor_event` 与 `ops.team` |
| 登录、凭证和应用入口 | 登录示例，Gateway 的请求链、客户端能力和应用槽位 |
| 背景、配色、启动动画 | 主题背景，Gateway 的 MediaSurface、外观和开场 Ops |
| 桌宠或桌面形态 | 应用形态，Gateway 的 ApplicationSurface 与形态资源 |
| 应用界面与会话行为共同变化 | 组合包，按两域职责拆分成员 |

Swarm 前端目录为 `<SWARM_ROOT>/jiuwenswarm/channels/web/frontend/src/features/webui/`，按问题直接定位：

| 当前问题 | 确定入口 |
| --- | --- |
| 有哪些槽位、作用域、容量和根组件 | `catalog/slots.ts`，再与后端 `jiuwenswarm/extensions_v2/webui/constants.py` 对照 |
| 组件名和 props 是否支持 | `catalog/componentCatalog.ts`、`catalog/components/` 和后端 `component_rules.py` |
| 组件与槽位书面契约 | `jiuwenswarm/extensions_v2/docs/specs/S_17_webui-component-props.md` |
| 槽位在哪里挂载 | 规约的“页面宿主与全部槽位”表，再读对应页面组件 |
| 何时发送 `ui.ready`、怎样上下行 | `features/webui/react/`、`runtime/`、`transport/` 与 `extensions_v2/webui/` |

先查清单中的对应项，再核对所属域的后端规则和直接测试。某个名称未命中时，按[源码查找说明](source-reading.md#3-报告能力缺失前的核对)补查公开导出与实际调用点，再判断缺口。

## 2. 先选对位置和作用域

不要用“左边”“右边”这种模糊描述直接编码。把原体验落到以下位置之一，并在目标版本再次核对：

| 用户可见位置 | 常用槽位 | 作用域与注意事项 |
| --- | --- | --- |
| 左侧全局图标栏底部 | `application.sidebar.footer` | application；适合紧凑入口，不是会话按钮 |
| 左侧应用导航与主页面 | `application.menu` → `application.menu.main` | application；切换会话保持挂载 |
| 任务功能入口与主页面 | `task.function` → `task.function.main` | application；页面保留会话侧栏 |
| 当前会话标题后的信息 | `conversation.header.title.after` | session；用于紧凑信息 |
| 当前会话头部操作区 | `conversation.header.actions` | session；适合按钮、下拉等会话动作 |
| 输入框上／下方 | `conversation.input.above`／`conversation.input.below` | session；适合上下文提示和输入辅助 |
| 当前会话右侧页签 | `conversation.panel.right` | session；根通常为 `Panel` 或 `Iframe` |
| 助手消息或轮次附近 | `message.assistant.meta`、`conversation.turn.footer.actions`、`conversation.session.content.after` | session／request；实例通常与 requestId 对应 |

应用作用域不依赖聊天会话：Handler 中 `ops.session_context` 可能为 `None`，构造目标时使用空 `session_id` 或复用请求目标，不得伪装成 session scope；可信连接由 Gateway 补充。会话作用域使用真实 `session_id`，不能把应用入口的空会话写法照搬过去。

选择原则：

- 原入口在会话头部，就优先寻找会话头部槽位；不能因为右侧面板更宽就把入口移走。
- 入口和内容可以分开：紧凑 Button 放头部，详细内容放右侧面板，但两者必须属于同包并有明确打开路径。
- application 与 session 的差异是产品行为和状态边界，不是布局细节。
- 目标版本的 `slots.ts` 是槽位数量、scope、根组件和 keep-mounted 行为的首要前端依据；不要抄旧 feature 文档里的数量。

## 3. Button、Box、Text、Tag 最小写法

以下仅示范当前组件树表达方式，字段仍以目标版本组件目录为准。

### 3.1 入口按钮打开已存在面板

```json
{
  "component": "Button",
  "props": {
    "value": "查看详情",
    "type": "text",
    "size": "small",
    "openPanel": "details"
  }
}
```

`openPanel` 是同包面板的 `instance_key`，不是 URL 或槽位名。只有用户点击、`ui.click` 返回明确接受、目标 `conversation.panel.right` 实例已挂载且仍活动时，宿主才打开目标。它不能绕过 contribution、scope、实例存在或生命周期校验。纯图标 Button 必须提供非空 `aria-label`。

### 3.2 用容器、文本和状态标签表达层级

```json
{
  "component": "Box",
  "props": {
    "direction": "row",
    "gap": "sm",
    "align": "center",
    "wrap": true
  },
  "children": [
    {
      "component": "Text",
      "props": {"value": "服务状态", "strong": true}
    },
    {
      "component": "Tag",
      "props": {"children": "已连接", "color": "success", "variant": "filled"}
    }
  ]
}
```

- `Box` 负责布局，不接受任意 CSS。先用 `direction`、`gap`、`align`、`justify`、`wrap` 和受控尺寸字段。
- `Text.type`、`Button.color/type/variant`、`Tag.color/variant` 使用宿主语义 token。成功、警告和错误分别使用对应语义，不用装饰色表达业务状态。
- 不要把所有内容做成 Button，也不要用 Tag 代替可点击控件。组件语义、键盘可用性和事件必须一致。
- 需要更多组件时，先查 `componentCatalog.ts` 和对应组件文件；不要猜 props，也不要把 React／Ant Design 原生属性直接塞入协议。

## 4. 建立界面还原基线

### 4.1 默认视觉策略

- **用户明确指定视觉：** 按用户给出的品牌、截图、设计稿或样式要求实现，同时遵守宿主组件协议与可访问性约束。
- **转换已有插件但未指定视觉：** 保留来源插件能被证据证明的入口位置、信息层级和关键交互；视觉默认适配当前宿主主题，不机械复制另一平台的底色、边框和控件外观。只有明确的品牌资产或用户要求保留的识别元素才单独处理。
- **没有视觉参考：** 以宿主原生界面为默认基线，使用组件默认样式、语义 token、现有字体、圆角和间距；同时支持当前亮／暗主题。不要自行增加渐变、高饱和主色、大面积自定义背景或另一套设计语言。

“美观”不能只靠个人判断。实现后把系统插件与同一挂载区域的原生按钮、面板、文本和状态控件对照；若颜色、密度、边界和字体层级明显像另一个应用，应先调整到宿主一致，再请用户验收。

### 4.2 还原基线

转换或仿制已有体验时，编码前写一页短基线：

1. **入口：** 在哪个页面、哪一侧、哪个区域，属于全局还是当前会话。
2. **交互：** 用户看到什么，点击或触发什么，打开哪个容器，何时内容就绪，如何执行核心操作。
3. **布局：** 信息层级、对齐、间距、密度、圆角、图标与长文案策略。
4. **主题：** 亮／暗主题下使用哪些宿主语义 token；没有明确视觉要求时怎样与相邻原生控件保持一致；来源界面的品牌色只在确有品牌意义且协议支持时保留。
5. **状态：** 加载、空数据、成功、错误、断连、禁用、窄窗口、会话切换和 reload 恢复。

有截图、演示或可运行版本时，把它们作为对照证据；没有证据时，只实现源码与文档能证明的结构，并把视觉细节列为用户验收项。禁止用任意渐变、高饱和背景或大量边框“补设计”；用户未指定视觉时，沿用宿主默认组件、间距和主题是必须满足的默认结果，不只是可选建议。

验收按“入口位置 → 点击路径 → 容器 → 内容 → 核心操作 → 反馈”逐项检查。组件树通过校验、收到 rendered 回执或 iframe 创建成功，都不能单独证明效果符合预期。

## 5. 嵌入网页与权限

WebUI 的 `Iframe` 是受管组件，原始 HTML 属性由宿主生成。常见需求分别处理：

| 需求 | 写法与前提 |
| --- | --- |
| HTML 中执行脚本 | 基础沙盒已有 `allow-scripts`，不用伪造组件属性 |
| 网页使用自己的 localStorage、IndexedDB | 用 `src` 指向独立来源的 HTTP(S) 网页，核对宿主已启用文档来源隔离 |
| 摄像头、麦克风、全屏等 | 在 `Iframe.props.permissions` 列出所需浏览器能力，页面照常调用浏览器 API |
| 只预览内联内容 | 使用 `srcDoc`；它不能保留正常来源，声明 permissions 也不能补齐来源或存储能力 |

```json
{
  "component": "Iframe",
  "props": {
    "title": "会议室",
    "src": "https://meeting.example.com/room",
    "permissions": ["camera", "microphone", "fullscreen"]
  }
}
```

这里只示范字段，实际 URL 换成允许嵌入的目标网页。宿主把 `permissions` 转成 `allow`；不要把 `sandbox` 或 `allow` 原始属性塞进 WebUI props。来源隔离不允许网页读取工作台 DOM 或存储；摄像头、麦克风仍需安全上下文、浏览器／Electron 授权和操作系统权限。

## 6. HTML 内又嵌套 iframe

系统插件提供的 HTML 内部再放 iframe 时，内层也要按需要声明；权限不能突破外层或响应头限制。

```html
<iframe title="会议室" src="https://meeting.example.com/room"
        sandbox="allow-scripts allow-same-origin allow-forms"
        allow="camera; microphone; fullscreen"></iframe>
```

- `allow-scripts`、`allow-same-origin` 是 `sandbox` 的空格分隔值；摄像头等是 `allow` 的分号分隔值。
- 外层 `srcDoc` 或宿主资源响应仍限制来源时，内层 `allow-same-origin` 不能解除祖先限制。依赖存储的应用优先直接用受支持的 `Iframe.src` 加载独立来源网页。
- 检查目标网页的 CSP、`frame-ancestors`、X-Frame-Options、Permissions-Policy 和重定向；跨源不等于可任意嵌入。
- 只声明本次需要的权限，不通过关闭隔离绕过失败。

## 7. 怎样验证

1. 隔离宿主验证 contribution、scope、组件 props、上行事件、真实下行帧和清理。
2. UI 行为测试覆盖入口点击、`openPanel` 的接受／拒绝、会话隔离、application 跨会话保持和 reload 恢复；视觉验收至少检查亮／暗主题以及与同区域原生控件的字体、间距、圆角、颜色层级是否协调。
3. 外部页面验证目标入口的浏览器可达 URL、来源、权限、响应头和核心业务操作。浏览器 `localhost` 与后端 `localhost` 可能不是同一环境；后端探活成功不能代替 iframe 可用。
4. 分清接口不存在、版本较旧、权限未声明、网页拒绝嵌入、服务未启动和用户尚未授权，处理对应层而不是一概要求新增 webview。
5. 安装后按主流程让用户确认实际效果。真实设备、外部网站或浏览器未验证时如实记录，不用“页面已渲染”代替人工验收。
