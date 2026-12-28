# server.run_command 规约

最近修订：2026-12-28。字段、示例、触发覆盖及证据维护在 [F_30](../features/F_30_server-run-command.md)。

## 1. 范围和契约

事件沿用项目名 server.run_command，对照 Claude command.run。当前接入 Worker DeepAdapter 的文本命令入口；Gateway 自行消费的命令和独立 command.* RPC 不在该入口内。插件 Ops 方法与命令目录不属于本次接口。

输入为 ServerRunCommandInput(command, args, origin, presentation)，输出为 ServerRunCommandResult(text=None, context=None, ref=None)。Python 通过冻结 dataclass 和 tuple 适配 Claude 对象与数组。

## 2. 不变量

| 编号 | 必须成立的行为 |
| --- | --- |
| CMD-01 | 平台先绑定真实会话、命令和来源，再触发事件；私有原生函数、Task 和完整结果不进入事件输入 |
| CMD-02 | 仅 args 可改写；command/origin 固定，presentation 省略时继承，改变时拒绝 |
| CMD-03 | USER 不调用 next 可接管命令，原生执行次数为 0；合法文字结果表达主动拒绝。有效接管结果即使没有文字也已消费，不得再作为普通消息触发 Agent |
| CMD-04 | CORE 在本次 Task/会话内最多执行一次原生函数，重复 next 复用结果或异常 |
| CMD-05 | ref 只能指向本次真实原生结果，携带 ref 时不得伪造原生文字；替换文字不能撤销已发生的副作用 |
| CMD-06 | context 每项为一条非空的隐藏用户消息；省略继承，显式返回保留完整原前缀；最终一次提交给模型上下文 |
| CMD-07 | 多 USER 的备注继承后仍对外层 next 可见；Session 身份、原生审批和 follow-up 事实不因改写文字丢失 |
| CMD-08 | 缺宿主帧的直接触发、跨 Task 借用及同会话重入不能执行受保护的原生 continuation |
| CMD-09 | 异常/取消关闭调用帧，不自动重试或回滚命令；备注提交失败不得伪装成功 |
| CMD-10 | 输入与输出校验、USER 故障隔离遵守既有 EventBus；非法 USER 返回不能作为可靠拒绝方式 |
| CMD-11 | 命令 Ops 保留本次请求已绑定的目录和模型快照；缺失字段从同一会话已准备的工作区及确认已应用的模型补齐。仅构建的默认模型不作为运行快照，未应用时沿用保存选择查询。会话身份采用宿主工作区查询的归一化口径，cwd 与项目根分别传递，不读取其他会话或进程默认 cwd，不为查询解析或激活模型；未知事实仍可为空 |
| CMD-12 | 先保留渠道既有的普通文本语义，再解析命令。Web 的 `/plan`、`/fork` 带非空正文时不触发命令事件，原文继续普通消息路径；已识别命令保持各自的参数语义，扩展自定义命令仍可接管 |
| CMD-13 | 聊天文本入口保持 0.2.8 的未命中语义：原生处理返回 None 且扩展未接管时，完整原请求继续普通 Agent 消息路径，涵盖有参、无参及定时任务输入。默认向原生处理器传递原文，保留大小写和分隔空白；只有扩展实际改写 args 时才重建原生命令入参。未命中使用私有原生回执传播，不将 None 直接作为事件输出，不重复执行原生处理；原生异常和取消继续传播 |

## 3. 生效与生命周期

个人版 Web 使用 WebSocket 的单 Agent 输入框在消息开头输入 `/` 时，通过 [包管理查询](S_02_backend-package-management.md) 获取候选。
已激活包仅按 `{"command": "report_preview"}` 这类单一条件注册、名称符合 `[a-z][a-z0-9_-]*` 的监听可展示。
同名仅展示一次，Web 内置命令优先。多个插件监听同一命令时，优先展示最先提供命令专属说明的插件，否则采用第一个监听插件的简介或包 ID。
展示顺序不改变处理器执行顺序。选中插件命令只补全，发送仍走 `chat.send`。候选不保证处理器最终接管。
禁用、卸载或重载后，下次打开面板重新查询。查询失败保留内置命令和技能。

bootstrap 注册唯一 CORE，用户包通过 registrar 注册/卸载 Handler。没有新增本事件 BUILTIN。Worker 没有终端测量时展示事实为 false/80。未命中的聊天文本继续原消息流程；USER 的有效接管或拒绝结果仍被消费，独立 command.* RPC 和客户端本地命令沿用所属入口规则。备注通过活跃或恢复的 Session 和 ContextEngine 保存，删除插件不会删除既有模型备注。

扩展按自己的匹配条件接管命令，不以原生命令白名单限制扩展名称。扩展未接管的输入继续遵守 0.2.8 的分类：已识别原生命令按原语法执行，其他文本进入普通消息；卸载后该包的 Handler 不再接管，其自定义名称恢复未命中回退。CMD-12 的渠道前置规则继续优先适用。

## 4. 验证入口

[事件与真实安装包测试](../../../../tests/unit_tests/extensions_v2/test_server_run_command.py)、[适配与真实 Core 上下文测试](../../../../tests/unit_tests/extensions_v2/test_server_run_command_adapter.py)。测试与独立进程证据的具体范围见 F_30 第 6 节。
