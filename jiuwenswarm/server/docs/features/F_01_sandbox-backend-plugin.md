# Sandbox 后端插件化（launcher / provider 扩展点）

## 元信息

| 项 | 值 |
|---|---|
| 类型 | feature（设计 + 决策） |
| 编号 / slug | F_01 / sandbox-backend-plugin |
| 日期 | 2026-11-27 |
| 状态 | 设计已定 · 契约 v1 已定稿（业务对齐后可修订）· 第 1/2 批 + 模型 B 远端工作区已实现 |
| 关联模块 | jiuwenswarm/server（`common/config.py`、`runtime/agent_adapter/sysop_builder.py`、`runtime/agent_adapter/interface_deep.py`、`agent_ws_server.py`、`handlers/sandbox.py`、`sandbox_lifecycle.py`）；openjiuwen（launcher / provider 扩展点、`SandboxGateway`）；jiuwenbox（运行时） |
| 测试基线 | 三轮累计：`test_sandbox_remote_workspace.py` 10 + release / projectless 存量回归 + 既有 sandbox 回归 14；插件通道专项用例（launcher_plugin / resolution / rebind / override_cleanup 等）曾随开发全绿，为控制 MR 体量随本 MR 精简移出（复现口径见 F_01「实现记录」与 S_04 修改检查单） |
| Refs | #6746 |
| 关联 spec | S_04 sandbox-lifecycle（拟新增 N9–N14，实现时落地） |
| 详细设计 | 仓库根 `sandbox-backend-plugin-design.md`（草案，含源码级证据） |

## 背景

issue #6746 要求把执行环境沙箱部署到 E2B 运行。澄清后诉求收敛为：**沙箱后端可插拔**——"这个会话用哪个沙箱（载体）"与"拿到沙箱后怎么操作它（交互）"两条轴都开放给上游实现，E2B 是第一个样例后端。

openjiuwen 已有两条扩展点（`SandboxLauncher` + `SandboxRegistry`），但 jiuwenswarm 只接通了交互侧：载体侧没有配置入口、组卡写死 `PreDeployLauncherConfig`、启动链只会拉本地进程、退出清理绕过 launcher。本特性把载体侧接上并定死契约。

**非目标**：不改 openjiuwen 的 gateway/registry 抽象；不改 jiuwenbox 运行时；不做整 launcher / 整 provider 之外的包装式钩子；E2B 端到端打通（镜像、鉴权、网络、微虚机内隔离能力）归下游。

## 决策

1. **两字段正交**：`sandbox.launcher_type` 选载体，`sandbox.type` 选交互，各自查 `SandboxRegistry` 的两张表。
2. **判定只有一条**：缺省 = `pre_deploy`（= 现状）；写 `pre_deploy` 不改行为、不特判；写其它值按名查表，**找不到 fail-fast，不回落默认逻辑**。
3. **注册 ≠ 启用**：扩展加载只登记实现；配置点名才生效。装插件不改任何默认路径。
4. **fail-closed**：插件路径不可达 / 鉴权失败 / 配额不足 → 工具调用报错，**不回落本地执行**；`fallback_on_failure` 对 launcher 后端不生效（启动期告警）。
5. **参数块归插件**：`sandbox.<launcher_type>` 整块透传为 `extra_params`，键名、语义、默认值、校验全部由插件定义；框架不解释。
6. **凭据归插件**：框架不注入凭据、不新增 `secret_registry` 条目。
7. **契约 A（已定 v1）**：`launch()` 只返回 `base_url`，`sandbox_id` 留空，由 `jiuwenbox` provider 在载体内部建沙箱（否则跳过 `create_sandbox`，policy / 文件上传 / idle TTL 全部失效）。若下游要求"launcher 连沙箱一起建"，必须同时改用自定义 provider，**不得与 `type: jiuwenbox` 组合**。
8. **E2B 归下游**：本特性交付"插座 + 样例契约"，E2B 实现与验收由下游负责。
9. **远端工作区 = 形态 2（已定）**：用户数据在**远端沙箱机器**上（`sandbox_workspace` 指向的远端真实目录），本地 jiuwenswarm 只存 agent 状态（todo/skill/memory/sessions）；agent 工作目录直接是远端路径，**不做宿主→远端同步**（`host_workspace` 不作为默认同步源，仅保留透传供需要本地项目的部署自选）。

