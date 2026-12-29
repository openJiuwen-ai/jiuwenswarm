# 会话属性查询示例

把本目录的 `manifest.json`、`extension.py` 和两份 README 放到 ZIP 根目录，通过 AgentServer 扩展管理安装并启用。在当前会话发送 `/session_metadata`。

命令的 USER Handler 调用四个无参 Ops。`id()` 读取本次绑定的会话 ID，`metadata()` 触发 `session.metadata`，示例的查询 Handler 调用 `next_handler(event)` 交给平台读取。`surfaces()` 列出当前关联的界面类型，`version()` 给出运行宿主版本。插件无需自行收集会话上下文。

1. 在 A 执行命令，核对 `session_id` 与 `metadata.session_id` 一致。Web 界面关联后，`surfaces` 包含 `desktop`。
2. 切到 B 再执行，确认 ID 和标签来自 B。切回 A 复查。若也安装了会话标签示例，可先在 A 执行 `/session_tag add review`，验证后执行 `/session_tag remove review`。
3. 未保存资料时 `metadata` 为 `null`，无界面关联时 `surfaces` 为 `[]`。无构建日期时省略 `version.builtAt`。
4. 其他插件明确拒绝查询时，命令返回 `{"error":"DENIED"}`。读取失败或字段格式异常时，命令返回 `{"error":"METADATA_UNAVAILABLE"}`。这两种情况都由插件直接回复，命令不会转给模型。

`metadata` 包含 24 个固定公开字段。除标题、标签等基本资料外，也能看到保存的渠道、项目目录、模型配置、团队及模板、轮次编号、状态、持久化选项和定时任务 ID。`model_mode` 未记录时为 `null`。

会话有已保存的扩展字段时，命令还会输出 `metadata.extension_data`。例如安装[会话创建示例](../session_create/README.md)后新建会话，执行 `/session_metadata` 可看到 `extension_data.review_stage` 为 `pending`。分享输出前请检查插件数据和 `project_dir` 中的本地路径。

查询只读已保存的元数据，不额外查询历史、Git 或 Runtime。需要当前工作目录、有效模型、已提交用户轮数或实时运行状态时，分别调用 `ops.session.cwd()`、`ops.session.model()`、`ops.session.turns()` 或 `ops.session.state()`。

修改查询结果只影响本地副本。字段含义见[会话属性契约](../../../.agents/agent-docs/specs/jiuwenswarm/extensions_v2/S_27_session-metadata.md)。
