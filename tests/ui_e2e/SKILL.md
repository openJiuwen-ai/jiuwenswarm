---
name: ui_e2e
description: 运行 JiuwenSwarm Web UI 端到端测试并收集截图、日志、report.md、report.json。用于验证任务多模态、Todo 和 Cron Web UI 流程、复现浏览器交互问题、选择运行解释器、准备 Playwright 环境，或返回可操作的失败证据时。
---

# UI E2E

复用本目录现成脚本，不要临时重写浏览器测试流程。

## 使用脚本

- `todo_ui_report.py`：验证待办创建、状态更新、Tool Panel 展示。
- `cron_ui_report.py`：验证定时任务面板中的创建、预览、立即执行、开关和删除。
- `task_multimodal_ui_report.py`：验证任务输入框 ASR 录音态、实验功能 ASR 配置和全双工入口。
- `a2ui_chart_report.py`：启动独立 Vite fixture，以真实浏览器验证 A2UI Chart 像素、更新、隔离、历史、状态、交互、安全、响应式和性能观察。
- `run_suite.py`：顺序执行多个场景并汇总结果。

## 准备环境

- 选择用于启动 `jiuwenswarm.app` 和 `jiuwenswarm.app_web` 的 Python 解释器。
- 在该解释器里安装项目依赖（Playwright 已是核心依赖，随项目一起安装）。
- 确保 `jiuwenswarm/channels/web/frontend` 已安装前端依赖。
- 确保本机可用 Chrome/Chromium；没有时再安装 Playwright 浏览器。

常用命令：

```bash
export JIUWENSWARM_E2E_PYTHON=.venv/bin/python
"$JIUWENSWARM_E2E_PYTHON" -m pip install -e .
"$JIUWENSWARM_E2E_PYTHON" -m playwright install chromium
```

## 解释器选择

1. `--runtime-python`
2. 环境变量 `JIUWENSWARM_E2E_PYTHON`
3. `./.venv/bin/python`
4. 当前解释器

优先使用仓库自己的虚拟环境，不要硬编码个人机器路径。

## 执行

`run_suite.py` 和三个场景脚本的 `--home` 默认值均为当前用户的家目录（`Path.home()`），不会自动创建临时 `HOME`。

需要使用临时 `HOME` 做冒烟验证时，先准备独立目录及运行所需配置，再在套件或单场景命令中显式传入 `--home /tmp/ui-e2e-home`。

运行完整套件：

```bash
python3 -m tests.ui_e2e.run_suite --build
```

运行单个场景：

```bash
python3 tests/ui_e2e/todo_ui_report.py --build
python3 tests/ui_e2e/cron_ui_report.py --build
python3 tests/ui_e2e/a2ui_chart_report.py --report-dir .local/a2ui-chart/browser
```

A2UI Chart 场景不启动完整业务服务，也不依赖真实模型；它在浏览器执行前用后端 `A2UIProtocolSpec` 校验同一批确定性消息。报告只覆盖实际记录的浏览器版本，不能据此推断其他浏览器版本或真实模型/Gateway 端到端已验证。

需要指定已安装的 Chrome/Chromium（例如最低版本回归）时，使用 `A2UI_CHART_BROWSER_EXECUTABLE` 传入可执行文件绝对路径：

```bash
A2UI_CHART_BROWSER_EXECUTABLE=/absolute/path/to/Chromium \
  python3 tests/ui_e2e/a2ui_chart_report.py \
  --report-dir .local/a2ui-chart/browser-chromium-107
```

指定解释器或输出目录时，显式传参：

```bash
python3 -m tests.ui_e2e.run_suite \
  --build \
  --runtime-python "$JIUWENSWARM_E2E_PYTHON" \
  --report-root /tmp/ui-e2e-suite
```

```bash
python3 tests/ui_e2e/cron_ui_report.py \
  --build \
  --runtime-python "$JIUWENSWARM_E2E_PYTHON" \
  --report-dir /tmp/cron-ui-report
```

## 产物

- `report.md`
- `report.json`
- `backend.log`
- `ui.log`
- 若干截图

默认产物目录在 `tests/ui_e2e/artifacts/`。

## 场景

- `todo_ui_report.py`：启动真实 `jiuwenswarm.app`，验证待办工具链和 Tool Panel。
- `cron_ui_report.py`：启动真实 `jiuwenswarm.app`，验证 Cron 面板中的定时任务流程。
- `task_multimodal_ui_report.py`：启动真实服务和浏览器，以确定性麦克风夹具验证任务多模态入口。

## 输出结论

- 实际执行的命令
- 使用的运行时解释器
- 报告目录
- 每个场景的通过或失败状态
- 第一处可操作的失败信息
- 对应证据文件名，例如截图或日志
