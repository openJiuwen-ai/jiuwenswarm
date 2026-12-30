# 日志脱敏热路径有界时延设计方案（log mask regex bounded latency）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-29 |
| 状态 | 已实施（最小方案 I-01/I-02；可选增强 I-03~I-06 未排期） |
| 范围 | `jiuwenswarm/infrastructure/log_masking/`、`jiuwenswarm/common/utils.py`；伴生增强 `jiuwenswarm/server/event_loop_monitor.py` |
| 关联 spec | [S_01_overview-and-boundaries](../specs/S_01_overview-and-boundaries.md)（utils 日志装配职责）、[S_12_observability-and-logging](../specs/S_12_observability-and-logging.md) |
| Refs | 内部问题单 BUG20261228452064（内部产品问题，不对外公开，省略 issue 号） |
| 确认 | 已确认（2026-12-29，最小修改方案） |

## 1. 设计定位与阅读说明

本文解决线上事故 BUG20261228452064 的根因：**日志脱敏正则在病态文本上灾难性耗时，把 AgentServer 事件循环持 GIL 卡死 150 秒以上，触发 C 级 faulthandler 自杀（exit 1），外显为 OA.05000010「智能体连接不稳定」**。前部写根因证据、方案取舍与验收条件；实现与验证结果由开发阶段补进本文后部。伴生的 server 侧可观测性增强（LoopMonitor 停摆签名落盘）在 5.11 节单独设计。

## 2. 背景、目标与范围

### 2.1 背景与问题

**事故链（已核实）**：会话 `20261228111858`（session `officeclaw_1a2baa8d69c_4edbfa7c9a15`）在 2026-12-28 11:19 起处理请求，11:22:50.186 AgentServer（PID 33380）最后一条日志，主线程随即冻结；150s 后（11:25:22.213）进程以 exitCode=1 退出（`RESOURCE_SIDECAR_EXIT`，与 `agentserver_fault.log` 唯一 `Timeout (0:02:30)!` 头吻合 = C 级 faulthandler `dump_traceback_later(exit=True)` 路径）；11:25:42 网关报 WS 断连（E-1228-1125-d4ed，`errorKind=connection`）→ 前端映射 OA.05000010。

**判死依据（与 monitor 自身设计口径逐条吻合）**：`exitCode=1` + `agentserver_fault.log` 唯一 `Timeout (0:02:30)!` 头 + 无 `loop_stall.jsonl` + 无 `===== loop watchdog =====` 头。这正是 `event_loop_monitor.py` L87-96 注释写明的「主线程在持 GIL 的 C 调用中卡死」形态——Python 采样 watchdog（`_watchdog_check` 每 0.5s tick、判死先于日志）依赖 GIL，被钉死时无法触发，由 faulthandler C 级定时器（`dump_traceback_later(exit=True)`，不依赖 GIL）兜底 `_exit(1)`。时间数学：死亡 11:25:22.213 = 最后一次心跳 re-arm 11:22:52.213 + 150s（120s 阈值 + 30s C 级余量），毫秒吻合（心跳间隔 1s）。反向铁证：采样线程只要在 11:24:52-11:25:22 窗口内拿到**任意一次** GIL，就会走 `loop_stall.jsonl` + `_exit(70)` 的 Python 路径——两者都没发生 ⇒ 末段 GIL 被主线程**连续**钉死 ≥30s（结合 OTEL 记录停更推算 ≥98s）。

**两阶段冻结模型（修正版，兼容 OTEL 线程窗口期活动）**：主线程冻结起点 11:22:52.213 之后，OTEL LLM 流工作线程仍在 11:22:55→11:23:44 创建了 42 条探针记录（`office-33380.log`）——证明该窗口 GIL **有间隙**：主线程当时在「多条消息 × 多规则 × 双层」的 sub **序列**里（单次数秒，调用间字节码边界让出 GIL）；~11:23:44 之后（最后一条 OTEL 记录）进入**单次**超大 sub——email 规则对点分长跑是唯一平方级规则，256K 外推 ~234s 单次调用，C 定时器在其进行到 ~98s 时击杀。同窗口全线程冻结解释了全部静默：full.log 最后一条 11:22:50.186（之后 loop 停转，所有 jiuwenswarm 管线的生产者都是 loop 绑定或事件驱动）、采样线程冻在 sleep 行、两个 glob 线程冻在纯 Python 递归帧。

**主线程卡点（直接证据）**：终冻前 18s，LoopMonitor 三次栈签名采样中两次命中日志脱敏链：
`engine.py:525/527:sanitize ← utils.py:2898:_sanitize_log_text ← utils.py:2989:_sanitizing_record_factory ← makeRecord ← _log`（`full.log` 2371-2374 行；调用方为 42 帧深的 `logger.warning`，即 agent 请求处理栈）。停摆升级曲线 11:17:45→11:22:34 共六次（2.4s→8.7s），与消息尺寸逐步增长（16K 点分 0.23s → 32K 3.7s → 终冻 ~256K）一致；11:22:36.484 的恢复后全栈样本（`windows_events select/_poll`）证明期间 loop 是「反复短停摆」而非连续冻结。

**正则耗时实测（本机复刻 `engine.py` 内置五规则，尺寸递进实测）**：

| 规则 | 病态形态 | 实测（当前 pattern） | 规模律 | 256K 外推 |
|---|---|---|---|---|
| `builtin_email` | A：`a.a.a.a…` 点分长跑无 `@`（base64、版本串、长路径列表均为此形态） | 2K=15ms → 8K=231ms → 32K=**3657ms**（尺寸×4 耗时×16） | **O(n²)** | **~234s** |
| `builtin_email` | B：点分长跑 + 尾部裸 `@` + 非有效域名（如 `@mention`） | 16K=1015ms → 32K=**3854ms** | **O(n²)** | ~240s |
| `builtin_email` | D：`a@` + 点分长跑（@ 后紧跟无分隔点串，如紧凑 JSON 里 `user@` 毗邻路径） | 32K=**3755ms** | **O(n²)** | ~240s |
| `builtin_kv_sensitive` | `aaaa…user_id=`（无分隔长跑+敏感键；`user_id=` 是每条日志 identity 前缀的组成） | 2K=70ms → 8K=296ms → 32K=1230ms（尺寸×4 耗时×4） | O(128n) 线性·大常数 | ~10s |
| data_uri / cn_mobile / cn_id | 同类形态 | 全部 ≤8ms@32K | 线性小常数 | 可忽略 |

