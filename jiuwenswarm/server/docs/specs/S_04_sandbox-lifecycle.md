# Sandbox 生命周期

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_04 / sandbox-lifecycle |
| 关联模块 | jiuwenswarm/server/{sandbox_lifecycle.py, sandbox_config_rpc.py, sandbox_policy_render.py, sandbox/jiuwenbox_runner.py, sandbox/port_util.py, handlers/sandbox.py, agent_ws_server.py（_bootstrap_internal_jiuwenbox）} |
| 最近一次修订日期 | 2026-12-09 |
| 关联 feature | F_01_sandbox-backend-plugin.md（N9–N18）、F_04_session-scoped-sandbox-isolation.md（N20–N23、N26） |
| 关联 bugfix | B_09_remote-cwd-rebind-and-enabled-gate.md（N22(e)/N24：重绑透传 remote + enabled 门控）；B_10_plugin-launcher-config-rpc-policy-set-silent-noop.md（N17：配置 RPC 写入口同口径拒绝）；B_12_jiuwenbox-health-auth.md（N25） |

## 范围 / 边界

### 本规约管什么

- sandbox auto-start 条件链（8 步 gate）：launcher_type 为插件 → enterprise 跳过 → macOS 跳过 → enabled=true → startup_mode=internal → 平台是 linux/win → 非 yuanrong → policy_file 存在。
- JiuwenBoxRunner 单例：ensure_running / shutdown / get_stderr_tail；host + port + startup_mode + policy_path + extra_env 入参。
- 端口分配：handlers/sandbox.py 的 `allocate_internal_jiuwenbox_port` → preferred_port 冲突自动回退 → AgentWebSocketServer 进程内 `_is_tcp_port_bindable` / `_pick_free_tcp_port`（AgentServerServices 门面暴露）。
- sandbox 端点持久化：auto-start 成功 → `update_sandbox_endpoint(url, sandbox_type, startup_mode="internal", policy_file=effective_policy_file)`；`sandbox.enabled` 同步置 `True`。
- Windows 平台 sandbox policy runtime 副本：sandbox_policy_render.ensure_copy_exists() 为 box-server 提供 runtime 级覆盖文件。
- shutdown 两步清理（app_agentserver.py finally）：先 DELETE 远端沙箱（HTTP → box-server）→ 再停 box-server 子进程（JiuwenBoxRunner.stop()）；企业版 sidecar 跳过 step 1。**插件载体路径例外**：经 `shutdown_plugin_sandboxes()` → `SandboxGateway.release_all_sandboxes()` 逐个 `launcher.delete`，不读 `sandbox.url`、不碰 box-server。
- `agent_ws_server._bootstrap_internal_jiuwenbox` 的 best-effort 契约：失败一律 warning，绝不阻断 AgentServer 启动。

### 本规约**不**管什么

| 子主题 | 归属 spec |
|---|---|
| AgentManager / AgentWarmPool / agent_adapter | [[S_03]] runtime-agent-management |
| HANDLERS 注册表 / 默认路径 | [[S_02]] request-pipeline-dispatch |
| im_connector Plugin、im_hosting 托管 | [[S_05]] im-channel-integration |

## 不变量