## 契约 v1 的决定（业务对齐后可改）

标"可改"的条目是**约定而非事实**，业务给出不同输入时只改这一行，不动其余契约。

> 2026-12-08 修订：第 1 条（沙箱作用域）和第 6 条（远端工作区）的入口已由
> [F_04](F_04_session-scoped-sandbox-isolation.md) §12.6 的沙箱后端声明取代：隔离粒度、工作区模式和
> 载体内工作区由后端用类属性声明（`remote_workspace` / `session_isolated` / `config`，直接实现
> agent-core 的 `SandboxLauncher`，不要求继承基类），不再靠 `launcher_type` 推断，也不再从插件参数块读
> `sandbox_workspace`（该键只作为未迁移的旧 launcher 的过渡被识别）。第 5 条"参数块归插件、框架不解释"
> 重新完全成立：后端用配置模型声明并校验自己的参数，框架既不解释也不检查参数块。当前契约见
> S_04 N22 / N23 / N26；下表保留 v1 当时的决定。

| # | 问题 | v1 决定 | 可改点 / 触发条件 |
|---|---|---|---|
| 1 | 沙箱作用域 | 保持**项目级**（`ContainerScope.CUSTOM` + 项目 hash） | 业务回答"隔离进程还是文件"后。改 per-session 需同步热更新路径与回收；**文件隔离另需 workspace 副本，改 scope 无效** |
| 2 | 回收参数 | 沿用配置 `idle_ttl_seconds`（出厂 180s）；沙箱 404 由 provider 重建，**重建失败才报错** | 业务要长驻 → 调大 TTL / `on_stop=pause`；要"死后必报错" → 关掉重建 |
| 3 | 载体种类 | **不做多 profile**：模板清单放后端，插件按 `isolation_key` 路由（方案 A） | 业务要求界面按项目选镜像 → 做方案 B（profile 折进 key） |
| 4 | `/sandbox` 命令（插件路径） | `status` 只读展示 launcher / 健康态；`enable` / `disable` 只切 `sandbox.enabled`，**不触碰远端沙箱**；`files allow/deny` 返回明确错误"当前后端不支持运行时文件策略" | 后续按需实现运行时策略（policy 目前只在建沙箱时下发） |
| 5 | 后端参数变更 | **不支持热改**；文档明示"改后端参数需重启 + 手动回收" | 做 `extra_params` hash 比对后放开 |
| 6 | 远端工作区 | **形态 2（数据在远端，本地只存状态）**：配置 `sandbox.<launcher>.sandbox_workspace`（远端真实目录，如 `/workspace`）后，agent cwd/workspace 直接用该远端路径、policy 不携带宿主 filesystem、agent 状态（todo/skill/memory/sessions）留在本地不进沙箱（S_04 N22）。**不做 `host_workspace` 同步**——用户数据本来就在远端 | 仅剩 agent 状态归属细节待业务定 |
| 7 | 带鉴权的远程 jiuwenbox | **v1 不修 openjiuwen**；要求插件把鉴权收敛在 `base_url` 之外（网关 / 隧道） | openjiuwen 透传 `auth_headers` 后放开 |
| 8 | 平台 gate | 插件路径**不受** `_require_sandbox_supported` 的 macOS 限制（远程载体不需要本地 bwrap） | 若远端 jiuwenbox 依赖本地平台能力则收回 |
| 9 | 企业版 | 插件路径可用；`update_sandbox_endpoint` 本就不回写企业版，行为不变 | 需企业部署验证后确认 |
| 10 | 失败处置 | launch 不可达 → 报错（fail-closed）；沙箱 404 → provider 重建 | 业务要"降级可用" → 必须显式标注降级，不得静默 |

## 拒绝的方案

| 方案 | 为什么不选 |
|---|---|
| 只保留一个 `type` 字段 | E2B + jiuwenbox 这类组合表达不了；等于为每种组合造复合名 |
| 让插件在 `launch()` 里产出 `isolation_key` | key 在 `launch` 之前已被用于 store 查询、provider 缓存、sysop 去重；由插件产出会导致第二次调用无法命中 |
| 插件失败时回落本地执行 | 用户会以为在隔离环境里跑，实际在宿主机裸跑 |
| 框架统一注入凭据 | 各后端凭据模型不同，框架无法定义通用 schema |
| `host_path` 原样透传给远端载体 | 远端没有宿主机路径；结果要么建不起来，要么挂出空目录（见"已知风险"） |
| 本期支持"一套配置多种镜像" | 需要先定选择维度并折进 key，成本另算（方案见详细设计 §4.11） |

