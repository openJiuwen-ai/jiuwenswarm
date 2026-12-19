# 安装、验收与交付

## 查询实例

在目标实例提供的终端执行。源码和 Wheel 环境使用 `jiuwenswarm`，桌面版使用 [`JIUWENSWARM_EXECUTABLE`](source-reading.md#确认宿主版本)。

```text
jiuwenswarm extension query --json
jiuwenswarm extension query "<插件 ID>" --json
```

第一条查询可用的后端服务，第二条查询指定插件。可用 `--domain agentserver` 或 `--domain gateway` 限定范围。`state.active` 中的 `package_id`、`version`、`root` 标识生效版本。`state.installed_packages` 的 `install_path` 仅说明安装位置。

独立 `webui` 插件和组合包在 Web 单智能体对话中查询。组合包按根清单的 `members[].path` 找到各成员的 `manifest.json`，用各自的 `package.id` 查询。没有清单时，用 `/extension query` 列出插件，在插件详情核对根 ID 和成员。按根 ID 查询失败不能说明组合包未安装。

服务不可用或查询范围不足时，说明哪些状态尚未确认。

## 确认安装意愿

用户已要求安装时直接执行。明确不安装时只交付 ZIP。未表态时，用 `ask_user` 询问“插件已打包，现在安装吗？”，提供“立即安装”和“不安装，只交付 ZIP”，等待用户选择。没有提问工具时通过对话确认。

安装会执行插件代码。安装外部包前核实来源、目标实例和执行范围。ZIP 必须能被目标服务读取。

## 执行安装和管理

| 插件类型 | 执行入口 |
| --- | --- |
| 独立 `agentserver` 或 `gateway` 包 | 终端执行 `jiuwenswarm extension install "<ZIP 绝对路径>" --json`。重载、卸载用 `jiuwenswarm extension reload "<插件 ID>" --json`、`jiuwenswarm extension uninstall "<插件 ID>" --json` |
| 独立 `webui` 包或组合包 | 使用下方的 Web 对话命令。组合包用根 ZIP 整包安装 |

只执行用户授权的操作。无法操作 Web 对话时，提供对应命令并说明尚未执行。不要在终端执行 `/extension`，也不要将组合包拆开安装。

## 验收效果

1. 核对 ID、版本和激活结果。终端检查 `status`、`operation_status`、`verification_status` 和 `state.active`。Web 查看操作报告及当前状态。组合包逐个核对成员，在插件详情查看整包状态。`extensions.v2.show` 返回的 `package.overallStatus` 不在对话命令中显示。遇到冲突、超时或部分成功时，先查询状态，避免重复安装。
2. 按用户场景触发功能。`business_verification: not_run` 表示业务效果尚未验证。`ui_notified` 只表示已发通知。区分已观察到的效果和需要用户实际查看的部分。
3. 涉及界面时，说明查看位置和操作方法，用 `ask_user` 询问“现在的效果你满意吗？”，提供“满意”和“不满意”，等待反馈。Web 可选“自定义”填写意见。只选“不满意”且原因不明时再追问。若界面要等本轮结束才更新，在回复末尾说明如何查看并请用户反馈，避免提前弹卡阻塞显示。
4. 本轮调整后复验，核对当前生效版本和安装路径，只将本轮改动同步到对应安装副本。重载并再次确认效果，不重复安装同一版本。纯后台插件验证后直接交付。

## 交付给用户

发送最终 ZIP，简述用途、实际验证范围和安装状态。给用户的操作说明使用 Web 单智能体对话输入框中的 `/extension` 命令，替换为本次实际 ID 或 ZIP 绝对路径，不附加终端参数 `--json`。

**已安装**时，按插件类型给出维护命令，不再提供安装命令。

| 操作 | 独立包 | 组合包 |
| --- | --- | --- |
| 查询 | `/extension query <插件 ID>` | `/extension query <成员 ID>`，每个成员一条 |
| 重载 | `/extension reload <插件 ID>` | `/extension reload <根 ID>` |
| 卸载 | `/extension uninstall <插件 ID>` | `/extension uninstall <根 ID>` |

**尚未安装**时，提供 `/extension install "<ZIP 绝对路径>"` 供用户自行安装。已知版本不兼容时省略安装命令，按[修改流程](../tasks/edit.md#核对宿主版本)交付未验证的 ZIP。
