# SkillDev Resource Sync 变更说明

本文档说明 `jiuwenclaw/agentserver/skilldev_agent/utils/resource_sync.py` 的目录约定、同步规则和测试关注点。

## 背景

SkillDev 任务会从前端或外部通道接收多类资源：普通参考文件、参考 Skill 包、工具定义、Agent 定义和 CLI 定义。旧逻辑容易把资源当作“追加写入”处理，导致用户删除或替换资源后，工作区中仍残留过期文件。

## 实现
`skilldev_agent/adapter.py` 处理对话上传，`skilldev/service.py` 处理显式删除。两条路径共用任务工作区中的 `resources/resource_state.json`。

## 规范
尽量不改动原有函数，非必要不新增代码。
保持函数单一职责，可读性强，注释清晰。

## 涉及文件

  - `skilldev_agent/utils/resource_sync.py` 负责资源写入、删除、状态记录和提示构造。

  - directImport 成功后记录直接导入的包名，导入的skill存放与 `skill/` 目录，记录到 `resources/resource_state.json` 中，避免后续重复进入 `ref-skills/` 或 `ref-files/`。

## 工作区布局

一次 SkillDev 任务的资源会落到当前任务工作区：

```text
<task_workspace>/
├── skill/
├── evals/
├── output/
└── resources/
    ├── resource_state.json
    ├── ref-files/
    ├── ref-skills/
    ├── available-tools/
    │   ├── <pluginId>__<toolName>.json
    │   └── tool_usage.json
    ├── agents/
    │   └── available_agents.json
    └── clis/
        └── available_clis.json
```

其中：

- `ref-files/`：普通参考文件。
- `ref-skills/`：参考 Skill 包，支持 `.zip` 和 `.skill`。
- `available-tools/`：工具定义文件以及工具使用目录。
- `agents/available_agents.json`：可用 Agent 定义。
- `clis/available_clis.json`：可用 CLI 定义。
- `resource_state.json`：资源状态表，目前用于记录 directImport 导入过的 Skill 包文件名。

## 输入参数

`write_uploaded_resources(task_workspace, params)` 支持以下资源字段：

```text
files
skill_packages / skillPackages
tool_spec_files / toolSpecFiles
skill_searched
```

普通文件和 Skill 包支持来源：

- URL：`url`

文件名从 `filename` 或 `name` 读取。

## 同步规则

### 普通文件与 Skill 包

普通文件与参考 Skill 包按本轮上传批次写入。未重新上传的附件会保留，显式删除由 `skilldev.resource.delete` 处理。通过去重检查的 URL 附件每次都会重新下载，状态表记录文件名和 URL。

### directImport 去重

directImport 的语义是“把用户给的 Skill 包直接导入到 `skill/` 目录作为当前 Skill”。这类包不应该再次出现在 `resources/ref-skills/` 或 `resources/ref-files/` 中。

流程如下：

1. `adapter.py` 收到 directImport 请求。
2. `collect_skill_packages(params)` 收集包信息。
3. `extract_packages_to_skill_dir(skill_dir, packages)` 解压到 `skill/`。
4. `record_direct_imported_skills(task_workspace, packages)` 把包名写入：

```text
resources/resource_state.json
```

状态示例：

```json
{
  "direct_imported_skills": [
    "example.skill"
  ]
}
```

后续 `write_uploaded_resources()` 和本轮附件提示会同时排除这些文件名。对 `file` 或 `skill` 执行显式删除时，`delete_uploaded_resources()` 移除匹配的文件名并保留 `skill/` 工作副本。即使参考目录里没有原始 ZIP，仅移除这条记录也计入 `deleted`。之后同名包可写入对应参考目录，Agent 会收到新包和解压目录的路径。

### 工具定义同步

支持输入：

1. 直接对象：从 `pluginId` / `bundleName` 和 `toolName` 推导工具身份。

每个工具定义写成：

```text
resources/available-tools/<pluginId>__<toolName>.json
```

当前请求中不存在的旧工具定义文件会被删除。

同步规则：

- 参数存在且json文件不包含时写入。
- 参数不存在且旧文件存在时删除旧文件。

## 错误处理

- `resource_state.json` 读取失败或 JSON 损坏时，记录 warning 并回退到空状态。
- `resource_state.json` 写入失败时，记录 warning，不中断主流程。
- Skill 包后缀非法时抛出 `ValueError`。
- URL 资源下载失败会沿下载逻辑向上抛错。

## 设计约束

1. 普通文件和参考 Skill 包只处理当前上传批次，工具定义按全量列表同步。
2. `resource_state.json` 只用于资源同步状态，不参与 Skill 运行时逻辑。
3. directImport 导入的包只排除 `ref-files/` 和 `ref-skills/`，不影响工具、Agent、CLI 定义同步。
4. URL 模式不做远端内容哈希比对。

## 测试关注点

建议覆盖以下场景：

- `resource_state.json` 路径、读写、损坏 JSON 回退。
- directImport 包名记录和去重。
- `ref-files/` 新增、更新和显式删除文件。
- `ref-skills/` 只允许 `.zip` / `.skill`。
- 未删除的 directImport 包不会重复进入 `ref-files/` 或 `ref-skills/`。显式删除后，同名新包可读且原有编辑保留。
