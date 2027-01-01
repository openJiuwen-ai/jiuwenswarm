# 快速开始

> **⚠️ 版本同步**: 本文档应与英文版 [`docs/en/Quickstart.md`](../en/Quickstart.md) 保持同步。更新一版时请同时更新另一版。

## 安装

### 环境要求

在安装 JiuwenSwarm 之前，请确保您的系统满足以下要求：

| 依赖项 | 版本要求 | 说明 |
|--------|----------|------|
| 操作系统 | Windows 10/11, macOS 10.15+, Linux | 支持主流操作系统 |
| Python | `≥3.11` | 推荐使用 Python 3.11 |
| Node.js | 18.x 或更高版本 | 用于前端界面 |
| Git | 最新版本 | 用于源码安装 |

检查 Node.js 版本：

```bash
node --version
# 预期输出：v18.x.x 或更高
```

### pip 安装

```bash
# 创建虚拟环境
python -m venv jiuwenswarm

# 激活虚拟环境
# Windows:
jiuwenswarm\Scripts\activate
# Linux/Mac:
source jiuwenswarm/bin/activate

# 安装 JiuwenSwarm
pip install workswarm
```

## 启动服务

```bash
# 初始化（首次运行）
jiuwenswarm-init

# 启动服务
jiuwenswarm-start
```

启动成功后，终端会显示服务端口信息横幅：

```
[INFO] ================================================================
[INFO]   服务已启动，端口信息如下：
[INFO]   ✓ Web UI                http://localhost:5173
[INFO]   ✓ AgentServer WebSocket  ws://localhost:18092
[INFO]   ✓ Gateway HTTP           http://localhost:19001
[INFO]   ✓ WebChannel WebSocket   ws://localhost:19000/ws
[INFO] ================================================================
```

当看到类似上述提示时，表示服务已启动，在浏览器中访问 `http://localhost:5173` 即可使用。

会话链接（例如 `/chat/new`、`/chat/<session_id>`）支持直接打开和刷新。内置 Python Web 服务与 nginx 部署会将嵌套路由下的 `assets/` 请求映射到前端构建资源；缺失的 JS、CSS 等静态资源返回 404。经 Manager 的 `/chat/` 前缀代理访问时，继续使用同一份相对路径构建产物。

### 查看应用版本与打包日期

更新页面的“当前版本”会显示完整版本号，并以次级文字显示“构建于 YYYY-MM-DD”。WHL、Windows EXE 与 macOS DMG 的打包日期统一使用 UTC+08:00，安装、启动和检查更新不会改变该日期。旧包或源码运行没有打包日期时，只显示版本号。

WHL 用户也可直接查看数据目录的 `config/config.yaml`，例如 `config_version: "0.2.8 · 2026-10-26"`。版本号保留每日构建后缀，日期不依赖界面语言。此字段用于版本记录，配置同步仍按模板执行；更新检查和协议接口继续使用原始版本号。

### Linux 远程访问 Web 前端（可选）

`jiuwenswarm-start` 默认将 Web 前端绑定到 `localhost`，可在 Linux 本机浏览器中访问终端显示的 Web UI 地址。如需从其他电脑访问 Linux 服务器上的 Web 前端，请使用以下命令启动：

```bash
FRONTEND_HOST=0.0.0.0 jiuwenswarm-start
```

然后在其他电脑的浏览器中访问 `http://<Linux服务器IP>:<Web UI端口>`。Web UI 默认端口为 `5173`；如果启动时自动切换了端口，请使用终端实际显示的 Web UI 端口。请同时确保 Linux 防火墙或云安全组允许该端口访问，并仅向可信网络或来源 IP 开放。

从其他电脑访问时，还需要把访问所用的 IP 或主机名加入 WebSocket 来源白名单，否则页面能打开，但会一直停在加载界面，无法对话。编辑 `~/.jiuwenswarm/config/.env`，在 `JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS` 末尾追加该 IP 或主机名，然后重启：

```
JIUWENSWARM_WS_ALLOWED_ORIGIN_HOSTS=127.0.0.1,localhost,none,<Linux服务器IP>
```

白名单按主机名精确匹配：不支持通配符，条目不要带端口；换用其他 IP 或主机名访问时需要一并追加。Web 前端监听非本机地址、而白名单尚未放行任何非本机主机名时，`jiuwenswarm-start` 会在端口信息下方打印配置提示。

也可以不修改 `.env`，改为在启动命令中设置环境变量 `AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS`：

