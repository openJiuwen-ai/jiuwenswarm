# 组合包开发

将需要一起安装和升级的多个后端插件打成一个 ZIP。成员可以属于同一运行域，也可以分属 `agentserver` 和 `gateway`。当前宿主只允许这两个域作为组合包成员，`webui` 需[独立打包](frontend-development.md#独立前端插件)。

单个后端插件可以直接渲染界面。只有多个插件需要一起管理时才使用组合包。

## 根清单

根目录放 `manifest.json`、使用说明和[实现清单](package-development.md#留下实现依据)。设置 `is_bundle: true`，用 `members[].path` 列出各成员的相对目录。根清单省略 `package.domain` 和 `extensions`。

```json
{
  "schemaVersion": 1,
  "package_type": "extension",
  "is_bundle": true,
  "package": {"id": "example.workbench", "version": "0.0.1"},
  "display": {
    "name": {"zh": "工作台", "en": "Workbench"},
    "description": {"zh": "协同处理接入请求和会话事件", "en": "Coordinate incoming requests and session events"}
  },
  "members": [{"path": "plugins/session"}, {"path": "plugins/access"}]
}
```

## 成员与依赖

- 每个目录按[独立包](package-development.md)提供自己的清单、代码和资源。根与成员的 ID 互不相同。当前 Core 的 `members` 接受 1 至 50 项，路径不能越界、重复或相互嵌套，成员不能再是组合包。
- 在成员的 `requires.packages` 中声明依赖。宿主按依赖关系确定加载顺序，不能有循环依赖。
- 跨进程协作时，核对宿主实际传递的字段及会话或连接标识。Gateway 与 AgentServer 不能共享 Python 对象或事件上下文。

对根目录[验证并打包](verification.md)。[安装后核对各成员的生效状态](installation.md#查询实例)，从实际入口触发协作，检查各成员是否收到预期数据，以及其他会话是否受影响。
