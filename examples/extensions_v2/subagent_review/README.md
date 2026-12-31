# review_agent 子代理扩展示例

打开 [extension.py](extension.py) 的 `add_reviewer()` 即可看到完整声明。Work 和 Code 共用 `review_agent`，最多迭代 20 次。它根据审查清单检查代码，调用工具为原文编号，并在启动和调用工具前记录日志。

要求 Swarm 和 agent-core 都支持 `SubagentOutput`。在 Web 的「扩展 → 我的扩展 → 系统插件 → 创建 → 上传文件创建」选择 ZIP，确认开启。默认预置名单随模式和配置变化。

## 文件结构

```text
manifest.json                      声明扩展入口
extension.py                       定义两个事件处理函数、中英文提示词和 SubAgentSpec
tools/number_review_lines.py       给原始代码逐行编号，不执行代码
rails/review_rail.py               记录子代理启动和工具调用
skills/review_checklist/SKILL.md   指导如何用边界输入验证问题
README.md                          说明和测试方法
```

## 调用顺序

1. `subagent.dispose` 调用 `dispose()`。遍历 `output.subagents`，找到 `spec.agent_card.name` 为 `plan_agent` 的预置项后，用 `output.subagents.remove(spec)` 删除并退出循环。找不到时保留原名单。
2. `subagent.register` 调用 `add_reviewer()`。函数直接创建 `SubAgentSpec`，用 `output.subagents.append(spec)` 加入名单。两个事件可以独立使用。只想新增审查子代理时，去掉删除事件的订阅即可。
3. 宿主校验删除范围和重名，标记来源。它按当前包根目录解析 Tool、Rail 的文件路径和 Skill 目录。SDK 根据文件和类名构建工具及 Rail。包内 Skill 由宿主接入 SDK 的 `PackageSkillRail`，在子代理工作区中挂载清单。

例如，预置名单为 `[explore_agent, plan_agent]`，删除后得到 `[explore_agent]`，注册后得到 `[explore_agent, review_agent]`。

## 测试 Query

```text
请用 subagent_spawn 把下面的代码片段派发给 review_agent。让它先读取 review_checklist 技能，再调用 number_review_lines 给原始代码编号，返回工具原始结果以及审查结论。

def first(items):
    return items[0]
```

## 核对结果

- 派发记录中的 `subagent_type` 应为 `review_agent`。
- 子代理开始时记录 `ReviewRail invoked by review_agent`。调用行号工具前记录 `ReviewRail calling number_review_lines`。两条日志均为 INFO 级别，后者只说明已进入调用前回调。
- 工具应返回下方两行。检查工具结果，可以区分实际调用和模型自行编号。
- 核对技能读取记录和审查内容。清单要求给出行号、触发输入、影响、最小修复和回归用例。例如第 2 行传入空列表时会抛出 `IndexError`。

```text
1 | def first(items):
2 |     return items[0]
```