email 三形态（A/B/D）平方律的统一机理：**点分长跑里每隔一个字符就是 `\b` 字边界**（`a` 是词字符、`.` 不是）→ 每个 `a` 都是合法匹配起点；local-part 字符类含 `.`，无界 `+` 从每个起点贪婪扫满剩余全文后回溯失败——n/2 个起点 × 每起点 O(n) 扫描。B/D 形态含 `@`，**字面量预检 `'@' not in text` 盖不住它们**（实测 B 形态 32K=3854ms）。对照：点分长跑 + 有效邮箱（形态 C）在现行正则下**不是平方**——匹配一次成功即返回（256K 实测 1.3ms），但代价是整条点分前缀被当作 local-part 贪婪吞掉，**整条 256K 消息替换成 6 字符 `******`、日志内容全损**（实测 out_len=6）；量词上界修复后 ~130ms 线性，且只掩邮箱及其 ≤64 字符 local 邻域、前缀保留——内容保真度反而提升。纯字母跑 + `@` 线性（内部无 `\b` 起点）。**一条 256K（`_MAX_SANITIZE_TEXT_LEN` 上限内）A/B/D 任一形态的消息，单次 sub 即 ~240s，超过 150s faulthandler 阈值——单条消息即可复现整起事故**。叠加第二层放大：

**双层脱敏（放大器）**：`install_source_record_masking`（LogRecord factory 层）与 `SensitiveDataFilter`（QueueHandler 层）对同一消息各跑一遍全部规则（factory 不设 filter 的 `_LOG_MASKING_DONE_ATTR` 标记，`test_double_masking_is_idempotent` 证明幂等但不免费），且两层均在**调用线程**（事件循环线程）同步执行——`setup_logger` 注释明说 QueueListener 只卸载 I/O，source-record masking 留在 caller thread。

**同窗口次要现场（受害 + 同源，非死因）**：两个 `search_files` 工具调用（11:22:10 启动）在 OfficeAce 整个安装目录做 `**/docx-craft/**/SKILL.md` 递归 glob，至进程死亡无 end——fault dump 中两个线程冻在 `glob.py:478/485/502` 纯 Python 递归帧（← `fs_operation.py:1110 _search_files_internal_sync` ← concurrent.futures worker）：glob 无法造成本案判死签名（`os.scandir` 释放 GIL，且在 executor 线程跑，主线程 await 它时心跳照跳），终段反而是被 GIL 冻结的受害线程之一；「无 end」另有独立缺陷成分——root 为整个安装目录（含 `tools\python\site-packages`，数万目录）且模式为 `**` 递归；openjiuwen 源码已核实（`core/sys_operation/local/fs_operation.py`，行号按 jiuwenclaw 环境安装版本，现场版本或有小偏移）：`search_files` 经 `asyncio.to_thread`（`:1057`）在 executor 工作线程执行，`:1097` 为 `list(base.rglob(pattern))`——无预算、不可取消、`list()` 全量物化；`:1098-1101` 对每个 exclude pattern 再做一次全量 rglob（N+1）；`:1075-1081` end 日志携带全量结果 dump 在事件循环线程 emit 过脱敏。本案两个 search_files 未传 exclude、至死无 end（rglob 未完成），后两点未参与本次死亡，但均属实，全部转外部反馈。它同时是**毒物供给链主力**：同一次技能发现行为先引发 11:21:32-11:22:01 的 **716 次工具操作风暴**（242 对 `list_files`/`list_directories` 目录树爬取 + 128 `write_file` + 102 `read_file`），每次操作的 end 日志同样携带全量结果 dump（`:939-945` 同款模式）在事件循环线程过脱敏——目录树爬取产出的路径列表（点分长串）正是 email 正则的病态输入。OTEL `_on_llm_stream_output` WARNING 洪流（3724 条，openjiuwen 侧）同样转外部反馈。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 256K A/B/D 任一病态形态消息过 sanitize | email 规则单次 sub ~240s，事件循环冻结 → C 级 watchdog 自杀 | email 规则线性 ~150ms；全五规则总耗时 <300ms（D-01 量词上界） |
| 256K 无分隔长跑 + 敏感键消息 | kv 规则 ~10s × 双层 = ~20s 停摆 | 最小方案下仍 ~10s（线性、罕见形态、单次远低于判死线）；启用 D-02 预算则截断在 500ms 并计数告警（可选） |
| 同一条消息先过 factory 再过 filter（可选增强 D-03，未随最小方案排期） | 两层各跑一遍全部正则 | factory 已脱敏的 message/exc_text 分支在 filter 中跳过（identity 分支不受影响） |
| 事件循环真卡死（任何原因）且 C 级 faulthandler 判死（可选伴生增强，未排期） | `agentserver_fault.log` 被采集侧截断丢主线程栈，事后无法定位 | 停摆告警时主线程栈签名已落盘 `loop_stack_tail.jsonl`（伴生增强） |

### 2.3 本次范围与非目标

- 本次包含（最小修改承诺）：`engine.py` `builtin_email` pattern 量词上界一行 + 复现事故形态的回归测试（先红后绿）。
- 可选增强（按需追加，各自独立、不阻塞最小方案）：D-01b 预检快路径；D-02 sanitize 单条时间预算；D-03 factory/filter 双层去重；LoopMonitor 停摆签名落盘（server 侧）。
- 本次不包含：openjiuwen 侧 `search_files` 扫描范围/时限（外部依赖，转反馈）；OTEL 探针洪流降采样（外部依赖，转反馈）；kv 规则的 O(128n) 窗口局部化重写（线性、单次 ~10s、远低于判死线，登记遗留）；`_MAX_SANITIZE_TEXT_LEN` 尺寸下调（安全权衡拒绝，见 R-03）。