## 契约（实现依据）

### C1 字段与判定

```yaml
sandbox:
  enabled: true                 # 总开关，插件路径同样受控
  launcher_type: "e2b"          # 载体；缺省 = pre_deploy
  type: "jiuwenbox"             # 交互；必须已注册 fs/shell/code 三件套
  e2b:                          # 插件命名空间：整块 → extra_params，框架不解释
    template: "jiuwenbox-ubuntu24"
```

### C2 字段归属

| 字段 | 谁产生 | 框架在调 `launch()` 之前用它 | 插件能否定义 |
|---|---|---|---|
| `isolation_key` | 框架 | 是（store / provider cache / sysop 去重） | ❌ 只能消费 |
| `container_scope` / `custom_id` | 框架 | 是（生成 key） | ❌ launcher 收不到 |
| `launcher_type` / `type` | 用户配置 | 是（两次查表） | ❌ 只能被选中 |
| `extra_params` 内容 | 插件 | 否 | ✅ 完全开放 |
| `timeout_seconds` | 框架 | 否（作为入参） | ⚠️ 可忽略 |
| `sandbox_id`（返回值） | 插件 | 否 | ⚠️ 语义受限（契约 A） |

### C3 框架调用插件的 8 个位置

| # | 调用点 | 位置 | 调到什么 |
|---|---|---|---|
| ① | 扩展加载 | `app_agentserver.py:462` → `extensions/manager.py:79-92` | `register()` |
| ② | launcher 实例化 | `gateway.py:256` → `sandbox_registry.py:30-34` | `E2BLauncher()`（无参） |
| ③ | 建载体 | `gateway.py:257-261` | `launch(config, timeout, isolation_key)` |
| ④ | provider 实例化 + 调用 | `gateway.py:129-134`、`:94-98` | `Provider(endpoint, config)`；`getattr(provider, method)(**params)` |
| ⑤⑥⑦ | 探测 / 恢复 / 暂停 | `gateway.py:222`、`:235`、`:174-176` | `check_status` / `resume` / `pause` |
| ⑧ | 销毁 | `gateway.py:185-190`、`:278-289` | `delete(sandbox_id, base_url=…, isolation_key=…, sandbox_type=…)` |

> `release_sandbox` / `SandboxGatewayClient.release` / `on_stop` 当前无调用方；进程退出清理绕过 launcher。二者在实现时一并处理。

### C4 失败语义

- launch / exec 失败 → 统一 `SYS_OPERATION_SANDBOX_GATEWAY_ERROR`，工具调用报错；
- 不产生本地执行；
- 不阻断 AgentServer 启动（对齐 S_04 N8）。

### C5 插件义务

- `launch()` 返回前自证可达（轮询 `/health`），否则会写进 `SandboxRecord(RUNNING)` 并缓存，后续一直打死地址；
- 同一 `isolation_key` 最多一个载体（并发首发 / 重建都靠它）；
- 必填参数自行校验并抛明确错误；
- `delete()` 幂等、可重入、有超时；`sandbox_id` 可能为空，靠 `isolation_key` 定位。

## 拟修订 spec：S_04 新增不变量

实现合入时把以下条目并入 `S_04_sandbox-lifecycle.md`（编号接现有 N8）：