1. **auto-start 条件链严格按顺序**：gate 自上而下命中失败即 return，不往后看；`enterprise=True` → 整条跳过，sidecar 由 K8s 提供。
2. **startup_mode 必须显式配置**：`get_sandbox_startup_mode_explicit()` 读 yaml 字段缺失返回 None，走默认 host 模式不拉起 box-server；**不要**用 `get_sandbox_startup_mode()`（它在字段缺失时回落默认 internal，会让没在用沙箱的用户升级后突然多出进程）。
3. **enabled=false 优先级最高**：Windows 平台 `sandbox.runtime.enabled=False` 时整条跳过 auto-start；即使 startup_mode=internal 也不拉（opt-in 默认 false）。
4. **JiuwenBoxRunner 单例**：`JiuwenBoxRunner.instance()` 是进程内唯一实例，构造参数 host/port/startup_mode/policy_path 首次生效；ensure_running 后续调用幂等。
5. **shutdown 两步顺序不能颠倒**：先 DELETE 远端沙箱（box-server 活着才能响应）→ 再停 box-server 子进程。反过来 DELETE 必败、沙箱没清。
6. **Windows box-server 需 JIUWENBOX_BUNDLED_PYTHON / JIUWENBOX_VENV_DIR / JIUWENBOX_RUNNER_PYTHON 三个 env**：runner 必须是标准 CPython（非 uv trampoline/venv launcher）——`_is_std_cpython()` 判定 `python.exe` 父目录有 `python3*.dll` 且不在 Scripts/ 子目录。
7. **yuanrong 沙箱不走本地 box-server**：`sandbox.type=yuanrong` auto-start 跳过（YuanRong 用 YR_* env + yr.init）。
8. **sandbox auto-start 永远不阻断启动**：`_bootstrap_internal_jiuwenbox` 内部 `except Exception: logger.warning(...); return`；失败留给 TUI `/sandbox enable` 重试。
9. **两字段正交**：`sandbox.launcher_type` 选载体、`sandbox.type` 选交互，分别查 `SandboxRegistry` 的两张表；空值/`pre_deploy` 走 `PreDeployLauncherConfig`，其它值走 `SandboxLauncherConfig`。
10. **判定不回落**：非 `pre_deploy` 的 `launcher_type` 必须已注册；未注册时启动期 error、首次调用报错，**不得回落 `pre_deploy` 或本地执行**。
11. **注册 ≠ 启用**：扩展加载只登记实现、不得改变默认路径；未配置 `launcher_type` 时行为与 N1–N8 完全一致。
12. **插件路径不写 url**：`sandbox.url` 不参与启用判定（判定为 `sandbox_url or launcher_type`）、不回写、不折进 `isolation_key`；`pre_deploy` 路径保持 endpoint 进 digest（端口抖动回归）。
13. **启动链短路**：配置了 `launcher_type` 时 `_bootstrap_internal_jiuwenbox` 首步直接跳过（不 spawn 本地 jiuwenbox、不回写 `sandbox.url`）。
14. **fail-closed**：插件路径 launch/exec 失败一律报错；`sandbox.fallback_on_failure` 对该路径不生效（启动期告警），禁止静默回落本地执行。
15. **可见性**：配置了 `launcher_type` 但实际走本地（`enabled=false` / 无 url / 建卡失败）时，启动日志与 `/sandbox status` 必须明确提示"本地执行"。
16. **平台不设限**：插件路径不受 `/sandbox` 的 Linux/Windows 平台 gate 限制（远端载体不依赖本地 bwrap/WFP）；`pre_deploy` 路径保持既有 gate。
17. **命令边界**：插件路径 `/sandbox enable|disable` 只切 `sandbox.enabled`，不创建/销毁远端沙箱、不回写 endpoint；`files.*` / `exclude.*` 写操作明确拒绝；`status` 只读展示 launcher。policy 仅在创建沙箱时下发。`sandbox.files.set` / `sandbox.network.set` 配置 RPC（配置面板写入口）**同口径明确拒绝**（拒绝发生在写运行时副本之前，不给"保存成功但既有远端沙箱边界未变"的假象）；只读 get 放行；`enabled` / `startup_mode` 写操作不在此列（前者只切开关、后者是持久有效的基础配置）。
18. **退出/关闭清理按载体分流**：`launcher_type` 为插件时，进程退出与 `enabled=false` 清理必须走 `shutdown_plugin_sandboxes()`（→ `SandboxGateway.release_all_sandboxes()`，逐个 `launcher.delete`）；`pre_deploy` 路径保持"先 DELETE 后停 box-server"两步。插件路径**不得**走 `shutdown_jiuwenbox_sandboxes()`——它读 `sandbox.url` 且只认 jiuwenbox provider 缓存，插件路径 url 为空会直接早退，导致远端载体泄漏。
19. **模板键存在性**：`sandbox.launcher_type` 必须写进出厂模板 `resources/config.yaml`；`sandbox.<launcher_type>` 插件参数块由 `active_sandbox_launcher_block` 在 override 清理与运行时合并中放行（仅当 `launcher_type` 为非内置载体且该键为 dict）。`fallback_on_failure` / `files` / `excluded_commands` / `preserve_file_sharing_mode` 由 `update_sandbox_runtime` 运行时写入，同样必须留在模板——否则下次启动的 override 清理会静默删掉用户设置（issue#5718 同类）。
20. **首轮工作区解析后的补丁按载体声明分流**：建卡发生在 `create_instance`，早于请求的 `_update_runtime_config`，`_resolve_project_dir_for_sandbox` 首轮可能回退 agent 根。`_update_runtime_config` 解析出真实工作区后经 `_reconcile_sandbox(runtime)` 补一次（deep 与 code 适配器同构调用点均接入，各自传入自己取得的运行时配置；失败只告警，不阻断 runtime config）——**声明远端工作区的载体（N26）直接返回**：工作区在载体内，policy 由 launcher 在 launch() 时决定，宿主工作区不参与分槽或挂载；**其余载体**先走 `apply_sandbox_runtime_patch(files_changed=True)` 热更 policy（对本地 pre_deploy 生效；其 isolation_key 依赖 project_dir hash、policy 含真实 bind_mounts），其中**宿主挂载的插件载体**不支持运行时热更，再由 `_sync_sandbox_workspace` 按解析后的会话工作区重建沙箱实例并释放旧 isolation key 的沙箱（`old_key` 必须是解析后的 isolation key——SESSION 作用域的模板含 `{session_id}` 占位符，直接传模板查不到 store 记录会漏释放，靠 `_resolved_sys_operation_isolation_key` 在请求上下文内解析、失败回退模板）。建卡时 `_sandbox_bound_workspace` 记录 policy 对应的工作区，未变化时幂等跳过。补丁是否做成单独记在 `_sandbox_reconciled_workspace`：只在 `_reconcile_sandbox` 成功（含「无需处理」，如远端工作区载体、pre_deploy、已绑定同一工作区）后推进；重建失败（`_create_sys_operation` 返回 None）或热更抛异常时**不推进**，下一轮 `_update_runtime_config` 会重试，避免插件载体首轮重建失败后一直停在旧的项目目录上。`_sandbox_active_workspace_root` 仍每轮跟随本轮解析结果（它表示会话当前的宿主工作区，供任务根目录等消费方使用），不再兼作「补过了」的门控。
21. **重绑必须重放 init-time 工具**：bash/fs/code/skill 工具在 `SysOperationRail.init` / `SkillUseRail.init` 里捕获 `self.sys_operation` 引用；只调 `set_sys_operation` 不重建工具实例，旧工具会继续打旧沙箱。`_rebind_sysop_on_rails` 对每个 sandbox-bound rail 按 `uninit(agent)` → `set_sys_operation` → `init(agent)` 重放，依赖 `add_ability` 对 stateful 工具的 refresh 语义（先摘旧再加新，同 id 残留 rebind 天然覆盖）。
22. **远端工作区（形态 2）**：沙箱后端声明 `remote_workspace = True`（N26；过渡期内未迁移的旧 launcher 参数块带 `sandbox_workspace` 时同样成立）时：(a) platform 组卡时 policy 置空——**不写 bind_mounts**，因为 `bind_mounts.host_path`（载体上的数据目录）是**后端在自己的 launch() 里建出来并声明的，位置由后端自己的配置决定**，平台在组卡时不知道也不该替它定；不做宿主机（本地 Windows）文件上传；(b) agent 的 cwd/workspace 直接注入配置里的工作区（`_remote_sandbox_workspace()` + `_seed_runtime_cwd` 远端短路，跳过宿主 `os.path.isdir`；**判定含 `sandbox.enabled`**——`enabled=false` 时返回 None、维持宿主语义，与 `use_sandbox_sysop` 的 `runtime.get("enabled")` 同口径；enabled 是运行时可切换开关，**不进** `_remote_sandbox_workspace` 的实例缓存，载体内工作区才缓存）；(c) 挂载由后端在自己的 `launch()` 里处理：创建载体后先建好要挂载的源目录（沙箱不会代为创建，源目录不存在时沙箱启动失败），再把 `{"host_path", "sandbox_path", "mode"}` 字典列表写进 agent-core 的 `policy`；同一份配置被多个会话复用，后端每次用本会话的挂载覆盖整个列表，不能追加，否则会带上前面会话的挂载（远端工作区的后端策略里没有平台自带的挂载，覆盖不会丢东西）。注意 agent-core 在创建沙箱时才从这份共享配置读取挂载，后一个会话的 `launch` 可能覆盖先前会话的挂载；在 agent-core 按隔离键保存策略之前，后端按会话挂载不构成文件隔离（见 F_04 §12.6 已知遗留）；(d) system prompt 环境身份（platform 字段、静态 identity 段、RuntimePromptRail 的 shell/cwd）随沙箱切为 Linux/载体内工作区，见 context 模块 [[S_07]] N6；(e) 轮任务重绑通道存同一套远端路径并透传 remote 标记——`StreamEventRail.set_runtime_cwd_paths(remote=)` 与 `RuntimePromptRail.set_execution_paths(remote=)`，远端模式下 `project_root` 一并为载体内工作区（**不回落宿主 project_dir**，避免 remote cwd + host project_root 撕裂）；请求任务的 `init_cwd` 不随 ContextVar 传播到交互轮任务，remote 丢失会让 N24 守卫在工具执行上下文失效（deep 与 code 适配器同一契约）。没有声明为远端工作区的插件载体维持宿主 bind mount 语义（本机/外部载体，见 N20 的重建路径）。
23. **隔离粒度由后端声明**：本地载体（`pre_deploy` / `yuanrong`）固定 `ContainerScope.CUSTOM` + 项目目录 hash（既有行为不变）；插件载体取后端的 `session_isolated` 声明（N26），没有声明时同样是 `CUSTOM` + 项目目录 hash（插件路径不带 endpoint）。声明了会话级隔离时 isolation key 用 openjiuwen 的 `{session_id}` 占位符、**每次 invoke 时**经 `get_session_id()` 动态解析成真实 session_id（gateway client 携带 resolver，不缓存解析结果——同一 `SysOperation` 被 adapter 复用 / 注册表按模板去重复用时，key 仍随当前会话变化），且**跳过项目目录 hash**（`custom_id` 置空，不调 `_sandbox_isolation_custom_id`）。会话级键的身份只有 session_id，企业版用 `SandboxIsolationConfig.prefix` 带上租户命名空间（`tenant_<租户工作区哈希>`，`_tenant_isolation_prefix`），补回项目级键的 `custom_id` 里原有的租户维度；项目级键不重复加 prefix，既有缓存键不漂移。插件路径不透传 `session_id` 到 launcher `extra_params`（session 身份已内嵌在 isolation key 中）。
24. **本地工具远端隔离**：远端工作区模式下（N22），agent cwd 经 `init_cwd(..., remote=True)` 打标（`CwdState.remote`，随 CwdState 既有隔离机制走，非新全局态）；标记经 N22(e) 的两条重绑通道在轮任务重建 CwdState 时保持——remote kwarg 仅远端模式传递，本地模式不传以兼容尚未合入该参数的旧 agent-core。**本地执行类工具**（宿主 Popen，如 `mcp_exec_command`）读到 `get_cwd_remote()` 为 True 时必须在入口明确拒绝并引导改用 bash——禁止拿沙箱路径在宿主机执行：Windows 宿主会解析成不存在的 `<盘符>:\workspace`（响亮失败），Linux 宿主若恰有同名目录则**静默写穿宿主文件系统**。信号缺失（旧版 agent-core 无该函数）fail-open 保持兼容。本地 / pre_deploy / 本地 jiuwenbox 路径 remote 恒 False，行为不变。
25. **Windows 托管 Box 的鉴权**：内部启动时，Runner 复用显式配置的 Bearer token，缺省时为本次 Box 子进程生成随机 token。凭据只注入 Box 子进程环境。健康检查和 SDK 请求仅在托管进程仍存活且协议、主机、端口一致时使用该凭据。external 模式的健康检查不改变存活进程的归属。外部服务从部署环境获取凭据。只有 HTTP 200 表示就绪。
26. **沙箱后端用类属性声明自己，平台不推断、不要求继承基类**：一个沙箱后端就是一个直接实现 agent-core `SandboxLauncher` 的类加一个配置类。平台按属性名读取三个声明：`remote_workspace`（用户数据在载体内，缺省否）、`session_isolated`（每个会话一台载体，缺省否）、`config`（后端自己的 pydantic 配置模型，对应 `sandbox.<launcher_type>.*`；平台只从中读取 `sandbox_workspace`）。声明了 `remote_workspace` 的后端，其配置里的 `sandbox_workspace` 就是沙箱内的工作区（缺省 `/workspace`，归一为 POSIX 绝对路径，写错即报错），技能目录固定是工作区下的 `skills`。对接 agent-core 的 `launch()`、校验配置、建挂载源目录、转交挂载全部由后端自己完成（见 N22 (c)）。`resolve_sandbox_backend`（`jiuwenswarm/server/sandbox_lifecycle.py`）是平台读取声明的唯一入口，组卡（`resolve_plugin_backend`，N22 / N23）与适配器（`_remote_workspace()`）都经它取值。没有 `remote_workspace` 属性的 launcher 被当作旧写法，保持引入声明之前的行为（宿主挂载、项目级；过渡期内其参数块的 `sandbox_workspace` 仍被识别，每种 launcher 告警一次）。