## 3. 设计约束、假设与待决问题

- 已确认约束与依赖：
  - `pyproject.toml` `requires-python = ">=3.11,<3.14"`——正则层面 3.11+ 语法可用，但实测证明占有量词/原子组**不能**消除 email 点分形态的 O(n²)（见 R-01），故不依赖该特性。
  - 观测 fail-open 铁律（common AGENTS 铁律 6 / [[S_12]] N1）：脱敏与预算的任何失败只计数告警，不得弄坏日志路径与请求路径。
  - filter 挂在 QueueHandler（调用线程）读 contextvars 身份的装配约束（`setup_logger` 注释）——本方案不移动 filter 装配位置。
  - 企业版 GDB/WS 热更规则（`reload_from_rows`）与内置规则共用 sanitize 执行路径。
- 关键假设：事故消息的确切内容不可恢复（fault dump 截断丢主线程栈），「点分/类 base64 形态大消息」由实测平方律 + LoopMonitor 栈签名交叉印证，属**机制性根因**而非逐字节复现——预检修复对整个形态类生效，不依赖复原单条消息。
- 待决问题：本次最小方案（D-01 一行正则）不新增配置与安全权衡，无待决项。可选增强 D-02 立项时需确认：时间预算默认值（500ms）与 env 开关名（`JIUWENSWARM_LOG_SANITIZE_BUDGET_MS`）；预算超限跳过与「脱敏漏检」的安全权衡需安全侧确认（见 D-02）。

## 4. 总体方案与设计取舍

### 4.1 方案概览

最小根治（本次承诺范围）：**量词上界一行正则**——把 email 规则从平方律钉死为线性（256K：~240s → ~150ms），单次 sub 永远无法超过 150s C 级阈值，死亡链在源头断开。可选增强（按需追加，不阻塞最小方案）：**预检快路径**（D-01b，省 150ms 线性成本）、**预算兜底**（D-02，防未来未知/自定义病态规则）、**单层执行**（D-03，消 ×2 放大）。伴生增强 LoopMonitor 停摆签名落盘，保证下一次 C 级判死有主线程现场。

```mermaid
flowchart LR
    subgraph 调用线程[事件循环线程 caller thread]
        A[logger.info 大消息] --> B[LogRecord factory<br/>同步脱敏 msg/exc_text]
        B --> C[QueueHandler filter<br/>identity + message 双层]
        C --> Q[SimpleQueue]
    end
    subgraph 引擎[LogMaskingEngine.sanitize]
        B --> S1[email 规则 sub<br/>量词有界 1,64 / 1,255 —— 本次修复]
        S1 --> S2[其余四规则 sub<br/>量词本就有界，不动]
    end
    Q --> L[QueueListener 线程<br/>I/O 落盘]
    S1 -. 待排期增强 .-> P[预检快路径 /<br/>时间预算 / 双层去重]
```

### 4.2 关键决策

#### D-01 email 规则量词加上界（最小根治：一行正则）

- 选择与依据：`_BUILTIN_RULES` 的 `builtin_email` pattern 从
  `\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,}\b`
  改为
  `\b[a-zA-Z0-9._%+-]{1,64}@[a-zA-Z0-9.-]{1,255}\.[A-Za-z]{2,}\b`
  （local-part 上界 64、domain 上界 255，均为 RFC 5321/1035 合法上限）。机理：平方律的引擎是**无界量词 + 点分长跑的字边界密集起点**——量词加上界后每次匹配尝试的扫描与回溯深度都有界（≤64/≤255），整条 sub 从 O(n²) 变为 O(128n) 线性，**对 A（无 @）/ B（含裸 @）/ D（@后点域）三个已实测平方形态全部生效**。实测：三形态 32K 从 ~3.8s → ~19ms（×200）；256K 从外推 ~240s → **~150ms**；正常邮箱语义回归全绿（`alice.smith@ex-ample.co.uk` / `bob@test.cn` / `carol+tag@sub.domain.org` / 中文混排全命中）。这是**一行修改**，且是唯一能同时覆盖 B/D 形态的最小方案。
- 代价与成立条件：行为损失仅一条——local >64 字符或 domain >255 字符的「非 RFC 邮箱形」字符串不再被掩码（此类串 SMTP 本就不可投递，通常为 hash/ID 而非邮箱 PII；登记为已知限制 9.2）。kv 规则的 `[\w.-]{0,128}` 量词已有界，无需同改。
- 实现体现：`engine.py` L163（`_BUILTIN_RULES` 的 `builtin_email` pattern）一行；验证 F04-V-01/V-02/V-03/V-03b/V-06。
- 相关候选：R-01（占有量词，实测拒绝）、D-01b（预检，降级为可选性能优化，见下）。
- 确认依据：待评审（最小修改方案，2026-12-29 实测定稿）。

#### D-01b 内置规则字面量预检（可选性能优化，非必须）

- 选择与依据：`CompiledMaskingRule` 增加预检谓词，sanitize 循环 sub 前先做字面量存在性检查（email：`'@' not in text` 跳过）。实测 256K 预检 0.022ms，可省掉 D-01 修复后剩余的 ~150ms 线性成本；`builtin_kv_sensitive` 已有同模式先例（L519-523）。**定位降级理由**：预检只覆盖 A 形态（无 `@`），B/D 形态含 `@` 实测仍平方——预检单独不构成安全修复，量词上界已把三形态全部根治后，预检只是快路径优化。

#### D-02 sanitize 单条时间预算（兜底未根治规则）

