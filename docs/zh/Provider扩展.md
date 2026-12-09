# PathProvider 与 ConfigProvider 扩展

JiuwenSwarm 提供两个进程级 SPI，用于按业务替换工作区路径或配置来源。
未注册 Provider，或 Provider 对某一类别返回 `None` 时，继续使用内置默认实现。

完整示例见 `examples/custom_path_config_provider.py`。

## PathProvider

实现 `jiuwenswarm.common.path_provider.PathProvider` 后，通过扩展注册：

```python
async def register_extensions(registry):
    extension = MyPathProviderExtension()
    registry.register_path_provider(extension)
    return [extension]
```

Provider 可选择性覆盖单一路径类别，也可通过
`build_workspace_directories()` 替换或追加 openjiuwen `Workspace` 节点。
路径优先级为：显式调用参数或构造参数、Provider、内置默认实现。

`PathContext` 提供当前 `service_id`、`agent_id`、`workspace_key`、
`session_id` 及已绑定的租户路径，Provider 应据此保持租户隔离。
Provider 抛出异常时宿主记录 warning 并回退默认路径。

扩展必须在首个 checkpointer 创建前完成 `CHECKPOINT` 注册。AgentServer
会先加载扩展再初始化 AgentManager，因此标准启动链路满足该约束；
运行期间替换 Provider 不会迁移已经创建的 checkpointer。

当 `build_workspace_directories()` 返回绝对节点路径时，应由业务预先创建目录，
并避免让当前 openjiuwen `DirectoryBuilder` 自动创建该节点。

## ConfigProvider

实现 `jiuwenswarm.common.config_provider.ConfigProvider` 后，通过扩展注册：

```python
async def register_extensions(registry):
    extension = MyConfigProviderExtension()
    registry.register_config_provider(extension)
    return [extension]
```

`get_process_config()` 用于同步返回进程级配置快照。返回稀疏字典时，宿主会补齐
发布模板、解析环境变量并执行现有配置归一化；返回 `None` 或抛出异常时继续读取
`config.yaml`。

`load_agent_config()` 用于异步返回 agent 级配置。Provider 返回 `None` 或抛出
异常时，宿主回退内置实现。内置实现通过以下选择器决定是否叠加企业策略：

1. 环境变量 `JIUWENSWARM_CONFIG_SOURCE`；
2. `config.yaml` 顶层 `config.source`；
3. 未显式配置时，企业版使用 `enterprise`，其他版本使用 `yaml`。

可选值为 `yaml` 和 `enterprise`。社区版显式选择 `enterprise` 时会记录 warning
并回退 `yaml`；企业版可显式选择 `yaml`，用于只使用本地配置。

`set_config()` 仅在 Provider 提供 `write_process_config(config)` 时写回 Provider；
否则记录 warning 并保持原有的本地 `config.yaml` 写回行为。

## 沙箱技能元数据（SkillMeta）扩展

用于脑手分离：技能的 SKILL.md 与脚本只存在于沙箱一侧，脑侧不保存任何技能文件。
扩展把"沙箱里有哪些技能、在什么路径、是做什么的"提供给平台，平台把这份清单并入
技能列表；模型经 `skill_tool` 按名称加载，读取自动经沙箱完成，加载成功后技能被激活。
扩展只提供结构化数据：不编写提示词，也不决定模型如何加载技能。
实现 `jiuwenswarm.extensions.sdk.skill_meta.SkillMetaSourceExtension` 后注册：

```python
from jiuwenswarm.extensions.sdk.skill_meta import SkillMeta, SkillMetaSourceExtension

class MySkillMetaSource(SkillMetaSourceExtension):
    async def initialize(self, config) -> None: ...
    async def shutdown(self) -> None: ...

    def fetch_skills(self) -> list[SkillMeta]:
        return [SkillMeta(
            name="csv-summary",                         # 必须与 sandbox_path 的最后一段相同
            sandbox_path="/workspace/skills/csv-summary",  # 沙箱内绝对路径，与 launcher 挂载点一致
            description="对 CSV 做行列统计并输出报告",      # 供模型选择技能
            read_only=True,                              # 目录为只读挂载时声明；平台会提示模型不要修改
        )]

async def register_extensions(registry):
    extension = MySkillMetaSource()
    registry.register_skill_meta_source(extension)
    return [extension]
```

契约要点（注册期校验，违例时该扩展加载失败，其他扩展不受影响）：

- `fetch_skills()` 只在注册期调用一次，必须廉价、不做 IO；清单对整个进程生效，不按会话区分。
- `name` 进程内唯一；与本地技能同名时保留本地技能；必须与 `sandbox_path` 的最后一段相同
  （启用 / 停用名单按目录名过滤）。
- `sandbox_path` 必须是以 `/` 开头的沙箱绝对路径，不含反斜杠和盘符。
- `read_only` 可选，默认 `false`。技能目录以只读方式挂载时设为 `true`，平台会在系统提示词里提示模型
  不要修改这些目录、需要变更时告知用户。它必须与实际的挂载方式一致。这个标记只对沙箱技能有意义，
  本地上传的技能不受影响。
- 沙箱技能本期不携带权限声明，加载时不弹出审批；后续工具调用照常经过通用权限检查。
- 依赖 agent-core 对远端技能条目的支持；不支持时清单被忽略并记录一条告警，本地技能不受影响。

完整设计见 server 模块 `docs/features/F_07_skill-tool-sandbox-unification.md`；示范模板见
`examples/extensions/skill_meta_source/`。