## 接口契约

### JiuwenBoxRunner（单例）

```python
class JiuwenBoxRunner:
    @classmethod
    def instance(cls) -> "JiuwenBoxRunner": ...

    async def ensure_running(self, *, host: str, port: int, startup_mode: str,
                              policy_path: str, extra_env: dict[str, str] | None = None,
                              timeout: float = 180.0) -> bool: ...
    async def stop(self) -> None: ...
    def get_stderr_tail(self, lines: int = 10) -> str: ...
    def get_owned_endpoint(self) -> str | None: ...  # internal 模式下返回本进程拉起的 endpoint url
```

### auto-start 条件链（`AgentWebSocketServer._bootstrap_internal_jiuwenbox`）

```
1. sandbox.launcher_type 为插件（非空且 != "pre_deploy"）？→ skip（载体由插件创建，不回写 url）
2. is_enterprise()？→ skip (enterprise 用 sidecar)
3. sys.platform 不是 linux/win32？→ skip
4. (win32 AND sandbox.runtime.enabled=False)？→ skip (opt-in 默认 false)
5. explicit_mode = get_sandbox_startup_mode_explicit()
   → None (yaml 字段缺失)？→ skip (走默认 host 模式)
   → explicit_mode != "internal"？→ skip (external 由用户拉)
6. endpoint = get_sandbox_endpoint() → sandbox.type == "yuanrong"？→ skip
7. policy_path = resolve_sandbox_policy_path(DEFAULT_SANDBOX_POLICY_FILE)
   → 无法解析到存在的文件？→ warning + return
8. allocate_internal_jiuwenbox_port → port = runner.ensure_running(...timeout=180)
   → ok → update_sandbox_endpoint(url, ...) + update_sandbox_runtime({"enabled": True})
   → not ok → stderr tail + warning
```

