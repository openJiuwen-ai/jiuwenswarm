# F_04 harness 工具轮间开销优化

## 元信息

| 项 | 值 |
|---|---|
| 类型 | feature |
| 编号 / slug | F_04 / harness-turn-overhead |
| 日期 | 2026-12-03 |
| 关联 spec | [[S_02]]（N9a / N11a 新增）、[[S_16]]（update_config 跳过重复发布）、server/runtime [[S_02_prewarm-and-warm-pool]]（阶段 0.6） |
| 关联仓 | agent-core（回调链耗时汇总、ExternalMemoryRail、SkillUseRail、filesystem 读取记录同步、ToolSecurityRail）；relay-claw 零改动 |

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

## 决策

1. **耗时统计**（agent-core `callback/framework.py`）：按 `(session_id, namespace)` 累计每个事件的回调链耗时，
   在 AFTER_INVOKE 输出一行 `[RailChainSummary]`（n / avg / p50 / p95 / max / 最慢的 5 个 rail）。
   短链也计入；累计表有上限（256 个 invoke × 每事件 2000 个样本），防泄漏。
2. **用户画像改后台获取**：`background_refresh`（默认开）下，每个 invoke 只解析一次画像；有旧内容先用旧的，
   后台刷新；没有内容时最多等 `first_wait_seconds`（默认 0.2 s）。画像为空 / 4xx / 超大按配置间隔负缓存；
   失败按 30 s 起指数退避，上限为刷新间隔。三次重试共用一个 HTTP 连接。`background_refresh: false` 保留原同步行为。
3. **外部记忆**：预取结果按查询文本缓存（成功 300 s、失败 30 s，最多 32 条），点确认卡后继续执行直接命中缓存；
   调模型前最多等 `prefetch_wait_seconds`，没取到本次调用就不带记忆，同一 invoke 的后续调用补上；没等到时打一行 INFO
   （`prefetch not ready`），用于统计。agent-core 默认 `None`（阻塞等待，最长 5 s，与原行为一致，不影响其他使用方）；
   swarm 未配置时传 0.3 s，配置 `memory.external.prefetch_wait_seconds: blocking` 恢复阻塞。
   swarm 侧对旧版 agent-core 不认识的参数做 TypeError 降级（保持阻塞）。
4. **技能检查**：SKILL.md 读取和目录扫描移到线程；签名检查按 `SKILL_SIGNATURE_CHECK_INTERVAL_SECONDS` 节流。
   swarm 用 `setdefault` 给出默认值（刷新 TTL 30 s、签名检查 5 s），显式设置的环境变量不覆盖；
   卸载技能仍走 `reload_skills()` 立即生效。启动预热新增阶段 0.6，后台建好进程级技能索引。
5. **工具生成文件后的处理**：
   - 只读命令（ls / cat / grep / git status / Get-ChildItem 等）不检测产物、不建基线；判定宁严勿宽，见 [[S_02]] N9a。
   - 前台命令返回时写入已完成，不再等静默期；只有带后台标记的命令才等，且只等刚被修改过的文件。
   - 后处理扩展分两类：`ARTIFACT_POST_PROCESS` / `IMAGE_ARTIFACT_POST_PROCESS` 视为会改写文件，仍同步执行；
     新增 `ARTIFACT_NOTIFY` 给只做上报 / 通知的扩展，后台执行。未声明的扩展按改写类处理，保证兼容。
   - 改写类执行完，调用 agent-core 新入口 `refresh_read_state_after_trusted_update` 按新内容同步文件工具的读取记录，
     水印 / 署名头之后模型编辑同一文件不再失败。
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
- **用 agent-core bash 工具的 `is_read_only` 判断只读命令**：那是权限用途的宽松判定，`echo x > f`、`tee`、`sort -o` 都算只读，用于产物检测会漏报。
- **agent-core 外部记忆默认改为限时等待**：对其他使用方是未经要求的行为变化，只有一次模型调用的请求（纯聊天）
  没等到就整条回复不带记忆。改为 agent-core 默认保持阻塞，由 swarm 显式传 0.3 s，与技能检查间隔的做法一致。
- **后处理扩展默认改为后台执行**：水印等扩展会改写文件，后台执行会和模型下一轮读写同一文件产生竞争。

## 验证

- 单测：swarm `test_office_ace_user_profile_rail.py`、`test_prewarm_skill_index.py`、`test_artifact_post_process_overhead.py`；
  agent-core `test_framework_chain_breakdown.py`、`test_external_memory_rail.py`、`test_skill_use_rail_signature_interval.py`、
  `test_filesystem_trusted_update.py`、`test_permission_rail_manager.py`。
- 端到端：用 R2 / R3 同题重跑，对比 `[RailChainSummary]` 中 BEFORE_MODEL_CALL / AFTER_TOOL_CALL 的 p50 / p95，
  以及 permissions.log 中每次点卡后的 `permission.manager.update` 次数。
