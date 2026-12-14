---
id: F_20261214_0924_process-cli-minimal
title: 进程式 CLI 接入极简模式
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
- jiuwenswarm/channels/process_cli
files:
- jiuwenswarm/channels/process_cli/commands.py
- jiuwenswarm/channels/process_cli/display_context.py
- jiuwenswarm/channels/process_cli/main.py
- jiuwenswarm/channels/process_cli/repl.py
- tests/unit_tests/process_cli/test_mode_options.py
- tests/unit_tests/process_cli/test_prompt.py
- tests/unit_tests/process_cli/test_repl.py
designs: []
design_note: 按用户明确要求拆分既有实现与验证；不增加独立设计或 Core 改动。
---

# 进程式 CLI 接入极简模式实施记录

## 范围与历史

2026-12-14 按用户要求将原合并 PR !11938 拆为两个独立评审单元；本分支基于 `releases/0.2.10` 的 `9057834754c8e185e2c55f9e3423544667da5437`。
[原合并实施与历史测量](https://gitcode.com/hw_liuyu/jiuwenswarm/blob/50ed88794548237de3a90b49e1ff150801eac985/.agents/agent-docs/features/F_20261208_1210_cli-minimal-lazy-startup.md) 保留在固定 Git 版本。本记录只承接本 PR 的范围，历史耗时不冒充本轮新基线测量。
Core 源码、依赖 pin、pyproject.toml 和 uv.lock 均不修改。

## 实现与边界

当前基线已可通过原始 `--mode minimal` 透传到 Runtime；本 PR 补齐公开帮助、REPL 候选与工作环境映射，不把已有底层透传误记为新能力。

- 非交互 `--mode minimal`、命令帮助、REPL `/mode minimal` 接入已有 Runtime Minimal 模式；模型配置、会话续接和 worker 命令保留既有协议。
- Minimal 的工作环境解析为 code，显示与透传保持 minimal；不将 Minimal 解释为 Plan 或 Team，不提供 `/plan`。
- develop 保留当前会话的工作/编码环境切换边界：编码环境可切 Minimal；工作环境需通过新的 Minimal CLI 会话进入。
- 本 PR 只变更 Process CLI 与相应测试、说明，不包含后台 import/init 优化。

## 验证

2026-12-14 在当前目标锁定依赖下运行 `python -B -m pytest -q -o addopts= tests/unit_tests/process_cli`：**1014 passed, 2 skipped in 233.42s (0:03:53)**。

两个版本分别验证 CLI-only Minimal、optimization-only Code/原始 Minimal 透传、两类改动合用的 Minimal/Code，共 **10 次真实源码 CLI 子进程**；均向本地固定 HTTP/SSE 模型发出请求、收到正文且退出 0。每个案例使用独立 legacy profile。测试产品源码与独立候选逐字节核对；这是源码入口功能验收，不是新 WHL、真实外网模型或性能基准。

配置/KV 提取函数与当前目标源码的结构对照一致；Core 和依赖声明保持。未运行格式化或静态检查；远端 CI 和维护者评审尚未纳入验收。
