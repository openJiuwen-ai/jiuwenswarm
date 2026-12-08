---
id: F_20261208_1210_cli-minimal-lazy-startup
title: Process CLI 接入极简模式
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
design_note: 用户明确要求回退启动依赖优化，仅保留 CLI 极简模式接入；复用已有 MinimalAdapter，不更改后端架构。
---

# Process CLI 接入极简模式

## 当前实现与范围

非交互 `--mode minimal` 的帮助和示例、交互 `/mode minimal` 及参数补全复用已有 MinimalAdapter。Minimal 的工作环境固定为 code，拒绝 `/plan`，不生成 minimal.normal；默认仍为 code.normal，既有 Work/Code/Team 选项保持原样。机器 JSON/JSONL schema 未扩展。

产品 Python 改动仅限四个 Process CLI 文件：commands.py、display_context.py、main.py、repl.py。同步三份 CLI 回归及中英文使用文档。

## 回退决定

2026-12-08 用户要求“只保留接入 CLI 的极简模式”。本分支已将所有后端、Runtime、Harness、SkillManager 初始化、配置提取、恢复协议提取、延迟导出及其专用回归恢复为固定目标 `22f9c64a985baa1f3b2f31ddd3fde987364009b2` 的实现。新增的 model_context_config.py、resume_protocol.py、skill_preparation.py 及启动导入边界测试随优化一并撤回。后端与目标逐文件相同，不在这个 PR 中保留共享审批 builder 或通配导出方面的额外修改。既有 Minimal 契约恢复目标版本。

开发过程中验证过的优化版本仅作为历史实验，不能作为当前保留的实现或性能承诺；对应源码提交与原始日志留在 Git 历史及工作区证据目录。

## 为什么没有稳定的端到端收益

“注册后依赖加载与初始化”是最后一条注册日志到 Runtime.start 的经过时间，不是 lint。延迟导入使该窗口提前结束；Runner、持久化、上下文配置、权限及第一次 Agent 执行仍需要的依赖，会在后续首次使用时加载。Python 进程第一次导入只付费一次，改变付费位置并不消除总工作。

旧固定快照的 Minimal 均值（秒）显示成本迁移：

| 版本 | 注册后阶段节省 | Runner 增加 | Agent→派发增加 | 后两段合计增加 | 命令→回复观察值 |
| --- | --- | --- | --- | --- | --- |
| 0.2.10 | 1.916 | 1.022 | 0.283 | 1.305 | 9.904→9.266 |
| develop | 1.461 | 0.641 | 0.605 | 1.246 | 8.732→8.443 |

后两段分别重新支付了约 68% / 85% 的第三阶段节省。该批次存在小幅均值下降，但阶段变快不能解释为同幅度总收益。内部打点中实际 Runner.start 约 17–20ms；较长的 Runner 窗口还包括首次 Runner 模块加载、配置和持久化等公共准备。

进一步延迟 SkillManager 的本机实验中，其实际构造仅约 3–4ms，模块导入约 17–24ms。Release 跳过 Team 准备使 Facade 构造窗口下降约 0.664s，Agent→派发整段仅下降约 0.139s；共同依赖在后续装配中仍会使用，不能重复累计嵌套 span 的节省。连接器/解析器约 3s 的注册链及必需的核心启动未修改，仍是主要成本。

进一步优化的最终批次：release Minimal 9.148→9.063s；锁定新 develop dc9e2c4 的复验为 8.602→8.994s，code.normal 控制组也增加约 0.356s，无探针 Minimal 8.809→8.818s 基本持平。每组 Minimal 仅 5 个样本，区间明显重叠，数据不能证明稳定的总时延改善，因此按用户决定撤回这些优化。

## 证据与验收边界

旧五阶段原始记录：cli-five-stage-current-20261208-1538。进一步优化实验：cli-minimal-next-final-20261208-1820；新 develop 合并后复验：cli-minimal-develop-sync-20261208-final。回退后的单独验证与安装包证据：cli-minimal-cli-only-rollback-20261208。

耗时记录来自 Windows 11/Python 3.11.15、新 OS 进程、隔离 home/config/data 和 legacy 布局，使用本地固定 HTTP/SSE 模型隔离外网与文本生成波动。五阶段之和到模型派发，Agent 首段正文和父进程收到回复另计；不是远端大模型性能或稳定 P95。回退后的测试和实际安装包检查在完成后追加，不把优化版本的通过数当作回退后结果。

## 回退后的实际验收

- 两分支净差异均为 12 个文件：四个 CLI 产品文件、三份 CLI 回归、中英文文档、当前 F 和两份索引。全部后端及 Harness 文件与固定目标一致。
- 回退后相关回归：0.2.10 **1269 passed，2 skipped in 219.58s**；develop **1271 passed，2 skipped in 202.48s**。
- 从干净工作树构建并全新安装 WHL：release 1826 个、develop 1950 个 Python 文件与构建源码和安装位置逐字节一致；RECORD 有效，同分支依赖和 Core pin 与固定目标对照一致。三个撤回模块在源码、包内和安装位置均不存在。
- 两版本共 8 次实际安装包 CLI 检查全部退出 0 并收到实际 Agent 回复：各自 minimal/code.normal，分别打点及无探针。Minimal 均为真实 MinimalAdapter 和三个原工具；打点样本的五阶段闭合、Agent 首段及 CLI 输出时间已核对。
- 每种组合仅一次冒烟，包含全新 Python 环境首次准备，原始时间单列，不混入历史预热后的正式均值，不作为回退后稳定性能的对照。