- 选择与依据：engine `sanitize()` 增加累计计时，超过预算（默认 500ms，env `JIUWENSWARM_LOG_SANITIZE_BUDGET_MS`，0 = 关闭）跳过剩余规则，计数器记录，首次 stderr 告警（与 `_sanitize_engine_fallback_failures` 同款模式，避免递归打日志）。依据：kv 规则 O(128n) 未根治（窗口局部化留作遗留），256K 最坏 ~10s，预算把它截断在 500ms；预检已保证正常路径远低于预算，预算只在病态形态触发。
- 代价与成立条件：**接受「预算截断的那条消息可能部分规则未脱敏」**——观测 fail-open 铁律下，一条消息的掩码缺失是可计数可告警的损失，进程卡死 150s+ 是事故。成立条件：计数器与告警让漏检可观测、可回捞。预算检查本身 O(1)（每规则一次 perf_counter）。
- 实现体现：5.2 的 `sanitize` 变更；验证 F04-V-02。
- 相关候选：R-03。
- 确认依据：未排期（可选增强）；立项时评审安全权衡（见 3 待决问题）。

#### D-03 factory 层脱敏结果对 filter 可见（消除双重正则）

- 选择与依据：`_sanitizing_record_factory` 完成脱敏后在 record 上设置新标记 `_jiuwenswarm_source_masked = True`；`SensitiveDataFilter.filter` 的 message 分支与 traceback 分支检查该标记跳过（正则重跑），identity 分支（企业版 identity/`user_id` 等字段脱敏）**不受影响照跑**——factory 不做 identity 脱敏，职责边界不变。依据：双层正则是本案 234s 主凶的 ×2 放大器；identity 分支必须保留（filter 在 QueueHandler 上读 contextvars 的装配约束不动）。
- 代价与成立条件：标记名与 `_LOG_MASKING_DONE_ATTR` 并存且语义不同（前者=「message/exc 已在源头脱敏」，后者=「本 filter 已完整处理含 identity」），命名与注释须防混淆；第三方 logger 不经 factory（未安装或后装的 factory？factory 是 `logging.setLogRecordFactory` 全局的，所有 record 都过）——实际所有 logger 的 record 都过 factory，故 filter 的 message 分支对 jiuwenswarm 根 logger 的所有 record 都可安全跳过。成立条件：factory 安装先于 filter 生效（`setup_logger` 现序已保证：`install_source_record_masking()` 在 L3574 装配序内）。
- 实现体现：5.2.2；验证 F04-V-04（保留 `test_double_masking_is_idempotent` 语义并新增 filter 跳过断言）。
- 相关候选：R-02。
- 确认依据：未排期（可选增强）；立项时评审。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 占有量词 / 原子组重写正则（`[a-zA-Z0-9._%+-]*+@`、`(?>...)`） | 3.11+ 原生语法，消灭组内回溯 | **实测证伪**：点分长跑整串在字符类内，占有化消灭回溯但不消灭「每个起点贪婪扫满剩余文本」，O(n²) 保留（fix_probe 探针 300s 超时即此形态）；且引入 3.11 语法下限依赖 | Python 切换 RE2/rust-regex 引擎时 |
| R-02 / D-03 SensitiveDataFilter 挪到 QueueListener 侧 | 一劳永逸把正则移出事件循环线程 | filter 需在调用线程读 contextvars 身份（`setup_logger` 注释明示）；拆 identity 与脱敏两个 filter 的结构性改动风险大于收益，且 D-01/D-02 后单条正则 <100ms，挪线程收益不再必要 | 出现「脱敏必须高频重正则」的新需求时 |
| R-03 / D-02 下调 `_MAX_SANITIZE_TEXT_LEN`（256K → 16K） | 零正则改动，直接掐掉大消息 | 安全语义受损：截断点之后的内容不脱敏，`password=xxx` 在消息尾部会明文落盘——脱敏是安全功能，截断=漏检，与预算兜底的「可计数漏检」相比更隐蔽 | 若产品侧决定日志预览另有截断层且脱敏不再承担全量兜底 |
| R-04 / D-01 kv 规则窗口局部化（finditer KW 定位 + ±300 字符局部匹配） | 根治 kv O(128n) 至 O(300×k) | 替换回填的 span 语义等价性论证与实现成本高；预检+预算已把 kv 压到 500ms 内 | kv 规则预算截断告警在实际运维中频繁出现时 |

## 5. 详细设计

> **范围裁定**：本章按完整方案（D-01 + 可选增强 D-01b/D-02/D-03/伴生）撰写，供后续增强立项时直接取用；**本次仅实施 D-01（一行正则）+ 回归测试**（承诺范围见 2.3 / 6.1 / 8），未排期条目落地前须按 §10 补评审记录。

### 5.1 模块责任与关键不变量

- `infrastructure/log_masking/engine.py`：（最小方案）`builtin_email` pattern 量词上界的唯一改动处；（可选增强）预检谓词、时间预算、计数器与告警的实现处。规则编译/热更路径（`compile_masking_rows` / `reload_from_rows`）不受影响（自定义规则无预检）。
- `common/utils.py`：factory 层标记（D-03）；`_sanitize_log_text` 签名与语义不变。
- `infrastructure/log_masking/filter.py`：message/exc_text 分支的跳过检查；identity 分支不变。
- 不变量：
  - **N1 预检保守性**：预检跳过当且仅当「预检字面量缺失 ⇒ 对应正则必然不命中」；新增预检必须附该证明（注释形式）。
  - **N2 预算 fail-open**：预算检查、超限跳过、计数与告警的任何异常不得抛出 sanitize 之外（沿用现行 try/except 结构）。
  - **N3 脱敏语义边界（最小方案下的新基线）**：对 local ≤64、domain ≤255 的正常邮箱及不含超长 email 形串的消息，掩码结果与现行实现**逐字节一致**（回归断言）；两类有意行为差异：① local>64 / domain>255 的 email 形串不再**整体**掩码——纯字母数字超长段（段内无 `\b` 起点）整串透传；含 ./- 超长段从最近可用词边界起做**后缀部分掩码**（前缀明文保留、@domain 后缀仍掩；与 ② 同一段内 `\b` 起点机制的两面）（D-01 已知代价，见 9.2）；② C 形态（点分长跑+有效邮箱）现行「整条消息替换为 `******`」的过度掩码消失，改为仅掩邮箱及其 ≤64 邻域（内容保真提升，输出与现行不同——回归测试按新基线钉）。
  - **N4 identity 脱敏不受 D-03 影响**：企业版 identity/user_id/domain_id/app_id 字段脱敏路径行为不变。

