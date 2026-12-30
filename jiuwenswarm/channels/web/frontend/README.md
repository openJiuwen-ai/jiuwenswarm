# OpenJiuwen Web 前端

基于 React + TypeScript + Tailwind CSS 构建的 AI 编程助手 Web 界面，设计风格参考 JiuwenSwarm。

## 功能特性

### 已实现功能

#### 企业版历史会话的 Agent 选择

打开历史会话时，如果原 Agent 不可用，或链接匹配到多个 Agent，页面会说明需要重新选择的原因。可以按名称搜索，或用滚轮和 Tab 键浏览全部可用选项。清空搜索可恢复完整列表。切换中英文会保留搜索词，刷新后沿用已选语言。

#### 插件轨迹范围选择

SwarmSkill 插件可从右侧面板请求当前会话的轨迹框选；诊断入口关闭或切换会话时取消待处理选择。桥接权限由宿主授予，其他插件默认关闭。使用不透明源 sandbox 时，插件需发送页面令牌和专属回复端口，须配套更新插件通信脚本。

#### 🎬 设计
- **工作流画布**：用户提示 → 简报 → 分镜 → 角色与场景设定 → R2V 镜头 → 合成，支持逐节点修改与重跑
- **智能体**：唯一的 Director，以及各节点 Leaf DeepAgent
- 文档见 [`docs/zh/设计.md`](../../../../docs/zh/设计.md)

#### 💬 聊天交互
- **实时对话**：WebSocket 双向通信，支持流式输出
- **Markdown 渲染**：支持代码高亮、列表、链接等格式
- **思考动画**：AI 思考时显示动态指示器
- **消息历史**：显示用户和助手的对话记录

#### 🛠 工具调用
- **工具执行可视化**：显示 AI 调用的工具名称和参数
- **执行结果展示**：显示工具执行成功/失败状态和返回结果
- **可用工具列表**：右侧面板显示当前可用的工具

#### 📋 任务管理
- **Todo 列表**：显示 AI 创建的任务列表
- **状态分组**：按进行中、待处理、已完成分组显示
- **实时更新**：任务状态变化实时同步

#### 右侧面板页签

- 任务、团队或子代理、产物、审查、浏览器和插件页面在同一层页签中切换。
- 浏览器页签保留原有的关闭按钮，关闭后隐藏且状态按会话持久化；插件页签不提供宿主关闭按钮，由插件通过 `clear` 移除。
- Iframe 页面默认适应面板；切换“桌面宽度”后以至少 1280px 宽度展示，窄面板底部可横向滚动。组件提供重新加载和在新标签页打开原始地址；加载超过 15 秒会提示，不中断页面。
- 定向验证：`npm run test:panel-pages`。

#### 📂 会话管理
- **个人版会话权限** 默认通过 WebSocket 控制。若部署已提供 HTTP 会话接口，使用 HTTP 时可在新建会话时选档，已有会话的权限只读。
- **会话列表**：侧边栏显示历史会话
- **会话切换**：点击切换不同会话
- **会话删除**：悬停显示删除按钮，支持删除会话
- **会话持久化**：刷新页面自动恢复上次会话

#### ⚙️ 模式切换
- **BUILD 模式**：默认编码模式
- **PLAN 模式**：规划模式
- **REVIEW 模式**：审查模式

#### 🎨 主题支持
- **浅色主题**：默认，蓝色基调
- **深色主题**：深色背景，优化蓝色可见度
- **系统跟随**：可选跟随系统主题

#### ⏯ 流程控制
- **暂停/继续**：暂停和恢复 AI 处理
- **中断**：中断当前任务，可附加新指令

#### 🎤 语音交互
- **语音输入**：点击麦克风按钮进行语音输入（STT）
- **语音朗读**：鼠标悬停在 AI 回复上显示朗读按钮（TTS）
- **打断演示**：语音输入时可随时打断 AI 处理

## RSI 插件优化

