# Relay 原生 PPT 宿主接入

| 项 | 值 |
|---|---|
| 类型 | feature |
| 编号 / slug | F_09 / relay-ppt-host |
| 日期 | 2026-12-08 |
| 状态 | 已实现；真实宿主定向验证通过；模型驱动全路由验收待执行 |
| 关联规约 | [S_07](../specs/S_07_relay-ppt-host.md) |

## 决策

JiuwenSwarm 运行自己的 RSI Agent，挂载 Relay 原版 pptx-craft Skill，通过 capability-bound MCP 调用已启动的宿主。不把整个任务转发给 Relay 聊天，不启动第二份宿主，不新增独立运行包。HTML 后端保持默认且不探测 Relay。

Core 持有产物后端 Protocol、任务局部绑定、评估及版本选择；Jiuwen 持有 Relay Adapter、脚本环境、会话和前端投影；Relay 持有原生引擎、受保护连接描述和后台 PNG 渲染。修改分别位于 vendor/jiuwenclaw 的 ppt-rsi、agent-core-devstable 的 ppt-rsi 及 Relay 当前分支。

## 执行与兼容

- 请求字段 ppt_backend 可取 html / relay_native，保存于任务配置；旧任务按 html 读取。恢复时拒绝切换后端或更换 Skill 内容身份。
- 普通系统操作、视觉和搜索工具加上隔离 MCP 配置装配进 Agent。Skill 从指定完整目录读取；子命令注入本地 Node/Python 环境，不修改全局环境。
- 每次写入使用新会话和候选副本；只允许主 Agent 写入。修改按原生 Edit Plan 验证范围，保存回执决定实际 workingPath。
- 每20秒续租，终止时释放自己的会话。不会关闭宿主或复用用户当前文档绑定。
- 原生文件通过 Core 既有可恢复 publication marker 进入版本索引，接受版本不变；候选失败使用整本回退。
- 请求日志复用已保存、哈希一致的候选，避免重试重复应用修改。
- 检查副本通过 Relay CLI 准备，携带复制回执；不能把 Core 新发布的任意路径直接 open_pptx，否则宿主拒绝缺失回执。
- 原生 PNG、对象文本、布局审计绑定已保存文件哈希。HTTP 预览读取同一证据，缺失时不伪装占位图为原生预览。
- Relay Web 的参考 PPT 上传统一先暂存，再在创建任务时复制到任务目录。模型建议用途，用户在原有需求问卷中逐份确认。支持多份内容参考和一份主版式，原生生成使用确认的内容卡片和主版式。没有附件的新任务继续使用原来的后端选择和问卷字段。
- 同一张问卷也可指定一份原稿。界面在选中后禁用其他文件的改稿选项，提交时由 Core 校验原稿唯一且已填写修改要求。
- 原稿作为 V0 通过同一个产物发布标记和版本索引登记。重复提交或续跑沿用该登记结果。评估后打开独立工作副本，按确认的要求改稿，两个版本都可下载。原稿评估已达标时仍执行确认的改动。若本轮未产出改后稿，工作台保留原稿并显示原因。

## 空间检查适配

原生适用检查为宿主实际测量的越界、文本溢出、重叠和低对比度。DOM 专用检查记录 unavailable、required=false，不计为通过，也不阻止原生适用集合的覆盖完成。适用集合必须非空，缺页、截图失败或必需检查缺失仍阻止覆盖完成。内容、视觉及评分 Probe 继续使用真实截图与文本。

该集合与 HTML 确定性空间检查不同，不能把两个后端的空间覆盖声明为完全等价。

## 本机运行

先在 Relay 根目录构建当前宿主与后台截图资源：

```powershell
pnpm --filter "@office-claw/pptx-slides..." build
node scripts/build-pptx-snapshot.mjs
```

启动 Relay 的终端设置以下变量。连接文件由宿主启动后生成，含敏感授权引用，仅允许当前用户读取；不要手工填写 capability，也不要上传该文件。

```powershell
$env:OFFICE_CLAW_PPTX_CONNECTION_FILE = "$env:LOCALAPPDATA\OfficeClaw\ppt-rsi\connection.json"
$env:OFFICE_CLAW_PPTX_SKILL_DIR = "D:\codes\relay1\relay-claw\office-claw-skills\pptx-craft"
$env:OFFICE_CLAW_PPTX_NODE = (Get-Command node).Source
$env:OFFICE_CLAW_AGENT_CORE_SOURCE = "D:\codes\agent-core-devstable"
$env:JIUWENSWARM_RELAY_PPT_CONNECTION = $env:OFFICE_CLAW_PPTX_CONNECTION_FILE
pnpm dev:a
```