### 5.2 关键类与函数设计

#### 5.2.1 关键类定义与说明

##### `CompiledMaskingRule`（engine.py，修改）

| 关键属性 | 类型与初始值 | 含义与约束 | 更新主体与时机 |
| --- | --- | --- | --- |
| `precheck_literals` | `tuple[str, ...] | None`，默认 `None` | 预检字面量组；语义：**组内任一字面量在文本中缺失 ⇒ 规则跳过**（None = 无预检，恒执行）。N1 保守性由内置规则各字面量的「必然包含」证明背书 | 规则构造时静态给定；热更自定义规则恒 None |

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `matches_precheck(text: str) -> bool`（新增，实例方法） | sanitize 循环 sub 前调用 | 返回 False ⇒ 跳过该规则；`precheck_literals is None` 恒 True | 无异常（纯 str `in` 检查） |

内置规则的 `precheck_literals` 取值：

| 规则 | precheck_literals | 必然包含证明（N1） |
| --- | --- | --- |
| `builtin_data_image` | `("data:image/",)` | 正则以字面量 `data:image/` 起头，大小写敏感一致 |
| `builtin_email` | `("@",)` | 正则命中必含字面 `@` |
| `builtin_cn_mobile` | `("\x00",)` 不适用——用数字探测 | 见下：cn_mobile/cn_id 用 `has_digit` 预检（正则命中必含数字） |

cn_mobile / cn_id 的「必含数字」无法用 `tuple[str, ...]` literals 表达，`precheck` 谓词设计为 `Callable[[str], bool]` 更通用：

```python
@dataclass(frozen=True)
class CompiledMaskingRule:
    ...
    precheck: Callable[[str], bool] | None = None  # None = 恒执行；False = 跳过
```

`builtin_email`/`builtin_data_image`/`builtin_kv_sensitive` 用 `lambda t: "@" in t` 等 closure；`cn_mobile`/`cn_id` 用预编译 `_HAS_DIGIT = re.compile(r"\d").search`。kv 规则的现行 `_SENSITIVE_KW_LITERALS` 检查（L519-523）**迁入**其 `precheck`，删除 sanitize 循环里的特判分支（行为等价）。

##### `LogMaskingEngine.sanitize`（engine.py，修改）

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `sanitize(self, text: str) -> str`（签名不变） | 每条日志文本的脱敏入口（factory 层与 filter 层共用） | 返回脱敏后文本；预算内逐规则 sub，超预算跳过剩余规则 | 超预算：`_sanitize_budget_exceeded` 计数器 +1，首次 stderr 告警（一次，防刷屏）；任何内部异常沿用现行 fail-open 返回原文本 |

```python
# sanitize 循环目标形态（伪代码，标注：目标设计）
budget_s = _resolve_sanitize_budget_s()          # env，默认 0.5，0 = 关闭
t0 = time.perf_counter()
masked = text
for rule in self._rules:
    if rule.precheck is not None and not rule.precheck(masked):
        continue
    masked = <现行 sub 逻辑>                     # with_fingerprint 分支保留
    if budget_s and time.perf_counter() - t0 > budget_s:
        _note_budget_exceeded()                  # 计数器 + 首次 stderr
        break
return masked
```

模块级新增：`_sanitize_budget_exceeded: int`（计数器）、`_resolve_sanitize_budget_s()`（env 解析，非法值回退默认并 stderr 一次）。

#### 5.2.2 关键函数定义与说明

| 函数 / 所属模块 | 完整签名与变更类型 | 职责与调用方 | 输入输出及行为约束 |
| --- | --- | --- | --- |
| `_sanitizing_record_factory`（`common/utils.py`，修改） | `def _sanitizing_record_factory(*args, **kwargs) -> logging.LogRecord` | LogRecord 创建层源头脱敏（现行） | 成功脱敏 msg/exc_text 后**新增** `record._jiuwenswarm_source_masked = True`；异常分支（现行 except）不设标记——filter 层照跑兜底 |
| `SensitiveDataFilter.filter`（`infrastructure/log_masking/filter.py`，修改） | `def filter(self, record) -> bool`（签名不变） | QueueHandler 层脱敏（现行） | message 分支：`getattr(record, "_jiuwenswarm_source_masked", False)` 为 True 时跳过（不重跑正则）；traceback 分支同；identity 分支**不检查该标记**照跑。`_LOG_MASKING_DONE_ATTR` 语义不变（filter 完整处理后的防重入） |

### 5.3 接口定义与消息契约

无新增公开 API。`jiuwenswarm.infrastructure.log_masking.__init__` 的导出面不变；`_jiuwenswarm_source_masked` 为 record 内部属性（下划线前缀，非契约字段）。env 新增 `JIUWENSWARM_LOG_SANITIZE_BUDGET_MS`（int，默认 500，0 = 关闭）——归 [[S_08]] 双轨环境变量体系的 A 轨（进程级开关）。

### 5.4 配置与能力控制

| 配置 | 默认 | 校验与回退 | 生效时机 |
| --- | --- | --- | --- |
| `JIUWENSWARM_LOG_SANITIZE_BUDGET_MS` | 500 | 非法值（非数字/负数）→ 默认 + stderr 一次 | 进程内下次 sanitize 调用即生效（每调用解析，O(1) env 读 + 结果缓存） |

`settings.log_masking_enabled` 总开关语义不变（False 时 sanitize 原样返回，预检/预算均不执行）。

