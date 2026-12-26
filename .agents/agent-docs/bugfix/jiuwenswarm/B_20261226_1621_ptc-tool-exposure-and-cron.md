---
id: B_20261226_1621_ptc-tool-exposure-and-cron
title: PTC 多模态外层直调与定时任务模式继承
type: B
author: xry
author_email: hsueiichi@gmail.com
modules: [ptc-runtime, cron]
files:
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/runtime/cron/models.py
  - tests/unit_tests/agentserver/test_code_adapter_multimodal_tools.py
  - tests/unit_tests/agentserver/test_cron_runtime.py
  - tests/unit_tests/symphony/test_toolkit.py
designs: [D-20261202-1105-ptc-mode]
---

# PTC 多模态外层直调与定时任务模式继承

## 现象与根因

在 develop 046aa7857 上，PTC 将多模态工具归为外层直调，但渐进式注册仍可将其标为延迟工具。即使搜索成功，外层调用仍会被 ProgressiveToolRail 拦截。该路径可解释 #17362、#17327 的发现报错。#17311、#17314 的脚本内拒绝符合契约。#17347、#17326 截图只显示替代调用，无法据此确定原始错误。

#17350 的一次性计划更新已完成时间转换，随后 CronTools.update_job 校验继承的 ptc.code.normal 失败，尚未提交 Gateway。沿用 releases/0.2.12 的 #17289 模式映射，补测更新路径。#17313 的工具调用成功，截图只传 type=auto，未传 mode。缺省策略由会话配置决定。

## 修复与验证

按 S_01_ptc-runtime-contract，在 Work/Code 共用的多模态构建入口声明外层直调，共享生成器使用本地工具卡。保留脚本拒绝、授权、审核以及未配置工具的限制。Cron 只接受已知 PTC 别名并在派发前转换。

Windows、Python 3.14.3，启用 JIUWENSWARM_PTC_ENABLED。新增回归修复前在两个适配器和一次性更新路径均失败。修复后运行 test_code_adapter_multimodal_tools、test_multimodal_capability_hot_reload、test_cron_runtime、test_ptc_rail_and_history、test_ptc_bridge_result_protocol、test_ptc_config_and_gates、symphony/test_toolkit，共 196 项通过。覆盖真实渐进式检查、两种脚本入口拒绝、模拟 Gateway 收到的补丁及编排服务收到的参数。

未连接真实模型或启动原生 V8、Gateway 调度。工具注册策略、调度模式或编排 schema 变更后应重跑对应回归。

## PR #17383 复查

合入 develop 763015e0b 后，Work 和 Code 的实例身份测试均复现了适配器重新取回全局生成器的问题。改为深复制无状态工具并保留实际注册实例，避免写入受保护的卡片字段。连续热更新验证能力管理器与适配器持有同一张卡，禁用后清空记录。新增测试比对 Cron 和 PTC 两侧完整的 PTC 别名集合，原有参数化用例继续验证每个映射值。

启用 PTC 和 pytest 的 asyncio 自动模式，原有七个测试文件加 test_cron_expr、test_cron_store、test_protocol_cron_contract，共 286 项通过。