Skill 的高级分支需要专用 Python 环境时，在启动 Relay 前将 OFFICE_CLAW_PPTX_PYTHON 指向已有且依赖齐全的 Python 可执行文件。本次接入不安装第二份 Python/模板转换依赖。

如果 Jiuwen 单独启动，在其终端设置相同的 JIUWENSWARM_RELAY_PPT_CONNECTION，并确认 Python 加载正确 Core：

```powershell
uv pip install --python .venv/Scripts/python.exe --no-deps -e D:/codes/agent-core-devstable
.venv/Scripts/python.exe -c "import openjiuwen; print(openjiuwen.__file__)"
```

Relay 的开发预检在 OFFICE_CLAW_AGENT_CORE_SOURCE 显式启用时恢复此 editable 绑定，避免 uv 刷新依赖后重新使用远端旧版。默认安装与发行锁文件不改为开发机路径。

后台 PNG 使用已有 Puppeteer 和编辑器 Konva 渲染代码，优先复用现有 Chromium/Chrome/Edge；特殊安装位置可设置 PUPPETEER_EXECUTABLE_PATH。不自动下载浏览器。

Jiuwen 前端重新构建后，在创建演示文稿任务时选择 Relay 原生 PPT。工作台显示宿主会话状态、版本、评分、原生预览和下载。

## Vendor 与发布

这些改动属于嵌套的 Jiuwen Git 仓，不属于 Relay Git 跟踪内容。Relay vendor 同步的 replace 模式现在拒绝覆盖已有 Git 工作区；merge 模式仍要求先处理未提交改动。

本次不自动提交或推送。正式发布需将 Jiuwen/Core 改动提交到各自 ppt-rsi 分支，再将部署依赖与 vendor 源 pin 到对应可获取提交；不能仅发布 Relay 根仓而遗漏两个 Python 仓。

## 验证证据与限制

- 真实、测试专用 Relay 宿主：Python Adapter 生成 V0、原生修改 V1、V0 字节保持不变、两版本 PNG 截图通过。使用确定性测试 Agent，不请求模型。
- 原 HTML 流程、版本、修改回合与 Core 新增产物测试：35项通过（Core 自有 Python 环境，含 Playwright）。
- Jiuwen 服务定向回归：59项通过；扩充的任务/租约/适用检查用例38项通过。
- 原生 Adapter 最终定向用例14项通过，包含缺失候选可修复错误、真实页序与媒体依赖哈希。
- Relay 宿主/原生跨语言用例4项通过；外部描述1项通过；开发依赖绑定及 vendor 保护22项通过。
- Relay API 与 Jiuwen 前端 TypeScript 检查通过；前端 wire/工作台归一化2项通过。前端依赖已按原锁文件恢复，无锁文件修改。
- 全仓 lint 因未修改的 xlsx/green-package 模块缺少 @relay/ui、@relay/ai-provider 等而失败；全仓 Biome 扫描持续数分钟无结果后停止，不能声称全仓检查通过。
- 独立检视提出的续租、Skill 根目录、非适用检查、格式修复和版本身份问题已修复；完整模型/用户界面验收仍待执行。
- 原版 Skill 文件没有修改、复制或缩减。真实模型驱动的全部 Skill 路由、用户界面完整任务和模型评分未执行，不能视为已验收。

### 统一上传与原稿修改联调（2026-12-11）

- Relay Web 通过真实 DeepSeek 接收 13 页中文原稿与华为版式参考。问卷正确预填用途与修改要求，重复指定原稿的请求被拒绝。原稿模式直接进入评估。
- 实际下载的 V0 与上传文件逐字节一致。V1 保留 13 页和原页序，仅第 5 页发生变化，标题符合指令。两个版本都返回原生预览和下载，对比接口按版本读取。
- 双参考生成路径已用同一对课件和华为模板验证。问卷预填内容和版式用途，确认大纲与正文后下载了两页新稿 V0。成稿中保留的主题、母版和版式文件与上传模板中的对应部件一致。
- 评分报告有指令遵循维度，并检查了第 5 页标题。该逐页探针仍在部分无关页误报。确认后的文件用途进入 Brief，现有评分未为每份文件固定生成用途遵从检查。
