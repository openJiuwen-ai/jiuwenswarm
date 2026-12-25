# 从 SQLite 切到 JSONL 后旧会话丢失模型上下文

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-13 |
| 严重程度 | 高，跨后端升级后的历史对话恢复 |
| 范围 | agent-core checkpointer，JiuwenSwarm AgentServer 和 warmup |
| 测试基线 | Core 385 通过，Swarm 指定回归及新增用例 68 通过，会话删除回归 6 通过 |
| 复核回归 | Core 390 通过，Swarm 指定回归及新增用例 83 通过，会话删除回归 6 通过，额外关停筛选 8 通过 |
| 关联 spec | [Runtime Agent 管理](../specs/S_03_runtime-agent-management.md)、[LLM 调用失败恢复](../../../agents/harness/docs/specs/S_07_llm-call-failure-recovery.md) |

## 现象与根因

升级后仍可看到会话历史。模型继续对话时只看到 JSONL 写入后留下的上下文。现场同时存在含未并入事务的 SQLite WAL 和持续追加的 JSONL。后端装配以前只打开当前配置指定的存储。warmup 即使从磁盘回灌消息，Core 在首次调用命中上下文池时也会从 Session 重载 checkpoint 保存的消息。

## 修复决策

- SQLite 源固定为原 persistence 基础目录的 `checkpoint.db`，JSONL 目标独立使用生效的根目录覆盖配置。Core 复制一致的 DB/WAL 到私有临时目录，用 SQLite 读取已提交状态，从空基线严格重放 step，并校验 JSONL 全实体快照。
- 迁移协调器只在 JSONL ready 之前运行。已有目标按实体保留新状态，并在身份和完整轮次可以对齐时补齐旧轮次。两段无重叠时要求源文件早于目标首帧，同时要求完整日志能证明目标上下文只追加。
- 每个会话独立发布。台账记录来源、目标和发布中间态。已有目标在原子替换前备份。发现无法确认的状态，保留目标并记录冲突。
- 永久删除会话时留下墓碑。租户删除用请求所属的 checkpoint 执行 Runner 清理。
- 已恢复的上下文在 warmup 中优先。仅缺失目标 context 时从请求之前的历史补齐，并同步到同一 Session。若使用临时 Session，成功补齐后还要提交。否则当 checkpoint 已有其他 context 时，新 Session 会用旧状态覆盖上下文池中的回灌结果。详见 [会话恢复 N10](../../runtime/docs/specs/S_04_session-ops-and-context-restore.md)。
- 根锁默认等待 30 秒，可用 `CHECKPOINT_MIGRATION_LOCK_TIMEOUT_SECONDS` 或 `checkpointer.migration.lock_timeout_seconds` 调整。根锁超时、源库无法读取或其他根级迁移失败时，当前 checkpointer 保持未就绪，租户不切换到共享实例。
- 零字节活动段且无归档或旋转临时文件时，按空目标处理并保留原文件指纹。空活动段有归档时需要人工核实恢复基线。
- AgentServer 正常关闭时停止入口与在途写入，自有 SQLite 引擎先执行 `PRAGMA wal_checkpoint(PASSIVE)`，随后 dispose。连接回收覆盖 checkpoint 失败的路径。

## 离线检查与应用

`jiuwenswarm-checkpoint-migrate inspect --source <checkpoint.db> --root <jsonl-root>` 枚举旧会话和目标，`verify` 校验可导入性。两个子命令都向标准输出写 JSON 报告，保持源和目标目录只读。`apply` 需要追加 `--service-stopped`，确认源和目标的写入进程已停止。目标根锁或会话锁被占用时立即报告，根锁占用使整次应用失败，会话锁占用只阻止该会话。应用报告同时保留在目标 `.migration/apply-report.json`。发现冲突或根级失败时进程返回非零退出码。

## 验证

Swarm 的旧锁定提交 `4bfef7923f` 缺少迁移模块、租户作用域和 SQLite 关闭接口。将 `uv.lock` 更新到 agent-core !4432 合并提交 `1be9f86660f836f5f66f74e2f02d80d714a7df2f`，从该提交构建 wheel 并在独立目录加载。回归覆盖租户删除隔离、自有 SQLite 引擎关闭、临时 Session 回灌后新 Session 的首轮模型入参，以及显式空 context 不触发回写。

回归覆盖未合并的 WAL、已有 JSONL 的旧轮次合并、首轮模型入参、重复启动、删除后重启、租户隔离以及损坏状态的会话级失败隔离。执行结果见当次评审产物。

复核增加了两个进程同根启动、迁移后正常旋转及归档回放、覆盖目录、空目标、根锁超时与源库读失败用例。PersonalContext 的完整生命周期附加套件在独立临时数据目录中，对 HEAD 基线和候选均得到 12 通过、1 失败、1 错误，涉及既有 SQLite 资源告警。关停用例单独筛选通过。

## 已知遗留

- 上线前已经删除且只在旧库保有状态、没有历史删除证据的会话仍可能被导入。移动 JSONL 根目录时须随会话文件迁移对应的 `.migration/` 台账、备份和墓碑。
- 启动仍逐次验证 DB/WAL 副本并一次性分组 SQLite 行。全量 I/O 和原始行的内存峰值随旧库增长。采用源摘要跳过前，需要定义报告、失败会话和删除标记的失效规则，并用大库测量实际收益。
- 压缩边界、未闭合轮次、无法验证的 offload 及有清理或缺段的 JSONL 保留为会话冲突。旧 SQLite 中尚待 HITL 续跑的会话需在旧后端处理或人工核实。上线前的老归档仍保留，迁移后的活动段若在首次正常旋转前被外部删除或损坏，Core 可能回退到迁移前的归档。
- CLI 的停写由操作者确认，锁检查能发现当前占用，无法识别暂时空闲且随后开始写入的服务。离线核验期间并发变化的日志也需要停写后复查。
- 生产 PVC 锁语义、服务器原始副本的轮次对齐与首轮模型实际命中需要现场验收。
