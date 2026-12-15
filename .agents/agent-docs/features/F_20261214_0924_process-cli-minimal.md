---
id: F_20261214_0924_process-cli-minimal
title: 进程式 CLI 接入极简模式
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
- channel-access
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

2026-12-14 按用户要求将原合并 PR !11939 拆为两个独立评审单元；本分支基于 `develop` 的 `a3d90cc41c26cbfa472ad4c2638fcc423c8e82ac`。
[原合并实施与历史测量](https://gitcode.com/hw_liuyu/jiuwenswarm/blob/9fd42dd8434d8bc3a13c8bf50fe62875cd312955/.agents/agent-docs/features/F_20261208_1210_cli-minimal-lazy-startup.md) 保留在固定 Git 版本。本记录只承接本 PR 的范围，历史耗时不冒充本轮新基线测量。
Core 源码、依赖 pin、pyproject.toml 和 uv.lock 均不修改。

## 实现与边界

当前基线已可通过原始 `--mode minimal` 透传到 Runtime；本 PR 补齐公开帮助、REPL 候选与工作环境映射，不把已有底层透传误记为新能力。

- 非交互 `--mode minimal`、命令帮助、REPL `/mode minimal` 接入已有 Runtime Minimal 模式；模型配置、会话续接和 worker 命令保留既有协议。
- Minimal 的工作环境解析为 code，显示与透传保持 minimal；不将 Minimal 解释为 Plan 或 Team，不提供 `/plan`。
- develop 保留当前会话的工作/编码环境切换边界：编码环境可切 Minimal；工作环境需通过新的 Minimal CLI 会话进入。
- 本 PR 只变更 Process CLI 与相应测试、说明，不包含后台 import/init 优化。

## 验证

2026-12-14 在当前目标锁定依赖下运行 `python -B -m pytest -q -o addopts= tests/unit_tests/process_cli`：**1030 passed, 2 skipped in 187.14s (0:03:07)**。

两个版本分别验证 CLI-only Minimal、optimization-only Code/原始 Minimal 透传、两类改动合用的 Minimal/Code，共 **10 次真实源码 CLI 子进程**；均向本地固定 HTTP/SSE 模型发出请求、收到正文且退出 0。每个案例使用独立 legacy profile。测试产品源码与独立候选逐字节核对；这是源码入口功能验收，不是新 WHL、真实外网模型或性能基准。

配置/KV 提取函数与当前目标源码的结构对照一致；Core 和依赖声明保持。未运行格式化或静态检查；远端 CI 和维护者评审尚未纳入验收。

## 2026-12-15 评审修订

- 双索引使用既有 `jiuwenswarm/channels/process_cli` 模块分区与已登记导航；登记行复用现有索引 renderer 生成，保留源文档的逻辑模块元数据，不重排无关历史条目。
- 非交互 Plan/Team 拒绝提示明确列出 Minimal 与普通单 Agent 模式；Minimal 中的裸 agent/team 别名保留 code 环境，develop 的普通模式/Plan 上下文与 work/code 会话边界保持，0.2.10 的其他历史别名行为保持。
- `/mode` 用法从 MODE_ARGUMENTS 生成；中英文 Minimal 使用说明移到页脚之前。
- 本轮完整 CLI 定向回归：**1040 passed, 2 skipped in 191.82s (0:03:11)**。覆盖大小写裸别名、Minimal 到编码 Agent/Team 的 worker 参数透传、原有模式/环境边界、启动 Runtime 前的 Plan/Team 拒绝提示；历史 12 月 14 日验证继续按原版本保留。Core、依赖声明和锁文件未改。
