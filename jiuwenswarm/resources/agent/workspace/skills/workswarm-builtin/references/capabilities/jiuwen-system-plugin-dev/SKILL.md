---
name: jiuwen-system-plugin-dev
description: >-
  创建或修改 JiuwenSwarm 系统插件，将 DeepSeek Harness（DSH）插件转换为系统插件，
  以及评估、验证、打包、安装、查询、重载或卸载系统插件。
  Create or update JiuwenSwarm system plugins, port DeepSeek Harness plugins, and manage plugin packages.
---

# 系统插件开发与转换

根据用户需求新建或修改 JiuwenSwarm 系统插件，或将 DeepSeek Harness（DSH）插件移植到 JiuwenSwarm。交付可安装的 ZIP，按用户选择安装并确认效果。

## 选择任务

| 任务 | 阅读内容 |
| --- | --- |
| 根据功能描述新建插件 | [新建系统插件](tasks/create.md) |
| 修改已有插件、修复问题或同步原版更新 | [修改系统插件](tasks/edit.md) |
| 分析 DSH 插件、评估可行性或首次转换 | [转换 DSH 插件](tasks/dsh-convert.md) |
| 验证或打包已有源码 | [验证与打包](guides/verification.md) |
| 查询生效状态、安装、重载或卸载 | [安装与管理](guides/installation.md) |

先读所选任务，其他指南用到时再读。只分析、评估或执行单项操作时，完成指定任务即可。

## 开发流程

1. **明确需求。** 新建时按用户描述从[模板](#定位技能文件)开始，修改时先看已有实现清单。转换时[先查全原版效果并写入清单，再核对本平台能力](tasks/dsh-convert.md#逐项核对后再开发)，无需用户挑选要保留的功能。
2. **开发插件。** 在工作区按[开发指南](guides/package-development.md)编写插件并维护[实现清单](guides/package-development.md#留下实现依据)。遇到具体问题再[核对宿主接口](guides/source-reading.md)，按需查阅[界面](guides/frontend-development.md)、[Gateway](guides/gateway-development.md) 或[组合包](guides/bundle-development.md)指南。只修改插件文件。另装依赖、启动外部服务或使用凭据前确认授权。
3. **验证并打包。** 按用户的操作和预期结果[选择检查并生成 ZIP](guides/verification.md)。已约定只交付未验证 ZIP 时，按约定结束。

## 安装与效果确认

1. **ZIP 就绪后确认安装意愿。** 用户已表态就按其选择执行。未表态时先用 `ask_user` 问“现在安装插件吗？”，提供“立即安装”和“不安装，只交付 ZIP”，等待选择。即使需要用户在 Web 手动安装，也要先问。选择不安装时交付 ZIP 并结束。
2. **[安装并核对生效状态](guides/installation.md#执行安装和管理)。** 纯后台插件验证实际功能后交付。有界面时，说明查看位置和关键操作。
3. **界面可见后确认效果。** 用 `ask_user` 问“现在的效果你满意吗？”，提供“满意”和“不满意”，等待反馈。Web 可选“自定义”直接填写意见。只选“不满意”且原因不明时再追问。按意见调整后[重新验收](guides/installation.md#验收效果)并确认效果。若界面必须等本轮结束才能显示，改在回复末尾直接询问。

两次确认分开进行。提问工具不可用时直接在对话中问。发送 ZIP、列出命令或邀请用户随时反馈都不能代替提问。

无论是否安装，最后都按[交付说明](guides/installation.md#交付给用户)总结结果。转换时说明与原版的差异。

## 定位技能文件

`<技能>` 指本文件所在目录。模板在 `<技能>/templates/system-plugin/`，脚本在 `<技能>/scripts/`。已知绝对路径时直接复用。

内置版可直接用 `skill_tool` 读取模板，无需查找本地目录。读取模板清单时使用以下参数，读取其他文件时只替换 `jiuwen-system-plugin-dev/` 后的相对路径。

```json
{
  "skill_name": "workswarm-builtin",
  "relative_file_path": "references/capabilities/jiuwen-system-plugin-dev/templates/system-plugin/manifest.json"
}
```

运行脚本或直接读取本地文件时，如需定位内置技能，用宿主 Python **单独执行一次**下方命令。桌面版按[宿主执行方式](guides/source-reading.md#确认宿主版本)运行其中的 Python 代码。

```text
python -c "from jiuwenswarm.common.paths import get_agent_skills_dir; print((get_agent_skills_dir() / 'workswarm-builtin/references/capabilities/jiuwen-system-plugin-dev').resolve(strict=True))"
```

未得到有效目录时，核对是否用了目标实例的 Python。不要从工程路径推算技能位置，也不要搜索整个仓库、磁盘或历史备份。
