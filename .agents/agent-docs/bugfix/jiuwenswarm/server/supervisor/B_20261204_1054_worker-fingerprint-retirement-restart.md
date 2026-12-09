---
id: B_20261204_1054_worker-fingerprint-retirement-restart
title: Worker 指纹变化后退役完成仍阻断重启
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/server/supervisor
files:
  - jiuwenswarm/server/supervisor/resident_lifecycle.py
  - jiuwenswarm/server/supervisor/runtime_supervisor.py
  - tests/unit_tests/agentserver/test_worker_identity_replacement.py
designs: []
design_note: 修复现有常驻 Worker 替换路径，不改变进程归属验证、IPC 协议或最终关闭的成功标准，无独立设计。
---

# Worker 指纹变化后退役完成仍阻断重启

日期：2026-12-04。范围：develop 与 releases/0.2.10。

关联问题：[GitCode #7766](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7766)。

## 现象与证据边界

Worker 启动后代码或已安装依赖发生变化，IPC 断开后重新连接同一 Worker，Supervisor 发现旧 HELLO 的指纹不匹配，记录 `replacing resident Worker from a different code build` 并请求退役。旧 Worker 的正常关闭超时后，即使已被强制结束并确认退出，Supervisor 仍进入 `resident Worker replacement failed`，设置 `_fatal=True` 后停止启动新 Worker。

用户提供的现场截图描述了安装 mypy、IPC 积压和约 29 秒后强制结束的时序。本次未取得现场原始日志，不单独证明该环境中的 mypy 安装就是指纹变化的唯一来源。受控复现通过临时 distribution 元数据变化触发实际依赖指纹比较，并注入旧 Worker 的关闭异常。

## 当前契约与记录归属

进程归属及 PID 重用保护沿用[进程身份规约](../../../../specs/jiuwenswarm/common/S_01_process-identity.md)。当前运行契约见[中文生命周期说明](../../../../../../docs/zh/runtime-worker-lifecycle.md)及[英文说明](../../../../../../docs/en/runtime-worker-lifecycle.md)。

本记录处理已验证进程退役后的启动决策，与[macOS 创建时间漂移修复](B_20261127_1636_macos-resident-worker-clock-drift.md)处理的归属校验阶段不同；不替代其对端 PID、部署、用户、可执行文件与端点校验。

## 根因与决策

`retire_worker()` 原先在强制退出、失败关闭回执或回执缺失时抛出 `WorkerShutdownIncomplete`，早于 IPC 生命周期锁释放检查。`_connect_resident()` 将所有退役异常统一当成永久替换失败，混淆了“旧进程仍不能安全替换”和“进程已退出但持久化未确认”。

修复保留两项独立结果：

- 退役仍先验证进程归属，在既有期限内请求关闭，必要时强制结束并等待实际退出。进程退出后先核验 `.owner.lock` 已释放；任一身份、退出或锁检查失败仍阻断替换。
- 只有上述条件全部满足，才以 `WorkerShutdownIncomplete` 报告优雅关闭或持久化未确认。指纹替换路径捕获该特定异常，保留告警并在原有启动选举锁内继续启动及校验新 Worker。

最终退出、升级前关闭与安装器回执继续采用严格成功标准；本次只在常驻 Worker 指纹替换入口允许带持久化告警继续恢复。

拒绝的方案：不捕获并放行任意退役异常，因为未经验证的进程、仍存活进程或未释放的生命周期锁不能获得替换许可；不把强制退出伪装成完整关闭成功；不减少指纹中的依赖信息，也不通过延长关闭超时掩盖恢复决策错误。

## 回归证据与适用范围

初轮比较基线为 develop `020e98a9800699184b2ea95a8555ae8b8af79d19`、releases/0.2.10 `cfe0c23c1420cee2f3f6bddd1789166f33b6fd19`。收尾时 develop 前进至 `aafd2f4a9c63452dbb65b238d0d840916fd8d78d`，修复已快进对齐并重验；该次推进未改变 Supervisor、IPC、Worker、依赖声明或锁文件。交付候选为当前对应基线加本记录涉及的实现、测试与生命周期说明差异；合并状态以关联 PR 为准。

在 Windows、Python 3.11.15 的两个独立测试解释器中，实际导入以下分支锁定的安装依赖：

| 分支 | agent-core | agent-gateway | agent-protocol / E2A |
| --- | --- | --- | --- |
| develop | `a3153f529f70af16ec3576f2a289a3845f28dce3` | `33f27d7238f61c7b34c4c10318e172afcd93b9ef` | `15146004031aa4b8328b944491d6c3b8473bcfea` |
| 0.2.10 | `d9f8032fd09a035dee9ae8441575f9b1c4541418` | `6532fc099c16229d649f29a450f416de82f35886` | `10ad4a2eeff11e0600c06a8235a797c5dd9f0a38` |

其他测试依赖复用现有环境；psutil 为 7.2.2，filelock 为 3.32.7。测试设置 `JIUWENSWARM_DATA_LAYOUT=legacy`，使用 conftest 的独立数据目录，避免触发本机 profile 迁移与符号链接提权。

- 两个未修改基线运行新增的 15 个用例，均为 7 failed、8 passed：4 种异常关闭的实际 IPC 重连停止在替换失败；另 3 项揭示持久化异常早于生命周期锁释放核验。正常退役及拒绝未确认退出等对照通过。
- 实际子进程覆盖正常关闭、关闭阻塞、已应答但非守护线程阻止退出、失败回执和缺失回执。依赖元数据从 1.0 改为 2.0，独立计算确认指纹变化，再关闭当前连接触发同一个 Supervisor 的恢复循环。
- 替换验收检查旧进程实际退出、新 PID 和 Worker instance、执行就绪及新 Worker 处理 `session.create` 请求；最终停止后另查进程退出、IPC 不再监听和生命周期锁可获取。
- develop 初轮锁定依赖候选（`020e98a980` 加修复）：327 项中 319 passed、7 skipped，另 1 项 profile 路径测试与 `legacy` 测试环境冲突；同配置下未修改基线也出现相同断言失败。仅在测试调用期间恢复默认 profile 布局后，基线与候选各自重验该项均 passed，共有 320 个不同用例取得通过证据。该测试辅助只改变路径选择配置，不修改被测代码或断言。
- 0.2.10 锁定依赖候选：283 passed、6 skipped。跳过项为不适用的 Unix socket/POSIX 平台分支。
- 两条候选的新增 15 项全部通过，包含各 5 项真实子进程依赖变化和 IPC 恢复场景。初检复用旧依赖环境的结果不作为锁定依赖结论；0.2.10 初检中的 `TodoTool` 导入失败在正确锁定依赖下消失。
- develop 最新 `aafd2f4a9c` 另跑相同新增用例：未修改基线仍为 7 failed、8 passed；最终修复候选 15 passed。初轮相邻回归仍归属初轮快照，不将其表述为最新提交上完整重跑。

本地证据目录为任务工作区 `artifacts/worker-identity-retirement-20261204/`；保留 `pinned-baseline-*.xml`、`pinned-regression-*.xml`、对应命令、依赖导入位置及 direct URL。测试入口为 `tests/unit_tests/agentserver/test_worker_identity_replacement.py`，使用 `python -m pytest -q -o addopts= --no-cov -o log_cli=false --asyncio-mode=auto`；相邻回归范围见对应命令记录。

profile 路径项另留 `profile-layout-baseline.xml`（legacy 配置下的基线失败）、`profile-layout-default-baseline.xml` 与 `profile-layout-fixed-develop.xml`（默认布局重验）。文档同步工具发现了基线已存在的索引漂移；本次仅保留新故障记录的自动生成条目，未夹带历史索引清理。

## 2026-12-04 修订：锁未释放时保留关闭失败原因

合入后 develop CI（候选 `637c6484529234377713d8b9370ffe13522ae706`，Linux、Python 3.11.5）中，`tests/unit_tests/agentserver/test_debug_worker_shutdown_budget.py::test_debug_stop_observes_persistence_and_actual_worker_exit[5.0-options1-False]` 失败：Worker 已被强制结束（退出码 -9）、CLI 返回 1，但输出只有 `Worker IPC lifetime lease is still held`，缺少测试要求的 `forced to exit`。

根因：本次修复把强制退出等结论推迟到生命周期锁检查之后。强制结束时只等待根进程退出，锁检查不等待；锁仍被占用时直接抛出只含锁信息的 `RuntimeError`，已确定的关闭失败原因被丢弃。CI 中锁在检查时仍被占用的具体持有方未取得证据，推断与被强杀后尚未退出的子进程有关。

决策：锁未释放时仍抛出 `RuntimeError`（不是 `WorkerShutdownIncomplete`），替换入口照旧拒绝启动新 Worker；报错信息以 `Worker IPC lifetime lease is still held` 开头，并追加强制结束、失败应答或缺少应答的原因。不在退役路径中增加等待锁释放的时间，也不改变替换许可条件。

验证（macOS、Python 3.13，swarm `.venv` 使用本地 editable agent-core）：

- `test_incomplete_shutdown_requires_released_lifetime_lease` 在锁被占用的三种失败场景中断言报错保留失败原因；修复前该文件 3 failed、12 passed，修复后 15 passed。
- `test_worker_identity_replacement.py`、`test_worker_shutdown_deadline.py`、`test_worker_legacy_compatibility.py`、`test_agentserver_regressions.py` 与 `tests/unit_tests/test_debug_launcher.py` 共 203 passed（`-o addopts= --no-cov --asyncio-mode=auto`）。
- `test_debug_worker_shutdown_budget.py` 修复后连续 3 次 2 passed；修复前在本机同样通过，本机未复现 CI 中锁仍被占用的时序，Linux CI 结果以重跑为准。

## 检视、资料同步与限制

本次同步中英文生命周期说明，并以回归用例固定“持久化未确认与可安全替换分别判断”的边界；已有进程身份不变量不变。代码复查覆盖身份验证、强制退出、退出观察、生命周期锁及启动锁顺序，以及最终停止和升级关闭调用方。

真实 IPC 与 OS 进程证据使用 stub 业务回声，关闭异常由测试 shim 注入。未执行原始现场完整会话、真实模型、安装包或桌面升级、Linux/macOS 实机及远端 CI。源代码、依赖、协议或测试配置变化后，需要重新核对受影响证据。
