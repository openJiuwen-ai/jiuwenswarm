---
id: B_20261223_2004_rea-mcp-status-downgrade
title: rea.status.get 瞬态探针失败持久降级 MCP 状态且无自愈路径
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules:
  - gateway/channel_manager/web
files:
  - jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py
  - tests/unit_tests/gateway/test_rea_setup_handlers.py
designs: []
design_note: 局部缺陷修复，无独立设计；降级写本身是既有设计（有单测钉死），本修复只收敛读路径副作用并补恢复路径。
---

# rea.status.get 瞬态探针失败持久降级 MCP 状态且无自愈路径

## 现象与影响

基线为 develop 的 6e5eb23a12。REA 已装好（record state=connected、scan ready=True）
后，任意一次 `rea.status.get`（能力页打开/刷新触发，前端有单飞守卫但无节流）中的
探针瞬态失败（120s~370s 探测窗口内 npx 冷启动慢、并发安装资源紧张、AV 实时扫描
拖慢进程拉起等）都会把持久化 state.json 中的 MCP 记录降级为 `registered`。

降级后的闭环：

1. `scan_rea_setup` 的 `_mcp_registration_check` 要求 `state == "connected"`
   才判 ok，降级后 mcp_check.ok=False → scan ready=False；
2. `_rea_status_get` 对 not ready 的 scan 直接短路返回"基础能力未就绪"，
   **跳过探测**，不再有任何机会把状态翻回来；
3. enhanced 列表被 `enhanced_blocked_by_base` 清空，能力页永久显示未就绪；
4. 唯一恢复手段是用户手动重跑 base 安装或重新 configure。

即：一次秒级瞬态失败把一个健康安装永久打成"未就绪"，且故障与真实健康状态
从此无关（MCP 早已恢复也不行）。

## 根因

`_verify_rea_mcp` 是状态查询与安装/配置收尾共用的验证函数，三个失败出口
（双路 inventory 均失败 / tools 为空 / 结果处理异常）无条件调用
`mark_rea_mcp_state("registered", workspace)` 持久化降级。降级写本身有单测
钉死为设计内行为（`test_verify_rea_mcp_downgrades_state_when_probe_fails`），
缺陷面不在"降级"这个动作，而在：

- **读路径写副作用**：状态查询不应改变持久状态；
- **瞬态/确定性失败不区分**：探测超时与真实损坏走同一条降级出口；
- **无自愈路径**：not ready 短路跳过探测，降级态永久冻结。

关联面说明：state.json 读-改-写并发丢更新（检视编号 G-4）已由上游
c11394eed3（fix(rea): stabilize setup capability state handling，2026-11-30）
通过 `_state_lock` + `_update_state` 单锁事务修复，本修复不涉及该面。

## 修复决策

最小 diff，两处收敛，均在 `rea_setup_handlers.py`：

1. `_verify_rea_mcp` 新增仅关键字参数 `persist_downgrade: bool = True`，
   三个失败出口的 `mark_rea_mcp_state("registered")` 调用全部受其门控；
   成功出口的 `mark_rea_mcp_state("connected")` 保持无条件（有真实证据的
   升级写，对已是 connected 的记录为幂等）。默认 True 保证安装/配置收尾
   路径（`_reload_and_verify_rea_mcp`、`_detected_available_component_ids`）
   行为不变，既有降级单测不动。
2. `_rea_status_get` 两处探测调用均传 `persist_downgrade=False`，状态查询
   成为纯读路径（只在探针成功时回写 connected）。同时把"not ready 直接
   短路"改为条件短路：新增 `_should_probe_stale_mcp(scan)`，当 scan 的
   base 检查里**仅** mcp 检查未过时仍执行一次探测——成功则重 scan 翻回
   ready=True，失败则维持原 not ready 应答。已被历史瞬态失败降级的存量
   安装由此获得自愈入口。

检视闭环（CR-001/CR-002/NH-001）后追加两条收敛：

3. **自愈判据收窄到降级签名**（CR-002）：`_mcp_registration_check` 对
   ok=False 统一报 `config_drift`——既覆盖 state 非 connected 的降级，
   也覆盖 state 已 connected 但 transport/版本串/命令与安装器不一致的
   配置漂移；后者探测成功也无法翻 ready，且会造成每次刷新探针 + 落盘
   写循环。故 `_should_probe_stale_mcp` 增读 `rea_mcp_record()` 并要求
   `record.state == "registered"`（历史瞬态降级唯一的落盘签名）才探测，
   配置漂移（record 仍 connected）与 record 缺失均不探测。
