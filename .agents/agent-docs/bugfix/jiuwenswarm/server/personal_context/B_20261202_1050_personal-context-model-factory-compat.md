---
id: B_20261202_1050_personal-context-model-factory-compat
title: PersonalContext model_factory 与 releases/0.2.10 固定 Core 不兼容
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules:
  - jiuwenswarm/server/personal_context
files:
  - jiuwenswarm/server/personal_context/host_api.py
  - tests/unit_tests/personal_context/test_host_api.py
designs: []
design_note: 无独立 D；本次只为固定 Core 版本补齐构造兼容，不改变 PersonalContext 配置或运行契约。
---

# PersonalContext model_factory 与 releases/0.2.10 固定 Core 不兼容

## 现象与影响

PR11428 在 `releases/0.2.10` 依赖基线上启动时，AgentServer Worker 在
`PersonalContextHostAPI` 构造阶段抛出：

```text
TypeError: PersonalContext.__init__() got an unexpected keyword argument 'model_factory'
```

Worker 因此无法进入 `agent_ready`。REA 安装产物可以完成，记录也曾短暂变为
`connected`，但后续 MCP reload 失败后回写为 `registered`，扫描结果
`ready=false`，页面重新显示一键安装入口。

## 关联设计与当前契约

Host 持续通过 `PersonalContext.Config.model_client` 和 `model_request` 传递模型配置。
新 Core 额外允许构造期注入 `model_factory`；目标分支固定的
`openjiuwen@0d95413363aa` 只接受 `home`。

## 根因与修复决策

`host_api.py` 无条件传入 `model_factory=llm.Model`，与目标分支固定 Core 的构造函数不兼容。

修复采用构造签名探测：

- 支持 `model_factory` 时继续传入 `llm.Model`；
- 不支持时仅传 `home`，模型配置仍由现有 `Config` 传入。

未升级 Core，也未用宽泛的 `TypeError` 捕获掩盖构造期其他错误。

## 回归证据与适用范围

- 新增 `[False, True]` 双签名参数化测试，均通过。
- 使用 PR11428 独立 venv 的 `openjiuwen@0d95413363aa` 实际构造
  `PersonalContextHostAPI` 成功，输出 `PersonalContext True`。
- 8473 重启后 Worker 进入 `agent_ready`；通过 WebChannel 调用
  `rea.status.get(scope=all)` 返回 `ready=true`，REA MCP 为 `connected`，
  `tool_count=229`。
- `py_compile` 与 `git diff --check` 通过。
- 完整测试文件在 Windows 测试进程退出阶段仍受既有后台线程影响；新增用例本身
  已完成并通过。

## 防错模式与资料同步

跨仓依赖存在版本差异时，通过能力探测选择兼容调用，不用异常文本或平台判断。

## 遗留与后续

无。后续若升级到支持 `model_factory` 的新 Core，将自动继续使用新构造路径。