### sandbox.launcher_type（插件载体，F_01）

```python
get_sandbox_launcher_type() -> str          # 归一化小写；空串 = pre_deploy
get_sandbox_launcher_params(t) -> dict      # sandbox.<t> 参数块；非 dict 视为空
```

- 组卡：插件路径 `extra_params = 插件参数 + 框架保留键`（`policy` / `policy_mode` / `excluded_commands` / `fallback_on_failure` / `preserve_file_sharing_mode` / `preserve_files_upload`），**框架键优先**，插件不得覆盖。
- 后端读取自己的配置：`sandbox.<t>` 经 agent-core 的 `extra_params` 传入（上游接口），后端在自己的 `launch()` 入口按它的 `config` 模型校验并构造一次（类型不符、缺必填项抛 `ValidationError`，不回落本地）；平台读取声明时也按同一模型构造，只取 `sandbox_workspace`。
- 平台不校验后端的配置：`sandbox.<t>` 的键名、默认值和校验全部由后端负责，平台只透传，不解释其中的键，启动期和组卡时也不做检查。想在启动时就发现配置问题，由后端在自己的注册入口按自己的配置模型校验并把结果记进日志。解析声明时平台会用到配置，分两种情况：配置不符合 `config` 时记 error 并按后端默认值解析（组卡与适配器保持一致），真正创建载体时才报错；按默认值也构造不出配置（`config` 有必填字段而 `sandbox.<t>` 里没有给出），或 `sandbox_workspace` 不是沙箱内可用的绝对路径时，没有合理的默认值可以回退，`resolve_sandbox_backend` / `resolve_plugin_backend` 抛 `SandboxBackendConfigError`。该异常在组卡与适配器两处都原样抛出，不得吞掉后返回 `None`：返回 `None` 会让会话在没有沙箱的情况下继续，使用者只看到"sys_operation is not available"，看不出是配置写错了。旧写法（参数块里的 `sandbox_workspace`）与新式声明对 `sandbox_workspace` 的取值要求相同，不合法时同样抛 `SandboxBackendConfigError`，组卡与适配器同样原样抛出。
- `launcher_type` 与 `type=yuanrong` 互斥：组卡抛 `ValueError`，启动期记 error。
- 启动期校验：扩展加载后调用 `sandbox_lifecycle.validate_sandbox_launcher_config()` 检查"已注册"与"组合冲突"，失败只记日志、不阻断启动（N8）。实现放本模块（`sandbox_lifecycle`）而非 `app_agentserver`，便于单测且不引入启动模块的 atexit 副作用。
- 退出 / 关闭清理：`sandbox_lifecycle.is_plugin_launcher()` 判定载体，插件路径调 `shutdown_plugin_sandboxes()`（→ gateway `release_all_sandboxes()`，逐个 `launcher.delete`），`pre_deploy` 路径保持原两步（N18）。

