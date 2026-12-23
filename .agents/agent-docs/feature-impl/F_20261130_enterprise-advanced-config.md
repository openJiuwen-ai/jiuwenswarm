---
id: F_20261130_enterprise-advanced-config
title: 企业级高级配置改为独立模板槽位（四开关）
type: F
author: hanjiahui
author_email: hanjiahui5@huawei.com
modules:
  - jiuwenswarm/enterprise
files:
  - jiuwenswarm/enterprise/config/config_provider.py
  - jiuwenswarm/enterprise/config/effective/apply_advanced_config.py
  - jiuwenswarm/enterprise/config/effective/db_queries.py
  - jiuwenswarm/enterprise/config/effective/loader.py
  - jiuwenswarm/enterprise/config/effective/schemas.py
  - tests/unit_tests/enterprise/config/test_apply_advanced_config.py
  - tests/unit_tests/enterprise/config/test_effective_loader_slots.py
designs: []
design_note: 2026-11 企业高级配置模板方案（Manager/Gateway/本仓三仓）；本仓无对应 D 编号。工作区设计说明见仓库外「高级配置企业配置设计」。
path_date_note: 原稿 .agents/agent-docs/features/F_20261130_enterprise-advanced-config.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: enterprise-advanced-config
path_date: '2026-11-30'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261130_enterprise-advanced-config.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: ce87e02cba5b2a6858a44c3860d1556520d7f4da
  migration_sha256: d3ea1e370780b17ec84e65d9f1060cd63c5a15964e50eff9262965bb449d4432
- migration_source: .agents/agent-docs/features/F_20261130_enterprise-advanced-config.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: ce87e02cba5b2a6858a44c3860d1556520d7f4da
  migration_sha256: d3ea1e370780b17ec84e65d9f1060cd63c5a15964e50eff9262965bb449d4432
migration_source: .agents/agent-docs/features/F_20261130_enterprise-advanced-config.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: ce87e02cba5b2a6858a44c3860d1556520d7f4da
migration_sha256: d3ea1e370780b17ec84e65d9f1060cd63c5a15964e50eff9262965bb449d4432
---

# 企业级高级配置改为独立模板槽位（四开关）

## 关联依据

- 设计：企业版把 Agent 级能力开关从「旁路表 / 读 yaml」改为可复用模板，经 `agent_template.template_ref.advanced_config` 引用。
- 日期：2026-11-30。
- 实际实施范围：本仓企业配置加载与套用。个人版仍只读 `config.yaml`（含个人版 Web/TUI 对部分开关的本地写入）。Manager 建表、界面、Gateway 落库在其他仓库；本记录只写交接契约，不展开那些仓库的实现细节。

## 决策归属与关系

新决定。此前企业侧曾存在按 `agent_template_id` 直存一行开关的旁路表 `advanced_config`；本期改为与执行护栏一致的 **`advanced_config_template` 模板表**，槽位键 `advanced_config`。

企业版四个开关**不采信**进程 `config.yaml` 中的同名值：先套代码写死的 `DEFAULT_ADVANCED_CONFIG_SWITCHES`（数值对齐当前包内 yaml 默认，但不读取 yaml），有启用模板时再用模板列覆盖。模板 `data` 本阶段不 merge 进 config。

## 本期四开关（有意收窄）

| 模板列 / 代码键 | 写入 config 的位置 | 代码默认 |
| --- | --- | --- |
| `progressive_tool_enabled` | 顶层同名键 | `true` |
| `progressive_tool_optimize` | 顶层同名键 | `false` |
| `a4p_enabled` | `a4p.enabled` | `false` |
| `enable_kv_cache_affinity` | `kv_cache_affinity_config.enable_kv_cache_affinity` | `false` |

**不纳入企业高级配置模板的键：** 顶层 `auto_memory_enabled`。企业版自动记忆与 `modes.*.memory`、工作区 `project_dir` / `plugin_owns_memory` 等门禁深耦合，本期不做 Agent 级模板下发；个人版仍读本地 yaml / TUI。本仓 `apply_enterprise_advanced_config_to_config` **不改写**该键。Manager / Gateway 的 `advanced_config_template` 契约须与四开关对齐，不得再暴露该字段为「可配但静默无效」。

`progressive_tool_optimize` 单独为 true、而 `progressive_tool_enabled` 为 false 时，运行时 `is_tool_retrieval_enabled` 为 false（需两开关同时为 true）；配置允许保存，业务效果等同检索层关闭。

## 上下文与跨边界影响（按需）

产生方是 Manager 资源中心「高级配置」模板。权威副本在 Gateway 库的 `advanced_config_template`；Agent 模板用槽位键 `advanced_config` 引用 `template_id`。本仓不调用 Gateway HTTP，而是用现有 Gateway DB 读取器按槽位取行（`fetch_templates_by_slot`，过滤 `enabled=True`）。

