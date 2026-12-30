# B_19 日志脱敏 email 正则无界量词在点分长跑上平方级回溯，钉死事件循环触发 watchdog 判死

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 归档日期 | 2026-12-29 |
| 模块 | common（脱敏装配调用链 `common/utils.py`；引擎在 `jiuwenswarm/infrastructure/log_masking/`） |
| 关联 issue | 内部问题单 BUG20261228452064（内部产品问题，不对外公开） |
| 影响范围 | 所有进程（Gateway / AgentServer）日志脱敏热路径——LogRecord factory 层与 QueueHandler filter 层均同步执行 `LogMaskingEngine.sanitize` |
| 状态 | 已修复，先红后绿全绿（见「验证」） |
| 关联 feature | [F_04_log-mask-regex-bounded-latency](../features/F_04_log-mask-regex-bounded-latency.md) |
| 关联 spec | [S_12_observability-and-logging](../specs/S_12_observability-and-logging.md)（N11） |

## 现象

2026-12-28 11:22，会话 `officeclaw_1a2baa8d69c_4edbfa7c9a15`（团队文档生成任务）
处理期间 AgentServer（PID 33380）主线程冻结：11:22:50.186 最后一条日志，心跳停跳，
150s 后（11:25:22.213）进程以 exitCode=1 自杀；11:25:42 网关报 WS 断连
（E-1228-1125-d4ed，`errorKind=connection`），前端映射 OA.05000010「智能体连接
不稳定」。

## 定位证据（判死链）

- **判死口径**：exitCode=1 + `agentserver_fault.log` 唯一 `Timeout (0:02:30)!` 头 =
  C 级 faulthandler `dump_traceback_later(exit=True)`（不依赖 GIL 的兜底路径）；
  死亡 11:25:22.213 = 最后一次心跳 re-arm 11:22:52.213 + 150s（120s watchdog 阈值
  + 30s C 级余量），毫秒吻合。无 `loop_stall.jsonl`、无 `===== loop watchdog =====`
  头——Python 采样 watchdog 被 GIL 钉死无法触发，只有 C 级定时器活到最后。
- **主线程卡点**：终冻前 18s，LoopMonitor 三次栈签名采样两次命中日志脱敏链
  `engine.py:525/527 sanitize ← utils.py:2898 _sanitize_log_text ← utils.py:2989
  _sanitizing_record_factory ← makeRecord ← _log`（`full.log` 2371-2374 行）。
- **停摆升级曲线**：11:17:45 → 11:22:34 共六次停摆（2.4s → 8.7s → 终冻），与消息
  尺寸逐步增长一致（16K 点分 0.23s → 32K 3.7s → 终冻 ~256K）。
- **毒物供给链**：leader 派单 docx-craft 但技能不在成员可见列表 → 技能搜索行为
  引发 11:21:32-11:22:01 的 716 次工具操作风暴（242 对 list_files/list_directories
  + 128 write_file + 102 read_file），每次操作的 end 日志携带**全量结果 dump**
  （openjiuwen `fs_operation.py` start/end 日志模式）在事件循环线程过脱敏——目录树
  爬取产出的路径列表（点分长串）正是 email 正则的病态输入。
- **排除项**：同窗口两个 `search_files` 的 rglob 线程在 executor 工作线程
  （`asyncio.to_thread`）跑，fault dump 栈为 `_worker` 受害现场，且停摆早于
  search_files 启动 79s——rglob 非死因；「进程崩溃瞬间内存 94%」实为
  `disk-usage.json` 死后 4 分钟（11:29:13）重启期的**系统**内存读数，进程自身
  RSS 死前最后读数 535MB / 3.3%（MemTrend 11:21:46）。

## 根因

