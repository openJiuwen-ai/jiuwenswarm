# 工具实例预加载后外层限时遗漏

| 项 | 内容 |
|---|---|
| 日期 | 2026-12-14 |
| 范围 | mcp_call_timeout_patch、stream_timeout_defaults |
| 类型 | 缺陷修复 |

AbilityManager 的 AnyIO 代理只记录期限，旧补丁依靠工具类 invoke 包装实施。
提前定义的子类可能遗漏，且 Tool 元类在创建实例时绑定 invoke，事后修改类仍
覆盖不到已经存在的实例。修复在 AbilityManager 已有 invoke_with_context 入口
在原任务中用 asyncio.timeout 实施一次限时，两个普通工具分派分支共用，内部清空本次 ContextVar 以免
重复套调用期限。保留原类级包装作为原路径兼容，不恢复跨任务 cancel scope。

反复 apply 保存原入口并重新包装一次，不叠加包装。测试对补丁前创建的真实 Tool
实例从实际调用入口执行，基线失败后修复通过。测试还原新增的模块绑定，避免
污染后续用例。旧 Core 已有同一入口，无新增 SDK API 依赖。

stream_timeout_defaults 只对数值型、有限且正的 HTTP timeout 不大于首包或 idle
期限告警，保持输入不变、输出补值不变和 null 继承语义不变。日志带模型名并按模型及配置数值去重，
不带模型凭据。未将告警升级为配置拒绝，也未修改默认超时或首包重试策略。

回归位于 tests/unit_tests/common/test_mcp_call_timeout_recovery.py 和
test_stream_timeout_defaults.py。MCP owner 清理仍由原生命周期处理。相同配置告警用 128 项缓存去重。限时
对不配合取消的协程不保证按数值硬返回，不能据此宣称远端已停止。

AM 入口与类级后备调用在同一任务中计时。工具吞掉取消并返回时，检查当前任务
是否新增外部取消请求，再检查计时器是否触发，避免把超期结果当成成功。

工具级停止守卫把单次新到取消转译为业务结果时，经
mark_cancel_translated_to_result 在任务上记录转译级别；入口收尾检查对恰好
等于该级别的取消豁免重抛（停止指引须送达模型），Task.cancelling() 计数原样
保留供回合收尾与 ACP 取消检测，更高级别的重复取消仍重抛。转译级别只在单次
入口调用内有效：入口开头清除早前调用或外层取消作用域留下的标记，期限到点时
同样清除本次记录的标记。
