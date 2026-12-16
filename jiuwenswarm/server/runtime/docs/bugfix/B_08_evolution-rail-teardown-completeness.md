# B_08 — evolution rail 卸载不彻底：stale 缓存场景 mismatch 兜底重试二次失败

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_08 / evolution-rail-teardown-completeness |
| 关联模块 | `jiuwenswarm/server/runtime/agent_adapter/interface_deep.py`（`_unconfigure_active_evolution_rails`、新增 `_unregister_residual_evolution_rails`、`_ensure_active_evolution_rails_registered`）；上游 `openjiuwen.harness.deep_agent.DeepAgent.strip_rails_by_type` / `find_rails_by_type`；测试桩 `tests/unit_tests/agentserver/test_agentserver_modes.py`、`tests/unit_tests/agentserver/test_flash_adapter_rails.py` |
| 修复日期 | 2026-12-16 |
| 关联 issue | #8537 |
| 关联 bugfix | [[B_03]]（mismatch 兜底重试的设计来源；本次补齐其安全网在 stale-ref 场景的实际强度） |
| 关联测试 | `tests/unit_tests/agentserver/test_agentserver_modes.py`：`test_deep_adapter_rebuilds_evolution_rails_when_signal_trigger_changes`（参数化双向）、`test_deep_adapter_retries_evolution_configure_after_cached_ref_mismatch`（断言强化）；`tests/unit_tests/agentserver/test_flash_adapter_rails.py`：`test_ensure_active_evolution_rails_retries_when_cached_rail_is_missing` 等（桩语义对齐） |

## 现象与影响

B_03 的三层防护中，「mismatch 兜底重试」（缓存引用失效时的安全网）在其
**声称覆盖的场景**下必然二次失败：

触发条件（三要素同时成立）：

1. agent 实例 `_registered_rails` 上持有旧 `SkillEvolutionRail`（触发器 /
   语言与本次目标配置不同）；
2. adapter 缓存引用失效（`_skill_evolution_rail` 为 None / dangling——
   session adapter fan-out 共享实例、configure 半途失败、热重载后未刷新
   均可造成）；
3. 请求触发 reconcile → 兜底重试路径执行。

实际行为：重试 configure 再次命中同一校验 → `RuntimeError` 二次上抛。
预期行为：unconfigure 后实例上无残留 evolution rails → 重试干净重建。

影响（dev-stable）：

- 聊天路径（deep/flash reconcile best-effort 包裹）：会话不中止，但该实例
  技能演进**静默降级**（每轮重建尝试失败），并持续产生 warning 噪音，
  直到 reload 或实例销毁；
- 显式路径（`_ensure_evolution_rail_for_slash` 等调用会抛版本）：直接报错；
- 附带：部分卸载状态可触发第二错误变体
  `EvolutionInterruptRail binding mismatch`（openjiuwen
  `harness/rails/evolution/configuration.py:367`），本仓 except 文案匹配
  不含它，直接上抛。

## 关联契约

### openjiuwen（上游 strip 语义，不可 fork）

- `DeepAgent.strip_rails_by_type`（`harness/deep_agent.py:1783`）：pending
  真删；**registered 只追加 `_stale_rails`，不从 `_registered_rails` 移除**。
- `find_rails_by_type`（:1753）：读 pending + registered，**不过滤 stale**。
- `_stale_rails` 的真正清理只发生在下一次 `initialize()`（:1207-1210）；
  运行中会话的后续请求不再触发 initialize。
- 结论：卸载后旧 rail 仍对 configure 的 `_find_existing_evolution_rail`
  可见——"unconfigure 过了"≠"rail 没了"。

### 本仓（B_03 的隐含假设被打破）

- `_unconfigure_active_evolution_rails` 的硬注销只覆盖**缓存仍有效**的
  `_skill_evolution_rail` / `_evolution_interrupt_rail` 两个引用；缓存失效
  时循环空转，bulk strip 的残留无人收口。

### 测试桩与真实行为分叉（本缺陷得以潜伏的原因）

三处 stub 的 `strip_rails_by_type` 均「真删 registered 列表」，与真实
DeepAgent 语义相反：`test_agentserver_modes.py` 两处 FakeInstance、
`test_flash_adapter_rails.py` 的 `_EvolutionAgentStub`。B_03 的 stale-ref
用例因此"有测试且绿"，但验证的是分叉后的假语义。

## 根因与修复决策

**根因**：卸载链完整性依赖 adapter 缓存引用 + 上游 strip 的 stale 语义
（延迟到 initialize 才摘除），两者组合出「bulk strip 声称已卸载、实例上
却仍可见」的窗口；B_03 兜底重试在该窗口内必然二次 mismatch。

