# 关闭加速技能后的请求级工具与引导修复

| 项 | 值 |
|---|---|
| 类型 / 编号 | bugfix / B_29 |
| 日期 | 2026-12-08 |
| 关联规约 | S_12_model-disclosure-and-delivery.md |

## 现象与根因

OfficeAce 的 20:04:53 PPT 请求中，pptx-craft 的 enable_turbo=false 已被发现层读取，
但模型仍调用 skill_acceleration_exec，导致安全护栏弹出 Turbo 授权卡。
请求级 renderer 只判断是否存在任意分段技能，通用指南却始终包含 PPT 调用示例；
根加载附录复用同一指南，使其他技能也收到 PPT 专属规则。

进一步通过空目录快照复现：没有任何可用加速技能时，工具仍留在 ModelCallInputs.tools，
仅将描述改成 No visible accelerators。auto_batch 的静态参数说明还保留 PPT 加速指令。
因此 Excel 启用不是误弹授权卡的必要条件，原先只归因于 Excel 触发指南的解释不完整。

## 修复范围

- renderer 接收当前请求可用的技能名，仅在 pptx-craft 可用时渲染既有 PPT 专属规则和示例；
  中英文及批量开关同向处理。根加载附录按所属技能渲染，Excel 附录不夹带 PPT 规则。
- 请求级 rail 在无可用技能、加速禁用或工具禁用时，移除当前模型请求中的加速工具和旧 section。
  所有分段均停用的技能不转作 legacy 能力；有可用 legacy 技能时仍保留原协议。
  共享工具卡、其他工具及注册表不变。
- auto_batch 的静态 schema 描述改为通用参数语义，PPT 专属调用指引由动态 renderer 提供。

用户本次只授权上述披露与工具移除修复，不修改授权前校验、执行权限、HITL 恢复、
前端卡片或技能配置。工作区原有批次错误展示及对应文档、测试改动保持不动。

## 验证

新增请求级回归在修改实现前为 16 failed，分别暴露 PPT 指令泄漏、静态 schema 的 PPT 指令，
以及空集合、全段停用和禁用场景下工具未移除。

修复后执行以下五份测试文件，176 passed，50.70 秒，无失败或跳过：

```powershell
.venv/Scripts/python.exe -m pytest `
  tests/unit_tests/server/runtime/skill_turbo/test_accelerator_model_integration.py `
  tests/unit_tests/agentserver/test_flash_turbo_discovery.py `
  tests/unit_tests/agentserver/test_skill_turbo_prompt_disabled.py `
  tests/unit_tests/server/runtime/skill_turbo/test_description_refresh.py `
  tests/unit_tests/server/runtime/skill_turbo/test_segment_acceptance.py `
  -o addopts='--asyncio-mode=auto' -o log_cli=false -q --tb=short --show-capture=no
```

记录：仓库本地 `.scratch/turbo-disclosure-regression.log`。
环境：Windows、仓库现有 .venv；Runtime 日志通过临时进程环境变量
OPENJIUWEN_RUNTIME_LOG_DIR 写入 `.scratch/turbo-disclosure-test-logs`，不修改服务配置。

使用真实 SDK Agent/模型调用入口和可控模型替身，观察最终收到的 tools/messages，覆盖
普通披露 rail、Flash、懒加载开关、PPT 关闭而 Excel 开启、全部关闭和 PPT 开启的原路径；
另核对中英文、技能根加载附录、共享工具卡隔离及既有单段/批次协议。
这些测试验证请求组装行为，不证明真实模型必然选择标准技能。
未运行真实 OfficeAce PPT 任务、格式化或静态检查；未重启服务、修改配置或提交代码。