### shutdown 两步清理（`app_agentserver.main()` finally）

```python
# step 1: 按载体分流清理远端沙箱
if is_plugin_launcher():
    # 插件载体：gateway.release_all → 逐个 launcher.delete（不读 sandbox.url）
    await shutdown_plugin_sandboxes()
elif not is_enterprise():
    # pre_deploy：DELETE 远端沙箱（HTTP → box-server；必须 box-server 活着）
    await asyncio.to_thread(shutdown_jiuwenbox_sandboxes)

# step 2: 停 box-server 子进程（插件路径没有本进程拉起的 box-server，无副作用）
await JiuwenBoxRunner.instance().stop()
```

## 执行路径 / 装配关系

### P1：启动时 auto-start

```
AgentWebSocketServer.start(listen=True)
  → legacy_serve 开 WS 端口
  → interface_deep 预热（阶段 1+2 fire-and-forget）
  → _bootstrap_internal_jiuwenbox()
     → 条件链 1-8 逐一 gate
     → win32？ensure_copy_exists()（runtime policy 副本）
     → win32？注入 JIUWENBOX_BUNDLED_PYTHON / JIUWENBOX_VENV_DIR / JIUWENBOX_RUNNER_PYTHON env
     → runner.ensure_running(timeout=180)
     → ok → update_sandbox_endpoint + update_sandbox_runtime({"enabled": True})
     → exception → logger.warning + return（不阻断）
  → event_loop_lag_monitor 启动
  → im_hosting.start()（非 enterprise）
```

