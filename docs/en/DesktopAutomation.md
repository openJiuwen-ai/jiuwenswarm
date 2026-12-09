# Desktop automation (cua_agent)

`cua_agent` is JiuwenSwarm's desktop automation (computer-use) subagent. It observes the
host through **window screenshots** and operates native application windows with **real
mouse and keyboard input**: Notepad, Office, IDEs, chat clients, system dialogs, settings
panels, and so on.

The [Computer Use](https://gitcode.com/openJiuwen/computer-use) system plugin supplies
`cua_agent` and its desktop backend.

> **Important:** input is real. While it runs, it moves your mouse and types into whatever
> window has keyboard focus. Do not use the machine during a task, or enable
> `pause_on_user_input` (see section 5).

## 1. When to use it

| Target | Use |
|---|---|
| Web pages (URLs, websites, web apps, logging in to a site) | `browser_agent`, see [Browser tools](Browser.md) |
| Native windows on this machine (installed apps, system dialogs, the desktop) | `cua_agent` |
| Electron desktop apps such as Discord, Slack, VS Code, Spotify | `cua_agent` (they are native windows; the browser agent cannot reach them) |
| File or shell work that needs no GUI | The main agent's own tools |

When a task spans both (for example, copying a value from a website into a desktop app),
the main agent runs the web part with `browser_agent` first, then the desktop part with
`cua_agent`.

## 2. Prerequisites

- **JiuwenSwarm** with system plugin support.
- **OS** — macOS 14 or later (Apple silicon or Intel), Windows x64, or Linux x64 or
  ARM64 with glibc 2.28 or later. Linux requires an active X11 desktop and a system
  Python with PyGObject and AT-SPI. Use an interactive, unlocked desktop session.
- **Python** — the universal ZIP includes backends for standard CPython 3.11–3.14
  (`cp311` through `cp314`). The plugin selects the backend matching the architecture
  and Python ABI of the JiuwenSwarm runtime, including the Python bundled with an
  EXE or DMG. On Linux, the desktop system Python must also use one of these ABIs.
- **A vision-capable model** selected in JiuwenSwarm for desktop tasks.

## 3. Install and enable

1. Get the `jiuwenswarm-computer-use-<version>-universal.zip` plugin from your JiuwenSwarm
   distributor or from [Computer Use releases](https://gitcode.com/openJiuwen/computer-use/releases)
   when published there. The same ZIP contains the prebuilt backends for all supported platforms.
   Distributors can assemble the ZIP from the platform wheels with
   `interface_adapter/plugins/jiuwenswarm/build_plugin.py` in the
   [Computer Use source](https://gitcode.com/openJiuwen/computer-use/pull/84).
2. In JiuwenSwarm, go to **Extensions → My Extensions → Plugins → Create → Create from file**
   and upload the ZIP. Enable **Computer Use** on its system plugin card.
3. Go to **Settings → Computer Use**, turn on **Enable Computer Use**, and grant the
   requested OS permissions. On macOS these can include Screen Recording and Accessibility.
   If the switch is disabled, the settings page shows why.

**Upgrading an older EXE or DMG?** Quit the old app, install a JiuwenSwarm version with
system plugin support, and reopen it with your existing data and configuration. Then
import and enable the ZIP as above. The plugin reads your saved desktop automation
preferences on upgrade.

## 4. Usage

Describe the outcome you want on the desktop; you do not need to mention a subagent. Once
enabled, the main agent:

- delegates desktop work through the synchronous `task_tool` with `subagent_type`
  `"cua_agent"`, keeping your full objective in `task_description` rather than reducing it
  to steps;
- shows an "操作确认: cua_agent" card before each delegation, with the task and a note that
  the subagent may start apps (`launch_app`) and type text (`type_text`). The options are
  Allow once, Session allow, Always allow, and Reject; Always allow sets
  `require_approval` to `false`, so no session asks again (see section 5);
- asks you to confirm irreversible actions (sending messages, deleting files, submitting
  forms, payments) before they happen;
- does not script the GUI itself via Bash, PowerShell, pyautogui, AutoHotkey, etc.; if
  `cua_agent` is unavailable it says so.

### 4.1 Examples

- "Open Notepad, type hello, and save it to the Desktop as hello.txt."
- "Which windows are open right now?"
- "Compute 1234 × 5678 in Calculator and tell me the result."
- "Open Settings and switch to dark mode."
- "In VS Code, open the command palette and run Format Document."

### 4.2 How it works

The subagent uses `cua_repl` to find and inspect the target window, operate it, and
check the result. It can inspect screenshots and accessibility data when available.

## 5. Configuration

The plugin stores preferences under `plugins["openjiuwen.computer-use"]` in
`~/.jiuwenswarm/config/config.yaml`. It uses saved `react.subagents.cua_agent` preferences
for keys that have no plugin value yet.

| Key | Type | Default | Description |
|---|---|---|---|
| `enabled` | boolean | `false` | Enable desktop automation. Use the switch in settings. |
| `max_iterations` | int | `100` | Subagent iteration cap. |
| `snapshot_keep_last_k` | int ≥ 1 | `3` | Number of recent screenshots kept in full in context. |
| `pause_on_user_input` | boolean | `false` | Wait for the user to be idle before operating the desktop where input detection is available. |
| `require_approval` | boolean | `true` | Ask before delegating to `cua_agent`. Choosing "Always allow" saves `false`. Set it back to `true` to restore confirmation. |

Environment variable:

| Variable | Default | Description |
|---|---|---|
| `OPENJIUWEN_SUBAGENT_TASK_TIMEOUT_S` | `720` | Timeout in seconds for one `task_tool` delegation. Raise it for long desktop tasks. |

## 6. Safety

- Do not use the mouse or keyboard during a run; your input and the subagent's interfere.
  Enable `pause_on_user_input` if you need to share the machine.
- To stop desktop automation, click **Stop** on the active JiuwenSwarm task.
- Close or minimize unrelated windows that show sensitive information; screenshots are sent
  to the model.
- The subagent can start local programs with `launch_app` and type into any focused window
  with `type_text`. Enable it only for trusted tasks and models.
- Check carefully when the main agent asks you to confirm an irreversible action.
- The delegation card is the last check before the subagent takes over your desktop. After
  Always allow, set the plugin's `require_approval` back to `true` to restore confirmation.

## 7. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| **Computer Use** is missing from settings | The system plugin is missing or disabled | Import the ZIP and enable its system plugin card |
| The **Enable Computer Use** switch is disabled | The backend or desktop session is unavailable, or a restart is required | Read the reason shown below the switch and check the platform and Python requirements above |
| Desktop automation is unavailable with the current model | The model is known to reject image input | Select a model that supports image input |
| The plugin cannot access apps on macOS | Missing Screen Recording or Accessibility permissions | Check those permissions under **System Settings → Privacy & Security** |
| No desktop is available on Linux | No active X11 session or missing PyGObject or AT-SPI | Start JiuwenSwarm from an unlocked X11 desktop session with those dependencies installed |
| Window reported as minimized | Target window is minimized | Restore the window and retry |
| `could not bring window ... to the foreground` | OS refused the focus change (fullscreen app, system prompt) | Close the blocking fullscreen app or prompt and retry |
| Clicks miss, repeated actions have no effect | Weak vision model or very small targets | Use a stronger vision model; describe where the target is |
| Task reaches the iteration limit | The run hit `max_iterations` before finishing | Resume the task, or raise `max_iterations` for long tasks |
| Task ends with a timeout | Hit the 720 s delegation ceiling | Set `OPENJIUWEN_SUBAGENT_TASK_TIMEOUT_S`, or split the task |

## 8. Known limitations

- There is one foreground window and one mouse/keyboard, so desktop tasks cannot run in
  parallel with your own use or with another desktop task.