### 5.7 正常执行流程

1. 事件循环线程 `logger.info(...)` → LogRecord factory 脱敏 msg/exc_text，打 `_jiuwenswarm_source_masked` 标记。
2. QueueHandler 上 `SensitiveDataFilter`：identity 分支（企业版）照跑；message/exc 分支见标记跳过。
3. record 入 SimpleQueue，QueueListener 线程完成 I/O 落盘。

sanitize 内部：截断至 256K（现行）→ 逐规则（precheck → sub → 预算检查）→ 返回。

### 5.8 异常、中断与重试处理

- 预检谓词抛异常（理论不可能，纯 str 操作）：外层 try/except 捕获 → 视为「执行规则」（保守方向，不跳过）。
- 预算超限：跳过剩余规则 + 计数 + 首次 stderr；**不中断日志输出**（返回已掩码部分文本）。
- factory 脱敏异常（现行）：不设标记 + 计数 + 首次 stderr → filter 层照跑（双层兜底语义保留）。

### 5.11 按需专项设计

#### 伴生增强：LoopMonitor 停摆签名落盘（server/event_loop_monitor.py）

**问题**：C 级 faulthandler 判死（exit 1）时 `agentserver_fault.log` 的全线程栈被日志采集侧截断（本案 709 行止于 `...`，主线程栈恰缺失）——判死证据在，但主线程卡点丢失。LoopMonitor 已在告警路径（600 行栈签名 / 620 行补采全栈）打印主线程栈，但只进 logging（full.log），案发后依赖采集完整才能回溯。

**设计**：停摆告警路径（`_STALL_THRESHOLD_S` 触发的 warning 分支）在打印日志的**同一时刻**，直接以 `open(..., "a") + write + flush`（不经 logging，不 fsync——停摆告警本身在采样线程，IO 卡顿风险需最小化）把最近停摆窗口的栈签名写入 `<logs_dir>/loop_stack_tail.jsonl`（一行一条 JSON：`{ts, gap_s, top_frames}`，环形保留最近 32 条，超出截头）。文件句柄每次开关或常驻复用现有 `_watchdog_fault_fh` 模式（实现时二选一，倾向常驻避免停摆期 open 开销）。写失败吞异常（fail-open，观测增强不得影响监控线程自身）。

**收益**：下一次任何形态的 loop 冻结（含 C 级判死）都有判死前最后窗口的主线程栈落盘，不再依赖被截断的 fault dump。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| I-01 | `infrastructure/log_masking/engine.py` `_BUILTIN_RULES` 的 `builtin_email` pattern（L163 一行） | local-part 量词 `+` → `{1,64}`、domain 量词 `+` → `{1,255}`（RFC 5321/1035 上限）；其余四规则、编译/热更/执行路径零改动 | 回归探针数据（本文 2.1 实测表） |
| I-02 | 测试：单测追加进现存 `tests/unit_tests/gateway/test_log_masking.py`；V-06 集成用例落点开发阶段定（复用现有 AgentServer 集成测试设施） | 先红后绿：① A/B/D 病态形态计时 + 零掩码断言（V-01，32K 先红 3.7s → 19ms，256K 修复后跑）；② 32K 长跑+敏感键掩码与线性计时（V-02）；③ 正常文本逐字节回归（V-03）；④ C 形态 / local>64 新基线钉（V-03b）；⑤ 事件循环线程注入 256K 点分消息（V-06） | 依赖 I-01 |

实施顺序：I-01 → I-02。I-01 一行合入即消除主凶（email 平方律）；I-02 钉住行为基线并留防回退探针。

**可选增强实施项（未排期，立项后取用；设计见 5.2 / 5.11，验证见 8 未排期条目）**：

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| I-03（D-01b 预检） | `engine.py` `CompiledMaskingRule` + `_BUILTIN_RULES` + `sanitize` | precheck 谓词字段与五内置规则预检；kv 现行特判（L519-523）迁入 precheck | 立项评审 |
| I-04（D-02 预算） | `engine.py` `sanitize` + 模块级计数器 / env 解析 | 预算计时、超限跳过、计数与首次 stderr 告警 | 立项评审（安全权衡，见 3） |
| I-05（D-03 去重） | `common/utils.py` factory + `infrastructure/log_masking/filter.py` filter | factory 设 `_jiuwenswarm_source_masked`；filter message/exc 分支按标记跳过（identity 分支不动） | 两文件同批落地；`tests/unit_tests/test_utils.py` 补标记跳过 + 幂等回归 |
| I-06（伴生落盘） | `server/event_loop_monitor.py` 停摆告警分支 | `loop_stack_tail.jsonl` 落盘（环形 32 条） | 独立；`tests/unit_tests/server/test_event_loop_monitor_watchdog.py` 补签名落盘用例；server 侧归档联动见 6.2 |

可选增强相互独立、可单独落地（I-05 内部两文件须同批）。

### 6.2 文档同步

- spec：最小方案落地时 [[S_12]] 增补一句不变量「内置脱敏正则的量词必须有界（email local ≤64 / domain ≤255，RFC 5321/1035 上限）」；可选增强落地时另补 [[S_01]] utils 职责表「源头脱敏」行的预算/预检语义，与 [[S_12]] N11（单次 sanitize 正常路径 <100ms、病态路径受预算约束，超限可观测）。
- bugfix 归档：common 侧 `B_19_<slug>`（正则量词根因 + 修复决策，随最小方案 I-01/I-02 合并为一个 `fix(common)` 提交）；可选增强与 server 侧 `B_27_<slug>`（LoopMonitor 签名落盘 + 本案判死口径复用）各自立项落地时另行归档。均省略 issue footer，Refs 写内部问题单号。
- 外部反馈（登记不实施）：openjiuwen `search_files` 全目录 glob 的范围/时限收敛；OTEL `_on_llm_stream_output` WARNING 洪流降采样。

## 7. 兼容与迁移