### P2：TUI /sandbox enable 显式拉起（绕过条件链）

```
handlers/sandbox.handle_command_sandbox(ctx, params={"action": "enable"})
  → 跳过 enabled / startup_mode gate（TUI 显式拉就是用户意图）
  → 调用 AgentWebSocketServer 侧同一 ensure_running + recreate_agent
```

### P3：进程退出清理

```
app_agentserver.main() finally
  → usage_reconciler.stop
  → MCP registry stop
  → HTTP server stop
  → server.stop()  # AgentWebSocketServer.stop
  → sandbox step 1（插件路径：shutdown_plugin_sandboxes / 否则 shutdown_jiuwenbox_sandboxes）
  → JiuwenBoxRunner.stop()（step 2）
  → perf flush
  → observability shutdown
```

`enabled` 从 true 切 false 时（`sandbox_config_rpc` / `_sync_sandbox_runtime`）同样按载体分流：插件路径调 `shutdown_plugin_sandboxes()`，`pre_deploy` 路径沿用旧清理。

### P4：sandbox_config_rpc 同步 RPC handler

```python
# sandbox_config_rpc 在 AgentWebSocketServer.start() 里 register_main_loop(loop)
# 工作线程里的同步 handler → run_coroutine_threadsafe 投递到主 event loop
# 替代废弃的 asyncio.get_event_loop().create_task()
```