4. **60s 冷却窗**（CR-002）：模块级 `_last_stale_probe_at`（事件循环线程
   独占读写）记录上次自愈探测时间，60s 窗口内 not-ready 直接短路返回，
   持续损坏且已降级的安装每分钟最多付出一次探针开销，单次查询不再被
   逐次放大。

行为对比：瞬态失败后，修复前 UI 永久"未就绪"需重装；修复后同一次刷新即
如实报告（ready=True + diagnostics 携带探测错误），下次刷新自愈。真实损坏
（确定性失败）不再降级，但 ready=True + 空能力卡 + diagnostics 错误信息
仍能如实暴露问题，且安装/配置路径的降级语义完整保留。

## 检视闭环

- CR-001（bugfix/INDEX.md 夹带 3 个非本 PR 文档的 12 处登记 + gateway/e2a
  小节）：采纳，索引回退到基线版并只保留本文档的单条登记；生成索引的
  追平登记应由对应文档作者或独立重生成提交完成。
- CR-002（自愈探测无节流 + config_drift 判据过宽）：采纳，落地为上面
  第 3、4 条。
- NH-001（docstring 对 config_drift 的描述与判定面不一致）：采纳，注释
  改为如实描述两类来源并说明以 record state 区分。

第二轮（AIReview，2026-12-24）：

- CR-003（冷却窗 60s 短于单次探测最长耗时 370s，慢探针期间重复查询
  并发拉起多路探针子进程）：采纳，新增模块级 `_stale_probe_in_flight`
  在途标记——探测发起前置 True、finally 清除；在途期间的查询整体跳过
  自愈路径。冷却窗继续承担"探针结束后不密集重试"的职责，在途标记承担
  "探针进行中不并发"的职责，两者互补。
- CR-004（`_should_probe_stale_mcp` 的同步读盘位于冷却判断之前，冷却窗
  内每次 not-ready 查询仍阻塞事件循环）：采纳，判定顺序改为
  在途标记 → 冷却窗 → 判定函数，冷却窗内的查询不再读盘。
- CR-005（以 0.0 作为 `time.monotonic()` 的"从未探测"哨兵，开机不足
  60s 时首次自愈探测被误抑制）：采纳，哨兵改为 None（`float | None`），
  冷却判定显式处理"从未探测"分支。

## 验证

红绿双向，`uv run pytest tests/unit_tests/gateway/test_rea_setup_handlers.py`：

- 新增 `test_status_probe_failure_does_not_downgrade_connected_state`：
  基线红（断言 marks==[]，实际 [("registered", None), {}]，读路径确实
  落盘降级）、修复后绿；
- 新增 `test_status_probes_stale_registered_mcp_and_recovers`：基线红
  （not ready 短路，探测一次都没发生）、修复后绿（探测一次、
  persist_downgrade=False、重 scan 后 ready=True）;
- 新增守卫 `test_status_does_not_probe_when_mcp_record_is_missing`：
  record 缺失（state=missing）不探测，修复前后均绿，钉住门控精度；
- 检视闭环后新增 `test_status_does_not_probe_connected_record_with_
  drifted_config`（基线红：判据收窄前 config_drift 一律探测）与
  `test_status_stale_probe_respects_cooldown`（基线红：无冷却时第二次
  查询也探测），修复后均绿；
- 二轮检视后新增 `test_status_stale_probe_is_not_duplicated_while_in_
  flight`（基线红：时钟推进使冷却窗失效后第二次查询并发探测）、
  `test_status_cooldown_skips_stale_probe_record_read`（基线红：冷却窗
  内仍读盘）、`test_status_stale_probe_fires_on_fresh_boot`（基线红：
  0.0 哨兵在开机 30s 时抑制首次探测），修复后均绿；
- 既有 `test_verify_rea_mcp_downgrades_state_when_probe_fails` /
  `..._returns_no_tools`（默认参数降级语义）、
  `test_base_status_rescans_after_mcp_verification_fails`（ready 路径
  失败后重 scan 与诊断输出）、`test_status_skips_mcp_verification_when_
  base_is_not_ready`（base=[] 不探测）修复后全部通过，无行为回归。

适用范围补注（检视后）：record 缺失与配置漂移（record 仍 connected）
两条路径都不探测；自愈只针对 state=registered 且其余 base 健康的安装。

## 适用范围

仅 `rea.status.get` 读路径；`rea.base.install` / `rea.enhanced.install` /
`rea.component.configure` 收尾的降级语义不变（安装完成后验证失败降级是
合理语义）。不动 `common/rea_setup.py` 状态机。
