---
id: F_20261214_2142_local-ut-evidence
title: 本地全量 UT 证明与 fork 证据分支门禁
type: F
author: alan_cheng
author_email: chengshuo5@huawei.com
modules: []
files:
  - scripts/local_ut/
  - .agents/skills/local-ut/
  - tests/unit_tests/scripts/test_local_ut_proof.py
  - tests/unit_tests/common/test_rea_setup.py
  - tests/unit_tests/deploy/test_refresh_user_config.py
  - tests/unit_tests/agentserver/test_worker_completion_replies.py
  - tests/unit_tests/conftest.py
  - tests/unit_tests/runtime/test_runtime_session_provisioner.py
  - tests/unit_tests/server/test_archive_lifecycle.py
designs: []
design_note: 方案在用户会话中确认，直接授权实现；无独立设计文档。
migration_source: .agents/agent-docs/features/F_20261214_2142_local-ut-evidence.md
migration_revision: 820a14fbfc0c5a326388ae3e0d128aaa6c448a4c
migration_blob: 09f1e9fe427a171c49f5663b790785e40d1da000
migration_sha256: e37ee66958f9568a7a710d11db868a15012b33f23c77a4701e08aaf09b12b6ae
---

# 本地全量 UT 证明与 fork 证据分支门禁

## 范围与决策

本记录维护工程测试工具的实施事实，不改变产品运行时或业务模块契约。基于 upstream/develop `066d830a649cccee6505edb92c505b0f8f2a4489` 在 `codex/local-ut-proof` worktree 实现。

信任团队成员不主动造假，以源提交 Author/Committer 标记责任身份，不另设身份系统或强制签名。普通本地证明不提供对抗恶意提交者的执行认证。

本地框架使用固定 Python 3.12 容器，按 Docker 服务端原生架构运行 Linux amd64/arm64 镜像，从 Git bundle 构造干净合并代码，运行原 swarm-ut.sh full 模式的全量 tests/unit_tests。绑定源 SHA、目标基线、合并代码树、锁文件 blob、架构、Dockerfile 摘要、框架和策略摘要、报告及完整 worker 收集；源提交变化必须重跑，基线允许在策略时限内落后（见下）。细节与命令以 scripts/local_ut/README.md 为维护位置。

证据推送到来源 fork 的 ut-evidence 独立历史，只追加且不强推；产品分支不写入证明。CI 验证器从受保护制品加载，使用平台 PR 事件取得来源和输入，读取证明并验明，不安装产品依赖、不重跑 UT。真实合入仍由平台最新提交门禁负责。

原子 skill 随框架在本仓 .agents/skills/local-ut/ 唯一维护，2026-12-29 由 local.md 仓库迁入，不再保留副本。用户调用授权本次证据提交和推送，不授权产品提交、创建真实 PR 或合入。

更新已有 PR 时，提前推送代码会使 CI 早于证明启动。原子指令采用本地提交后测试、先推证据分支、再推被测 feature SHA 的顺序；不新建产品提交、不自动强推。若代码已经提前推送，证明发布后需要重试原失败 CI。流水线应排除证据分支的产品构建触发。

## 实施与兼容

保留原脚本两个 worker、超时、调度和初始化。依赖严格采用 uv.lock，不在同步后另行安装或降级；固定镜像使用标准库 SQLite，并验证版本 >= 3.35，不再强制替换 pysqlite3。增加完整执行记录、Python 故障栈和 cgroup 内存事件输出。初始化、依赖或测试失败均不签发成功证明。证据有效期 90 天，不自动改写远端历史。

Docker HTTP Debian 镜像下载曾遇到 502，改为 HTTPS。Apple Silicon 上 amd64 QEMU 启动 uv 发生 SIGSEGV，实际验证设置 QEMU_GUEST_BASE=0x800000000000 后可启动；设置仅作用于工具镜像，不改宿主全局 Docker 配置。

后续诊断实测 QEMU 子进程内外观察到不同的启动计数、可执行文件和 argv，因此不适合真实进程身份测试。改用原生架构；策略 v2 认可每个架构对应的固定镜像，CI 可以验证不同架构的证明。未放宽进程身份检查或测试断言。

继续排查时 rebase 到 upstream/develop 0f77037c6cf2d63d6804c55e5f1d672519025ccb；上游已修复脱敏正则复杂度与 fallback 测试异步等待，不重复修改业务代码。端到端模拟使用独立临时索引捕获全部已跟踪候选改动，避免只复制框架而漏测其他变动。

