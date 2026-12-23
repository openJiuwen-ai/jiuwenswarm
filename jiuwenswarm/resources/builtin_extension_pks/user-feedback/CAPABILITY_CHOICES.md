# 能力选择记录

本文件只记录「用户反馈」系统插件最终采用的宿主能力，不抄写平台文档。

| 项目 | 选择 | 依据位置 |
| --- | --- | --- |
| 交付方式 | 内置系统插件：源码目录随应用发布，启动时自动安装并固定开启 | `resources/builtin_extension_pks/README.md`、`docs/zh/extension/内置系统插件.md` |
| 运行域 | `agentserver`（本地服务加载，可直接读取本机日志、版本信息和设备标识） | `extensions_v2/assembly.py` |
| UI 槽位 | `application.sidebar.footer`（应用范围，入口按钮和反馈窗口，不需要打开对话；最多显示 3 项）；`conversation.turn.footer.actions`（会话范围，出错轮次下方的操作区，实例标识是这一轮的请求 ID，用于显示报错反馈的「提交反馈」按钮） | `resources/extensions_v2/webui/slots.json`、`channels/web/frontend/src/components/ChatPanel/MessageItem.tsx`、`features/chatTimeline/buildTurnTimeline.ts`（`turnFeedback`）、`features/webuiExtensionsV2/pageInstances.ts`（`MESSAGE_SLOTS`） |
| 渲染方式 | `webui-tree`：侧栏入口按钮 + `Modal` 弹窗，内容用 `Form`、`Form.Item`、`Input`、`TextArea`、`Switch`、`Button`、`Text`、`Box` 拼出 | `extensions_v2/webui/component_rules.py`、`docs/specs/S_17_webui-component-props.md` §4.22、§4.28 |
| 采用的事件 | `ui.ready`（槽位就绪时恢复入口）、`ui.click`（打开、选择类型、返回、提交、关闭）、`ui.cancel`（弹窗的取消、关闭按钮、Esc）、`session.turn_failed`（报错反馈，只观察不改变事件结果） | `extensions_v2/webui/constants.py`、`extensions_v2/event_types/session_turn_failure.py` |
| 复用的 Ops | `ops.ui.render`（发布界面树）、`ops.package_metadata`（平台注入的插件身份）、`ops.session_context`（失败事件附带的会话与连接信息） | `extensions_v2/handler_ops/ui.py` |
| 真实触发入口 | 用户点击侧栏底部的「反馈」按钮；表单提交按钮一次带回全部字段值；会话执行失败时平台发出 `session.turn_failed` | `features/webui/catalog/components/form-button.json`、`server/worker/execution_requests.py` |
| 报错反馈的订阅条件 | 宿主没有登记的事件类型不能注册处理器，否则整次插件激活失败。插件先确认宿主带有登记该事件的模块 `extensions_v2/event_types/session_turn_failure.py`，没有时不订阅 | `openjiuwen/core/extension/runtime.py`（批量注册失败即激活失败） |
| 报错反馈的过滤与去重 | 后台任务的失败和错误码为 `login_required` 的失败不提供入口（心跳任务由平台直接不发出事件）；按请求 ID 去重，没有请求 ID 时按「会话 + 错误码 + 错误信息」哈希；已反馈的记录保存在宿主工作目录的 `feedback-seen-errors.json` | `user_feedback/turn_errors.py`；`channels/web/frontend/src/hooks/useWebSocket.ts`（`login_required` 弹登录框） |
| 报错反馈的按钮位置 | 收到失败事件后，把「这一轮执行出错了」和「提交反馈」按钮渲染到 `conversation.turn.footer.actions` 中实例标识等于该轮请求 ID 的位置，紧跟在出错的这一轮下方，不弹出窗口。两者放在一个带边框的小块里：用 `Box` 的 `style` 设置边框和底色，颜色变量与网页端报错行相同（`--color-border-default`、`--color-action-secondary`），随主题变化。网页端只在出错的那一轮没有显示助手回复时，才在报错消息下方挂载这个位置（`buildTurnTimeline.ts` 标记 `turnFeedback`），有回复时沿用回复下方的位置。团队模式的回复不是助手消息，网页端不在它下方挂载这个位置，所以团队模式下出错的轮次一律在报错消息下方挂载，不论团队负责人有没有输出回复。位置尚未显示时，等它的 `ui.ready` 到达后再渲染。点击时从事件上下文的 `ws_id` 取得浏览器连接（会话级目标本身不带连接），在该连接的侧栏实例上打开问题反馈表单 | `user_feedback/extension.py`；`extensions_v2/webui/action_validation.py`（点击要求该实例已渲染）、`extensions_v2/webui/runtime.py`（`dispatch` 把连接写入 `metadata.ws_id`） |
| 报错反馈的表单 | 入口打开的是侧栏「问题反馈」的同一个表单，描述由错误信息、错误码、请求 ID 和原始错误预填，用户可以直接提交。预填内容的标签跟随界面语言（中文或英文），错误文本本身保持平台输出的原文。它是文本框的内容，只能是一种语言，所以不能像其他文案那样同时提供中英文、由浏览器选择；语言取自宿主的 `resolved_ui_language()`，因为插件的点击事件不携带浏览器语言 |提交成功后该位置的按钮变为「已反馈」，并写入已反馈记录；取消或提交失败时按钮保留。未使用的按钮只保存在内存中，重启后不再出现 | `user_feedback/extension.py`、`user_feedback/turn_errors.py`（`SeenFailures.mark_reported`） |
| 联系方式不预填 | 每次打开表单时联系方式留空，由用户自行填写；提交后也不保存联系方式。联系方式是用户自愿提供的信息，不应在用户不知情的情况下随反馈一并发出（用户要求，2026-12-29） | `user_feedback/extension.py`（`_fresh_values`） |
| 日志压缩 | 日志部件 gzip 压缩后上传（变小才压缩），文件名加 `.gz`；云服务在后台解压 | `user_feedback/submitter.py` |
| 未采用的能力 | `FileImport` 只对 Gateway 应用包开放，本地服务域的插件不能上传文件，所以本版不收集截图 | `agent_gateway/extensions_v2/webui/transfers.py` |
| 云服务地址 | 环境变量 `FEEDBACK_API_BASE_URL`，未设置时使用内置默认地址（`https://feedback-openjiuwen.com`）。只接受 https；http 仅允许指向本机（`localhost`、`127.0.0.1`、`::1`），用于本地联调，其他 http 地址按 `insecure_address` 拒绝发送，因为请求体包含用户描述、联系方式、设备标识和日志 | `user_feedback/submitter.py`（`resolve_api_base_url`、`api_base_url_problem`）；WorkSwarm 启动时读取 `~/.jiuwenswarm/config/.env` |
| 日志范围 | 服务日志、运行时日志、任务执行日志和 worker 错误输出；不读取会话记录和 `openjiuwen_runtime.log` | `user_feedback/logs.py` |
| 日志位置 | 通过 `common.paths` 的服务日志目录函数取得当前位置：`logs/server/`（agent_server.log）、`logs/gateway/`（gateway.log）、`logs/worker/`（jiuwen.log、runner.log、llm.log）、`run/worker-logs/`（worker 错误输出，可用 `JIUWEN_WORKER_LOG_DIR` 改位置）。`config.yaml` 的 logging 段移动目录时跟着变；旧布局（`logs/agent_server.log`、`logs/agent/` 等）只作兜底，同一日志取最新的非空副本 | `common/paths.py`（`get_server_logs_dir`、`get_gateway_log_dir`、`get_worker_logs_dir`、`get_run_dir`）、`user_feedback/logs.py`（`LOG_GROUPS`、`log_candidates`） |

## 验收方式

自动化测试位于 `tests/unit_tests/extensions_v2/builtin_plugins/`，通过真实的插件加载器安装本目录后执行。

1. 完全退出并重启 WorkSwarm 后，侧栏底部出现「反馈」按钮，点击后弹出居中窗口。
2. 分别提交一条新功能需求和一条问题反馈，在反馈云服务端能看到记录；问题反馈附带压缩的日志，新功能需求不附带任何文件。
3. 让一轮对话执行失败（例如模型调用超时）：这一轮下方出现「这一轮执行出错了」和「提交反馈」按钮，没有弹出窗口。有助手回复时按钮在回复下方；只有工具调用、没有回复文字时按钮在报错行下方；团队模式下一律在报错行下方。点「提交反馈」后打开问题反馈表单，描述已填入错误信息、错误码和请求 ID，日志默认勾选；提交后云服务端收到这条问题反馈，按钮变成「已反馈」。
4. 在表单里取消后按钮保留；已经反馈过的错误不再显示「提交反馈」按钮，重新打开这个会话时显示「已反馈」。定时任务失败、未登录时使用免费模型的失败不显示按钮。
5. 提交失败时窗口内显示原因，已填写的内容保留。