## 边界 case 清单

| 场景 | 现行为 | 风险 | 测试覆盖 |
|---|---|---|---|
| enterprise=true | 整条 auto-start 跳过 | sidecar K8s 启动顺序未知 | enterprise 跳过 gate |
| macOS | 整条跳过 | jiuwenbox 依赖 Linux bwrap/Landlock + Windows WFP | 非 linux/win32 gate |
| sandbox.runtime.enabled=false（win32） | 整条跳过 | opt-in 默认 false，开箱不拉起 | enabled gate |
| startup_mode yaml 字段缺失 | explicit_mode=None → skip | 走默认 host 模式，不拉 box-server | explicit gate |
| startup_mode=external | skip | 用户自行拉起 box-server | external gate |
| sandbox.type=yuanrong | skip | YuanRong 不用本地 box-server | yuanrong gate |
| policy_file 解析失败 | warning + return | 用户可能没显式写 policy_file，走 DEFAULT_SANDBOX_POLICY_FILE 也可能解析失败 | policy gate |
| preferred_port 已被占 | allocate_internal_jiuwenbox_port 自动回退 → update_sandbox_endpoint(url) 带实际端口 | box-server 仍能拉起，TUI 显示真实端口 | 端口回退 |
| box-server ensure_running timeout=180s | 超过时间 → ok=False → stderr tail + warning | 不阻断 AgentServer 启动 | timeout gate |
| shutdown 先停 box-server 再 DELETE | DELETE 全失败 | enterprise sidecar 秒退也会失败，外部 box-server 必须先 DELETE | shutdown 两步顺序 |
| win32 Python 非 CPython（uv trampoline） | _is_std_cpython 返回 False → 手动探测候选路径 | runner 拿不到合法 python → jbx-sandbox 跑不了 | Windows Python 探测 |

## 修改检查单

