---
id: B_20261212_1634_ptc-code-adapter-composition
title: PTC Code 模式懒初始化丢失 PTCRail
type: B
author: yangzequ
author_email: yangzequ1@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/agents/harness/ptc
files:
  - jiuwenswarm/agents/harness/code/spec.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/stream_execution.py
  - jiuwenswarm/server/runtime/agent_adapter/control_input_execution.py
  - jiuwenswarm/server/runtime/agent_adapter/management_requests.py
  - tests/unit_tests/test_web_plan_mode.py
  - tests/unit_tests/agentserver/test_chat_turn_method_guard.py
  - tests/unit_tests/agents/harness/code/test_code_deep_agent_spec.py
designs:
  - D-20261202-1105-ptc-mode
design_note: PTC 模式设计已明确 manager mode 与 profile sub_mode 分离；本记录补充懒初始化入口的实现偏差。
---

# PTC Code 模式懒初始化丢失 PTCRail 修复记录

## 现象与影响

请求层能将 `ptc.code.normal` 解析为 manager mode `ptc` 和 sub-mode `code`，但某些控制、流式、管理或 session prewarm 入口在 Adapter 尚未创建时只按 Code profile 选择 Adapter。CodeAdapter 随后以 `mode="code"` 创建，严格的 `mode == "ptc"` 判断不成立，`PTCRail` 未挂载，导致 PTC Code 场景无法使用 `run_code` / `wait_code` 等能力。

## 关联设计与当前契约

本修复关联 `D-20261202-1105-ptc-mode`。PTC Code 的实现可以复用 CodeAdapter，但 PTC 语义必须通过 `mode="ptc"` 保留，并以 `sub_mode="code"` 选择 Code profile；Work profile 同理使用 `sub_mode="work"`。

## 根因与修复决策

`_adapter_mode_for_request()` 的普通 profile 选择逻辑会把所有 Code profile 归一为 `"code"`。当懒初始化入口直接使用该结果时，PTC canonical mode 的 manager 语义被丢弃。新增 PTC-aware 的 Adapter 参数解析：识别 PTC canonical mode 后始终返回 `{"mode": "ptc", "sub_mode": "work"|"code"}`，其它模式继续使用原有 Deep/Code 选择。普通聊天、流式执行、控制输入、管理请求及 kernel/session prewarm 均复用该契约。

修复后仍发现 Code Spec Provider 在构建 rail 时硬编码 `mode="code"`，再次覆盖了 Adapter 的 PTC 语义。现改为把 Adapter 的 manager mode 写入 `CodeBuildContext`，由 Spec Provider 使用；团队成员的直接 rail 装配也采用相同的 PTC 判断。复核过程中又补上两处契约：PTC Code 仍应沿用普通 Code 的 compact prompt 判定，且请求同时提供 `mode="ptc"` 与 `work_mode="code"` 时，显式 `work_mode` 必须优先选择 Code sub-mode。

拒绝仅在 CodeAdapter 中无条件挂载 `PTCRail`：这会污染普通 Code 会话，违反 PTC 显式门禁和工具暴露边界。也拒绝只修请求解析：解析结果已经正确，故障位于后续懒初始化边界。

## 回归证据与适用范围

在 Windows Python 3.12.12 环境执行：

- `tests/unit_tests/test_web_plan_mode.py`：新增 Work/Code PTC 组合回归，相关用例通过。
- `tests/unit_tests/agentserver/test_chat_turn_method_guard.py`：23 项通过。
- `tests/unit_tests/agentserver/test_control_input_execution.py`：定向用例通过。
- `tests/integration/test_ptc_mode_e2e.py`：Work/Code PTC E2E 与 Gateway 路由断言共 16 项通过。
- `tests/unit_tests/agents/harness/code/test_code_deep_agent_spec.py`：Code/ PTC Spec rail mode 回归及完整 Code Spec 单测通过。
- `tests/unit_tests/test_web_plan_mode.py`：覆盖 `mode="ptc"` 搭配显式 `work_mode="code"` 的 Adapter 选择。
- `tests/unit_tests/agents/harness/code/test_code_deep_agent_spec.py`：覆盖 PTC Code 的 compact prompt 判定。
- 修改文件 `py_compile` 与 `git diff --check` 通过。

`test_agentserver_modes.py` 的全量定向运行在本机被既有环境权限问题阻断（`openjiuwen_runtime` 尝试创建 `D:\tmp\deploys` 返回 `WinError 5`）；该失败与本修复无关。为移除 pytest 默认参数后单独运行 `test_goal_runtime_adapter.py` 时，显式加入 `--asyncio-mode=auto` 后 74 项通过。

## 防错模式与资料同步

Adapter 的实现 profile 与 Runtime manager mode 是两个维度：PTC 必须保留 manager mode，Work/Code 通过 sub-mode 选择底层 profile；显式 `work_mode` 优先于 PTC 默认 sub-mode。PTC Code 的 rail 构建还必须保留 Code 的 compact prompt 语义。后续新增 Adapter 或 Spec Provider 入口时，既不能直接将 `is_code_profile_mode()` 的结果作为创建 mode，也不能在 Provider 内硬编码 `mode="code"`。本文档需随代码提交，并由文档同步工具维护索引。

## 遗留与后续

无代码遗留。若新增 PTC canonical mode 或新的 Adapter 创建入口，应补充对应的 mode/sub-mode 组合回归。