**修复**（`_unconfigure_active_evolution_rails` 补第三步残留硬注销）：

1. 新增 `_unregister_residual_evolution_rails`：经公开
   `find_rails_by_type` 枚举实例上残留的
   `(SkillEvolutionRail, EvolutionInterruptRail)`（按 id 排除已硬注销者），
   逐个 `unregister_rail` 硬注销并计入 `unregistered_rails`，使末尾
   `_stale_rails` 清理同步剔除对应条目。`getattr` 探测，实例缺任一 API
   时维持原行为（不 fork 上游契约）。deep / flash / code 三个 adapter
   共用该方法，一处修复全部生效。
2. 可观测性（顺带满足事故单 #8537 的日志诉求）：漂移重建命中处与
   mismatch 重试成功处补 info 日志，含新旧
   `signal_trigger` / `review_trigger` / `language` 对照；sessionId/traceId
   由请求路径 `bind_log_session` 日志上下文承载，不在消息体重复。

**拒绝的方案**：

- 改 openjiuwen `strip_rails_by_type` 语义（对 registered 也硬删）：上游
  契约，stale 语义服务于 hot-reload（`_hot_reload_rails` 依赖它做延迟
  换装），本仓不应 fork。
- 直接捅实例内部列表（绕过 `unregister_rail`）：丢失 uninit /
  cancel_pending_evolution 等收尾副作用，制造半卸载状态。
- 兜底重试放宽为捕获任意 RuntimeError：过宽，会吞非 mismatch 故障
  （B_03 已有结论，维持不变）。

## 回归证据与适用范围

先红后绿（红态 = `git stash` 暂存生产修复、仅保留测试桩对齐）：

- 红：modes `test_deep_adapter_retries_evolution_configure_after_cached_ref_mismatch`
  FAILED——重试 configure 在 fake 上二次抛
  `Evolution rail config mismatch: signal_trigger`；
- 红：flash `test_ensure_active_evolution_rails_retries_when_cached_rail_is_missing`
  FAILED——**真实 openjiuwen**（venv 安装版）`configuration.py:330` 二次
  mismatch，证明缺口在真实上游语义下成立、非桩自证；
- 红态边界精确：flash `rebuilds_on_trigger_drift` ×3 参数组仍 PASSED
  （缓存有效路径由既有缓存引用循环覆盖，不受本缺口影响）；
- 绿：恢复修复后 `test_agentserver_modes.py` + `test_flash_adapter_rails.py`
  全量 **185 passed**；外围 `test_agent_warm_pool.py` **23 passed**；
- 环境：本机 venv（真实 openjiuwen 安装版），
  `JIUWENSWARM_DATA_DIR`/`JIUWENSWARM_CONFIG_DIR` 重定向至临时目录隔离。
- 未覆盖：真实多进程 prepare→chat 端到端（与 B_03 相同限制）；
  `EvolutionInterruptRail binding mismatch` 变体未单独构造用例——残留
  硬注销已消除其触发面（interrupt rail 一并清场）。

## 防错模式与资料同步

- **桩必须对齐上游真实语义**：凡 stub 复刻上游 API（strip/find），语义
  （含延迟清理类行为）须与上游实现一致，否则安全网测试自证无效。本次
  三处桩已对齐并在注释中注明依据（`harness/deep_agent.py` 行号）。
- 上游 `strip_rails_by_type` 新增延迟清理类行为时，本仓卸载链需同步
  评估残留可见性（本文件的残留硬注销即为收口点）。
- B_03 文档「兜底重试（安全网）覆盖 stale refs 场景」的声称自本修复起
  真实成立；其「漂移检测属性集须与上游校验集同步」的维护约束不变。

## 遗留与后续

1. openjiuwen 提供结构化 mismatch 错误码 / typed exception（本仓重试与
   relay-claw 分类均靠文案子串匹配，上游改文案两侧静默失效）——B_03
   遗留项，跨仓跟进。
2. deep 路径 `_reconcile_evolution_rails` 无串行锁（flash 有
   `_flash_evolution_rail_lock`）；并发请求下 reconcile 的 interleaving
   未在本单范围内验证，如现网出现并发重建异常另案处理。
3. relay-claw MR 7033（`evolution_rail_conflict` / OA.05000076）为错误
   分类侧配套，独立生效；1.8.8 客户端对应的 runtime 构建（11-10 形态）
   不含 B_03/B_08，需升级至 ≥2026-11-27 dev-stable 构建方可获得完整
   修复链。