`_BUILTIN_RULES` 的 `builtin_email` pattern
`\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,}\b` 中 local-part / domain 量词
无上界。点分长跑（`a.a.a…`，base64、版本串、长路径列表均为此形态）内每隔一个
字符就是一个 `\b` 字边界（`a` 是词字符、`.` 不是）→ 每个 `a` 都是合法匹配起点；
local-part 字符类含 `.`，无界 `+` 从每个起点贪婪扫满剩余全文后回溯失败——
n/2 个起点 × 每起点 O(n) 扫描 = **O(n²)**。脱敏在调用线程（事件循环线程）同步
执行（factory 层 + filter 层双层各跑一遍，×2 放大），单次大 sub 连续持 GIL 后
心跳（1s re-arm）永不再起跳 → 150s 无心跳 → C 级 faulthandler 判死。

本机复刻实测（修复前，内置五规则）：

| 病态形态 | 32K 实测 | 256K 外推 | 规模律 |
|---|---|---|---|
| A：点分长跑无 `@` | 3724.8ms | ~240s | O(n²) |
| B：点分长跑 + 尾部裸 `@` | 3685.9ms | ~240s | O(n²) |
| D：`@` 后点分长跑（尾点+单字母间隔） | 3684.7ms | ~240s | O(n²) |
| kv 无分隔长跑+敏感键 | ~1.9s | ~10s | O(128n) 线性（已知限制，未根治） |

一条 256K（`_MAX_SANITIZE_TEXT_LEN` 上限内）A/B/D 任一形态的消息，单次 sub 即
~240s，超过 150s 判死线——单条消息即可复现整起事故。

## 修复决策

**一行量词上界**：local-part `+` → `{1,64}`、domain `+` → `{1,255}`（均为
RFC 5321 / RFC 1035 合法上限）：

```python
re.compile(r"\b[a-zA-Z0-9._%+-]{1,64}@[a-zA-Z0-9.-]{1,255}\.[A-Za-z]{2,}\b")
```

机理：量词加上界后每次匹配尝试的扫描与回溯深度都有界（≤64 / ≤255），整条 sub
从 O(n²) 降为 O(128n) 线性，对 A / B / D 三个平方形态全部生效。实测三形态
32K ~3.7s → ~19ms（×200），256K ~240s → ~150ms；单次 sub 永远无法超过 150s
判死线，死亡链在源头断开。

- 正常邮箱语义零变化：local ≤64、domain ≤255 的邮箱掩码结果与修复前逐字节
  一致（V-03 基线钉）。
- 防回退：pattern 静态钉 + 三病态形态 32K 计时断言（超时即红）+ 256K 事故尺寸
  计时断言 + 事件循环心跳间隙断言（与 LoopMonitor 停摆告警阈值 2s 同口径）。

## 拒绝的方案

- **占有量词 / 原子组重写**（`[a-zA-Z0-9._%+-]*+@`、`(?>...)`）：实测证伪——
  点分长跑整串在字符类内，占有化消灭回溯但不消灭「每个起点贪婪扫满剩余文本」，
  O(n²) 保留；且引入 3.11 语法下限依赖。
- **下调 `_MAX_SANITIZE_TEXT_LEN`（256K → 16K）**：截断点之后的内容不脱敏，
  `password=xxx` 在消息尾部会明文落盘——脱敏是安全功能，截断 = 隐蔽漏检。
- **预检快路径 / 单条时间预算 / 双层去重**：F_04 可选增强（D-01b / D-02 /
  D-03），不随最小方案排期——预检只覆盖 A 形态（B/D 含 `@` 盖不住），预算与
  去重是纵深防御不是根治。

## 验证

先红后绿（红态 = 修复前实测，见根因表；绿态 = 修复后实测）：

