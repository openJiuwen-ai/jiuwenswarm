---
id: B_20261218_1152_windows-elevation-retry
title: Windows 管理员授权后重复请求与结果误判
type: B
author: ShowHsiang
author_email: xiangxiaoneng@h-partners.com
modules:
  - jiuwenswarm/agents/harness/common
files:
  - pyproject.toml
  - uv.lock
  - jiuwenswarm/agents/harness/common/rails/permissions/_auto_permission/before_tool.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/agents/harness/common/tools/bash_tool_safety.py
  - jiuwenswarm/agents/harness/common/tools/command_tools.py
  - jiuwenswarm/agents/harness/common/tools/windows_elevation.py
  - tests/unit_tests/agentserver/permissions/test_auto_permission_pipeline.py
  - tests/unit_tests/agents/test_windows_elevation.py
  - docs/zh/工具权限与安全防护.md
  - docs/en/ToolPermissionsSecurity.md
designs: []
design_note: 用户确认直接修复现有命令执行与审批行为，不新增权限模式。
---

# Windows 管理员授权后重复请求与结果误判

## 现象与影响

[Issue #10702](https://github.com/openJiuwen-ai/jiuwenswarm/issues/10702) 反馈 Windows 上修改登录自启时反复要求确认。
应用内审批、系统启动授权和子进程是否修改成功是三件事。截图能说明重复请求，不能还原每次 Windows 错误码。
非提权对照中，PowerShell 成功启动的子进程可以退出 5，外层成功并非修改成功，子进程失败也非用户取消。

## 根因与修复决策

- 先只读分辨登录自启和系统服务。仅合并用户已明确授权且相关的操作。系统密码只交给 Windows。
- 在现有命令钩子中，按可信会话与请求 ID，在首次等待前登记一次前台启动。应用审批拒绝时也记录，
  使同轮可识别的 RunAs、服务、注册表和计划任务替代写入不再发起第二次请求。只读核实及新请求互不影响。
- PowerShell 和 cmd 的命令字符串可在首个动词前带单引号或双引号。启动与替代写入共用命令起始规则，
  避免用户拒绝后再次进入审批，也避免已有一次前台请求时漏拦。只读查询不消耗授权机会。
- 固定包含 [Agent Core #4102](https://github.com/openJiuwen-ai/agent-core/pull/4102) 的官方 SDK 0.1.23。
  直接保留 `windows_elevation` 返回的启动状态、Win32 错误码与子进程退出码。旧版 SDK 仅在约定的前台
  命令返回独立数值时读取子进程退出码，不据此推断用户拒绝。未变更 Windows UAC 或权限规则。

## 回归证据与范围

releases/0.2.11，Windows / Python 3.11.5，使用官方 SDK bcaf805fb 和 Gateway 6fe2da369。
锁文件校验、锁定安装通过。定向测试（含发布依赖、可选依赖和 Gateway 兼容性检查）：321 通过、14 跳过。
引号回归覆盖执行前检查、人工拒绝后的审批拦截和只读放行。使用模拟命令，不执行系统写入。
release 基线另有 Gateway 要求 `openjiuwen-e2a==0.3.1`、项目固定 `0.3.0` 的不一致，本次 SDK 更新未改动协议依赖。
模拟进程结果验证 Bash 和 PowerShell 均保留用户取消、拒绝访问、子进程失败、成功及状态未知五种结果。
范围：test_windows_elevation、test_bash_tool_safety、test_command_tools_sandbox、test_command_tools_posix_windows、
test_shell_environment、test_auto_permission_pipeline 和运行环境提示词顺序用例。
覆盖并行派发、审批拒绝、跨工具重试、前后台、只读查询、新请求、沙箱、语言及真实工具类与模拟进程的组合。
不操作实际服务，不采集凭据，未在安装包中手动点击 UAC。

## 适用边界

请求记录仅存于当前进程，最多保留最近 256 个已登记请求的标识和固定原因，不存命令或密码。
仅识别常见 Windows 调用和替代写入，不分析任意脚本，不替代安全策略或操作系统权限。
系统超时后子进程可能仍在执行，不能自动补发。说明已同步到中英文工具权限文档。