- **N9 两字段正交**：`launcher_type` 与 `type` 分别决定载体与交互；任一变化都产生新的 `isolation_key`。
- **N10 判定不回落**：`launcher_type` 缺失或为 `pre_deploy` 走现状；其它值必须已注册，否则启动期告警、首次调用报错。**禁止回落到 `pre_deploy` 或本地执行。**
- **N11 注册 ≠ 启用**：扩展加载不得改变默认路径；未配置 `launcher_type` 时行为与 N1–N8 完全一致。
- **N12 插件路径不写 url**：不参与启用判定、不回写 `sandbox.url`、不折进 `isolation_key`；`pre_deploy` 路径保持原行为（含 endpoint 折进 digest）。
- **N13 启动链短路**：配置了 `launcher_type` 时跳过本地 jiuwenbox spawn 与 endpoint 回写。
- **N14 fail-closed**：插件路径失败即报错；`fallback_on_failure` 对该路径无效。
- **N15 可见性**：配置了 `launcher_type` 但实际走本地（`enabled=false` / 无 url / 建卡失败）时，启动日志与 `/sandbox status` 必须明确提示。
- **N16 平台不设限**：插件路径不受 `_require_sandbox_supported` 的平台限制（远程载体不依赖本地 bwrap）；`pre_deploy` 路径保持既有平台 gate。
- **N17 命令边界**：插件路径下 `/sandbox enable|disable` 只切 `sandbox.enabled`，不创建 / 销毁远端沙箱；`/sandbox files allow|deny` 返回明确"不支持"，不得静默无效。

### 修改检查单

- **改判定规则** → 同步 `create_sandbox_sysop_card` 的分支顺序（`launcher_type` 必须在 `type=yuanrong` 提前 return 之前）→ 补判定矩阵测试。
- **改字段归属** → 同步 §C2 与插件文档；框架不得开始校验 `extra_params` 内容。
- **改 `isolation_key`** → 必跑 `tests/unit_tests/agentserver/test_sandbox_isolation_key.py`（7 个用例锁 `project_<hash>[_ep_<hash>]` 形状）。
- **改启动链 gate** → 对照 S_04 现有七条件，新增 gate 放在最前并保持 N8 best-effort。
- **改失败语义** → 跑 fail-closed 回归（fake launcher 抛错 + 本地路径未被调用）。
- **改回收** → 检查 `release_sandbox` / `on_stop` 死代码与退出清理是否走 launcher。

## 改动清单（按批次）

**第 1 批（无外部依赖）**：配置字段（§4.6-1）、组卡分支（-3）、插件入口（-7）、isolation key 插件路径（-8）、启用判定（-9）、启动链 gate（-10）、`/sandbox` 命令分支（-11）、启动期校验（-13）、fail-closed（-15）、可见性（-16）、组合校验（-17）、热更新适配（-12）、平台 gate 放行（v1 第 8 条）；配套 fake launcher 单测。

**第 2 批（依赖 openjiuwen）**：回收机制（-5、-14）、`_evict_idle` 与缓存探测修复、退出"释放全部"。openjiuwen 侧见详细设计 §4.7（5 项）。

> **状态**：退出"释放全部"的 jiuwenswarm 半边**已完成**（`shutdown_plugin_sandboxes` + 三个入口分流，N18）；`_evict_idle` / 缓存探测在 openjiuwen 侧独立 worktree 完成待合入；`auth_headers`（§4.7-5）未做。

**第 3 批（依赖下游）**：`host_path` 远端适配 spike → 方案 → E2B 联调。

## 验证计划

判定矩阵 / 兼容回归 / 插件调用点 / fail-closed / 可见性 / 平台 gate / 命令边界七类场景曾由
`test_sandbox_launcher_plugin.py` 等专项用例覆盖（为控制 MR 体量随本 MR 精简移出，语义
记录于 S_04 N9–N18 与本文档）；回收（第 2 批）见 N18/N20 与 openjiuwen 配套；逐项
"改 X → 必跑 Y"映射见 S_04 修改检查单。

## 待业务对齐

契约层面已无未决项。下列 5 项是**业务输入可能推翻 v1 约定**的地方，对齐后只改「契约 v1 的决定」对应行（必要时补一条 spec 不变量），不动其余契约：

1. 沙箱作用域（项目级 vs per-session）——先回答"隔离进程还是文件"；
2. 回收参数（寿命 / 死后行为）；
3. 载体种类（是否要界面按项目选镜像）；
4. 远端工作区——**已定形态 2**（用户数据在远端沙箱机器，本地只存 agent 状态；**不做 host_workspace 同步**，见 S_04 N22）。仅剩细节是 **agent 状态归属**：todo/skill/memory/sessions 留在本地后，沙箱内 agent 要读取时如何提供——通过远端 provider/接口，而非 bind mount 宿主目录。
5. 失败处置（是否允许显式降级）。

## 实现记录（第 1 批，2026-11-27）

