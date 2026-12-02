# 前端系统插件开发

先确定用户从哪里进入、怎样操作、看到什么结果，再选择槽位和组件。
本文只给出核对方法；槽位、组件和 props 可能变化，必须以目标版本代码和直接测试为准。

## 1. 开发前必须核对的入口

| 要确认的内容 | Swarm 仓库中的入口 |
| --- | --- |
| 槽位、scope、容量和允许的根组件 | `jiuwenswarm/channels/web/frontend/src/features/webui/catalog/slots.ts` |
| 组件名、前端 props 和交互 | 同目录 `componentCatalog.ts`、`components/` |
| 后端允许组件、props 和取值 | `jiuwenswarm/extensions_v2/webui/component_rules.py` |
| 树深度、节点、父子关系和根节点限制 | `jiuwenswarm/extensions_v2/webui/schema.py` |
| 后端槽位规则 | `jiuwenswarm/extensions_v2/webui/constants.py` 和 contribution 目录 |
| `ui.ready`、上行事件、render 和页面更新 | WebUI runtime、transport、前端挂载代码与直接测试 |
| 书面规约 | `jiuwenswarm/extensions_v2/docs/specs/` 中对应 WebUI spec |

不能只查 Button、Box、Text、Tag 或 Iframe 的 props。还要检查：该组件能否作为当前槽位根节点、能否有 children、
允许哪些子组件、事件怎样声明、整棵树是否满足后端校验。目标版本中 Panel、Iframe 等组件可能只允许位于树根，
应直接读取 `schema.py`，不能从组件目录猜嵌套规则。

实现前在 `CAPABILITY_CHOICES.md` 记录：

```text
用户入口 → slot → scope → contribution → 根组件 → 组件树 → 上行事件 → Handler → 下行结果
```

每一项都写真实名称和依据位置。缺少任何关键环节时先补查，不先编码。

## 2. 位置和作用域

- 应用级入口与会话级入口不是等价布局。原效果属于当前会话时，不因右侧面板更宽就改成全局页面。
- 入口和内容可以位于不同槽位，但必须有明确、可验证的打开路径，并保持同一插件身份和正确 scope。
- application 目标可能没有 session 上下文；session 目标必须使用真实 session ID。不能伪造作用域满足渲染条件。
- contribution 的 package ID、slot、instance key、目标和页面当前活动状态都要核对；收到事件不等于目标仍然有效。

## 3. 组件和交互

- 只使用目录中真实存在的组件、props、语义 token 和事件，不照搬 React、Ant Design 或另一平台的属性。
- 容器负责布局，文本、状态和操作使用各自语义组件；不要用可点击组件模拟纯展示，也不要用展示组件模拟操作。
- 交互必须来自 manifest 声明且与当前 contribution 匹配。打开面板、选择、点击和输入分别核对目标实例和返回状态。
- 组件树先通过后端 `schema.py` 与 `component_rules.py` 的真实校验，再验证上行、Handler、Ops 和下行帧。

## 4. 默认视觉

- 用户提供品牌、截图或设计稿时，在宿主协议范围内按其要求实现。
- 转换已有插件但未指定视觉时，保留有证据的入口位置、信息层级和关键交互，外观适配 JiuwenSwarm 当前主题。
- 没有视觉参考时，使用同一区域原生控件的字体、间距、圆角、密度和语义颜色，同时适配亮／暗主题。
- 不自行增加高饱和主色、大面积渐变、自定义背景或另一套设计体系。

编码前记录加载、空数据、成功、错误、断连、禁用、长文案、窄窗口、会话切换和 reload 恢复中的适用状态。
验收按“入口 → 操作 → 容器 → 内容 → 核心动作 → 反馈”检查，不能用组件树合法或 rendered 回执代替产品效果。

## 5. Iframe 和外部网页

- `src` 页面需要浏览器可达且允许嵌入；后端能够访问 `localhost` 不代表用户浏览器也能访问。
- 核对 CSP `frame-ancestors`、X-Frame-Options、Permissions-Policy、重定向和混合内容。
- 摄像头、麦克风、全屏等只声明真实需要且宿主支持的 permissions；不能用未知 props 绕过限制。
- `srcDoc`、独立来源页面和 HTML 内再次嵌套 iframe 的来源、存储和权限语义不同，按目标版本协议分别核对。
- 页面服务、MCP 服务和系统插件 ZIP 分开管理；安装生效前完成必要启动、健康检查和一次核心调用。

## 6. 验证

1. 隔离宿主验证 contribution、scope、根组件、完整组件树、上行事件、Handler、Ops、下行帧和清理。
2. 只为本次交互覆盖接受、拒绝和必要的作用域隔离；不机械测试所有组件和生命周期。
3. 外部页面验证浏览器侧可达地址、响应头、权限和一次核心操作。
4. 安装或 reload 后确认活动版本和页面更新链路无已知失败，再按主流程请用户确认实际效果。