```bash
FRONTEND_HOST=0.0.0.0 AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS=127.0.0.1,localhost,none,<Linux服务器IP> jiuwenswarm-start
```

这里必须使用 `AGENT_GATEWAY_*` 变量名：`.env` 中已有的 `JIUWENSWARM_*` 变量会覆盖终端里的同名设置，而网关优先读取 `AGENT_GATEWAY_*`。新旧变量同时存在且取值不同时，网关日志会出现一条告警，可以忽略。旧版本的网关可能只识别 `JIUWENSWARM_*`，设置后仍无法对话时，请改用上面修改 `.env` 的方式。

### 端口冲突自动处理

JiuWenSwarm 默认使用一组固定端口（`18092 / 19000 / 19001 / 5173`）。若启动时检测到某端口已被占用（例如上一次未完全停止、或被其他应用占用），系统会**自动向上扫描相邻索引寻找可用的端口组**并使用，而不会直接退出：

```
[start_services] ⚠️  Original ports conflict. Falling back to alternative port group (index 1):
[start_services] Using ports:
  agent_server: 19092
  web: 20000
  gateway: 20001
  frontend: 6173
[start_services] TUI/CLI connect with:
  jiuwenswarm-tui --url ws://127.0.0.1:20001/tui
  jiuwenswarm chat   (auto-reads GATEWAY_PORT)
```

选中的新端口会被**持久化**，下次启动和 TUI/CLI 都会自动读到，无需手动记忆。若整段扫描范围内仍无可用端口组，会打印占用排查命令并退出。

如需**强制使用特定端口**，有两种方式：

1. **停掉占用进程**：`jiuwenswarm-start --stop default`（Linux/Mac 可 `lsof -i :19001`，Windows 可 `netstat -ano | findstr :19001` 后 `taskkill /PID <pid> /F`）。
2. **用环境变量覆盖 base 端口**（适合 Docker / 容器化部署）：

   ```bash
   # 覆盖 base 端口（index 0 的起始端口，命名实例在其上 +index×1000）
   export JIUWENSWARM_GATEWAY_PORT=29001
   export JIUWENSWARM_AGENT_SERVER_PORT=28092
   export JIUWENSWARM_FRONTEND_PORT=15173
   export JIUWENSWARM_WEB_PORT=29000
   jiuwenswarm-start
   ```

### 终端 CLI

也可以直接在终端中与 JiuwenSwarm 对话：

```bash
jiuwenswarm chat "你好，介绍一下你自己"
```