- 影响对象：所有进程（Gateway/AgentServer）的日志脱敏行为；企业版热更规则路径。
- 处理策略：本次最小方案仅改 email pattern 一行——local ≤64、domain ≤255 的正常邮箱掩码行为不变（N3 逐字节回归钉），不新增配置与开关。可选增强落地后的策略：预检仅内置规则（自定义规则无预检恒执行，行为不变）；预算默认开启，env 可关（0）；标记机制对未装 factory 的场景（测试直调 filter）退化为现行行为（标记缺失 → filter 照跑）。
- 回退边界：D-01 为 pattern 一行，revert 即回现行正则（无配置开关、无状态、无数据迁移）；可选增强落地后另增 env `JIUWENSWARM_LOG_SANITIZE_BUDGET_MS=0` 关预算，预检与标记随代码回退即消失。

## 8. 验证设计与通过条件

**本次必测（最小方案验收，I-02 交付物）**：

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| F04-V-01 | A 形态 `('a.' * 16384)`（32K，先红）与 `('a.' * 131072)`（256K，修复后跑）；B/D 形态 32K 各一条 | 单测（计时断言，进程级 perf_counter） | 32K 三形态总耗时 <500ms（现行 A 形态 3.7s，先红）；256K A 形态 <300ms（email 量词有界后线性 ~150ms + 其余规则，现行 ~240s 不进 CI）；三形态**零掩码、输出与输入逐字节一致**——A 无 `@`、B 的 domain 无点、D 尾段无连续字母，均非有效邮箱；本用例常驻 CI 作**防回退探针**（量词上界被误删即超时变红） | 单测 |
| F04-V-02 | `('a' * 32760) + "user_id=secret123"`（32K 无分隔长跑+敏感键）过 `sanitize` | 单测 | 敏感值 `secret123` 按现行 kv 语义掩码（替换为 `******`、前缀原样保留）——email 修复不外溢影响 kv 的回归钉；总耗时 <2s（kv O(128n) 线性，32K 实测 1230ms）；256K 同形态 ~10s 登记已知限制（9.2），不进 CI 计时断言 | 单测 |
| F04-V-03 | 正常文本（含邮箱/手机号/身份证/api_key 各一，邮箱 local ≤64、domain ≤255）过 `sanitize` | 单测 | 掩码结果与修改前基线**逐字节一致**（N3 回归钉） | 单测 |
| F04-V-03b | 新基线钉：C 形态（点分长跑 + 有效邮箱）与 local>64 / domain>255 超长 email 形串（纯字母数字与含 ./- 两分支）过 `sanitize` | 单测 | C 形态：仅掩邮箱及其 ≤64 邻域、点分前缀保留（输出长度 ≈ 输入；对照现行「整条消息 → `******`」的过度掩码消失）；超限形态：纯字母数字段整串透传；含 ./- 段前缀明文 + 后缀（@domain）掩码（`"a"*100+".b@x.com"` → `"a"*100+"******"`）；domain 超 255 且内部点在 {1,255} 可达时尾部 `******.com` 残留（有意行为差异，9.2） | 单测 |
| F04-V-06 | 端到端复现：注入 256K 点分消息于事件循环线程的 logger 调用 | 集成（AgentServer 测试进程） | 心跳不停摆（LoopMonitor 无新增停摆告警）；消息正常落盘（脱敏后） | 集成 |

**未排期验证（可选增强立项时启用）**：

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| F04-V-02b | `('a' * 262136) + "user_id="`（256K 长跑+敏感键）过 `sanitize`，预算 500ms | 单测 | 总耗时 <600ms（预算内截断）；`_sanitize_budget_exceeded == 1`；首条截断时 stderr 告警一次 | 单测 |
| F04-V-04 | record 经 factory → filter 全链；`test_double_masking_is_idempotent` 既有用例 | 单测 | filter 的 message 分支对已标记 record 跳过（以「filter 层 sanitize 调用计数」断言）；identity 分支仍调用（企业版桩）；企业版 identity 脱敏结果不变（N4） | 单测 |
| F04-V-05 | 停摆告警触发（loop 卡 2s+ 模拟） | event_loop_monitor 单测 | `loop_stack_tail.jsonl` 新增一行含 ts/gap_s/top_frames；环形 32 条截头；写失败不影响告警主流程 | 单测（复用 watchdog 测试的时间注入模式） |

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| 未来维护者改 `builtin_email` pattern 时误删量词上界（回退平方律，事故复发） | 病态文本再次钉死事件循环 | V-01 计时断言常驻 CI（超时即红）；量词上界与 RFC 上限的绑定关系写入 2.1 / D-01 依据 | V-01 防回退探针 |
| 行为差异被误报为脱敏漏检（local>64 / domain>255 不再整体掩码——纯字母段透传、含 ./- 段前缀明文+后缀掩码；C 形态掩码范围缩小） | 安全侧 / 运维误判为回归 | 已知限制 9.2 登记 + 新基线测试钉——差异是有意的：超 RFC 上限的串本非可投递邮箱（含 ./- 段的 @domain 后缀仍被掩，方向保守无回退）；C 形态现行输出是过度掩码（整条消息只剩 `******`） | V-03 / V-03b 新基线断言（含 ./- 超长形态探针） |
| （未排期，随 D-02 落地时评估）kv 预算截断漏 KV 掩码（敏感键在 256K 长跑尾部，500ms 后才轮到 kv 规则） | 单条消息 `password=` 类明文落盘 | 计数器 + stderr 首报可回捞该条日志人工复核；预检让 email 先跳过、kv 排序在 email 之后（priority 50 > 20）不受 email 拖累 | F04-V-02b 断言截断告警路径；运维侧巡检计数器 |
| （未排期，随 D-01b 落地时评估）预检谓词语义证明疏漏（未来改内置正则忘了同步预检） | 规则被跳过 → 漏脱敏 | N1 保守性不变量 + 修改检查单联动（改内置规则 pattern 必须复核 precheck） | V-03 逐字节回归钉 |

### 9.2 已知设计限制