**已实现**（对应上表第 1 批全部条目）：

| 文件 | 改动 |
|---|---|
| `common/config.py` | 新增 `get_sandbox_launcher_type()` / `get_sandbox_launcher_params()`；`get_sandbox_endpoint()` 增加 `launcher_type` 字段（附加字段，向后兼容） |
| `runtime/agent_adapter/sysop_builder.py` | `create_sandbox_sysop_card(..., launcher_type=, launcher_params=)`：插件分支用 `SandboxLauncherConfig`；isolation key 不折 url；强制 `fallback_on_failure=False`；`type` 缺省回落 `jiuwenbox`；与 `type=yuanrong` 互斥（抛 `ValueError`） |
| `runtime/agent_adapter/interface_deep.py` | 启用判定 `sandbox_url or launcher_type`；插件路径跳过 `JiuwenBoxRunner.get_owned_endpoint()` 覆盖；走本地时告警；`apply_sandbox_runtime_patch` 对插件路径直接跳过 |
| `agent_ws_server.py` | `_bootstrap_internal_jiuwenbox` 首步按 `launcher_type` 短路（不 spawn、不回写）；`_sync_sandbox_runtime` 在 `enabled=false` 且插件路径时经 launcher 释放 |
| `sandbox_lifecycle.py` | 新增 `validate_sandbox_launcher_config()`（启动期校验，从 app_agentserver 移入以便单测）、`is_plugin_launcher()`、`shutdown_plugin_sandboxes()`（→ `SandboxGateway.release_all_sandboxes()`，逐个 `launcher.delete`） |
| `app_agentserver.py` | 退出 step 1 按载体分流：插件路径走 `shutdown_plugin_sandboxes()`（与 enterprise 无关），否则保持原 DELETE 流程 |
| `sandbox_config_rpc.py` | `enabled` 切 false 清理按载体分流（插件 → `shutdown_plugin_sandboxes`） |
| `handlers/sandbox.py` | 平台 gate 对插件路径放行；`/sandbox` 插件分支（status 只读 / enable-disable 只切开关 / files-exclude 写操作拒绝） |
| `tests/unit_tests/agentserver/test_sandbox_launcher_plugin.py` | 15 个用例：判定与组卡形状、fail-closed、平台 gate、`/sandbox` 命令边界、启动期校验、退出清理分流（为控制 MR 体量随本 MR 精简移出，语义记录于本表与 S_04 N9–N18） |
| `common/config.py` / `common/utils.py` / `resources/config.yaml` | **验证阶段修复**：`launcher_type` 写进出厂模板；override 清理（`_prune_override_keys`）与运行时合并（`merge_template_with_override`）按当前 `launcher_type` 放行 `sandbox.<launcher_type>` 插件参数块；同时把 `fallback_on_failure` / `files` / `excluded_commands` / `preserve_file_sharing_mode` 补进模板（否则重启被清理，issue#5718 同类） |
| `runtime/agent_adapter/interface_deep.py` | **修复会话工作区缺失**：新增 `_sync_sandbox_workspace()`（首轮 `_update_runtime_config` 发现 workspace 变化 → 重建 sysop + 重绑 rails + 释放旧 key）与 `_rebind_sysop_on_rails()`；`_create_sys_operation(project_dir_override=, release_previous=)`；把会话工作区作为 `host_workspace` 透传给插件 launcher |
| `runtime/agent_adapter/sysop_builder.py` | **模型 B 远端工作区**：插件 + `sandbox_workspace` 时 policy 不生成宿主 `bind_mounts`/`read_only`，`preserve_files_upload` 清空（filesystem 交 jiuwenbox baseline + 下游远端配置） |
| `runtime/agent_adapter/interface_deep.py` | **模型 B**：新增 `_remote_sandbox_workspace()`；`_seed_runtime_cwd` 远端短路（跳过宿主 `os.path.isdir`）；`_update_runtime_config` 里 cwd/workspace 注入远端路径、宿主工作区只作 `host_workspace` 同步源 |
| `tests/unit_tests/agentserver/test_sandbox_remote_workspace.py` | 10 个用例：远端 policy 空 + upload 清空、本机载体保留宿主 mount、远端判定（含 enabled 门控与运行时开关翻转）、`_seed_runtime_cwd` 种入 `/workspace` 不校验 isdir、轮任务重绑 remote 透传（StreamEventRail / RuntimePromptRail） |
| `examples/extensions/sandbox_local_launcher/` | 示例改写为模型 B：`e2b` launcher 模板（`launch()` 三段式——建载体 → 定 host_path → 写 bind_mounts）；移除 path_map / 路径翻译 provider / workspace_only 重写等模型 A 产物与多 launcher 冒烟脚本 |

