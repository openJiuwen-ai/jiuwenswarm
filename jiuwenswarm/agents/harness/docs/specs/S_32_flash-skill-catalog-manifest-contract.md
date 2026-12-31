# FlashSkillRail 技能清单 manifest 契约（flash-skill-catalog-manifest-contract）

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_32 / flash-skill-catalog-manifest-contract |
| 关联模块 | `jiuwenswarm/agents/harness/flash/rails/flash_skill_rail.py`（清单构成与渲染全部逻辑）、`jiuwenswarm/server/runtime/agent_adapter/interface_flash.py`（`_build_flash_skill_rail` 配置装配 / `_read_fallback_skills` provider / `_resolve_skill_dirs` 异常留痕）、`jiuwenswarm/resources/config.yaml`（`flash.skill_catalog` 配置模板，含显式默认值）；数据源为 relay 仓 `office-claw-skills/manifest.yaml`（跨仓、只读、部署侧维护） |
| 最近一次修订日期 | 2026-12-31 |
| 关联 feature | [[F_09]] |

## 范围 / 边界

### 本规约管什么

- 740 技能清单的**构成契约**：manifest 双产物解析（启用条目 + 全量名集）、合并过滤集合、私有补充预算、降级白名单路径。
- manifest 定位（`_resolve_manifest` 候选顺序）与 `(mtime, size)` 解析缓存。
- 清单截断语义与尾注文案的取值规则；`catalog_max_entries` / `catalog_description_max_length` / `fallback_skills` 三个配置键。
- 清单路径的可观测性契约（manifest 缺失 / 解析失败 / 截断的日志分级与 once 语义）。
- adapter 侧装配传参与 `skills_dirs` 解析失败的留痕义务。

### 本规约不管什么

- 700/710/720/730 四个规则段的**正文内容**（同文件承载，但属提示词改造线，见段序表体系；本 spec 只管 740 数据段的构成）。
- `search_skill` 工具本体与 `react.disabled_tools` 黑名单判定（skill_selection 域，未归档）；本 spec 只消费其可见性结论决定日志分级与尾注文案。
- SkillUseRail 对 skills 根目录的原生扫描与 `skills_meta`（agent-core `openjiuwen`，fallback provider 的数据源头）。
- relay `manifest.yaml` 的**数据内容**（启用集策展是部署侧决策）；`skill_tool` 的加载与授权链（agent-core SDK + skill_authorization）。

## 不变量

1. **清单构成**：740 清单条目 ⊆ manifest 启用集 ∪ (manifest 未收录的本地已加载私有技能)。manifest 禁用项——`default_enabled: false` 或 meta 非法——**0 次出现**，即使其盘上存在且已被 SkillUseRail 加载。可测形式：`set(catalog) ⊆ {manifest 启用} ∪ {本地技能} − {manifest 收录但未启用}`。
2. **合并过滤集合 = manifest 全量名集**：`_parse_manifest` 第二产物；含禁用条目与 meta 非法条目的**有效名字**（manifest 知道它存在即视为已覆盖，防其经 fallback 回流）；空名 / 非字符串名跳过。**禁止回退为启用名集合**——历史缺陷曾用启用名集合过滤，371 条 manifest 禁用技能回流、清单从 30 条常开膨胀到 401 条（[[F_09]] 背景）。
3. **启用集永不截断**：manifest 启用条目按 YAML 声明序**全量**进入清单；`catalog_max_entries` 只约束 manifest 之外的私有补充，预算 = `max(0, max_entries − len(启用集))`。启用集自身超上限 → 全量展示 + WARNING（可观测突破，不静默切片）。渲染层对 manifest 路径**不得二次全局切片**（`_render_catalog(precut=True)` 绕过内部截断）。
4. **降级白名单（选配，默认空）**：manifest 缺失/解析失败且 `fallback_skills` 非空时，清单 = 白名单 ∩ 已加载技能，**按白名单配置序**（配置序 = 优先级）；白名单为空（默认）= 全部已加载技能（扫描序、全局截断）；白名单命中为空或 fallback 为空 → 渲染「清单不可用」提示。**⚠️ 无 manifest 是受支持的部署常态**（云端直挂技能目录、无 relay 仓——清单 = 全部已加载技能就是其正常形态），此类部署**必须保持白名单为空**：非空会把清单从全部已加载技能塌缩成白名单几个条目。白名单只适用于「部署预期有 manifest、把失明当故障」的环境做保底。
5. **一次解析双产物**：`_parse_manifest` 返回 `(启用条目, 全量名集)`；`None` = 解析失败（回退）、`([], ∅)` = 成功但无启用（照常接管注入空清单）——二者必须区分。缓存键 `(mtime_ns, size)`，失败不缓存（每轮重试），成功缓存至文件变化。
6. **once 可观测性三标记互不吞并**：`_manifest_missing` 粘性（manifest 缺失分级——配置了 `manifest_path` 却找不到或候选为空 = **ERROR** 硬故障；未配置且环境本无 manifest = **WARNING** 常态留痕，每 rail 一次）、`_parse_fail_logged`（解析失败 ERROR once，**恢复后复位**）、`_extras_truncation_logged`（manifest 路径私有截断 WARNING once）与 `_fallback_truncation_logged`（fallback 全局截断，search_skill 不可见时升 **ERROR**——清单是唯一发现入口，被截技能对模型不可达属硬故障）。禁止共用标记（「先补充截断、后 manifest 损坏」序列里第二类日志会被吞）。
7. **skills_dirs 解析失败不得静默**：adapter `_build_flash_skill_rail` 内 `_resolve_skill_dirs()` 抛异常必须 `exc_info` 留痕（仍回退 `[]`，不阻断 rail 构建）——「技能全体消失但零日志」必须可归因。

