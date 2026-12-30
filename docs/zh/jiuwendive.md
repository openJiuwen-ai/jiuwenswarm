# jiuwendive 首版 · 桌面语音控制

首版面向 macOS 和 Windows 完整桌面端，支持连续口令、跨应用操作和手动接管。使用时无需从应用列表中选择窗口。首版以浏览器搜索、文本输入和跨应用复制为验证场景，实际效果取决于目标软件、操作系统权限和视觉模型。后续版本将逐步扩大应用覆盖和实机验证范围。

点击 JiuwenSwarm 聊天输入框里麦克风旁的 **打开 jiuwendive**。首次开启会显示授权说明，点击允许后才会启动工作进程。在同一窗口内停止后再次点击可直接开启，刷新页面后需要重新确认。

![桌面输入框内的 jiuwendive 入口](../images/jiuwendive-open.png)

## 第一次使用

先按下文配置桌面端和模型。关闭敏感窗口和通知。默认每轮按鼠标所在的屏幕取景，先把目标应用和鼠标放在同一块屏幕上。可在下方 TOML 的 `[base_urls]` 之前设置 `display = 1` 选用主屏幕。看到浮条显示“正在听”后，可以依次尝试以下口令。

1. “帮我打开浏览器搜索上海天气。” 观察浏览器切到前台、搜索框输入和结果页加载。
2. “把刚才的城市改成杭州，再搜一下。” 无需再开一次，也无需重新指定窗口。
3. “先停一下。” 确认浮条消失，麦克风停止采集。

![jiuwendive 正在执行语音指令](../images/jiuwendive-active.png)

要马上接管，点击浮条的 **停止** 或连按两次 **Esc**。语音识别可能有延迟或误识别，紧急时优先使用实体按键。转写或动作结果不明时，先检查桌面实际状态再决定是否重试。停止不会撤销已经执行的动作。

模型若连续要求在同一输入框写入相同文字，第二次输入会被拦截。系统会重新查看一次画面和焦点，后续动作仍须单独判断。

## 安装独立工作进程

使用完整的 Electron 桌面版。普通浏览器、仅前端预览和 Linux 不显示此入口。需要 Python 3.11 或更高版本和 Git。以下示例使用 Python 3.12。应用从用户目录查找独立的 Python 环境，不会在启动时下载依赖或自动修改系统权限。

macOS 终端

```sh
python3.12 -m venv "$HOME/.jiuwendive/venv"
"$HOME/.jiuwendive/venv/bin/python" -m pip install "git+https://github.com/Anil-matcha/open-skydive.git@6bfd3c241493bc6109068fadbc0887607bf60f04"
```

Windows PowerShell

```powershell
py -3.12 -m venv "$HOME\.jiuwendive\venv"
& "$HOME\.jiuwendive\venv\Scripts\python.exe" -m pip install "git+https://github.com/Anil-matcha/open-skydive.git@6bfd3c241493bc6109068fadbc0887607bf60f04"
& "$HOME\.jiuwendive\venv\Scripts\python.exe" -m pip install "comtypes==1.5.1"
```

已有单独环境时，可把 `JIUWENDIVE_PYTHON` 设为解释器的**绝对路径**。集成依赖 [Open Skydive v0.1.5](https://github.com/Anil-matcha/open-skydive/tree/6bfd3c241493bc6109068fadbc0887607bf60f04)（[MIT 许可，Freefall 和 Open Skydive 贡献者](https://github.com/Anil-matcha/open-skydive/blob/6bfd3c241493bc6109068fadbc0887607bf60f04/LICENSE)）。保留上游 Python 包名、配置路径和环境变量名，版本不匹配时不启动。

## 选择视觉模型和语音识别

在用户目录下的 `.config/openskydive/config.toml` 配置支持图片输入的模型。已使用该文件时，合并需要的字段，保留其他设置。以下示例假定本机已有兼容 Chat Completions 的视觉服务，端口和模型名请使用实际值。

```toml
provider = "openai-compatible:my-vision-model"
decider = "local"
stt_language = "zh"
coordinate_space = "norm1000"
max_turns = 12

[base_urls]
openai-compatible = "http://127.0.0.1:8000/v1"
```

`coordinate_space` 取决于模型的坐标格式，也可用 `pixels` 或 `auto`。环境变量 `OPENSKYDIVE_PROVIDER` 和 `OPENSKYDIVE_OPENAI_COMPATIBLE_BASE_URL` 可覆盖文件配置。在线服务使用 HTTPS，鉴权信息通过服务对应的环境变量传入。工作进程要求显式指定视觉模型，聊天输入框的文本模型不会自动接收截图。

语音识别选用下列任一方式。

- **设置里的语音转写**。在 **设置 → 语音** 配置并启用任务语音转写。每段语音由 JiuwenSwarm 网关交给已配置的转写服务。
- **本机流式识别**。以下安装命令需要 Python 3.12 及以上版本。下载 [Sherpa 双语流式 Paraformer](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-paraformer-bilingual-zh-en.tar.bz2)，解压后将 `tokens.txt`、`encoder.int8.onnx`、`decoder.int8.onnx` 放在用户目录下的 `.jiuwendive/asr/` 中。也可以用 `JIUWENDIVE_ASR_DIR` 指向包含这三个文件的目录。指定本机识别后会优先使用它，加载失败即停止，音频不会自动改发网关。

仅使用本机识别时，按平台安装以下依赖。

macOS

```sh
"$HOME/.jiuwendive/venv/bin/python" -m pip install "sherpa-onnx==2.0.4" "numpy==2.6.0"
```

Windows PowerShell

```powershell
& "$HOME\.jiuwendive\venv\Scripts\python.exe" -m pip install "sherpa-onnx==2.0.4" "numpy==2.6.0"
```

修改配置或环境变量后完全退出桌面程序，再从能读取这些变量的环境启动。`decider = "local"` 只指定操作风险判断。要让语音和截图都留在本机，需要同时配置本机语音识别、视觉模型和本地判断。

## 操作范围和隐私

- Windows 下请在同一个普通用户桌面运行 JiuwenSwarm 和目标应用，并允许桌面应用使用麦克风。工作进程通过 Windows UI Automation 检查焦点和密码框，无法核实目标时会停止。Windows 无法使用 macOS 的应用排除列表，设置了 `exclude_bundle_ids` 时会拒绝截屏。
- macOS 需允许麦克风、屏幕录制、辅助功能和输入监控。请根据系统提示核对请求的桌面应用和 Python 进程。可在上面 TOML 文件的 `[base_urls]` 表之前添加 `exclude_bundle_ids = ["com.example.Private"]`，使用实际的应用 Bundle ID。配置排除后依赖 ScreenCaptureKit，无法过滤时会停止。
- 每个任务会根据前台屏幕规划动作，无需手选目标窗口。能否打开、定位和操作某个应用，取决于操作系统、应用暴露的控件和视觉模型。执行前请关闭敏感窗口，不要让屏幕出现口令或验证码。不要把它用于无人看守的操作。
- 语音开启后，附近人的声音也可能触发操作。屏幕图像、识别出的文字以及最近的任务上下文可被发送给指定的模型服务。使用远端服务时请核实服务商的保留政策。停止后无法收回已经发出的请求。
- 点击停止、窗口最小化、切换会话、系统锁屏和用户接管都会中断本次控制。无法确定动作结果时不重试，需人工处理的高风险步骤也会中止。再次使用需重新点击入口。