1. 在插件市场安装所需插件，再在 RSI「创建实验」的「初始插件」中选择它。这里只选择单个插件作为初始 Harness，不会隐式使用聊天中选中的全部插件。
2. 前端复用 `rsi.task.create` 的可选 `package_id`。省略时沿用当前 Harness／原生基线的原有回退逻辑；显式选择不存在的插件会报错，不会悄悄换成其他基线。
3. 服务把插件及其资源复制到任务私有目录。优化后的 Prompt、Skill、Tool、Rail 注册表会同步进插件声明，再通过同一个 `DeepAgent.load_plugin()` 校验、评测和加载。
4. 发布后使用现有 `rsi.harness.install` 安装优化产物。新会话恢复该版本；已加载同名原插件的会话先替换再加载，失败时恢复旧版本。不会覆盖插件市场的原始包，拒绝的候选不会自动安装。

当前隔离评测不支持插件的 MCP 依赖，选择这类插件会在训练前明确报错。

## 技术栈

- **框架**：React 18 + TypeScript
- **样式**：Tailwind CSS + CSS Variables
- **状态管理**：Zustand
- **构建工具**：Vite
- **通信**：WebSocket + REST API

## 快速开始

### 环境要求

- Node.js 18+
- npm 或 pnpm

### 安装依赖

```bash
cd jiuwenswarm/channels/web/frontend
npm install
```

### 配置后端地址

编辑 `vite.config.ts` 中的 proxy 配置：

```typescript
proxy: {
  '/api': {
    target: 'http://127.0.0.1:19000',  // 修改为你的后端地址
    changeOrigin: true,
  },
  '/ws': {
    target: 'http://127.0.0.1:19000',  // 修改为你的后端地址
    ws: true,
    changeOrigin: true,
  },
}
```

### 启动开发服务器

```bash
npm run dev
```

访问 http://localhost:5173

### 启动后端

后端由 `jiuwenswarm-app` 编排启动（AgentServer + Gateway）。Gateway 在 `WEB_PORT`（默认 `19000`）提供 `/api` 与 `/ws` 接口，即上文 vite 代理指向的后端地址。

```bash
# 在仓库根目录执行（不要 cd 进 jiuwenswarm 子目录）
uv run jiuwenswarm-app
```

开发 WebUI 插件时，在仓库根目录运行 `uv run jiuwenswarm-app`，在前端目录的另一个终端运行 `npm run dev`。
使用自定义工作区时，两个终端设置相同的 `JIUWENSWARM_DATA_DIR` 或 `JIUWENSWARM_HOME`。

Vite 自动启动一个绑定到 `127.0.0.1` 动态端口的 Python 进程，提供 `/webui/current.json`、
`/webui/releases/...` 和 `/extension-splash/hint`。每次打开或刷新主页面时，Vite 将 Python Web 服务提供的当前启动信息写入 HTML。
已启用的插件可用清单中的 `appearance.identity.splash` 设置 React 加载前的等待画面。同一标签页刷新可再次显示等待画面，
独立的 `application.splash` 开场仍按启动会话播放。普通插件在首次配置就绪后加载。
安装、启停插件或切换工作台页面时，页面重新检查当前清单。Vite 重启或退出时会关闭它启动的资源进程。
如果已经单独运行 Web 服务，可在启动 Vite 前设置 `WORKSWARM_WEB_ACCESS_PORT`，由 Vite 将这些请求转发到指定的本机端口。
自动启动的资源进程意外退出后，相关请求返回 HTTP 503。重启 Vite 可重新启动资源进程。

## 后端 API 要求

前端依赖以下后端接口：

### REST API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/config` | GET | 获取服务配置（provider, model 等） |
| `/api/sessions` | GET | 获取会话列表 |
| `/api/sessions/:id` | DELETE | 删除会话 |

### WebSocket

连接地址：`/ws`

说明：
- 前端当前通过统一 WS 端点进行 RPC 通信（`req/res/event`）
- `session_id` 通过请求体 `params.session_id` 传递，不在 URL 路径中传递
- `provider` 默认由后端配置决定；仅在需要覆盖后端默认配置时，才通过 query 传递

#### 客户端 → 服务端消息

统一请求帧（示例）：

```json
{
  "type": "req",
  "id": "req_xxx",
  "method": "chat.send",
  "params": {
    "session_id": "sess_xxx",
    "content": "hello"
  }
}
```