详情见 [命令行指令 / 终端 CLI](命令行指令.md#终端-clijiuwenswarm-chat)。

**配置目录自动创建**：
首次启动服务后，系统会自动创建配置目录：
- **Windows**：`C:\Users\<你的用户名>\.jiuwenswarm`
- **Linux/Mac**：`~/.jiuwenswarm/`

配置文件、记忆文件等数据将存储在该目录下。

以下安装方式适合基于JiuwenSwarm进行二次开发适配的用户。

首先克隆仓库并进入项目目录：

```bash
git clone https://gitcode.com/openJiuwen/jiuwenswarm.git
cd jiuwenswarm
```

### `uv`方式安装
- 使用`uv`新建虚拟环境
  ```bash
  # 使用uv新建虚拟环境（支持 3.11–3.14 任一版本）
  uv venv --python=3.11
  # 或 uv venv --python=3.12
  # 或 uv venv --python=3.13
  ```

- 执行uv同步操作

  进入项目根目录`jiuwenswarm/`执行：
  ```bash
  uv sync
  ```

- 安装前端依赖

  进入前端目录 `channels/web/frontend` 安装依赖：
  ```bash
  cd channels/web/frontend
  npm install
  ```

- 运行前端服务

  可以采取两种方式运行前端服务：
  - 静态运行前端服务（适合生产环境部署）
    ```bash
    npm run build
    cd ../../../
    uv run jiuwenswarm-init
    uv run jiuwenswarm-start
    ```

  - 动态运行前端服务（适合开发调试）
    ```bash
    cd ../../../
    uv run jiuwenswarm-init
    uv run jiuwenswarm-start dev
    ```

  运行完成后即可在网页前端访问JiuwenSwarm服务。

### `conda`方式安装
- 使用`conda`新建虚拟环境
  ```bash
  # 使用Anaconda新建虚拟环境（支持 3.11–3.14 任一版本）
  conda create -n JiuwenSwarm python=3.11
  # 或 conda create -n JiuwenSwarm python=3.12
  # 或 conda create -n JiuwenSwarm python=3.13
  ```
- 激活 conda 虚拟环境
  ```bash
  conda activate JiuwenSwarm
  ```
- 安装python依赖

  进入项目根目录`jiuwenswarm/`执行：
  ```bash
  # 模式1：开发模式安装（推荐，便于修改代码）
  pip install -e .

  # 模式2：普通安装
  pip install .
  ```
  **注意：** 该安装方式依赖项目的可安装包（pyproject.toml），同时会默认安装`jiuwenswarm`自己。

- 安装前端依赖

  进入前端目录 `channels/web/frontend` 安装依赖：
  ```bash
  cd channels/web/frontend
  npm install
  ```

- 运行前端服务

  可以采取两种方式运行前端服务：
  - 静态运行前端服务（适合生产环境部署）
    ```bash
    npm run build
    cd ../../../
    jiuwenswarm-init
    jiuwenswarm-start
    ```

  - 动态运行前端服务（适合开发调试）
    ```bash
    cd ../../../
    # 直接启动（不使用 uv run）
    jiuwenswarm-init
    jiuwenswarm-start dev
    ```

  运行完成后即可在网页前端访问JiuwenSwarm服务。

---

## 快速上手

### 1️⃣ 对话模式

| 方式 | 说明                                        |
|------|-------------------------------------------|
| **Web前端** | 启动服务后访问 `http://localhost:5173`，通过浏览器直接对话 |
| **小艺频道** | 华为手机用户可直接唤醒小艺，与JiuwenSwarm对话               |
| **飞书频道** | 完成渠道配置后，在飞书中与JiuwenSwarm畅聊                 |

### 2️⃣ 配置模型

详见下方 [配置模型](#配置模型) 章节。

## 配置模型

在 Web 页面左侧点击「**更多**」→「**配置信息**」，进入配置页面：

![](../assets/images/current-ui/02-配置信息-模型配置.png)

完善以下基本配置，完成后点击右上角「保存」：

![](../assets/images/current-ui/02-配置信息-模型配置.png)

**配置项说明：**

| Field | Environment variable | Description | Required |
|--------|------------------------|-------------|----------|
| `model_name` | `MODEL_NAME` | 模型名称，如 `deepseek-chat`、`gpt-4o` | ✅ 必填 |
| `api_base` | `API_BASE` | 模型 API 基础 URL，如 `https://api.deepseek.com` | ✅ 必填 |
| `api_key` | `API_KEY` | 模型 API 密钥 | ✅ 必填 |
| `model_provider` | `MODEL_PROVIDER` | 模型提供商，如 `OpenAI`、`DeepSeek`、`DashScope`、`SiliconFlow`、`InferenceAffinity`、`OpenRouter`、`OpenAIAccount` | ✅ 必填 |

**配置后测试：**

填写完配置后，建议点击「测试」按钮验证模型是否可用。测试通过会显示 ✅ 提示，若失败请检查：
- API Key 是否正确
- API Base URL 是否可访问
- 模型名称和 Provider 是否匹配

**注意事项：**

- **保存后自动热重载**：点击保存后，系统会自动热重载配置；多数配置项即时生效，少数变更可能触发进程重启
- **必填项**：以上四项是模型运行的基础配置，必须填写完整才能正常使用
- **模型供应商**：`OpenAI`、`DeepSeek`、`DashScope`、`SiliconFlow`、`AscendAffinity`、`OpenRouter`、`OpenAIAccount`

## 开始对话

在 Web 页面左侧点击「**工作**」，输入问题即可开始：

![](../assets/images/current-ui/10-工作页面-完整.png)

## 无头一次性执行（`jiuwenswarm-process`）

如果需要在脚本、定时任务（cron）或外部宿主程序中非交互式调用 JiuwenSwarm（无需提前启动 Gateway / AgentServer，任务完成后自动退出），可直接使用进程式 CLI `jiuwenswarm-process`。每次调用独享一次本地 Runtime 生命周期：

```bash
# 通过标准输入进行一次性非交互执行（仅 schema_version、type、input 为必填字段）
jiuwenswarm-process --run-json - <<'EOF'
{"schema_version": "0.1", "type": "run", "input": "Explain the purpose of this project without changing files."}
EOF

# 或通过 JSON 请求文件执行
jiuwenswarm-process --run-json request.json
```

与依赖运行中 Gateway 的 `jiuwenswarm chat` 不同，`jiuwenswarm-process` 无需执行 `jiuwenswarm-start`，且支持单次请求的 `permissions.tools`（`allow` / `ask` / `deny`）、`output_schema` 结构化输出校验、`max_turns`、`max_budget_usd` 以及通过请求文档中的 `session_id` 续接会话（`--session` 仅用于非 `--run-json` 的直接提示词调用）。

- 机器协议（`--run-json` / `--run-jsonl` / `--query-json`）：[One-shot Process CLI](../en/Process_CLI_Machine.md)
- 模型连接参数：[模型连接参数](Process_CLI_Model.md)
- Python / TypeScript 宿主 SDK：[Process SDKs](../../sdks/README.md)

## 会话管理

点击左侧导航栏的「+」号（新建对话按钮），可清空当前会话并开启新会话：

![](../assets/images/current-ui/01-工作页面.png)

清理后页面显示：

![](../assets/images/current-ui/10-工作页面-完整.png)

**什么时候需要清空会话？**

| 场景 | 说明 |
|------|------|
| **话题切换** | 当前对话已完成，想开始一个完全不同的新话题 |
| **上下文混乱** | 当前会话中讨论内容过多，模型理解出现偏差 |
| **重复/错误回复** | 模型陷入循环回复或给出与之前请求不相关的答案 |
| **隐私/敏感信息** | 当前会话中包含临时敏感信息，需要立即清除 |

**清空 vs 不清空会话的效果差异：**

| 对比项 | 不清空（继续当前会话） | 清空（开启新会话） |
|--------|------------------------|-------------------|
| **上下文保留** | ✅ 保留所有历史对话，模型了解完整背景 | ❌ 不保留任何对话历史，模型从零开始 |
| **Token 消耗** | ⚠️ 随对话增长，消耗更多 Token | ✅ 初始 Token 最少，成本更可控 |
| **回答相关性** | 早期话题可能干扰当前问题理解 | 每个问题独立处理，无历史干扰 |
| **隐私安全** | 历史对话持续存在于当前会话 | 敏感信息不会带入新会话 |

## 清空记忆

当你需要让 JiuwenSwarm 忘记之前的所有对话历史和用户信息时，可以清空记忆文件。

> **⚠️ 风险提示：** 清空记忆是**永久性操作**，删除的记忆文件**无法恢复**。操作前请确认：
> - 重要记忆是否已备份
> - 是否确实需要删除（还是仅想开始新的会话）

**与会话清理的区别：**

| 操作 | 作用范围 | 影响 | 适用场景 |
|------|---------|------|---------|
| **新建会话** | 当前对话窗口 | 不删除任何记忆，仅开启新对话线程 | 想换一个话题，但保留历史记忆供后续参考 |
| **清空记忆** | 所有记忆文件 | 永久删除所有历史对话、用户信息、项目记忆 | 彻底清除所有历史，保护隐私，或重置到初始状态 |

**适用场景：**
- **隐私保护**：清除包含敏感信息的历史记录
- **全新开始**：开始一个完全不同的项目或话题，避免历史信息干扰
- **调试排错**：记忆文件损坏或内容异常时重置
- **用户切换**：多用户共用环境时，清除上一个用户的信息

**清空记忆操作步骤：**

默认内置记忆目录：
- **Windows**：`C:\Users\<你的用户名>\.jiuwenswarm\agent\workspace\memory\`
- **Linux/Mac**：`~/.jiuwenswarm/agent/workspace/memory/`

其中，长期记忆文件 `MEMORY.md` 的完整默认路径为：
- **Windows**：`C:\Users\<你的用户名>\.jiuwenswarm\agent\workspace\memory\MEMORY.md`
- **Linux/Mac**：`~/.jiuwenswarm/agent/workspace/memory/MEMORY.md`

**方式一：通过 Agent 删除**
直接告诉 JiuwenSwarm："请删除所有记忆文件" 或 "清空我的记忆"，Agent 会调用文件工具删除 memory 目录下的文件。

**方式二：手动删除**
停止 JiuwenSwarm 服务后，直接删除 `memory/` 目录下的所有 Markdown 文件即可。

> ⚠️ **注意**：清空记忆后无法恢复，请谨慎操作。建议定期备份重要的记忆文件。
---

## 返回导航

- [返回文档首页](../README.md)
- [返回项目首页](../../README_CN.md)
