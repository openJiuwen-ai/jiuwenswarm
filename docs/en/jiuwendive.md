# jiuwendive desktop voice control · First iteration

This first iteration targets the full macOS and Windows desktop apps. It supports continuous speech, cross-app actions and manual takeover without a window picker. The initial test scenarios cover web search, text entry and copying between apps. Results depend on the target app, operating system permissions and vision model. Future iterations can extend application coverage and testing on physical devices.

In the full JiuwenSwarm desktop app, click **Open jiuwendive** next to the microphone. Review the desktop access prompt before starting. After accepting, you can stop and restart from that button in the same document. Reloading the window requires a new confirmation.

![The jiuwendive button in the desktop composer](../images/jiuwendive-open.png)

## Try a short session

Set up the worker and models below first. Close sensitive windows and silence notifications. Each turn starts on the display under the pointer by default. Keep the target app and pointer together, or set `display = 1` above `[base_urls]` in the TOML file to select the primary display. Once the floating panel says **Listening**, try each of these in turn.

1. “Open the browser and search for weather in Shanghai.” Check that the browser comes forward and shows results.
2. “Change that city to Hangzhou and search again.” Keep the same session open. You do not have to pick a window.
3. “Stop.” Check that the panel disappears and the microphone turns off.

![The floating panel showing a voice command in progress](../images/jiuwendive-active.png)

Click **Stop** in the panel or press **Esc** twice for immediate takeover. Speech recognition may be delayed or inaccurate. Use the keyboard in an emergency. If the app cannot verify an action, check the screen before retrying. Stopping does not undo an action already performed.

If the model tries to type the same text twice in the same field, the second attempt is blocked. The session can recheck the screen and focus once before planning the next step.

## Install the isolated worker

Use the full Electron app. The button is hidden on Linux, in ordinary web browsers and in frontend-only previews. You need Git and Python 3.11 or newer. The examples use Python 3.12. The app looks up a separate virtual environment in your home directory. It does not install software or grant itself OS permissions.

macOS terminal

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

If you already have a suitable environment, set `JIUWENDIVE_PYTHON` to its **absolute interpreter path**. The worker uses [Open Skydive v0.1.5](https://github.com/Anil-matcha/open-skydive/tree/6bfd3c241493bc6109068fadbc0887607bf60f04) under the [MIT license from the Freefall and Open Skydive contributors](https://github.com/Anil-matcha/open-skydive/blob/6bfd3c241493bc6109068fadbc0887607bf60f04/LICENSE). The upstream Python package, settings path and environment variables keep their original names. The worker rejects incompatible versions.

## Configure vision and speech

Set an image-capable provider in `.config/openskydive/config.toml` in your home directory. Preserve unrelated settings if the file already exists. This example assumes a local Chat Completions endpoint with vision support. Replace the model name and port with your own.

```toml
provider = "openai-compatible:my-vision-model"
decider = "local"
stt_language = "en"
coordinate_space = "norm1000"
max_turns = 12

[base_urls]
openai-compatible = "http://127.0.0.1:8000/v1"
```

Match `coordinate_space` to the model, using `pixels` or `auto` when appropriate. `OPENSKYDIVE_PROVIDER` and `OPENSKYDIVE_OPENAI_COMPATIBLE_BASE_URL` override the file. For remote services, use HTTPS and the provider's API key environment variable. The worker requires an explicit vision provider. The chat model does not automatically receive screenshots.

Choose a speech recognition route.

- **Task transcription**. Configure and enable task transcription under **Settings → Voice**. The JiuwenSwarm gateway forwards each utterance to your configured service.
- **Local streaming**. The pinned packages below require Python 3.12 or later. Extract the [Sherpa bilingual streaming Paraformer model](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-streaming-paraformer-bilingual-zh-en.tar.bz2). Place `tokens.txt`, `encoder.int8.onnx` and `decoder.int8.onnx` directly in `.jiuwendive/asr/` in your home directory. Alternatively set `JIUWENDIVE_ASR_DIR` to the directory containing those files. This route takes precedence. If the local model fails to load, the session stops without forwarding the audio to the gateway.

For local streaming, install the following packages in the worker environment.

macOS

```sh
"$HOME/.jiuwendive/venv/bin/python" -m pip install "sherpa-onnx==2.0.4" "numpy==2.6.0"
```

Windows PowerShell

```powershell
& "$HOME\.jiuwendive\venv\Scripts\python.exe" -m pip install "sherpa-onnx==2.0.4" "numpy==2.6.0"
```

Quit the desktop app completely and relaunch it in an environment that can see these settings. `decider = "local"` selects local risk assessment only. To keep audio and screenshots on the computer, configure local speech recognition, vision and risk assessment together.

## Scope and privacy

- On Windows use the same regular desktop session for JiuwenSwarm and the target app. Enable microphone access for desktop apps. The worker checks Windows UI Automation for focus and password fields. It stops if it cannot verify the target. Windows cannot apply Mac exclusions. If `exclude_bundle_ids` is set, the worker refuses to capture on Windows.
- macOS requires microphone, screen recording, accessibility and input monitoring permissions. Verify which desktop app and Python process are requesting them. To exclude a Mac application add `exclude_bundle_ids = ["com.example.Private"]` before the `[base_urls]` table, using its actual bundle ID. The worker requires ScreenCaptureKit for exclusions and stops if it cannot filter the screen.
- Each task uses the active display. Opening and interacting with an application depends on the OS, accessibility support and vision model. Close sensitive windows and keep passwords and one-time codes off the display. Stay with your computer during operation.
- Nearby speech can trigger actions. Screenshots, transcripts and recent task context may be sent to your configured models. Check retention policies for any remote service. Stopping cannot recall a request already sent.
- Pressing Stop, minimizing the main window, changing conversations, locking the screen or taking over interrupts the session. The worker stops when it cannot verify the outcome or a risky action needs manual review. Click the button again to start another session.