- kv 规则 O(128n) 未根治（R-04 暂缓）：256K 最坏仍需 ~10s（线性、单次远低于 150s 判死线）；D-02 预算落地后可截断在 500ms（未排期），届时极端形态下 KV 掩码可能不完整（可观测）。
- 企业版自定义规则无预检：病态自定义 pattern 仍可卡死（预算可兜底截断，但 500ms 预算前的单条规则内无法中断——正则 sub 本身不可中断，预算只能在**规则间**检查）。单条自定义规则 sub 若超 500ms，本次方案无法截断其自身（Python re 无超时中断）——登记为框架级限制。
- 事故原始消息内容不可恢复：本次按「形态类」修复与验证，未逐字节复现事故输入。
- LoopMonitor 签名落盘不含全栈（仅 top frames 签名），全栈仍依赖 620 行补采路径与 fault dump。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-29 | — | 初稿（根因证据 + 方案设计） | 待评审 | 基于 BUG20261228452064 日志包实测与本机正则探针 |
| 2026-12-29 | — | 最小修改方案定稿：可选增强（D-01b 预检 / D-02 预算 / D-03 双层去重 / LoopMonitor 落盘）降级为未排期，本次仅实施 D-01 一行 + 回归测试 | 方案收敛 | 2.2/2.3/4.1/5（范围裁定注）/6.1/6.2/7/8/9 全文按最小方案口径收口；V-02b/V-04/V-05 挪未排期，新增 V-03b 新基线钉与 V-01 防回退探针定位；依据 ABCD 根治实测（三形态 32K ~3.8s → ~19ms、256K ~240s → ~150ms，C 形态保真 out_len 6 → 262090） |
| 2026-12-29 | — | 外部结论裁决：另一开发将死因归为 search_files rglob 拖死事件循环 + 内存 94% | 触发链属实、死亡机制证伪，维持正则根因 | ① rglob 在 executor 工作线程（`fs_operation.py:1057` `asyncio.to_thread`；fault dump 两 glob 线程栈为 `_worker` 受害现场）；② 停摆早于 search_files 79s（11:20:51 已有「主线程长时间持 GIL」标记，search_files 11:22:10 才启动）；③「94%」为 `disk-usage.json` 11:29:13 重启期**系统**内存读数（进程死亡后 4 分钟），进程死前 RSS 仅 3.3%（535MB/16GB，MemTrend 11:21:46）；④ 毒物供给主力是 11:21:32-11:22:01 的 716 次工具风暴 end 日志（全量结果 dump），非 search_files 本身——openjiuwen 侧 4 项独立缺陷转外部反馈（2.1） |
| 2026-12-29 | — | 最小方案实施（I-01/I-02）与验收 | 先红后绿全绿，详见 B_19 | 实施 = engine.py `builtin_email` 量词上界一行 + 9 个测试项；红态 7 failed（pattern 静态钉 / 三形态×2 尺寸计时 / C 形态过度掩码 / 心跳间隙）+ 2 passed（kv 外溢钉与正常文本基线，设计上应保持绿）；绿态全量 33 项通过（24 存量 + 9 新增）。实施偏差：① V-06 按单测级事件循环心跳断言落地（256K 病态消息在 loop 线程同步 sanitize，心跳间隙 < 2s 与 LoopMonitor 告警阈值同口径），未搭独立 AgentServer 集成进程——单测已复现「loop 线程同步 sub 阻塞心跳」的事故执行位置与负载形态，B_19 登记为覆盖范围说明；② V-02 计时阈值按实测定为 4s（实测 ~1.9s，设计预估 1230ms 偏乐观，留 2 倍余量）；③ 测试执行环境为 `D:\codes\jiuwenclaw\.venv` + `JIUWENSWARM_DATA_DIR/CONFIG_DIR` 临时目录隔离（本仓 `.venv` 未装依赖；默认数据根会被本机运行中的服务持锁导致 setup `PermissionError`，B_19 有记录） |
| 2026-12-30 | Codex 自动检视（P3） | 新基线「超长 email 形串不再掩码」对含 ./- 形态过宽——实际为前缀明文 + 后缀部分掩码 | 采纳，表述收窄 + 探针补钉 | ① B_19 已知遗留① / N3 / V-03b 验收行 / 9.1 风险表四处统一收窄为「不再**整体**掩码：纯字母数字段透传；含 ./- 段从最近词边界后缀部分掩码（@domain 仍掩）」；② V-03b 新增 ②b 探针：`"a"*100+".b@x.com"` → 前缀明文+`******`、`"a"*80+"-b@x.com"` 同理、`"u@"+b200+"."+b200+".com"` → `******.com`（domain 超 255 且内部点可达时尾部残留），三断言实测钉住。依据：含 ./- 超长段与 C 形态共用段内 `\b` 起点机制（正则实测评审核实），方向保守无脱敏回退；非阻塞不改代码 |

## 11. 参考与交接

- 关联设计、架构和 spec：[[S_01]]（utils 日志装配）、[[S_12]]（观测体系 fail-open）；server 侧判死口径见 `jiuwenswarm/server/docs/bugfix/B_19_loop-watchdog-host-suspend.md`。
- 开发交接：已确认范围 = 最小方案 I-01~I-02（`builtin_email` L163 一行量词上界 + 先红后绿回归）与验收 F04-V-01 / V-02 / V-03 / V-03b / V-06；可选增强（I-03~I-06：D-01b 预检 / D-02 预算 / D-03 去重 / LoopMonitor 落盘）未排期，立项时按 5 与 8 的未排期条目取用；待决事项 = D-02 立项时的预算默认值与安全权衡确认。
- 关联实施归档：[B_19_log-mask-email-regex-bounded](../bugfix/B_19_log-mask-email-regex-bounded.md)（最小方案，含先红后绿实测表与已知遗留）；server 侧 `B_27`（LoopMonitor 签名落盘 + 判死口径复用）未排期，随伴生增强立项另行归档。
