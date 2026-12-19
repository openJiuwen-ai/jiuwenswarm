# 验证与打包

根据用户要求的效果选择检查。优先使用现成检查，只有关键行为缺少覆盖时才补测试。

| 验证目标 | 执行方式 |
| --- | --- |
| 独立 AgentServer 插件首次向会话槽位发送一行固定文字 | 使用 `--ui-slot` 和 `--ui-text`，无需另写用例 |
| 点击、数据更新、后台处理或多个成员协作 | 触发实际事件，核对结果和关键失败分支。将适用的业务测试一起传给验证脚本 |
| 独立 `webui` 插件 | 检查浏览器入口、资源与槽位声明。在支持的工作台打开目标页面，核对首次显示和交互 |
| 只有配色、布局等需要实机查看的变化 | 无适用的自动检查时，先[检查包结构](#只检查包结构)，安装生效后在实际页面验收 |

## 一次完成选定检查

在宿主 Python 环境运行脚本。桌面版用 [`JIUWENSWARM_EXECUTABLE`](source-reading.md#确认宿主版本) 代替下方的 `python`。`<技能>` 代表本技能目录。

```text
python "<技能>/scripts/finalize_package.py" "<插件目录>" "<产物>.zip" --ui-slot "<会话槽位>" --ui-text "<预期文字>"
```

- 两个界面参数成对使用，值取自用户的验收条件。[通用检查](../scripts/checks/test_ui_ready.py)在临时环境注册 AgentServer 的事件类型，允许插件同时订阅业务事件。检查时只触发 `ui.ready`，按中文界面核对第一条 `webui.render` 的包 ID、会话、槽位和根组件 `Text` 的 `props.value`。业务事件、浏览器布局和 JavaScript 交互需要另验。
- 同时验证业务逻辑时，在命令末尾追加测试文件或目录。只跑业务检查时省略两个界面参数。测试从 `JIUWEN_SYSTEM_PLUGIN_ZIP` 读取候选 ZIP，`JIUWEN_SYSTEM_PLUGIN_SOURCE` 和 `JIUWEN_SYSTEM_PLUGIN_SKILL_ROOT` 分别指向源码和技能目录。
- [finalize_package.py](../scripts/finalize_package.py) 生成临时包，通过 [run_tests.py](../scripts/run_tests.py) 调用一次 pytest，仅运行选定检查。全部通过后，将同一份 ZIP 移到交付路径。明确允许覆盖已有文件时加 `--force`。

必验项失败、跳过或未执行时，先定位原因。缺少宿主模块、pytest 或 pytest-asyncio 时说明缺口，不能用结构检查代替必验项。临时目录只隔离安装数据，执行外部代码前应核实来源和授权。

## 只检查包结构

```text
python "<技能>/scripts/build_package.py" "<插件目录>" "<产物>.zip"
```

[build_package.py](../scripts/build_package.py) 校验清单、运行域、入口和组合关系。独立 `webui` 包还会调用宿主的 `read_webui_package` 检查前端声明。脚本不执行插件代码。

输出放在插件目录外，ZIP 根层直接包含 `manifest.json`。排除本机配置、凭据和无关文件。仅执行此步骤时，说明“仅检查包结构，运行效果未验证”。