常用 `method`：

| method | 说明 |
|------|------|
| `chat.send` | 发送聊天消息 |
| `chat.interrupt` | 中断/暂停任务 |
| `chat.resume` | 恢复任务 |
| `chat.user_answer` | 提交用户问答结果 |
| `session.list` | 获取会话列表 |
| `config.get` | 获取服务配置 |

#### 服务端 → 客户端消息

请求响应帧（`res`）：

```json
{
  "type": "res",
  "id": "req_xxx",
  "ok": true,
  "payload": {}
}
```

事件推送帧（`event`）：

```json
{
  "type": "event",
  "event": "chat.delta",
  "payload": {
    "session_id": "sess_xxx"
  }
}
```

常见事件：
- `connection.ack`
- `chat.delta`
- `chat.final`
- `chat.tool_call`
- `chat.tool_result`
- `todo.updated`
- `chat.processing_status`
- `chat.interrupt_result`
- `chat.subtask_update`
- `chat.ask_user_question`

## Dev 模式 WS 日志

`npm run dev` 时，前端会把 `/ws` 的请求与响应写入本地日志文件，用于排查通信问题：

- 日志文件：`~/.jiuwenswarm/logs/channel/web/ws-dev.log`
- 每行一条 JSON（JSONL）
- 记录方向：
  - `payload.direction = "outgoing"`：前端发送的 `req`
  - `payload.direction = "incoming"`：后端返回的 `res/event`
  - `payload.direction = "lifecycle"`：连接生命周期（open/error/close）

示例：

```json
{"ts":"2026-02-12T08:10:05.120Z","payload":{"direction":"outgoing","messageType":"req","data":{"type":"req","id":"req_xxx","method":"chat.send","params":{"session_id":"sess_001","content":"你好"}},"at":"2026-02-12T08:10:05.119Z"}}
{"ts":"2026-02-12T08:10:05.150Z","payload":{"direction":"incoming","messageType":"res","data":{"type":"res","id":"req_xxx","ok":true,"payload":{"accepted":true}},"at":"2026-02-12T08:10:05.149Z"}}
{"ts":"2026-02-12T08:10:05.300Z","payload":{"direction":"incoming","messageType":"event","data":{"type":"event","event":"chat.delta","payload":{"session_id":"sess_001","content":"..."}},"at":"2026-02-12T08:10:05.299Z"}}
```

若只看到 `lifecycle error/close (code=1006)`，通常表示后端未启动或 WS 端口不可达。

## 项目结构

```
jiuwenswarm/channels/web/frontend/
├── public/
│   └── logo.png           # 应用 Logo
├── src/
│   ├── components/
│   │   ├── ChatPanel/     # 聊天面板
│   │   ├── SessionSidebar/# 会话侧边栏
│   │   ├── StatusBar/     # 状态栏
│   │   ├── TodoList/      # 任务列表
│   │   └── ToolPanel/     # 工具面板
│   ├── hooks/
│   │   └── useWebSocket.ts# WebSocket Hook
│   ├── stores/
│   │   ├── chatStore.ts   # 聊天状态
│   │   ├── sessionStore.ts# 会话状态
│   │   └── todoStore.ts   # Todo 状态
│   ├── types/             # TypeScript 类型定义
│   ├── utils/             # 工具函数
│   ├── App.tsx            # 主应用组件
│   ├── index.css          # 全局样式 + CSS 变量
│   └── main.tsx           # 入口文件
├── index.html
├── tailwind.config.js
├── vite.config.ts
└── package.json
```

### 建议优先实现

1. **侧边栏详情面板** - 查看工具调用的完整输出
2. **聊天附件** - 支持上传文件
3. **Config 配置** - 可视化配置编辑
4. **Logs 日志** - 调试和问题排查必备
5. **Exec Approval** - 安全相关，防止危险命令执行

## 自定义配置

### 修改品牌

1. 替换 `public/logo.png`
2. 修改 `index.html` 中的 `<title>`
3. 修改 `src/App.tsx` 中的品牌文字

### 修改主题颜色

编辑 `src/index.css` 中的 CSS 变量：