## 接口契约

| 接口 | 签名 / 键 | 语义 |
|---|---|---|
| 解析 | `_parse_manifest(path) -> (list[(name, desc)], frozenset[str]) \| None` | 双产物；`_load_enabled_skills` 为兼容包装仅返回启用列表 |
| 缓存 | `_parse_manifest_cached(path)` | `(mtime_ns, size)` 键；失败不缓存 |
| 构造 | `FlashSkillRail(manifest_path, skills_dirs, catalog_description_max_length=800, catalog_max_entries=100, fallback_skills=None, fallback_skills_provider, config_provider, disabled_tools_provider)` | `fallback_skills` 容错清洗（str 化 / trim / 保序去重），空列表 = 关闭 |
| 配置键 | `flash.skill_catalog.{enabled, manifest_path, catalog_description_max_length, catalog_max_entries, fallback_skills}` | **模板 `resources/config.yaml` 为真相源默认值**——模板显式值覆盖代码默认（改上限必须两处同步） |
| 渲染 | `_render_catalog(enabled, language, *, hidden=None, precut=False)` | `precut=True` 仅由 manifest 路径传入（裁剪已在合并点完成）；fallback 路径保留内部全局截断 |

## 数据结构

| 状态 | 谁写 | 谁读 | 生命周期 |
|---|---|---|---|
| `_resolved_manifest` / `_manifest_missing` | `_resolve_manifest`（首轮） | 每轮 | rail 实例级（会话），**粘性**：启动时未找到则该实例终身降级 |
| `_enabled_cache: ((mtime_ns, size), (启用, 名集))` | `_parse_manifest_cached` | 每轮 | 文件变化即失效；rail 实例级 |
| `_fallback_whitelist: list[str]` | 构造器清洗 | `_apply_fallback_whitelist` | rail 实例级，不可变 |
| `_parse_fail_logged` / `_extras_truncation_logged` / `_fallback_truncation_logged` / `_enabled_overrun_logged` | 各日志点 | — | once；`_parse_fail_logged` 解析成功时复位 |

## 执行路径全景

- **P1 装配**（会话创建）：`interface_flash._build_flash_skill_rail` → 读 `flash.skill_catalog`（模板 ∪ 用户 override）→ manifest_path / max_entries / fallback_skills 透传 → `_resolve_skill_dirs()`（异常 → WARNING + `[]`）→ `FlashSkillRail(**kwargs)`。
- **P2 每轮 `before_model_call`**：`_enabled_by_config()` 门控（禁用则撤 700–740）→ `_resolve_manifest()`（config manifest_path 优先，其次各 skills_dir 下 `manifest.yaml`；缺失 → ERROR）→ `_parse_manifest_cached()`（失败 → ERROR once）→ 合并：`extra = fallback − manifest_names`，`budget` 截断 + 两类 WARNING → 或降级：`_apply_fallback_whitelist(fallback)` → 撤原生 skills 段 → 注入 700–740，740 用 `_render_catalog(enabled, lang, hidden=hidden_extra, precut=manifest命中)`。
- **P3 渲染**：`precut` → 全量渲染 + `hidden` 尾注（预算语义文案「本地补充技能超出清单预算」）；非 `precut` → 内部全局截断（search_skill 不可见时 ERROR）+ 尾注（「仅展示前 N 条」或检索引导）。

## 异常分支与退出路径

