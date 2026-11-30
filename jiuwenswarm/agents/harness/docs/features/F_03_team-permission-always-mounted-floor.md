# F_03 team 权限 rail 恒装配：team 模式 hostguard 兜底

## 元信息

| 项 | 值 |
|---|---|
| 类型 | feature |
| 编号 / slug | F_03 / team-permission-always-mounted-floor |
| 日期 | 2026-11-30 |
| 关联 spec | [[S_17]]（N1 边界改写：team 链路接入） |
| 关联仓 | agent-security（零改动）、agent-core（零改动）、relay-claw（零改动） |
| 前序 | F_02（单 agent / code / flash 的 always_on 主链，其中"明确不纳入"的 team member 路径由本特性承接） |

## 动机

F_02 落地后，总开关（`permissions.enabled`）关闭时单 agent / code / flash profile 已由
agent_shield 引擎的 `always_on_components` 兜底（hostguard 拦杀宿主进程等）。但 team 模式
实测 `Stop-Process -Name 'jiuwenswarm' -Force` 真实执行、hostguard 完全不触发。

根因是 team 权限的三层门控链路：

1. `harness/team/config_loader.py` `_resolve_enable_permissions`：全局 `permissions.enabled`
   AND team 级 `enable_permissions`（relay 前端 per-team 开关）→
   `spec_dict["enable_permissions"]`。注意"默认"有两层：relay-claw 产品缺省为 true
   （`TeamCatalog.TEAM_SPEC_DEFAULTS.enablePermissions`，且总是下发该键），jiuwenswarm
   解析层 `.get("enable_permissions", False)` 只是绕过 TeamCatalog 直调时的防御缺省——
   "team OFF"主要触发面是显式关闭与旧持久化配置为 false 的存量团队（与下文部署过渡互补）。
2. `swarm/config_specs.py` chat / code.team 两 builder：`if enable_permissions and role == ...`
   才写权限 RailSpec——team 级开关关闭时权限 rail 在 **spec 装配层**就不存在；且 code
   profile 的 leader 被 `_code_base_rail_names` 剔除 PERMISSION_INTERRUPT、builder 也不补；
3. `swarm/providers/member_rails.py` 运行时防御门：`if not inp.permissions_config.get("enabled"):
   return None`——即使前两层放行，enabled=false 仍不建轨。

三层全过不成立 → TeamPermissionRail / PERMISSION_INTERRUPT 不装配 → agent_shield 引擎
不参与任何判定 → always_on 底线在 team 模式整体失效。

## 决策

1. **team 级开关语义从"门控装配"改为"决定审批流"**：权限 rail 装配恒发生；team 级
   `enable_permissions` 只折算进传给引擎的 `enabled`（= 全局 enabled AND team 开关）。
   与 F_02 主链哲学一致——开关不门控装配、总开关裁决下沉 agent_shield 引擎。
2. **`_team_permissions_config` helper**（`config_specs.py`）：deepcopy `_config_section`
   返回的 permissions 段（该函数返回共享 dict 非副本，原地改会污染全局配置缓存），
   `enable_permissions=False` 时置 `enabled=False`。chat 与 code.team 两 builder 无条件挂载：
   teammate 挂 TEAM_PERMISSION，leader 挂 TEAM_PERMISSION_POLICY + PERMISSION_INTERRUPT。
3. **code leader 补 PERMISSION_INTERRUPT**：此前 code profile 的 leader 既被
   `_code_base_rail_names` 剔除 PERMISSION_INTERRUPT、builder 也不补，是普通 code profile
   与 team code builder 的既有不对称；本特性对齐 chat leader 行为（PERMISSION_INTERRUPT
   承载底线判定）。
4. **member_rails 移除 TEAM_PERMISSION 的运行时 enabled 门**：TeamPermissionRail 继承自
   agent-core PermissionInterruptRail，同一 agent_shield 引擎含 host_guard 组件——disabled
   时照常建轨，由引擎只对 always_on 白名单判定。`narrowed_config` else 分支改为浅拷贝 +
   `_normalize_disabled_always_on_floor` 归一（缺键/误配播种 `["host_guard"]`，显式 `[]`
   尊重）——与单 agent 主链同源兜底；误配告警经 `_warn_always_on_floor_misconfig` 与主链
   build_permission_rail 内联逻辑同源（引擎对未知名/非 list 静默降级，宿主侧必须出日志）。
   **TEAM_PERMISSION_POLICY 的 enabled 门保留**：policy rail 只注入审批提示词，enabled=False
   （无审批流）时返回 None 是正确降级，非底线缺口。
5. **`_resolve_enable_permissions` 逻辑不变**：AND 语义保留（team 级开关仍能关闭审批流），
   仅 docstring 更新语义说明。

## 行为矩阵（转测关注）

| 全局 enabled | team `enable_permissions` | 改前 | 改后 |
|---|---|---|---|
| ON | ON | 完整审批流 | 完整审批流（不变） |
| OFF | ON | 无权限 rail（hostguard 失效） | **floor 模式：hostguard 兜底**（本次诉求） |
| ON | OFF | 无权限 rail | **floor 模式**（行为变化：team 开关关闭 ≠ 无权限判定） |
| OFF | OFF | 无权限 rail | **floor 模式** |

