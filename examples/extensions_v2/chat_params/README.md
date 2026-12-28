# chat.params 聊天自定义参数示例

包 ID 为 `example.chat-params`。将本目录的 manifest.json、extension.py、README.md、
README_EN.md 放在 ZIP 根目录，经现有 `extensions.v2.install` 安装到 AgentServer。
示例不会随源码或 Worker 自动安装，不需要新 UI 或 ui.render。

调用现有 chat.send，在原 params 中增加：

```json
{
  "session_id": "session-a",
  "query": "Generate this week's report",
  "extension_params": {
    "example.report": {"style": "brief", "max_items": 3, "include_summary": false}
  }
}
```

HTTP 使用 `/api/v1/chat/completions`，上述对象为请求体；保留原有登录、通道和会话访问配置。
这里只演示字段，不提供绕过登录的命令。通过现有调用方发送即可，不需要修改聊天页面。

`style` 填 brief / detailed，缺省 brief；`max_items` 填 1–20 的整数，缺省 5；
`include_summary` 填 bool，缺省 true。未传整个 extension_params 也会应用默认值。
这些是示例插件字段，不是平台模型参数；未知命名空间保留。

插件订阅 `chat.params`：平台提供会话上下文，插件校验、补默认值并调用 next；CORE 返回
候选，宿主确认后绑定本次请求。随后插件订阅已有 `prompt.context`，从平台传来的
`metadata.chat_params` 读取最终值，增加 `example.report` 提示 block，形成“简短、最多 3 项、
不加总结”的本次生成规则。提示按本次 language 选择中文或英文。
如果其他 USER 在 next 返回后移除了部分示例字段，提示消费者对缺失字段使用上述默认值；
整个命名空间被移除或清空时，不添加示例提示块。

### 用 `/report_preview` 验证 `ops.request.params()`

在支持 `ops.request.params()` 的 Server 上安装本目录的 1.1.1 版。个人版 Web 单 Agent 输入框中，
输入 `/rep` 可看到 `/report_preview` 和“预览本次周报配置”。点选后确认发送即可查看配置。
命令由 `extension.py` 注册，说明取自 `manifest.json` 的 `display.commands`。

要验证自定义参数，把上面请求的
`query` 改为 `/report_preview`，保留同一条请求里的 `extension_params`。
`server.run_command` 的 USER Handler 在模型执行前调用 `await ops.request.params()`，
只展示周报明确使用的三个字段。上述输入得到以下命令文本。

```json
{"style": "brief", "max_items": 3, "include_summary": false}
```

再直接发送一次 `/report_preview`，省略扩展字段。此时看到的是本次 `chat.params`
补齐的默认值 `brief / 5 / true`。其他插件可以在同一有效请求的任意 Handler 中使用相同
Ops，无需订阅 `prompt.context`。请求结束后无法用此方法查看上一条请求。

日志 `CHAT_PARAMS_READY session=... request=...` 表示参数链已经过该 USER；确定性验收
还需检查 Adapter 最终输入含规则，不能只以日志或模型回答为准。
传 `max_items=0` 得到 `CHAT_PARAMS_DENIED`，原因码 `EXAMPLE_REPORT_INVALID_COUNT`，
本次不会进入 Adapter / 模型。style / summary 错误分别返回对应示例原因码。

参数只保留在当前请求，下一轮重新处理，不写 metadata.json；原请求身份、正文、模型及权限
不能通过这些参数覆盖。完整生效范围与错误见
[S_24](../../../.agents/agent-docs/specs/jiuwenswarm/extensions_v2/S_24_chat-params.md)。

验证入口：`tests/unit_tests/runtime/test_chat_params_integration.py` 实际安装 ZIP 后调用公共
Runtime，并以真实 Adapter 构造的模型输入验收；外部模型被探针替代，不代表真实 LLM 验收。
