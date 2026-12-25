# 系统插件开发

**转换或按 DSH 原版修改时，按 `CAPABILITY_CHOICES.md` [完整还原原版效果](../tasks/dsh-convert.md#按清单开发)。** 在许可范围内优先复用原版成熟的业务逻辑、数据处理和[前端实现](frontend-development.md#复用与构建前端)，将依赖 DSH 的部分适配到宿主。即使需要重写，也只有用户明确要求或已核实平台限制时才可简化或省略。发现清单漏记功能时，先补全再实现。

在工作区单独建一个插件目录，只放要交付的文件。调研用的原版源码、临时资料和生成的 ZIP 都放在目录外。

新建或首次转换时，按[模板路径](../SKILL.md#定位技能文件)读取 [`manifest.json`](../templates/system-plugin/manifest.json)，按需改写。需要后端入口时再读[处理函数](../templates/system-plugin/plugin/extension.py)。[模板](../templates/system-plugin/README.md)无需运行或安装。修改时沿用现有结构和用户数据。文件较长时可分段写入。

## 选择插件身份

- 新插件按用途确定 `package.id`，在目标实例[按 ID 查重](installation.md#查询实例)。如有冲突，确认是升级已有插件还是使用新 ID。无法连接时注明尚未查重。初版默认 `0.0.1`。
- 正式升级沿用原 ID，版本号递增，避免与已安装版本冲突。本轮验收中按反馈微调，保持当前版本。用户已验收或上次已交付后再改，按正式升级处理。

## 填写 manifest.json

`manifest.json` 使用标准 JSON，不写注释。下表说明模板字段。独立前端包的 `frontend.entry` 见[独立前端插件](frontend-development.md#独立前端插件)，组合包的 `is_bundle` 和 `members[].path` 见[根清单](bundle-development.md#根清单)。

| 字段 | 怎么填 |
| --- | --- |
| `schemaVersion`、`package_type` | 声明格式用数字 `1`。系统插件的包类型为 `"extension"` |
| `package.id` | 宿主用它识别插件。1 至 128 位，以英文字母或数字开头，其余可用字母、数字、点、下划线和短横线。避开连续点、末尾点和 Windows 设备名 |
| `package.version` | 当前发行版本的字符串，按上面的身份规则选择 |
| `package.domain` | 代码运行的位置。`agentserver` 处理会话和工具，`gateway` 处理请求和连接，`webui` 在浏览器中运行 |
| `display.name`、`display.description` | 用户看到的名称和用途，分别提供 `zh` 和 `en` |
| `display.events[].name`、`display.events[].description` | 事件名和中英文用途说明。这里只用于展示，实际监听在代码中登记 |
| `extensions[].id` | 包内唯一的代码入口标识。同一个包可以有多个入口 |
| `extensions[].runtime`、`extensions[].module` | Python 入口用 `"backend"`。模块写相对包根的文件路径，如 `plugin/extension.py` |
| `ui.apiVersion`、`ui.items[]` | 界面协议版本用数字 `1`，每项声明一处界面贡献。没有界面时移除整个 `ui` |
| `ui.items[].type`、`ui.items[].id` | 模板使用 `"web.slot.contribution"`，每项用稳定且不重复的标识 |
| `ui.items[].slot`、`ui.items[].order` | 宿主提供的[显示位置](frontend-development.md#选择显示位置)及同一位置的排列顺序，数字小的在前 |
| `ui.items[].renderer.kind` | `"webui-tree"` 表示由宿主前端绘制组件树 |

### 可选字段

| 字段 | 作用 |
| --- | --- |
| `enable` | 仅兼容旧工作区的开关迁移。新包省略此字段，启用状态由宿主的安装记录管理 |
| `requires.host` | 宿主版本范围，如 `">=1.0.0 <2.0.0"`。多个条件用空格分隔 |
| `requires.packages[]` | 依赖的系统插件，用 `id` 和 `version` 指定包及版本范围 |
| `extensions[].requires` | 同包内依赖的入口 ID 列表。Python、npm 等外部依赖写入使用说明 |
| `ui.items[].scope` | 视图作用范围，如 `"session"` 或 `"application"` |

## 注册后端事件

[模板入口](../templates/system-plugin/plugin/extension.py)里，`create_extension()` 为每次激活创建对象，`register(registrar)` 用 `register_event_handler` 登记事件、处理函数、匹配条件和 `HandlerLevel.USER`。包身份由宿主注入。

- `event.event_input` 是输入。匹配条件只用事件允许的字段。仅观察或加工结果时，调用一次 `await next_handler(event)`，保留原动作的失败和取消结果。只有契约允许且确需拦截时才直接返回该事件规定的结果。
- `ops` 提供本次调用能用的接口。以 `ops.package_metadata` 和 `ops.session_context` 为准，不缓存跨事件的 Ops。会话数据按会话分开，持久化优先用宿主提供的存储接口，不写进安装目录。

### 调整 Work 或 Code 的主代理

在 agentserver 域订阅 `agent.spec.build`，匹配条件用 `{}`、`{"mode": "work"}` 或 `{"mode": "code"}`。在 USER Handler 中调用一次 `output = await next_handler(event)`，直接设置 `output.spec.max_iterations` 等字段，最后返回原来的 `output`。添加组件时，将同步无参工厂写入 `output.rail_factories` 或 `output.tool_factories`，工具名称要与键一致。无需调用额外的 Ops。不要记录完整 Spec，它可能包含模型凭据。

新建会话或完整重载后检查效果。禁用插件后再次完整重载，核对默认值和组件是否恢复。

## 留下实现依据

`README.md` 面向使用者，发布双语说明时提供对应的 `README_EN.md`。

在插件根目录维护一份 `CAPABILITY_CHOICES.md`，供下次修改定位实现。按功能记录预期行为、所用接口及依据、代码位置和验证方法。随进度补全同一条记录，只改受影响的部分。按需注明宿主版本和依赖，不复制源码、凭据或另建转换表。本次验证结果写在[交付回复](installation.md#交付给用户)中。