原生 ARM64 全量运行发现 3 个 IDA 配置测试隐含依赖宿主平台；这些用例验证配置内容，应显式模拟获准平台。修复测试隔离，并新增 Linux ARM64 不受支持时拒绝且不写文件的测试；不扩展产品的平台清单。

确认 OOM 后，经用户明确授权，将本机 Docker Desktop 内存从 4 GiB 调整为 8 GiB 并重启，实际可用 8,320,491,520 字节。全量入口增加内存前置校验（至少 7 GiB 实际可用，对应 Desktop 配置 8 GiB 以上），不足时直接给出配置提示；框架不自动修改宿主全局设置。增加 2 个行为测试覆盖已知不足的 4 GiB 与配置 8 GiB 后扣除系统开销的场景。

最后两处用例隔离修复：ADX 渲染测试显式选择仓库模板并禁止包探测，避免依赖宿主 python3.11；TCP 夹具保留暂停读取、受限发送和发送队列阻塞断言，移除会在 Linux 上造成恢复后吞吐滞留的极小接收窗口，恢复阶段还原发送缓冲区。测试超时、控制消费断言和产品 IPC 代码均未放宽。

pytest 9 的 JUnit 汇总包含 subtest 数量，但复用父 testcase；控制端独立记录成功、跳过、失败 subtest，要求其数量精确解释汇总差异。新增真实 xdist 子测试成功/跳过与失败拒绝回归。提供显式 UT_INSTALL_OFFLINE=1 安装模式，严格按锁文件使用已有缓存，缺少缓存时失败；模式写入日志及证明，不影响测试参数。网络 TLS 中断时可据此重建环境，无需替换依赖来源。

继续全量发现 aiosqlite 后台线程在所属事件循环关闭后回写 Future，错误延迟出现在无关测试。临时生命周期跟踪定位到撤销测试创建的 SQLAlchemy 引擎未释放（13 条连接记录）。增加仅由这些测试显式请求的 SQLite 存储工厂夹具，在原事件循环内 await engine.dispose()，将 4 个撤销相关测试文件的真实数据库交由夹具持有。保留真实数据库与业务断言，不屏蔽线程异常、不关闭警告检查。

再次 rebase 到 upstream/develop 时，上游已在 test_tool_revert_runtime.py 与 test_tool_revert_session_rounds.py 的 revert_on 夹具中自行释放引擎，这两个文件采用上游实现；存储工厂夹具保留给 test_runtime_session_provisioner.py 与 test_archive_lifecycle.py。

PR 流水线（451ae75bb）的 git 低于 2.38，不支持 `merge-tree --write-tree`，框架测试 15 项在夹具阶段报错；ci.sh 正式校验走同一路径，会同样失败。合并树计算改为按 git 版本选择：旧版在临时 worktree 中合并并 write-tree，冲突仍拒绝，结束后移除 worktree。同时处理静态检查 33 条：print 改为 logging（普通结果仍走 stdout，供脚本捕获），外部命令解析为绝对路径，拆分超长行；policy.json 的框架摘要随之更新。

2026-12-29 起放宽基线规则：develop 合入间隔中位数约 10 分钟，要求证明对应最新基线会使约 25 分钟的全量结果几乎总是失效。策略新增 `max_base_lag_hours: 24`，从所测基线被下一个 first-parent 提交取代时起算；基线必须曾是目标分支最新提交，且源提交与当前目标合并无冲突。未配置该字段时仍要求最新基线。时间取目标分支的提交时间，抽查最近 300 个提交均由合入机器人生成且单调递增。代价是不能发现与窗口内其他合入之间的语义冲突，需由定时全量 UT 兜底。policy.json 更新 proof.py 摘要并新增该字段。

同日取消认可镜像 ID：分发镜像需要额外的存放和维护，且开发者拿不到镜像就无法签发证明。Dockerfile 移入 local-ut skill 的 assets，由开发者本机构建，标签取自文件摘要，内容不变即复用。摘要在构建时写入镜像并记入证明，策略升级为 v3，绑定 Dockerfile 摘要，不再绑定镜像 ID；`proof.py image` 子命令和 skill 的 `--image` 诊断参数随之删除。代价是 apt 系统包未锁版本，不同时间构建的镜像可能有小版本差异。上文策略 v2 与固定镜像的描述为历史过程。

