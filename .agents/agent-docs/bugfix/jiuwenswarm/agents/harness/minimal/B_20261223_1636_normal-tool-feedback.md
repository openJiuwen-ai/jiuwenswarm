---
id: B_20261223_1636_normal-tool-feedback
title: 减少 Normal 重复命令并明确文件编辑前置条件
type: B
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
- jiuwenswarm/agents/harness/minimal
- jiuwenswarm/server/runtime/agent_adapter
files:
- jiuwenswarm/agents/harness/minimal/prompt.py
- jiuwenswarm/server/runtime/agent_adapter/interface_minimal.py
- jiuwenswarm/server/runtime/agent_adapter/normal_file_recovery.py
- tests/unit_tests/agentserver/test_normal_eval_tools.py
- tests/unit_tests/agentserver/test_minimal_runtime.py
- tests/unit_tests/agentserver/test_eval_mode_assembly.py
designs: []
design_note: 用户已确认按一体机 A 版时间线迁移工具行为，沿用本修复记录，无独立设计。
---

# Normal 文件工具说明与命令回显

旧说明没有明确区分查看内容和登记读取。使用 Shell 看过文件或只读了部分内容后，模型仍可能生成整个文件，随后被覆盖保护拒绝。Bash 结果还会把已在调用参数中的整段脚本再发给模型。

Normal 提示局部修改优先用 `edit_file`，通过 `read_file` 读取目标行，整文件覆盖需了解全文。Bash 只隐藏能精确匹配的回显。保留原始结果，避免按行裁剪误删警告、标准输出或错误信息。

`test_minimal_runtime.py` 检查模型收到的请求、真实命令执行、流式及错误结果。`test_eval_mode_assembly.py` 覆盖两种平台和评测开关。未改变公共工具权限或参数。该修复不保证模型一定选择局部编辑，实际时延收益需单独复测。

## 2026-12-26 A 版迁移

用户要求按一体机修复时间线迁移最终 A 版。以归档的 `interface_minimal.py` 摘要 `2f4c155f88b3` 为行为依据，按功能适配当前上游，未直接覆盖整份现场文件。A 版系统提示已与归档请求中的 933 字符文本核对相同。保留当前 Core 的跨会话读取状态隔离，不复制现场较旧的状态归属实现。

工具行为见 [S_06](../../../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_06_normal-evaluation.md)。Bash 等待与取回、输出首尾、草稿复用、范围读取和项目内受限直接编辑均已迁移。普通非沙箱会话仍用原生工具。沙箱显式超时优先于默认预算，不照搬现场可能延长显式超时的实现。已回退的搜索排序、首轮纠正和 B、C 版提示不迁移。

配套修复已通过 [agent-core !4842](https://gitcode.com/openJiuwen/agent-core/merge_requests/4842) 合入官方 `v0.1.22.agent_os`。默认依赖、Harmony 依赖和 `uv.lock` 均固定到 `openJiuwen/agent-core` 的 `26066899bdb4dcf5882198de7fd79bec9dac0b14`，包含默认关闭的 `_can_edit_unread` 子类入口。

Windows 源码配套联调 200 项通过、2 项跳过，覆盖工具装配、真实文件副作用、Bash 后台查询、取消、模型重试及会话清理。Core 文件工具回归排除 grep 后 147 项通过、6 项未选；未排除时有 5 个既有 Windows grep 用例失败。未运行新 Office 实验，未修改一体机 A 版，既有 A 版得分与时延不能直接算作本次上游代码的实测结果。