| 分支 | 行为 |
|---|---|
| manifest 缺失（配置了 manifest_path / 候选为空） | ERROR（含全部候选路径）→ 白名单（非空）或全量 fallback；`_manifest_missing` 粘性 |
| manifest 缺失（未配置，云端常态） | WARNING 留痕 → 全部已加载技能（清单正常形态，非降级） |
| manifest 解析失败 | ERROR once（恢复复位）→ 同上降级 |
| skills_dirs 解析异常（adapter） | WARNING + 堆栈；skills_dirs=[] → manifest 候选为空 → 走缺失分支 |
| fallback provider 异常 | WARNING + 空列表 → 清单不可用提示 |
| 启用集 > max_entries | 全量展示 + WARNING once |
| 私有补充超预算 | 截断 + WARNING once（含前 10 隐藏名） |
| fallback 全局截断 + search_skill 不可见 | ERROR once |

## 边界 case 清单

| 场景 | 现行为 | 风险 | 测试覆盖 |
|---|---|---|---|
| manifest 禁用技能盘上存在且已加载 | 不回流 | 回归即清单污染 | `test_manifest_present_filters_disabled_backflow` |
| meta 非法条目（非 dict） | 名字计入已覆盖，不回流 | 误当私有技能回流 | 同上 |
| 2 常开 + 3 私有、上限 3 | 常开全留 + 1 私有 | 常开被切（本不变量已禁） | `test_manifest_budget_protects_enabled` |
| 启用集 3 条、上限 2 | 全展示 + WARNING | 静默突破预算 | `test_manifest_enabled_overrun_all_shown_with_warning` |
| manifest 缺失 + 白名单 | 白名单 ∩ 已加载，配置序 | 盲列表回流 | `test_fallback_whitelist_orders_and_filters` |
| 白名单全未加载 | 「清单不可用」 | — | `test_fallback_whitelist_no_match_renders_unavailable` |
| 截断且 search_skill 不可见 | ERROR | 降为 WARNING 则不可观测 | `test_render_catalog_truncation_escalates_to_error_without_search` |
| 解析失败连续多轮 | ERROR 仅一条 | 逐轮刷屏 | `test_parse_failure_error_logged_once_and_resets_on_recovery` |
| 先私有截断、后 manifest 损坏 | 两类日志都在 | 共用标记则第二类被吞 | `test_truncation_flags_independent_between_paths` |
| manifest 热更新（mtime/size 变） | 重解析，名集同步 | 旧缓存残留 | `test_manifest_cache_invalidates_on_file_change` |
| 启动时 manifest 未挂载（预期有的环境） | 该 rail 实例终身走 fallback（`_manifest_missing` 粘性） | 已知边界：ERROR 留痕逼修根因 | 手工契约（检查单第 2 条） |
| 云端常态：未配置 manifest_path、技能目录无 manifest | WARNING + 清单 = 全部已加载技能（≤ 上限） | 误配非空白名单 → 清单塌缩 | `test_manifest_missing_ambient_logs_warning_not_error`、`test_shipped_template_declares_skill_catalog_defaults` |

## 修改检查单

- **改合并过滤 / 白名单 / 预算语义** → 必须同步 N1–N4 与对应单测（先红后绿）；确认过滤集合是全量名集不是启用名集合。
- **relay 侧改 `default_enabled`** → 核对 `fallback_skills`（若该部署配置了）是否需要同步（**手工契约**，代码无法强制）。
- **改 `fallback_skills` 模板默认** → 必须保持空列表：无 manifest 部署（云端）的清单 = 全部已加载技能，非空默认即回归（曾误设 5 技能地板，[[F_09]] 云端修正节）。
- **改 `catalog_max_entries`** → 代码默认值与模板 `config.yaml` **两处同步**——模板显式值覆盖代码默认，只改一处不生效。
- **动 once 标记** → 保持四标记独立（解析失败 / 私有截断 / fallback 截断 / 启用超限），不得合并。
- **改尾注文案** → 语义必须如实描述被截对象（manifest 路径=私有补充超预算；fallback 路径=全局前 N 条），不得混用。
- **动 `_render_catalog` 签名** → manifest 路径的 `precut` 语义不得丢失，否则 N3 被渲染层切回。
- **改 skills_dirs 解析 / 适配器装配** → 异常路径必须留 `exc_info`（N7）。

## 与其它 spec 的关系

- [[S_25]]（运行时技能目录）管 RuntimePromptRail 的目录提示域——**相邻不重叠**：S_25 管运行时目录上下文注入，本 spec 管 740 常驻清单的构成契约。
- skill_selection 域（本地 BM25 检索索引、`search_installed_skills`）**未归档**——动该域时另立 spec。
- relay `manifest.yaml` 是部署侧数据（跨仓只读），其策展变更不在本仓 spec 管辖，但触发检查单第 2 条的同步义务。
- 提示词段正文（700–730）归段序表 / 提示词改造线，见 `flash/prompt/` 体系与 [[F_09]] 的边界说明。