- **改 auto-start 条件链** → 8 步 gate 自上而下检查（launcher_type → enterprise → 平台 → enabled → explicit_mode → sandbox_type → policy → runner）→ 新增 step 必须在 AgentWebSocketServer.start() 里同步插入 → 确认不打破 N8（best-effort）。
- **改 launcher 判定或组卡** → 检查 `create_sandbox_sysop_card` 的分支顺序（`launcher_type` 必须先于 `type=yuanrong` 的提前 return）→ 按判定矩阵核对 N9–N18 语义（专项用例文件曾随 F_01 落地，为控制 MR 体量移出，复现口径见 F_01 实现记录）。
- **改 `/sandbox` 插件分支** → 确认 enable/disable 不触碰远端沙箱、files/exclude 写操作明确拒绝（N17）→ 确认平台 gate 只对 `pre_deploy` 生效（N16）。
- **新增/改 sandbox 配置键** → 同步写入 `resources/config.yaml` 模板（缺席会被启动清理删除，N19）；插件参数块键名由插件定义，依赖 `active_sandbox_launcher_block` 放行 → 核对 override 清理与运行时合并对插件块的放行语义（用例曾覆盖，为控制 MR 体量移出，见 F_01）。
- **改沙箱组卡时机 / workspace 解析** → 对齐 N20：确认首轮 `_reconcile_sandbox` 按载体声明分流——远端工作区的载体直接 no-op；pre_deploy 热更 policy；宿主挂载的插件载体按解析后的工作区重建并重绑 rails → 语义见 N20/N21。
- **改后端声明或它的读取** → 同步 `jiuwenswarm/server/sandbox_lifecycle.py` 的 `resolve_sandbox_backend`、示例后端（`examples/extensions/sandbox_local_launcher/`）与 `docs/zh/Provider扩展.md` → 核对 N22 / N23 / N26 三处消费方一致；声明变更后重跑 `test_sandbox_backend_resolution.py`。
- **改后端的配置模型** → 配置的校验归后端自己：核对后端 `launch()` 入口的校验仍然生效；示例后端增减配置字段时同步示例 README 的字段表（示例不带单测）。不要在平台侧新增对 `sandbox.<t>` 的检查。
- **改 `get_sandbox_startup_mode_explicit`** → 确认不回落默认 internal；默认值语义变化会让没在用沙箱的用户升级后拉起 box-server → 同步所有 auto-start 条件链引用。
- **改 JiuwenBoxRunner.ensure_running** → host/port/startup_mode/policy_path/extra_env 入参不变 → Windows 平台三个 env（JIUWENBOX_BUNDLED_PYTHON / JIUWENBOX_VENV_DIR / JIUWENBOX_RUNNER_PYTHON）同步。
- **改 shutdown 顺序** → step 1（DELETE 远端）必须在 step 2（停 box-server 子进程）之前 → enterprise 跳过 step 1 → 跑退出清理测试。
- **改退出/关闭清理** → 先判 `is_plugin_launcher()`：插件路径必须走 `shutdown_plugin_sandboxes()`（N18），不得走 `shutdown_jiuwenbox_sandboxes`（插件路径无 `sandbox.url`，会静默早退）→ 覆盖退出、`enabled=false` 两个入口。
- **新增/改本地执行类工具**（宿主 Popen / 宿主文件系统直读直写）→ 入口检查 `get_cwd_remote()`：远端工作区模式必须明确拒绝并引导改用沙箱工具（N24）。边界用例文件曾随 harness B_12 落地、为控制 MR 体量移出，复现口径见 harness B_12（POSIX 宿主边界 / Windows 远端透传）。
- **改 `_remote_sandbox_workspace` 判定** → 与 `use_sandbox_sysop` 同口径（含 `sandbox.enabled`）；enabled 是运行时开关**不得进实例缓存**（静态 launcher 参数部分才缓存，N22(b)）→ 跑 `test_sandbox_remote_workspace.py`（enabled 门控 / 运行时开关翻转用例）。
- **改 cwd 重绑通道**（`StreamEventRail.set_runtime_cwd_paths` / `RuntimePromptRail.set_execution_paths`）→ remote 标记与远端 project_root 必须随路径一起存取（N22(e)）；本地模式不传 remote kwarg（兼容旧 agent-core）→ 跑 `test_sandbox_remote_workspace.py` 重绑透传用例（projectless 专项用例随 !12157 的 revert 从上游删除，重试语义见 `test_sandbox_backend_resolution.py` 的 reconcile 用例）。
- **改 win32 `_is_std_cpython` 判定** → `python.exe` 父目录有 `python3*.dll` 且不在 Scripts/；**不要把 venv launcher 当标准 CPython**（jbx-sandbox 跑不了）→ 跑 Windows 平台探测测试。
- **加新 sandbox.type** → 在 gate 里显式区分（yuanrong 当前 skip）→ 同步 handlers/sandbox.py 的 action 分派。

## 与其它 spec 的关系

- [[S_01]] AgentWebSocketServer.start() 装配链里的 sandbox auto-start 步骤
- [[S_02]] handlers/sandbox.py 的 HANDLERS 注册（command.sandbox → handle_command_sandbox）
- [[S_03]] runtime/ 不碰 sandbox 启动（跨域门面约束）
