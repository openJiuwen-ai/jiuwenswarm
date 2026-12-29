---
id: F_20261228_2206_subagent-roster
title: Work 和 Code 的子代理扩展构建顺序
type: F
author: cycong_1
author_email: changyucong1@huawei.com
modules: [agent-harness, code-agent, extension-runtime]
files:
  - jiuwenswarm/agents/harness/code/spec.py
  - jiuwenswarm/agents/harness/common/spec.py
  - jiuwenswarm/agents/harness/common/subagent_roster.py
  - jiuwenswarm/agents/harness/work/spec.py
  - jiuwenswarm/extensions_v2/event_types/agent_spec_build.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - tests/unit_tests/extensions_v2/test_agent_spec_build.py
  - examples/extensions_v2/subagent_review/README.md
  - examples/extensions_v2/subagent_review/README_EN.md
  - examples/extensions_v2/subagent_review/extension.py
  - examples/extensions_v2/subagent_review/manifest.json
  - examples/extensions_v2/subagent_review/rails/review_rail.py
  - examples/extensions_v2/subagent_review/skills/review_checklist/SKILL.md
  - examples/extensions_v2/subagent_review/tools/number_review_lines.py
designs: []
design_note: 依据用户确认的 SubAgent 方案，删除和注册保持独立，共用名单输出，重名由宿主校验。
---

# Work 和 Code 的子代理扩展构建顺序

## 实施

首次构建和完整重载共用 `prepare_build`。在主事件 CORE 内声明模式默认项，执行删除、注册，将结果交给主事件 USER。主事件显式清空时尊重空名单。Work 保留依赖父级组件的通用子代理工厂及原权限边界，首次关闭通用子代理时仍保存过滤后的基础 Rail，支持后续开启。Code 仅在尚未组合时走原有的组合路径。

2026-12-29 修订。Swarm 通过 SDK 是否提供 `SubagentOutput` 识别名单接口。示例直接按名称查找声明并从列表移除。Work 和 Code 通过声明来源字段、组合和构建接口判断子代理事件是否可用，移除了对旧注册和删除辅助函数的检查。

## 验证与交付

Work 首次构建和重载共用通用子代理的 Rail 筛选逻辑。开启 `general-purpose` 时，删除事件不包含该项，注册事件预留其名称，主构建事件和运行名单各出现一次。测试分别核对运行名单和注册声明，避免重复计数。

Python 3.12 下扩展、Harness、权限和重载相关测试 5606 项通过，16 项跳过。最终复测 362 项通过，含 Work 和 Code 隔离宿主中的 15 个 ZIP。L01 调用已删除的旧接口，按预期加载失败，原名单保持不变。此轮未调用外部模型。

移除辅助函数后，使用本地 agent-core 和 Python 3.12 复测子代理组合和主构建事件，167 项通过。在 Work 和 Code 测试宿主中用 A02、A03 1.0.1 ZIP 复测首次构建、重载和卸载恢复，均通过。

2026-12-29 在 Python 3.12 下复测主构建事件和子代理扩展。当前本地 SDK 通过 166 项，原依赖版本 `0b0f25313` 通过 163 项、跳过 3 项。另用 A02、A03 的 1.0.1 ZIP 分别在 Work 和 Code 测试宿主验证首次构建、完整重载与卸载恢复，两项均通过。

新 SDK 联合测试通过 165 项。使用现有依赖锁的兼容测试通过 162 项，3 项新接口用例跳过。新接口依赖 agent-core 同步交付，旧 SDK 仍沿用旧流程。示例见 `examples/extensions_v2/subagent_review`。独立本地服务使用真实 Web 上传和本地模型协议替身验证两个模式的安装、升级、卸载、冲突处理与派发，未验证外部模型的自主选择。

本模块的构建测试结束后清理新增的提示词优先级，避免影响后续用例。最终组合复测覆盖扩展、Harness、子代理组合、系统提示词和预热池，3,081 通过、4 跳过。额外的大范围回归中有两个 Worker TCP 测试在当前 macOS 设置零发送缓冲区时失败，原依赖同样可复现。
