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

先读所选任务，其他指南用到时再读。只分析、评估或执行单项操作时，完成指定任务即可。

| 用户目标 | 先读 |
| --- | --- |
| 根据功能描述新建插件 | [新建系统插件](tasks/create.md) |
| 修改已有插件、修复问题或同步原版更新 | [修改系统插件](tasks/edit.md) |
| 分析 DSH 插件、评估可行性或首次转换 | [转换 DSH 插件](tasks/dsh-convert.md) |
| 验证或打包已有源码 | [验证与打包](guides/verification.md) |
| 查询生效状态、安装、重载或卸载 | [安装与管理](guides/installation.md) |

## 开发流程

### 1. 确定开发目标

新建时按用户描述选用[模板](#定位技能文件)，修改时先看已有实现清单。

**转换或按 DSH 原版修改时，必须先将原版功能和预期效果[写入 `CAPABILITY_CHOICES.md`](tasks/dsh-convert.md#查清原版效果并写入清单)**，再[核对本平台能力](tasks/dsh-convert.md#核对本平台能力)，[按清单高保真移植](tasks/dsh-convert.md#按清单开发)。

### 2. 开发插件

在工作区按[开发指南](guides/package-development.md)编写插件并维护[实现清单](guides/package-development.md#留下实现依据)。只修改插件文件。另装依赖、启动外部服务或使用凭据前确认授权。

- 涉及界面时，先按预期效果[选择展示位置和渲染方式](guides/frontend-development.md)。
- 按需查阅[宿主接口](guides/source-reading.md)、[Gateway](guides/gateway-development.md) 或[组合包](guides/bundle-development.md)指南。

### 3. 验证并打包

对照用户要求和清单中的预期结果[选择检查并生成 ZIP](guides/verification.md)。

## 安装与效果确认

已约定只交付未验证 ZIP 时，跳过以下步骤，直接[交付](guides/installation.md#交付给用户)。

> 提问工具不可用时，直接在对话中问。安装成功或用户同意安装都不能代替效果确认。

### 1. ZIP 就绪后确认安装意愿

- 用户已表态时，按其选择执行。
- 未表态时，用提问工具问“现在安装插件吗？”，提供“立即安装”和“不安装，只交付 ZIP”，等待选择。需要用户在 Web 手动安装时也要先问。

选择不安装时直接[交付](guides/installation.md#交付给用户)。

### 2. 安装与验收

[安装](guides/installation.md#执行安装和管理)并激活后，先[自行验收](guides/installation.md#验收效果)。发现插件问题先修复并复验。

- **有界面的插件**必须先做[浏览器自验](guides/installation.md#浏览器自验)。排查并多次尝试仍无法完成时，按清单补验。
- **纯后台插件**验收后交付。

### 3. 确认界面效果

**有界面的插件，无论浏览器自验通过还是完成清单补验，都必须询问满意度。**

说明入口、关键操作和预期效果，用提问工具问“你对插件的实际使用效果满意吗？”，提供“满意”和“不满意”，等待反馈。

用户不满意且原因不明时再追问。按意见调整并[复验](guides/installation.md#验收效果)后，再确认使用效果。

## 交付

无论是否安装，最后都按[交付说明](guides/installation.md#交付给用户)总结结果。

## 定位技能文件

`<技能>` 指本文件所在目录。模板在 `<技能>/templates/system-plugin/`，脚本在 `<技能>/scripts/`。已知绝对路径时直接复用。

### 读取内置模板

内置版可直接用 `skill_tool` 读取模板，无需查找本地目录。读取模板清单时使用以下参数，读取其他文件时只替换 `jiuwen-system-plugin-dev/` 后的相对路径。

```json
{
  "skill_name": "workswarm-builtin",
  "relative_file_path": "references/capabilities/jiuwen-system-plugin-dev/templates/system-plugin/manifest.json"
}
```

### 运行脚本或直接读取本地文件

如需定位内置技能，用宿主 Python **单独执行一次**下方命令。桌面版按[宿主执行方式](guides/source-reading.md#确认宿主版本)运行其中的 Python 代码。

```text
python -c "from jiuwenswarm.common.paths import get_agent_skills_dir; print((get_agent_skills_dir() / 'workswarm-builtin/references/capabilities/jiuwen-system-plugin-dev').resolve(strict=True))"
```

未得到有效目录时，核对是否用了目标实例的 Python。不要从工程路径推算技能位置，也不要搜索整个仓库、磁盘或历史备份。
