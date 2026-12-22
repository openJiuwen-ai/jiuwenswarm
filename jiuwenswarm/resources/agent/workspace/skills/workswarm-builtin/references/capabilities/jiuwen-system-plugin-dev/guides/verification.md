# 验证与打包

按用户预期选择检查，直接运行对应命令。参数和报错信息不足以定位问题时，再读脚本实现。有交互时检查操作后的结果，初始界面或成功回执不能证明操作有效。

对照实现清单分别核对入口、主要内容和操作结果。多个入口共用同一页面时，分别确认能否打开，页面内容和相同交互只查一次。涉及设置时，核对更改后的效果和重开后的状态。只完成部分功能时写明缺项，无法实测的标为待验证。

## 一次完成选定检查

用宿主 Python 运行 [finalize_package.py](../scripts/finalize_package.py)。桌面版使用 [JIUWENSWARM_EXECUTABLE](source-reading.md#确认宿主版本)。按[技能目录](../SKILL.md#定位技能文件)替换路径。

```text
python "<技能>/scripts/finalize_package.py" "<插件目录>" "<产物>.zip" --ui-slot "<结果槽位>" --ui-root "<根组件>"
```

独立 AgentServer 插件的会话界面可用[内置检查](../scripts/checks/test_ui_ready.py)。`--ui-slot` 指定结果出现的位置。`--ui-root` 检查根组件类型，如 `Box`。若根组件是 `Text`，可将 `--ui-root` 换成 `--ui-text "完整中文文案"` 核对内容。

- **初始显示**直接运行上面的命令。脚本触发 `ui.ready`，核对宿主发到指定位置的界面。
- **一次交互**追加 `--ui-action "<操作槽位>" "<事件名>" "<动作 ID>"`。脚本从当前界面的根节点和 `children` 中定位唯一控件，按它声明的参数触发事件，再查目标位置的新输出。打开已渲染的面板时，核对控件指向的实例。需要输入时用 `--ui-data` 传入 JSON 对象，如 `{"checked":true}`。
- **业务逻辑或复杂交互**用现有测试，必要时只补关键行为。将测试路径追加到同一命令，单独跑业务测试时省略界面参数。测试可从 `JIUWEN_SYSTEM_PLUGIN_ZIP` 读取候选包，`JIUWEN_SYSTEM_PLUGIN_SOURCE` 和 `JIUWEN_SYSTEM_PLUGIN_SKILL_ROOT` 分别指向源码和技能目录。

脚本生成一份临时 ZIP，调用 [run_tests.py](../scripts/run_tests.py) 一次运行所选检查，全部通过后原样交付。无需提前打包或重复运行。明确允许覆盖时加 `--force`。执行外部代码前先核实来源和授权。

渲染失败时先看 `webui.render.error` 的目标、错误码和消息。必验项失败、跳过或缺少依赖时，说明原因，不能改用更弱的检查来宣称通过。

内置检查只核对后端发出的界面。根组件匹配不能证明内容和布局正确。真实数据、浏览器交互及独立 `webui` 包的效果在[安装后验收](installation.md#验收效果)。未验证的部分如实说明。

## 只检查包结构

仅需结构检查或没有适用的自动检查时使用。

```text
python "<技能>/scripts/build_package.py" "<插件目录>" "<产物>.zip"
```

[build_package.py](../scripts/build_package.py) 校验清单、运行域、入口和组合关系。独立 `webui` 包还会调用宿主的 `read_webui_package` 检查前端声明。脚本不执行插件代码。

输出放在插件目录外，ZIP 根层直接包含 `manifest.json`。排除本机配置、凭据和无关文件。仅执行此步骤时，说明“仅检查包结构，运行效果未验证”。

## ZIP 生成后

新建、修改或转换任务继续[安装与效果确认](../SKILL.md#安装与效果确认)。