消费者是企业版配置合并后的内存快照，以及统一入口 `resolve_runtime_config_for_advanced_switches`（显式 config → adapter/`_config_base_cache` → 企业 bare：全量 `get_config()` 基底 + 四开关代码默认覆盖 → 个人版 `get_config()`）。a4p 运行时、KV 亲和、以及其它读上述四开关的路径应走该入口或已套用后的 `_config_base_cache`，避免直接裸调 `get_config()` 读到 yaml 遗留值。

查询失败时跳过该槽位并在套用阶段仍写入代码默认（`applied` 恒为 True），不让整次企业配置加载失败。未绑定或行未启用时同样只套代码默认。多模板只取第一个并打 warning。Gateway 写入不会清本仓缓存：模板行缓存默认 3600 秒，Agent 模板绑定缓存 600 秒，每个 AgentServer 进程一份。个人版在非企业版时不进入企业套用。

配套 Gateway !415 / Manager !840 已合入 `advanced_config_template`（含 `template_id`、`enabled` 与四布尔列）。本仓 `agent-gateway` pin 对齐 Gateway develop 上的 `e59a7ee05`（!415）。pin 过旧时槽位查询失败会静默降级为代码默认；防漂移断言见 `test_advanced_config_table_contract_matches_gateway_pin`。

## 实际实现与开发决策

- 槽位键是本地字符串 `advanced_config`，表名 `advanced_config_template`。`e2a.template_slots` 尚未登记该枚举时，接线方式与 react / execution_guard 相同：仓内字符串常量 + `normalize_template_ref` 保留未知键。
- 套用在 `_apply_enterprise_policy` 中进入企业路径；先深拷贝配置，再写四开关；不写回 `config.yaml`。
- 旧旁路 `fetch_advanced_config(agent_template_id)` 已删除；`EffectiveEnterpriseConfig.advanced_config` 为 `list[dict] | None`。
- 企业版 a4p 配置面板的运行时改写（RPC set）对本期按 FORBIDDEN 收口；GET 不带 session 时可能读到代码默认，前端企业版隐藏/禁用属后续项，不在本 F 强制范围。

## 与设计的偏差

相对「五开关」早期草案：企业模板**刻意不含** `auto_memory_enabled`（见上节）。其余四开关与模板化槽位设计一致。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-11-30 套用单测 | 检视工作区 | `pytest tests/unit_tests/enterprise/config/test_apply_advanced_config.py` | 代码默认铺底、模板列覆盖、未绑模板不采信 yaml 四开关、企业 bare 保留全量基底键 | 依赖本机环境可导入 |
| 2026-12-01 槽位 / 契约 | 本仓 + pin `e59a7ee05`（Gateway !415） | `test_effective_loader_slots` 含降级与 `test_advanced_config_table_contract_matches_gateway_pin` | 表契约与四开关对齐后断言应绿；表缺失降级用例仍覆盖 | 端到端仍依赖部署侧 Gateway 已建表 |
| 2026-11-30 企业环境（hjh） | 命名空间 `hjh` | Manager 下发模板后查 Gateway DB + AgentServer worker stderr `enterprise_advanced_config` | 模板绑定后 apply 日志可见四开关；progressive 开/关对照 ToolRetrieval 挂载/skipped | auto_memory 企业效果不在验收范围；KV 亲和受模型 fail-closed 限制 |

## 验证结论

- 已证明范围：四开关企业路径不依赖 yaml；有模板列则覆盖；无模板 / 查询失败仍套代码默认；槽位字符串进入加载与降级白名单。
- 闭环条件：本仓 pin 已对齐 Gateway !415；部署 Gateway 建表并绑定模板后，管理面配置可覆盖代码默认。
- 已知遗留：企业 a4p GET 无 session 时与运行态可能分叉（NTH）；缓存失效与多副本不一致沿用现有企业配置缓存策略。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 部署侧未建表时仍代码默认 | 运行时降级保留 | loader 记 warning；防漂移 UT 约束 pin | 部署含 !415 的 Gateway 后绑模板 E2E |
| 企业不模板化 `auto_memory_enabled` | 与 memory 门禁耦合，企业暂不可用 | 个人版仍走 yaml；企业不改写该键 | 若日后企业化，须三仓同步加列并补套用断言 |
| 企业 a4p RPC GET bare | 本期只禁 UPDATE | 面板显示可能与会话生效值分叉 | 透传 session_id 或前端企业版隐藏 |
| Gateway 写入不清 AgentServer 缓存 | 沿用现有 TTL | 绑定/开关最多缓存窗口内旧值 | 需更短生效时重启 AS 或做主动失效 |