- **code leader 新增 PERMISSION_INTERRUPT**：审批 ON 时 leader 自工具开始被权限判定
  （对齐普通 code profile 成员），leader 转发成员 ASK 的链路（TeamApprovalOrchestrator）
  不受影响。
- 装配恒发生带来 disabled 场景每成员一次引擎进程内调用（未命中快速 ALLOW），开销可忽略，
  与 F_02 主链一致。

## 已知边界（floor 模式白名单只应含纯 DENY 组件）

floor 模式（enabled=False）下若 `always_on_components` 白名单扩展到能产出 **ASK** 的
组件（agent-security 的 file_guard 读写执行默认即 ASK），teammate 的 ASK 会经
TeamApprovalOrchestrator 转发 leader 并 suspend，但 agent-core 的 leader 工具工厂
（`tool_factory.py` `create_team_tools`）在 `team_permissions_enabled=False`（即折算后的
enable_permissions=False，正是 floor 模式）时**剔除 `approve_tool`**——leader 无法解除
该中断，teammate 挂起。默认模板白名单 `["host_guard"]` 全部判定只有 DENY（无 ASK），
默认配置不受影响；**在 agent-core 对齐 approve_tool 门控之前（中期修法：保留条件从
`team_permissions_enabled` 改为"team 权限 rail 装配即保留"——装配现已恒发生），floor
模式白名单只应配置纯 DENY 组件**。本约束受"agent-core / agent-security 零改动"限制，
本次仅登记不修。

## 部署过渡

成员权限 rail 在 spec 装配期物化：persistent team 的**已运行成员**、以及从存量
checkpoint / spec 恢复的成员不因升级自动获得底线 rail（保持旧行为），需重建 team /
重启成员才生效——与 F_02 单 agent 的 per-request 重建自愈不同，转测时注意。

## 拒绝的方案

- **维持三层门控、只在第一层把默认值改为 true**：改变 relay 前端 per-team 开关的产品语义
  （默认关闭审批流是既有行为），且 team OFF + global OFF 组合仍无底线。
- **只在 member_rails 运行时门上放行**：spec 装配层不挂 rail 时运行时 provider 根本不会被
  调用——三层必须整体打通，装配层是主门。
- **policy rail 也去掉 enabled 门**：无审批流时注入审批提示词是噪音，policy rail 的 None
  降级语义正确。

## 验证

- `tests/agents/swarm/test_manifest_catalog.py`：新增
  `test_team_permission_rails_mount_with_disabled_floor`（team / code.team 双模式 ×
  leader/teammate：恒挂载、enabled=False、always_on_components==["host_guard"]、tools 保留）
  与 `test_team_approval_flow_enabled_keeps_enabled_passthrough`（enabled=True 原样透传，
  team / code.team 双模式）；`test_config_specs_bakes_attribute_params` 更新 code leader
  PERMISSION_INTERRUPT 断言。
- `tests/agents/swarm/test_team_permission_provider.py`（新增）：provider 运行时级钉住——
  disabled 照常建轨、缺键/标量误配播种 `["host_guard"]`、显式 `[]` 尊重、enabled=True
  原样透传；防止运行时门被回改或归一被移除时 spec 级用例仍全绿的静默失效。
- **leader 消费链钉住（流水线检视意见 1/2 回归）**：`build_permission_interrupt` 曾把
  折算配置塞进 `build_permission_rail(config=...)` 位置参数——该参数不被消费，配置二分
  回落 `get_effective_permissions_config()` 全局配置，"全局 ON + team OFF"下 leader 重新
  弹完整审批卡、与 teammate floor 分叉。修复为经 `PermissionRailBuildOptions.permission_config`
  传入（对齐主链 interface_deep 传法）；`test_leader_permission_interrupt_consumes_folded_config`
  把全局 mock 成 enabled=True、断言折算 enabled=False 胜出（修复前该用例必红）。
- **主链告警同源重构（检视意见 3）**：`build_permission_rail` enabled=False 分支的
  未知名/非 list/缺键三段告警改为复用 `_warn_always_on_floor_misconfig`（播种逻辑留在
  主链原位），行为等价、单一维护点。
- `tests/agents/swarm/test_swarm_assembly.py`：`test_build_member_capability_specs_rail_names`
  期望集补新挂载的权限 rails。
- 存量修复（非本特性引入）：两个 review_trigger 用例依赖本机 `.env` 泄入 Track-B tip 的
  `EVOLUTION_AUTO_SCAN`——`monkeypatch.delenv` 清不掉 tip，跨文件组合运行时随机失败；
  按 `test_config.py` 既有模式绑定密封 overlay 隔离，断言回归纯 config 语义。
- 回归：manifest_catalog + swarm_assembly + team_progressive 169 passed；
  权限/中断/team 相关（meta_tool_expansion / spawn_fallback / deep_adapter_interrupt /
  interrupt_helpers / harness/team）122 passed 1 skipped。
