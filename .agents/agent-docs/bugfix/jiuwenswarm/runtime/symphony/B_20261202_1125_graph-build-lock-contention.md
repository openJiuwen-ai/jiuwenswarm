---
id: B_20261202_1125_graph-build-lock-contention
title: Symphony 技能图谱构建遇到指纹锁竞争
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules:
- jiuwenswarm/runtime/symphony
- agent-core/openjiuwen/symphony
files:
- jiuwenswarm/runtime/symphony/service.py
- tests/unit_tests/symphony/test_direct_service.py
- agent-core/openjiuwen/symphony/runtime.py
- agent-core/tests/unit_tests/symphony/test_runtime_config_integration.py
designs: []
design_note: 按 Issue #7476 的已确认实施计划修复既有构建接口，无独立设计文档。
---

# Symphony 技能图谱构建遇到指纹锁竞争

## 现象与根因

[Issue #7476](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7476) 记录主模型探测通过后，技能图谱以 119007 失败。Core 统一能力检索让默认单技能源的分类树和图谱共用指纹目录，已有文件锁会拒绝并发写入，技能指纹构建原先在首次取锁失败时退出。两个 Worker 同时构建同一个图谱时，也可能在指纹阶段冲突，并各自重置同一份进度日志。Issue 缺少能确定现场锁持有者的后端日志。

## 修复决策

- Core Runtime 创建的技能指纹服务复用已有的异步等待。取消仅终止对应的构建任务。增量构建按现有规则复用指纹，全量构建继续重算。
- Swarm 按实际图谱目录互斥，从初始化进度日志到处理完通知均保有构建锁。状态查询取得锁后才能修复孤立日志，新任务会等待短暂的日志修复结束。跨 Worker 的重复构建复用活跃进度，取消交给任务所属 Worker。
- 等待日志修复锁最多 5 秒。超时按锁仍被占用处理，继续返回已有进度并保留日志，后续请求可重试修复。
- 指纹文件锁覆盖指纹写入，图谱任务锁覆盖模型探测、图谱发布和构建日志。两个阶段各自维持原子发布和旧版本保护。

## 回归证据

- macOS 上，Core 两个构建顺序在修复前均复现 119007。候选通过 Symphony 测试目录的 1083 项测试，覆盖等待取消、增量复用和全量重算。
- Swarm 的双进程用例在修复前观察到第二次模型探测和日志重置。使用本地 Core 候选源码运行 develop 的 Symphony、Web RPC 与 i18n 用例，481 项通过，覆盖持锁者退出后重建、任务启动前取消及日志修复与新构建同时发生。
- 检视补丁新增日志路径隔离、启动等待超时以及查询和取消等待超时的回归测试。macOS 上使用各分支当前锁定的 Core 源码运行相同范围，develop 484 项通过，releases/0.2.10 483 项通过，另有 1 项下述既有 Core pin 检查失败。

## 发布验证

- releases/0.2.10 使用该分支的 Core pin 0d9541336 叠加本修复运行相同范围，480 项通过。唯一失败为该分支已有的 Docker 默认参数与 Python Core pin 不一致。
- Core [!4106](https://gitcode.com/openJiuwen/agent-core/merge_requests/4106) 合入 `release/v0.1.22` 后，Swarm `releases/0.2.10` 的 Python 依赖、锁文件及两个容器配置统一使用合入提交 `8938c6869`。macOS 上用该提交源码运行相同范围，484 项全部通过，包含 Core pin 一致性检查。Core 的分类树和图谱双向并发及指纹复用用例共 3 项通过。
- 依赖随后统一更新到 `release/v0.1.22` 的 `d9f8032fd`，该提交包含指纹锁修复。macOS / Python 3.12 上，Swarm 同范围 484 项通过，Core 的 Symphony 运行时、轨迹归因和团队角色相关用例 199 项通过，`uv lock --check` 通过。
- `storage.artifact_root` 末级目录为 `runtime` 时继续读取原路径的构建日志。显式配置其他目录名时，日志和锁进入 `runtime_jobs/graph/<目录哈希>/`，互相隔离。升级后页面从新位置读取进度，旧的构建历史日志保留在原位置。已发布的技能图谱继续从配置的图谱目录读取。

Windows 集群模式的 `test_work_team_131` 需要在实际测试环境复跑。