| 用例（`tests/unit_tests/gateway/test_log_masking.py`） | 红态 | 绿态 |
|---|---|---|
| V-01 三病态形态 32K（A/B/D 参数化，计时 + 零掩码） | ~3.7s 超时红 | ~20ms，阈值 500ms（25 倍余量） |
| V-01 事故尺寸 256K | ~240s 超时红 | ~150ms，阈值 300ms |
| V-03b 新基线（C 形态保真 / 超限形态透传或部分掩码 / 边界仍掩码） | 过度掩码红（C 形态 out_len=6；local65 掩码） | 前缀保留（out_len≈in_len）；纯字母超限段整串透传；含 ./- 超限段前缀明文+后缀掩码（`"a"*100+".b@x.com"` → `"a"*100+"******"`；domain 可达点形态尾部 `******.com`）；边界=64/255 掩码 |
| V-02 kv 语义外溢回归钉（32K 长跑+敏感键） | 绿（该路径线性） | 绿（~1.9s，阈值 4s） |
| V-03 正常文本逐字节基线 | 绿 | 绿（多段邮箱/手机/身份证/KV 输出与修复前一致） |
| V-06 事件循环心跳（256K 病态消息在 loop 线程 sanitize） | 心跳间隙 ~240s 红 | 间隙 ~0.2s < 2s（LoopMonitor 告警阈值同口径） |

测试基线：`pytest tests/unit_tests/gateway/test_log_masking.py -o
addopts="--asyncio-mode=auto"` 全绿（含存量 24 个测试项，回归无破坏）。因本仓
`.venv` 未装依赖，实际以 `D:\codes\jiuwenclaw\.venv` 环境 + 仓库 checkout 优先
conftest 执行；**必须设 `JIUWENSWARM_DATA_DIR` / `JIUWENSWARM_CONFIG_DIR` 指向
临时目录**——默认数据根是真实 `~/.jiuwenswarm`，若本机有正在运行的 jiuwenswarm
服务，会因 `workspace\cache\marketplace\catalog-cache.sqlite` 被进程持锁，
在 conftest 的 `_reset_local_env_config_state` → workspace 迁移 rmtree 处抛
`PermissionError [WinError 32]`（环境问题非用例问题）。

## 已知遗留

- **有意行为差异（新基线）**：① local >64 / domain >255 的 email 形串不再
  **整体**掩码（超 RFC 上限，SMTP 本就不可投递，通常为 hash/ID 而非邮箱
  PII）。精确语义按超长段内有无词边界分两支：**纯字母数字超长段**（段内
  无 `\b` 起点）整串透传不掩；**含 `.` / `-` 的超长段**——分隔符本身在
  local/domain 字符类内且为非词字符，段内产生新 `\b` 起点，正则从「能构成
  ≤64 / ≤255 的最近词边界」起做**后缀部分掩码**：前缀明文保留、`@domain`
  后缀仍被掩码（实测 `"a"*100+".b@x.com"` → 前 100 字符明文 + `.b@x.com`
  掩码；`"a"*80+"-b@x.com"` 同理；domain 超 255 且内部点在 `{1,255}` 可达
  范围内时尾部残留 `******.com`）。该分支与 ② C 形态是同一套段内 `\b`
  起点机制的两面——既让 C 形态能掩到嵌套在点分长跑尾部的有效邮箱，也让
  超长段产生部分掩码，纯正则无法只取其一；掩码方向保守（@ 后缀不外泄，
  无脱敏回退风险），探针钉于 V-03b；② C 形态
  （点分长跑 + 有效邮箱）现行「整条消息替换为 `******`」的过度掩码消失，改为
  仅掩邮箱及其 ≤64 邻域——内容保真提升。
- kv 规则 O(128n) 未根治：256K 最坏 ~10s（线性、单次远低于 150s 判死线），
  F_04 R-04 暂缓。
- 企业版自定义规则无界量词仍可卡死：`validate_pattern_performance` 只拦嵌套
  量词类结构，拦不住单层无界量词的平方律；Python re 无超时中断，预算兜底只能
  在规则间检查（框架级限制，F_04 9.2）。
- openjiuwen 侧 4 项独立缺陷转外部反馈（登记不实施）：`search_files` rglob 无
  预算不可取消且 `list()` 全量物化；exclude_patterns N+1 次全量 rglob（本案未
  传 exclude，未参与）；start/end 日志全量结果 dump 进主线程脱敏管线（毒物供给
  主力）；技能可见性（leader 派单不可见技能，产品侧）。
