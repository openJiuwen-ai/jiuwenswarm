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
扩展把"沙箱里有哪些技能、是做什么的"提供给平台，平台把这份清单并入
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
            name="csv-summary",                         # 技能名，等于技能目录名
            description="对 CSV 做行列统计并输出报告",      # 供模型选择技能
        )]

async def register_extensions(registry):
    extension = MySkillMetaSource()
    registry.register_skill_meta_source(extension)
    return [extension]
```

契约要点：

- `fetch_skills()` 在注册时调用一次，之后平台每轮对话刷新技能列表时再调用一次。每次返回当前的完整清单，
  沙箱里新增、删除了技能或改了描述，下一轮对话就按新清单来，不需要重启。清单对整个进程生效，不按会话区分。
- 平台每轮对话触发一次**后台**刷新：取数在独立线程里执行，调用线程（AgentServer 的事件
  循环）立即拿到当前生效的清单、从不等待——扩展慢只会让清单晚一两轮生效，不会卡住其他
  会话。单个扩展最多被后台线程等 2 秒，超时沿用上一份清单并告警一次。扩展可以做短耗时
  IO，但不要依赖长阻塞。
- 某次调用抛出异常、返回不合法的条目，或与其他扩展的技能重名时，平台继续使用这个扩展上一次给出的清单并
  记一条告警，其他扩展和当前对话不受影响。注册那一次出错仍然算扩展加载失败，其他扩展不受影响。
- `name` 进程内唯一；与本地技能同名时保留本地技能；技能名必须等于技能目录名（目录 =
  `<技能根目录>/<名称>`，启用 / 停用名单按目录名过滤）。
- 元数据不含路径：目录由平台按「技能根目录 + 名称」推导，脑手分离下技能根目录是沙箱后端
  声明的载体内工作区下的 `skills`（默认 `/workspace/skills`），其余部署沿用脑侧技能目录。
- 脑手分离下所有技能目录都只读，平台自动在系统提示词里提示模型不要修改，无需逐技能声明。
- 沙箱技能本期不携带权限声明，加载时不弹出审批；后续工具调用照常经过通用权限检查。
- 依赖 agent-core 对技能元数据 provider 的支持；不支持时清单被忽略并记录一条告警，本地技能不受影响。

完整设计见 server 模块 `docs/features/F_08_skill-sysop-read-unification.md`；示范模板见
`examples/extensions/skill_meta_source/`。

## 沙箱后端

一个沙箱后端就是一个配置类加一个直接实现 agent-core `SandboxLauncher` 的类，不需要继承任何平台基类。
完整示例见 `examples/extensions/sandbox_local_launcher/`：

```python
from openjiuwen.core.sys_operation.sandbox.launchers.base import LaunchedSandbox, SandboxLauncher
from pydantic import BaseModel

class E2BConfig(BaseModel):                 # 对应 sandbox.e2b.*，字段、类型、默认值都在这里
    sandbox_workspace: str = "/workspace"   # 沙箱内的工作区路径
    host_workspace: str = "/data/sandbox"   # 虚机内存放工作区数据的目录

class E2BLauncher(SandboxLauncher):
    config = E2BConfig                     # 声明：后端的配置模型
    remote_workspace = True                # 声明：用户数据在载体内（脑手分离）
    session_isolated = True                # 声明：每个会话一台载体；不写则项目级

    async def launch(self, config, timeout_seconds, isolation_key=None):
        cfg = E2BConfig.model_validate(config.extra_params or {})   # 校验配置
        session_dir = f"{cfg.host_workspace}/{isolation_key}"       # 每个会话一个数据目录
        base_url = await create_vm()                                # 创建载体
        await mkdir_in_vm(base_url, session_dir)                    # 建好要挂载的目录
        apply_mounts(config, [{                                    # 把挂载交给沙箱
            "host_path": session_dir, "sandbox_path": cfg.sandbox_workspace, "mode": "rw"}])
        return LaunchedSandbox(base_url=base_url)
```

然后用 agent-core 的 `SandboxRegistry.register_launcher("e2b", E2BLauncher)` 注册，用户把
`sandbox.launcher_type` 设为 `e2b` 即可。设计见 server 模块
`docs/features/F_04_session-scoped-sandbox-isolation.md` §12.6。

- 平台按属性名读取 `config`、`remote_workspace`、`session_isolated` 三个声明。`config` 对应
  `sandbox.<launcher_type>.*`，各字段均可配置，缺省取模型默认值；平台只读取 `sandbox_workspace`。
- `remote_workspace = True` 时不写宿主挂载，agent 的工作目录是 `sandbox_workspace`（缺省
  `/workspace`），技能目录固定是其下的 `skills`。
- `launch` 由后端实现：创建载体、建好挂载的源目录（必须事先存在）、把挂载写进沙箱策略。同一份启动器
  配置会被多个会话复用：远端工作区的后端每次用本会话的挂载覆盖整个列表，不要追加；
  数据留在宿主上的后端不要覆盖，平台已把宿主目录的挂载写在该列表里。agent-core 在创建沙箱时才读取
  这份共享配置里的挂载，按会话挂载目前不构成文件隔离（见 F_04 §12.6 的已知遗留）。
- 配置由后端校验，平台不代为检查：`launch` 开头按配置模型校验并报错，也可在注册入口校验并记日志。
- 没有 `remote_workspace` 属性的旧 launcher 仍按宿主挂载、项目级的载体处理，其参数块里的
  `sandbox_workspace` 过渡期内仍被识别（告警一次）。
