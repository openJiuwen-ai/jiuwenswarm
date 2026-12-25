# 安装、验收与交付

## 查询实例

在目标实例提供的终端执行。源码和 Wheel 环境使用 `jiuwenswarm`，桌面版使用 [`JIUWENSWARM_EXECUTABLE`](source-reading.md#确认宿主版本)。

```text
jiuwenswarm extension query --json
jiuwenswarm extension query "<插件 ID>" --json
```

第一条列出可用宿主上的插件，第二条查询指定插件。可用 `--domain agentserver` 或 `--domain gateway` 限定宿主。后端插件看 `state.active` 中的 ID、版本和目录。独立 `webui` 插件看 `state.packages` 中对应记录的 `status` 和 `active_version`。仅有安装目录不能证明插件已生效。

组合包按根清单的 `members[].path` 找到各成员的 `manifest.json`，用各自的 `package.id` 查询。没有清单时，用 `/extension query` 列出插件。整包状态见插件详情（`extensions.v2.show` 的 `package.overallStatus`）。按根 ID 查询失败不能说明组合包未安装。

服务不可用或查询范围不足时，说明哪些状态尚未确认。

## 执行安装和管理

只执行[用户已同意](../SKILL.md#安装与效果确认)的操作。安装会执行插件代码。安装外部包前核实来源、目标实例和执行范围，确认目标服务能读取 ZIP。

用户选择立即安装时，在目标实例的终端执行 `jiuwenswarm extension install "<ZIP 绝对路径>" --json`。独立包（含 `webui`）使用插件 ZIP，组合包使用根 ZIP 整包安装。

用户选择自行安装或目标实例不支持终端安装时，发送 ZIP 和 Web 命令，说明尚未安装，请用户执行后告知结果。不要在终端执行 `/extension`。

重载或卸载独立 `agentserver`、`gateway` 包可用 `jiuwenswarm extension reload "<插件 ID>" --json`、`jiuwenswarm extension uninstall "<插件 ID>" --json`。独立 `webui` 包和组合包使用下方的 Web 管理命令。

## 验收效果

1. 核对 ID、版本和激活结果。终端检查 `status`、`operation_status` 和 `verification_status`，Web 查看操作报告及当前状态。组合包核对整包和各成员。安装结果已包含所需状态时直接使用。遇到冲突、超时或部分成功时，先[查询实例](#查询实例)，避免重复安装。
2. 按用户场景触发功能。`business_verification: not_run` 表示业务效果尚未验证。`ui_notified` 只表示已发通知。遇到空白、报错或操作无响应，先排查。
3. 按反馈修改时，在工作副本中复验，核对生效版本和安装路径，只同步本轮改动到对应安装副本。重载后再次检查效果，避免重复安装同一版本。

## 交付给用户

发送最终 ZIP，简述用途、实际验证范围和安装状态。

转换或同步原版时，对照实现清单在最终回复中列出差异。改了入口或操作的，说明原来怎么用、现在去哪里操作、为什么改变。未实现的说明具体限制，尚未验证的单独注明。区分用户指定的改动与平台限制，相同部分可合并概括。

给用户的操作说明使用 Web 单智能体对话输入框中的 `/extension` 命令，替换为本次实际 ID 或 ZIP 绝对路径，不附加终端参数 `--json`。

**已安装**时，按插件类型给出维护命令，不再提供安装命令。

| 操作 | 独立包 | 组合包 |
| --- | --- | --- |
| 查询 | `/extension query <插件 ID>` | `/extension query <成员 ID>`，每个成员一条 |
| 重载 | `/extension reload <插件 ID>` | `/extension reload <根 ID>` |
| 卸载 | `/extension uninstall <插件 ID>` | `/extension uninstall <根 ID>` |

**尚未安装**时，只有用户同意安装、版本兼容且需要手动操作时，才给出 `/extension install "<ZIP 绝对路径>"`。
