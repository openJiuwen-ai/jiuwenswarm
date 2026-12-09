# 关闭技能加速后的授权入口修复

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_29 |
| 日期 | 2026-12-08 |
| 关联规约 | S_03_security-model.md；S_02_skill-routing-and-registration.md |

## 现象与根因

OfficeAce 的 20:04:53 PPT 请求中，发现层已读取 enable_turbo=false，
但模型仍可调用通用 skill_acceleration_exec。原权限入口不核对目标技能开关，
因此先弹出整批工具授权卡，再进入工具体内的执行校验。

## 方案替代

原提交 ff252dc09 按技能名过滤 PPT 指令、移除空清单工具并改写静态参数描述，
曾通过 176 项定向回归。用户确认将该部分整体撤销，改由开关控制授权入口；
ce6698148 已撤销原提交。原 renderer、工具参数说明、披露 rail 和对应测试已恢复，
历史测试结果不代表本次实现的验证结论。批次错误透传 B_28 保持不变。

## 当前修复

- 外部发现新增只读选项 include_disabled=True；默认发现仍过滤关闭技能。
  复用请求目录、元数据读取和严格 False 语义，按 roots 与内部技能名维持既有优先序，
  不注册包、不导入入口、不使用展示缓存。
- SkillTurboPermissionRail 在首次权限检查、权限确认恢复及业务询问恢复之前，
  重新发现显式 skill 对应记录。enable_turbo is False 时经 SDK 拒绝机制跳过当前工具，
  返回 skill_turbo_disabled 和标准 skill_tool 指引，不请求批准，也不执行工具体。
- 检查不依赖安全审计开关；开启或开关缺省时保留原审批，已开启的业务询问恢复不重复审批。
  回调复用 fail-closed 装饰器，异常终止执行，AbortError 与取消透传。
- 不按 PPT、Word、Excel 或用户措辞分支。未知技能、无显式 skill 的 query-only 调用保持原协议，
  不承诺覆盖授权前尚未确定目标的旧路由；不改业务审阅卡、断点格式或清理生命周期。

## 验证

实现前新增用例为 16 failed，暴露关闭时仍进入权限确认，以及发现接口无法读取关闭记录。
实现后最初两份定向文件为 70 passed；随后补充真实 SDK 的开启批准/拒绝、等待期间关闭和并行调用隔离用例。
完整相关回归为 549 passed、1 条第三方 AuthlibDeprecationWarning，38.15 秒，无失败或跳过。
日志为 `.scratch/turbo-switch-permission-regression.log`；覆盖以下 16 份测试文件：

```powershell
.venv/Scripts/python.exe -m pytest `
  tests/unit_tests/server/runtime/skill_turbo/test_skill_turbo_approval_tools.py `
  tests/unit_tests/server/runtime/skill_turbo/test_turbo_package_loader.py `
  tests/unit_tests/server/runtime/skill_turbo/test_batch_execution.py `
  tests/unit_tests/server/runtime/skill_turbo/test_batch_finish_parity.py `
  tests/unit_tests/server/runtime/skill_turbo/test_accelerator_model_integration.py `
  tests/unit_tests/agentserver/test_flash_turbo_discovery.py `
  tests/unit_tests/agentserver/test_skill_turbo_prompt_disabled.py `
  tests/unit_tests/server/runtime/skill_turbo/test_segment_acceptance.py `
  tests/unit_tests/agentserver/test_flash_permission_actions.py `
  tests/unit_tests/agentserver/test_flash_permission_lifecycle.py `
  tests/unit_tests/agentserver/test_skill_authorization_permission_rail.py `
  tests/unit_tests/agentserver/test_skill_turbo_hitl_resume_react.py `
  tests/unit_tests/agentserver/test_skill_turbo_hitl_tie_rewrite_repro.py `
  tests/unit_tests/agentserver/test_skill_turbo_interrupt_recovery.py `
  tests/unit_tests/agentserver/test_skill_turbo_resume_usage.py `
  tests/unit_tests/agentserver/test_skill_turbo_tools.py `
  -o addopts='--asyncio-mode=auto' -o log_cli=false -q --tb=short --show-capture=no
```

使用仓库现有 Windows .venv，Runtime 日志由临时进程环境变量
OPENJIUWEN_RUNTIME_LOG_DIR 写入 `.scratch/turbo-switch-permission-test-logs`。
通过实际 SDK AbilityManager/回调链、可控权限确认及工具体副作用计数，
验证单段、full、显式批次的发卡次数与执行次数；元数据由隔离临时技能目录提供。
另覆盖中断恢复、开关反复切换、未知目标、只读扫描与默认发现不变。
未调用真实在线模型、未运行 OfficeAce PPT 任务、未重启服务或修改配置；未运行格式化和静态检查。