## 验证记录

- 本地构建镜像：protocol_smoke.sh 在真实 Docker（arm64）中跑通首次构建和复用两种情形，均签发、发布证明，再由第二个容器验证、拒绝 11 类无效证明并模拟合入。夹具只含 1 个 UT，不代表 swarm 全量通过。
- 基线落后规则：框架测试 39 项、local-ut skill 测试 12 项通过。覆盖时限内外、多次合入、合并冲突、非主线基线、未配置时限及发布/拉取路径。ci_simulate.py 经正式 ci.sh 验证通过、拒绝 11 类无效证明并模拟合入；使用构造的证明，未在 Docker 中执行 UT，也未在真实流水线运行。

- 旧版 git 兼容：git 2.34.1 / Python 3.11 容器中框架测试 28 项通过。跨版本协议夹具（基线与源分支分叉且含重命名，真实执行 1 个 UT，不代表 swarm 全量）：git 2.54.1 生成证明，git 2.34.1 经 ci.sh 验证通过、拒绝 11 类无效证明并模拟合入。使用临时策略和本机已有镜像，未使用 policy.json 认可的 runner 镜像。
- 原生架构与策略 v2：框架定向行为测试 20 项通过（含资源前置校验和 subtest 兼容）。ARM64 双容器夹具真实执行 1 个 UT，证明发布、11 类拒绝场景与模拟合入全部通过；门禁耗时 0.070 秒，CI 总计 0.369 秒。记录位于 outputs/local-ut-protocol/20261221T074044Z-44440/e2e-result.json；此项仍不代表 swarm 全量 UT 验收。
- 原生定向复测：脱敏、自动审查、团队 fallback、IPC、冷恢复及框架共 1,000 项通过，耗时 66.08 秒，无 worker 崩溃。修复平台假设后，REA 配置测试文件 137 项全部通过，耗时 3.63 秒。
- 第一次原生全量尝试收集 38,082 个可执行用例及 5 个收集阶段跳过；运行中 Docker 的 32 GiB 虚拟磁盘耗尽，主动中止。11,300 通过、134 跳过、4 失败及 2,375 setup 错误；3 个失败来自上述平台假设，另 1 个失败及批量 setup 错误来自磁盘已满。无成功证明，CI 在 0.057 秒拒绝并确认主干不变。记录位于 outputs/local-ut-e2e/20261221T081649Z-45518/。随后只清理本任务旧诊断容器、诊断卷与不用的 AMD64 下载缓存，保留镜像和 ARM64 依赖。
- 第二次原生全量尝试：收集 38,083 个可执行用例及 5 个收集阶段跳过；19,281 通过、166 跳过后 gw0 退出，pytest 以 1 个 worker 崩溃错误结束（439.75 秒），无断言失败。memory.events 的 oom_kill 从 0 增至 1，确认这次退出为 OOM；Docker Desktop 配置内存 4 GiB，实际可用约 3.8 GiB。CI 在 0.060 秒拒绝无成功证明的模拟 PR，主干不变。记录位于 outputs/local-ut-e2e/20261221T082521Z-45991/。此证据不追溯认定旧 AMD64 运行的崩溃原因。
- 扩容后的完整全量运行：37,703 通过、385 跳过、2 失败，另有 34 个 subtest 通过，耗时 1,411.91 秒；两个 worker 均完成，无 worker 崩溃，oom_kill=0。两个失败即上述 ADX 模板和 TCP 夹具问题；CI 以 0.056 秒拒绝无成功证明的模拟 PR。记录位于 outputs/local-ut-e2e/20261221T083723Z-48005/。
- 最终候选定向合并复测：框架、REA、ADX 部署和 TCP 完成回执 4 个文件共 200 项通过，另有 8 个 subtest 通过，耗时 6.95 秒。正式统计器成功校验 200 个 testcase + 8 个 subtest = 208 个 JUnit 汇总计数。记录位于 outputs/local-ut-debug/targeted-final/。
- 随后的完整全量运行：37,708 通过、385 跳过、2 个 aiosqlite 线程生命周期错误，另有 34 个 subtest 通过，耗时 1,414.70 秒；ADX/TCP 原失败均通过，无 worker 崩溃、oom_kill=0。记录位于 outputs/local-ut-e2e/20261221T090837Z-52258/。
- SQLite 生命周期复测：最初 676 项通过但跟踪仍发现 1 条未释放连接；补充撤销相关文件后共定位到 13 条连接记录。修复后相关 6 个文件 194 通过、1 个既有条件跳过（15.71 秒），跟踪未再发现未关闭连接；两处原报错文件包括在复测范围。诊断插件仅保存在 outputs，不进入产品或正式运行器。
- 最后一轮全量按用户接受剩余风险的决定主动停止：中止前 5,451 通过、5 跳过，耗时 149.74 秒；未签发成功证明。记录位于 outputs/local-ut-e2e/20261221T094401Z-53410/。最终候选没有取得完整全量通过结果。
- 最终代码快速双容器协议验证通过：真实执行 1 个夹具 UT，按锁文件离线重建环境，生成并发布证明，再通过正式 CI 入口验证、拒绝全部 11 类无效证明并模拟合入。门禁 0.071 秒、CI 总计 0.391 秒，未安装产品依赖或重跑 UT。记录位于 outputs/local-ut-protocol/20261221T094720Z-53588/e2e-result.json。此项只验协议，不代表 swarm 全量通过。
- 框架定向行为测试：10 项通过，覆盖成功、source/base/fork 不匹配、摘要损坏、后续 suite 失败、worker 收集不一致、未认可框架、证据追加与历史保留，以及真实 xdist 收集阶段模块跳过。
- 协议夹具验证（不代表 swarm 全量 UT）：正式 ci.sh 入口验证成功，11 类无效证明均拒绝，模拟主干合入成功；门禁本身耗时 0.388 秒，整个协议模拟 2.037 秒。记录位于 outputs/protocol-smoke-mb43nywn/e2e-result.json。
- 双容器正向协议（真实执行一个夹具 UT，不代表 swarm 全量）：正式 local.sh publish 在首个容器执行 pytest、生成证明并先推证明再推代码；第二个容器通过正式 ci.sh 验证、拒绝 11 类无效证明并实际更新模拟 upstream/develop。门禁本身 1.913 秒，CI 阶段合计 7.675 秒，没有安装项目依赖或重跑 UT。记录位于 outputs/protocol-real-docker/e2e-result.json；可用 protocol_smoke.sh 重现。
- 打包后的 protocol_smoke.sh 再次通过同一真实双容器正向链路，门禁 1.666 秒、CI 总计 7.092 秒，11 类拒绝场景通过；模拟主干合入提交 00ed50b2af76c41a4d57f6d889cb94bf370214ef。记录位于 outputs/local-ut-protocol/20261214T143017Z-31186/e2e-result.json。
- 真实 swarm 全量尝试：源模拟提交 0c96b721b9f712875ab66e34d206e53ee9ae8a18，基线 066d830a649cccee6505edb92c505b0f8f2a4489。两个 worker 各收集 36,137 个可执行用例，另有 3 个收集阶段跳过。pytest 在 1,879.38 秒后以失败退出：8,057 通过、11 断言/超时失败、1 worker 崩溃错误、104 跳过；其余用例因禁止 worker 重启而未继续执行，不能声称完成全量验收。
- 失败涵盖团队 fallback 的 activation_calls 断言、脱敏处理超过 60 秒、真实 IPC worker 的 PID identity 异常及等待超时；gw0 在 permission cold fresh input 用例中崩溃，现有报告不足以确认该崩溃根因。不把这些现象全部归因为 QEMU，不修改业务代码或排除用例来生成绿灯。
- 真实失败链路：未生成成功 manifest 或证据分支，第二个 CI 容器以 1.310 秒的门禁校验拒绝该模拟 PR，主干保持原基线，CI 阶段合计 9.882 秒。报告、依赖、完整收集和日志保存在 outputs/local-ut-e2e/20261214T135019Z-19828/。
- 未执行格式化、静态检查、make check 或 make format。
- 文档索引同步工具曾生成大量与本次无关的历史索引变化，已恢复这两个生成索引；保留本次实施记录，未扩展修订索引工具。

## 上线边界

上述验证只操作本地临时 fork / upstream。变更通过 PR #12929 供检视；定向验证和最终协议链路通过，最终候选的完整全量验收尚未完成，真实远端流水线及保护规则尚未配置。实际平台需采用当前 source 的必需检查、批准框架/策略及镜像分发；本地模拟只覆盖 Git、容器与验证入口，不代表 GitCode API/权限配置已验收。
