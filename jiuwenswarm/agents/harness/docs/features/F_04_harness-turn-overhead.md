# F_04 harness 工具轮间开销优化

## 元信息

| 项 | 值 |
|---|---|
| 类型 | feature |
| 编号 / slug | F_04 / harness-turn-overhead |
| 日期 | 2026-12-03 |
| 关联 spec | [[S_02]]（N9a / N11a 新增）、[[S_27]]（N1 限时等待）、[[S_16]]（update_config 跳过重复发布）、server/runtime [[S_02_prewarm-and-warm-pool]]（阶段 0.6） |
| 关联仓 | agent-core（回调链耗时汇总、ExternalMemoryRail、SkillUseRail、ToolSecurityRail）；relay-claw 零改动 |

## 动机

oa-flash 1.10.0 对比 deepseek-harness，同一道题的工具轮间隔：OA 0.31–0.59 s，DS 0.012–0.013 s。
差距几乎都在框架自己的回调里，模型和工具本身不慢：

| 来源 | 实测 | 位置 |
|---|---|---|
| 用户画像 | 每次调模型前同步拉云端，198–237 ms；画像为空也每轮重拉 | `OfficeAceUserProfileRail` |
| 外部记忆 | 每次对话请求预取 140–275 ms；点确认卡后继续执行会再取一次（R3 一道题 20 次） | agent-core `ExternalMemoryRail` |
| 技能检查 | 46–86 ms；首轮在事件循环里同步读 SKILL.md | agent-core `SkillUseRail` |
| 产物后处理 | bash 产物固定等 0.5 s 以上；后处理扩展全部同步；水印改写文件后 edit_file 报"文件被外部修改" | `TaskExecutionRail` / `CodingArtifactPostProcessRail` |
| 点确认卡后继续执行 | 权限配置重复发布 4 次（R3 共 86 次），以及上面几项全部重做 | agent-core `ToolSecurityRail` |
| 工具过滤 | 3.6–7.5 ms，最大 24 ms；每次打一行上百个工具名的 INFO 日志 | `ProgressiveToolRail` |

`[RailChain]` 只记录 ≥50 ms 的回调链，看不到整体分布，所以先补了耗时统计。

其中三处由其他提交先合入 dev-stable，本特性在其基础上补充，不重复实现：

- 画像空结果缓存、失败冷却、并发合并：[[S_27]] / B_18；
- 水印改写后刷新读登记：[[S_02]] N15 / B_17；
- 外部记忆首次最多等 0.3 s、后台重试：agent-core `39210817b`。

## 决策

1. **耗时统计**（agent-core `callback/framework.py`）：按 `(session_id, namespace)` 累计每个事件的回调链耗时，
   在 AFTER_INVOKE 输出一行 `[RailChainSummary]`（n / avg / p50 / p95 / max / 最慢的 5 个 rail）。
   短链也计入；累计表有上限（256 个 invoke × 每事件 2000 个样本），防泄漏。
2. **用户画像限时等待**：在 [[S_27]] 上补充——有过期画像时先用旧的、后台刷新；本地没有画像时最多等 1 s；
   云端无响应时只等一次，之后在后台重试（S_27 N1）。
3. **外部记忆点卡后复用**：恢复请求（`InteractiveInput`）不带用户原文，agent-core `ExternalMemoryRail` 在中断时按会话
   记下问题原文和检索结果，恢复时直接使用（检索后 300 s 内有效，过期用原文重新检索）；任务最终完成后写入一次外部记忆，
   原来点过卡的任务整轮不写入。定时任务和心跳恢复后仍不写入。用户没有点卡而是发了新消息时，按新问题检索。
4. **技能检查**：SKILL.md 读取和目录扫描移到线程；agent-core 的目录扫描改用 `os.scandir`，每个技能只 stat 一次
   SKILL.md（本机 398 个技能：调模型前的变化检查约 62 ms → 20 ms，请求开始的刷新约 66 ms → 25 ms），
   调模型前每次都检查，不再节流。swarm 用 `setdefault` 把请求开始的刷新 TTL 设为 30 s，显式设置的环境变量不覆盖；
   卸载技能仍走 `reload_skills()` 立即生效。启动预热新增阶段 0.6，后台建好进程级技能索引。