### 模型 B 落地：远端工作区（cwd 远端 + policy 无宿主 mount）

经过验证澄清（2026-11-28），E2B 的正确形态是**模型 B（远端工作区）**，不是宿主路径映射（模型 A）：

- **agent 的工作目录是远端路径**：配置 `sandbox.<launcher>.sandbox_workspace`（如 `/workspace`）后，
  框架把 agent 的 cwd/workspace 直接注入该远端路径（`_remote_sandbox_workspace()` +
  `_seed_runtime_cwd` 远端短路，跳过宿主 `os.path.isdir` 校验）；
- **policy 不携带宿主 filesystem**：`create_sandbox_sysop_card` 在远端工作区下不生成
  `bind_mounts` / 宿主 `read_only`，`preserve_files_upload` 清空；filesystem 由 jiuwenbox
  baseline（`policy_mode=append`）与下游远端配置决定；
- **宿主路径只作同步源**：`host_workspace` 透传给 launcher，由下游在 `launch()` 里同步进
  远端 `sandbox_workspace`。

不再需要：宿主路径映射（`C:\` → `/mnt/c`）、自定义 provider 做调用期路径翻译、`workspace_only`
policy 重写——这些是模型 A 的临时产物，已在实现中移除（见 S_04 N22）。

> **验证阶段发现的问题**：服务启动时 `update_config()` → `cleanup_override_against_template()`
> 会删除"模板里不存在"的 override 键；当时模板没有 `launcher_type` 与插件参数块，
> 导致用户配置在重启后被静默清空。修复后已用真实模板跑过
> `cleanup_override_against_template` + `merge_template_with_override`，
> `launcher_type`、`external_jbx`、`fallback_on_failure` 均能保留。

**本地参考实现**：`examples/extensions/sandbox_local_launcher/`（`e2b` launcher 模板）：演示契约 A、`launch()` 三段式（建载体 → 定 host_path → 写 bind_mounts）与 `delete` 边界。同 key 幂等 / fail-closed / 插件通道全链路行为由框架层单测覆盖（见「验证」）。

**与设计的偏差**：功能无偏差；实现中补了两个设计未点明的细节——

1. 插件路径未配置 `type` 时回落 `jiuwenbox`（否则会落到 `SandboxLauncherConfig.sandbox_type` 的默认值 `"mock"`，首个操作 `NotImplementedError`）；
2. 插件路径 `extra_params` 合并顺序为"插件参数在前、框架保留键在后"，防止插件覆盖 `policy` / `policy_mode`。

**验证**：

- 开发期专项套件：`test_sandbox_launcher_plugin.py` 25 → 精简合并后 15、`test_interface_deep_sandbox_resolution.py` 12、`test_sandbox_workspace_rebind.py` 6、`test_config_sandbox_override_cleanup.py` 6（以上为控制 MR 体量随本 MR 精简移出）
- 保留套件：`test_sandbox_remote_workspace.py` 10、`test_sandbox_isolation_key.py` / `test_sandbox_params.py` / `test_sandbox_workspace_isolation.py` 既有回归 14、release / projectless 存量回归
- 导入 smoke：`app_agentserver` / `agent_ws_server` / `handlers.sandbox` 均可导入

**未覆盖（后续批次）**：

- openjiuwen 侧：`release_all_sandboxes` / 缓存探测 / TTL 修复已在独立 worktree 完成待合入；`auth_headers`（§4.7-5）仍未做；
- 第 3 批：`host_path` 远端适配（依赖 spike / 下游）；
- `/sandbox status` 未接入真实载体健康态（当前只有 launcher 名与 `registered` 布尔）；
- E2B 端到端联调由下游负责。

## 下游实现清单（远端工作区，归下游；不在本仓范围）

**定位**：sandbox 后端插件（launcher）与载体同步归下游。框架提供插座 + 远端工作区语义
（cwd 远端 + policy 无宿主 mount + `host_workspace` 作同步源），不承诺载体创建/同步/鉴权。

**框架已提供的扩展点**：Launcher 插座（`launch()` 只返 `base_url`，`sandbox.<launcher>`
整块透传 `extra_params`，fail-closed / 清理走 launcher，见第 1 批单测与 S_04 N9–N18）；
远端工作区语义（模型 B，`test_sandbox_remote_workspace.py` + S_04 N22）；Provider 插座
（`SandboxRegistry.register_provider(...)`，`type` 除 `yuanrong` 外不做白名单校验）。

**下游需要做**（由下游排期）：载体创建/销毁/健康检查（E2B 微虚机、jiuwenbox 进程等——
内置 jiuwenbox provider 原样透传路径，**无需自写 provider**，仅当载体不是 HTTP/jiuwenbox
协议时才需自写）；工作区准备（形态 2 下数据本来就在远端，launcher 只需保证
`sandbox_workspace` 存在且可写）；鉴权/连通性；清理回收（`launcher.delete`）。
`host_workspace` 仍透传（保留给"本地项目需同步进远端"的部署自选），形态 2 默认不使用。

**参考实现模板（随示例提供）**：`examples/extensions/sandbox_local_launcher/`——`e2b`
launcher 模板，`launch()` 三段式（建载体 → 定 host_path → 写 bind_mounts），`_create_carrier`
为 TODO 占位。插件通道行为由单测覆盖，见「验证」。

### 结论

- 框架已交付：插座 + 远端工作区语义（模型 B）+ fail-closed + 清理 + 配置透传；
- 下游只需：载体创建/销毁 + 工作区同步 + 鉴权。

## 检视修复（2026-11-30 第二轮，跨仓）

整体检视后补的修复（Swarm 仓 + openjiuwen 仓配套），逐项决策与拒绝方案见对应归档：

- gateway client key 动态解析（`isolation_key_resolver`，修 SESSION 作用域 key 钉死，详见 F_04 12.4）；WriteFileTool 沙箱感知（对齐 EditFileTool 既有降级）；
- POSIX 判定宿主感知（`os.name == "nt"` 前置——修 Linux/macOS 宿主规范化丢失与 workdir 边界绕过，详见 harness B_11/B_12）；
- 远端目录上下文标注（agent 内部数据目录"文件工具不可访问"标注 + project_dir 切远端，详见 context B_02）；
- 释放旧沙箱用 resolved isolation key（`_sync_sandbox_workspace`，S_04 N20）；
- 本地工具远端隔离（`CwdState.remote` 打标 + `mcp_exec_command` 入口拒绝并引导改用 bash，S_04 N24——防 Linux 宿主静默写穿）；
- 调试日志清理（`[bash_debug]` / `[sysop_debug]`）。

验证：Swarm 侧 sandbox/prompt/边界相关回归全绿；agent-core 侧 gateway 生命周期与 fs 工具
回归全绿（`test_local_and_aio_providers_coexist` 为环境相关基线失败，与本批无关）。

## 已知风险 / 遗留

- **工作区同步归下游**：框架已不再往 policy 塞宿主路径（远端工作区下 policy 无宿主 filesystem）；但"宿主 `host_workspace` ↔ 远端 `sandbox_workspace`"的双向同步必须由下游在 `launch()` / `delete()` 里完成，否则沙箱内是空工作区。
- **provider 不透传 `auth_headers`**：`SandboxGatewayConfig.auth_headers` 存在但 jiuwenbox provider 未传给 client；远程带鉴权的 jiuwenbox 连不上。
- **回收两端都有风险**：~~出厂模板 `180` + 缓存不刷新 `last_used_ts` → 活跃沙箱会被误删~~（已修复：agent-core `_probe_record` 在缓存命中 / endpoint 解析时刷新 `last_used_ts`，见"检视修复"）；代码默认 `idle_ttl_seconds=None`（不驱逐）与出厂模板 `180` 的差异仍在——不配置 TTL 的部署没有驱逐兜底。
- **缓存与记录是进程内的**：多进程 / 多 Pod 同 key 会各建一个沙箱；重启后旧载体无人回收。
- **E2B 内隔离能力**（bwrap / Landlock）归下游验证，不影响插座交付。
