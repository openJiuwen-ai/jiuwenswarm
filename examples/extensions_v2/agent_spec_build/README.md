# 主代理构建示例

将本目录的 `manifest.json`、`extension.py` 和两份 README 放在 ZIP 根目录，通过扩展管理安装并启用。新建 Work 或 Code 会话，或对已有会话执行完整重载。示例将迭代上限设为 100，任务循环超时设为 1800 秒。发起调用时，`ReviewRail` 记录一行启动日志。工具 `demo_text_length` 对输入 `你好abc` 返回 5。

只想改变构建参数时，可以删除两行工厂赋值。只对 Code 生效时，把注册时的匹配条件 `{}` 改为 `{"mode": "code"}`。Handler 先调用一次 `await next_handler(event)`，再修改并返回同一份 Output。每个工厂必须同步、可无参调用，Tool 的名称要与字典键一致。

扩展自行选择要改的 `DeepAgentSpec` 字段。例如，在拿到 `output` 后写入 `output.spec.card.name = "review_agent"` 即可修改主代理名称并保留原 ID。停用后完整重载，会恢复默认名称。迭代上限等字段仍需满足取值要求，工具名称仍需避开内置工具。只启用可信扩展。

禁用示例后在下一次完整构建中核对默认配置和组件。Spec 可能包含模型凭据，避免记录或转发完整对象。