5. **工具生成文件后的处理**：
   - 静默期保持原逻辑（所有候选至少等 0.5 s 再比较大小）。改写类 hook 失败的文件不推进基线，下一次检测重试，同一文件最多 3 次，见 [[S_02]] N9a。
   - 后处理扩展分两类：`ARTIFACT_POST_PROCESS` / `IMAGE_ARTIFACT_POST_PROCESS` 视为会改写文件，仍同步执行；
     新增 `ARTIFACT_NOTIFY` 给只做上报 / 通知的扩展，后台执行。未声明的扩展按改写类处理，保证兼容。
   - `CodingArtifactPostProcessRail`（code / flash）的检测原先直接在事件循环里跑，改走线程 + 超时。
6. **点确认卡后继续执行**：没有另开一条"继续执行"分支，而是让每项准备工作在结果没变时自动复用——
   画像、记忆、技能分别由第 2–4 项的缓存覆盖；权限配置在 agent-core `ToolSecurityRail.update_config` 里判断：
   合并后的配置与上次发布相同、manager 里仍是本 rail 发布的内容时，不再重建 engine。配置真的变了（包括用户在点卡前改了权限设置）照常发布。
7. **工具过滤**：过滤结果不变时，`filter tools` 日志降为 debug，只在结果变化时打 INFO。

## 拒绝的方案

- **为"继续执行"单独开一条跳过初始化的路径**：需要逐项判断哪些准备可以跳过，漏判一项（例如点卡前刚改了权限）就是安全问题；
  按"结果没变就复用"处理，新请求和继续执行走同一条路径，判断都落在各自的缓存里。
- **缓存工具过滤结果 / 调模型前跳过 MCP 列表同步**：过滤里的技能门控必须用实时的工具卡，缓存结果有越权风险；
  MCP 同步负责在同一个 invoke 内把已删除的 MCP 工具移出导航段，是有测试锚定的契约（`test_navigation_drops_removed_mcp_tool_after_list_tool_info_sync`）。
  这一项实测只有几毫秒，不值得冒险，只做了日志降噪。
- **按 mtime 判断文件已写完、跳过静默期**（2026-12-09 检视后撤回）：Windows 写句柄未关闭时最后写入时间不保证及时更新，
  后台生成器仍在分块写入时 mtime 可能已超过 0.5 s，会把半截文件交给水印。
- **只读命令（ls / cat / grep 等）跳过产物检测、前台命令不等静默期**（2026-12-09 检视后撤回）：写入者可能是之前命令
  留下的后台进程。后台生成器还在写图时下一条前台命令返回，按命令文本不等静默期会把半截文件交给水印；最后一条调用是
  `ls` 时跳过检测，后台写完的文件整轮不做后处理。白名单本身也难以写严：`rg --pre`、`./test` 这类带路径的可执行文件、
  `-e''xec` 这类 shell 拼接都能绕过。要做需先有可靠的"会话内没有后台写入者"判据。
- **记忆结果按查询文本跨请求缓存**：会让用户重复提问时拿到旧结果；只对点卡恢复复用就能拿到全部收益。
- **首次没有画像时只等 0.2 s、一次 invoke 内固定画像**：云端正常返回约 0.26 s，首次请求会整轮没有画像；改为 1 s 并允许后续调用使用。
- **后处理扩展默认改为后台执行**：水印等扩展会改写文件，后台执行会和模型下一轮读写同一文件产生竞争。

## 验证

- 单测：swarm `test_office_ace_user_profile_refresh.py`、`test_prewarm_skill_index.py`、`test_artifact_post_process_overhead.py`；
  agent-core `test_framework_chain_breakdown.py`、`test_external_memory_rail.py`、`test_skill_use_rail_signature_interval.py`、
  `test_permission_rail_manager.py`。
- 端到端：用 R2 / R3 同题重跑，对比 `[RailChainSummary]` 中 BEFORE_MODEL_CALL / AFTER_TOOL_CALL 的 p50 / p95，
  以及 permissions.log 中每次点卡后的 `permission.rail.config_updated` 次数。
