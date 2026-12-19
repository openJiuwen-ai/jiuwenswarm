# 系统插件开发

新建或首次转换时，按[模板说明](../templates/system-plugin/README.md)在工作区创建插件。修改已有插件时沿用原有目录结构和用户数据。

## 选择插件身份

- 新插件按用途确定 `package.id`，在目标实例[按 ID 查重](installation.md#查询实例)。如有冲突，确认是升级已有插件还是使用新 ID。无法连接时注明尚未查重。初版默认 `0.0.1`。
- 正式升级沿用原 ID，版本号递增，避免与已安装版本冲突。本轮验收中按反馈微调，保持当前版本。用户已验收或上次已交付后再改，按正式升级处理。

## 填写 manifest.json

[模板清单](../templates/system-plugin/manifest.json)使用标准 JSON，不写注释。根据运行方式选择入口，保留实际需要的字段。

| 包类型 | 清单写法 |
| --- | --- |
| 单个后端插件 | `package.domain` 为 `"agentserver"` 或 `"gateway"`。在 `extensions` 登记 Python 入口，页面由后端渲染时保留 `ui` |
| [独立前端插件](frontend-development.md#独立前端插件) | `package.domain` 为 `"webui"`。用 `frontend.entry` 指向浏览器模块，省略 `extensions` |
| [组合包](bundle-development.md#根清单) | 根清单加 `is_bundle: true` 和 `members[].path`，移除 `package.domain` 与 `extensions`。成员各自提供完整清单 |

| 字段 | 怎么填 |
| --- | --- |
| `schemaVersion`、`package_type` | 声明格式用数字 `1`。系统插件的包类型为 `"extension"` |
| `package.id` | 宿主用它识别插件。1 至 128 位，以英文字母或数字开头，其余可用字母、数字、点、下划线和短横线。避开连续点、末尾点和 Windows 设备名 |
| `package.version` | 当前发行版本的字符串，按上面的身份规则选择 |
| `package.domain` | 代码运行的位置。会话和工具由 AgentServer 处理，请求和连接由 Gateway 处理，页内模块由浏览器加载 |
| `display.name`、`display.description` | 用户看到的名称和用途，分别提供 `zh` 和 `en` |
| `display.events[].name`、`display.events[].description` | 事件名和中英文用途说明。这里只用于展示，实际监听在代码中登记 |
| `extensions[].id` | 包内唯一的代码入口标识。同一个包可以有多个入口 |
| `extensions[].runtime`、`extensions[].module` | Python 入口用 `"backend"`。模块写相对包根的文件路径，如 `plugin/extension.py` |
| `ui.apiVersion`、`ui.items[]` | 界面协议版本用数字 `1`，每项声明一处界面贡献。没有界面时移除整个 `ui` |
| `ui.items[].type`、`ui.items[].id` | 模板使用 `"web.slot.contribution"`，每项用稳定且不重复的标识 |
| `ui.items[].slot`、`ui.items[].order` | 宿主提供的[显示位置](frontend-development.md#选择显示位置)及同一位置的排列顺序，数字小的在前 |
| `ui.items[].renderer.kind` | `"webui-tree"` 表示后端发送组件树，由宿主前端绘制 |

### 可选字段

| 字段 | 作用 |
| --- | --- |
| `enable` | 初始启用状态，布尔值。独立包默认启用，已安装副本以宿主记录为准 |
| `requires.host` | 宿主版本范围，如 `">=1.0.0 <2.0.0"`。多个条件用空格分隔 |
| `requires.packages[]` | 依赖的系统插件，用 `id` 和 `version` 指定包及版本范围 |
| `extensions[].requires` | 同包内依赖的入口 ID 列表。Python、npm 等外部依赖写入使用说明 |
| `ui.items[].scope` | 视图作用范围，如 `"session"` 或 `"application"`。独立前端插件的普通槽位需按槽位目录显式填写 |

## 注册后端事件

[模板入口](../templates/system-plugin/plugin/extension.py)里，`create_extension()` 为每次激活创建对象，`register(registrar)` 用 `register_event_handler` 登记事件、处理函数、匹配条件和 `HandlerLevel.USER`。包身份由宿主注入。

- `event.event_input` 是输入。匹配条件只用事件允许的字段。仅观察或加工结果时，调用一次 `await next_handler(event)`，保留原动作的失败和取消结果。只有契约允许且确需拦截时才直接返回该事件规定的结果。
- `ops` 提供本次调用能用的接口。以 `ops.package_metadata` 和 `ops.session_context` 为准，不缓存跨事件的 Ops。会话数据按会话分开，持久化优先用宿主提供的存储接口，不写进安装目录。
- 例如用量变化可以监听 `context.usage.updated`，再用 `await ops.session.usage(breakdown="summary")` 读取当前值。团队变化可从 `team.monitor_event` 取得团队名，用 `ops.team.members` 或 `ops.team.tasks` 查询对应范围。按目标版本确认接口可用再调用。

## 留下实现依据

`README.md` 面向使用者，发布双语说明时提供对应的 `README_EN.md`。在插件根目录维护一份 `CAPABILITY_CHOICES.md`，供下次修改时定位实现。每项记录预期行为、宿主依据、代码位置和验证方法。已有清单只更新受影响的条目。

| 预期行为 | 事件、接口与依据 | 插件代码 | 验证方法 |
| --- | --- | --- | --- |
| 输入框上方显示会话摘要 | `ui.ready` → `ops.ui.render`，`slots.json` 允许 `conversation.input.above` | `assets/index.mjs` 的 `summary` 视图 | 打开已有会话，核对位置和文字。切换会话后核对内容 |

转换时在同一份文件补上原版来源和版本，以及用户认可的差异。按需注明目标宿主版本、依赖和未验证项。不要复制源码、凭据或另建一份转换表。