```css
:root {
  --accent: #60a5fa;        /* 深色模式主色 */
  --accent-hover: #93c5fd;  /* 悬停色 */
}

:root[data-theme="light"] {
  --accent: #2563eb;        /* 浅色模式主色 */
  --accent-hover: #3b82f6;  /* 悬停色 */
}
```

## 插件 WebUI 图标白名单

唯一手工维护文件：[src/features/webui/icons/whitelist.json](src/features/webui/icons/whitelist.json)。
仓库完整路径为 `jiuwenswarm/channels/web/frontend/src/features/webui/icons/whitelist.json`。
Button 和 Dropdown 共用其中约 100 个 Lucide 图标，具体名单以该文件为准；`refresh` 是 `refresh-cw` 的兼容别名。
例如插件可声明 `{"label": "搜索", "icon": "search"}`，不传 icon 时仍是普通文字按钮。

新增图标只需在 `icons` 增加一项，例如 `"file-text": "FileText"`；键是插件使用的名称，值是
当前 `lucide-react` 的组件导出名。兼容旧名称时在 `aliases` 增加 `"旧名称": "已有名称"`。
宿主统一图标大小和主题颜色，插件不能通过该文件传入 SVG、CSS 或组件代码。

在前端目录运行 `npm run generate:webui-icons`，自动更新前端静态导入表
`src/features/webui/icons/registry.generated.ts` 和后端 `jiuwenswarm/extensions_v2/webui/icon_whitelist_generated.py`。
生成文件随白名单一起提交，不手工编辑。`npm run dev`、`npm run build` 和组件、契约测试启动前会自动生成；
已运行的开发服务在修改白名单后需重新启动。`npm run check:webui-icons` 检查导出名、别名和生成文件是否同步。
静态导入只保留白名单图标，后端运行无需前端源码或 Node。组件语义见[组件规约](src/features/webui/docs/specs/S_01_components.md)。

## 插件 WebUI 组件接口

Select 可绑定 `ui.change` 接收完整选择值，支持多选取消和清空；原有 select/search/clear 按需独立绑定。
组件尺寸推荐 small/medium/large，兼容 sm/md/lg；Switch/Card 仅有 small/medium，Avatar 兼容 default 和数值。
Text.max_lines 必须为正整数，不限行时省略（旧的 0 需移除）；显式 tone 优先于 variant。
Text 的 primary/danger/ghost 及 Button.secondary 均有对应主题样式。
Dropdown 必须在 icon 与非空 children 中选择一个触发区；两者同时存在或均缺失会被拒绝。
`application.menu.main` 支持普通组件树和宿主页滚动。完整规则见[组件规约](src/features/webui/docs/specs/S_01_components.md)。

## License

MIT

### 群聊

从最左侧导航的「聊天」进入聊天页面。左栏常驻已有会话，分为「置顶」和「会话」，支持置顶／取消置顶。
点击左栏「发起群聊」选择已安装的专家或专家团；进入已有聊天后也可继续创建新群。
群聊页面支持公开消息、显式 @、讨论／派任务、任务进度、产物链接、成员添加和群信息编辑。
任务卡片只根据后端执行事件和快照展示，不从消息文本推测任务进度。

`/groups` 和 `/groups/<group_id>` 支持直接访问及刷新恢复。发送失败时保留输入和消息标识，
等待后端 `team.group_message.accepted` 后才清空输入。成员移除、清空记录和发言模式切换
尚无管理接口，页面暂不提供这些操作。删除群聊调用 `group.delete`，同时清理关联运行资源。

运行 `npm run test:group-chat` 验证消息／执行去重、成员标识、结果关联及接口调用契约。


群聊确认交互复用 `ask_user`：问题显示在输入区上方，回答通过 `chat.send` 的
`source=ask_user_interrupt`、`request_id`、`answers` 回传到原提问者，不创建新任务。
`group.get.pending_questions` 用于刷新恢复；问题和回答保存在群会话目录的 `questions.json`。
浏览器刷新可恢复待答问题；原执行进程已退出时无法向旧的模型实例恢复输入。
任务卡片只显示简短总任务名、真实子任务名称、成员和状态统计，不展示内部执行指令，也不推算百分比。
