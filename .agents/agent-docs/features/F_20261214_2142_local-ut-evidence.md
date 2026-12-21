---
id: F_20261214_2142_local-ut-evidence
title: 本地全量 UT 证明与 fork 证据分支门禁
type: F
author: alan_cheng
author_email: chengshuo5@huawei.com
modules: []
files:
  - scripts/local_ut/
  - tests/unit_tests/scripts/test_local_ut_proof.py
designs: []
design_note: 方案在用户会话中确认，直接授权实现；无独立设计文档。
---

# 本地全量 UT 证明与 fork 证据分支门禁

## 范围与决策

本记录维护工程测试工具的实施事实，不改变产品运行时或业务模块契约。基于 upstream/develop `066d830a649cccee6505edb92c505b0f8f2a4489` 在 `codex/local-ut-proof` worktree 实现。

信任团队成员不主动造假，以源提交 Author/Committer 标记责任身份，不另设身份系统或强制签名。普通本地证明不提供对抗恶意提交者的执行认证。

本地框架使用固定 Linux amd64/Python 3.12 容器，从 Git bundle 构造干净合并代码，运行原 swarm-ut.sh full 模式的全量 tests/unit_tests。绑定源 SHA、目标基线、合并代码树、锁文件 blob、镜像 ID、框架和策略摘要、报告及完整 worker 收集；源/基线变化必须重跑。细节与命令以 scripts/local_ut/README.md 为维护位置。

证据推送到来源 fork 的 ut-evidence 独立历史，只追加且不强推；产品分支不写入证明。CI 验证器从受保护制品加载，使用平台 PR 事件取得来源和输入，读取证明并验明，不安装产品依赖、不重跑 UT。真实合入仍由平台最新提交门禁负责。

原子 skill 位于 local.md 仓库唯一的 .agents/skills/local-ut/，避免在产品仓库重复维护实体。用户调用授权本次证据提交和推送，不授权产品提交、创建真实 PR 或合入。

更新已有 PR 时，提前推送代码会使 CI 早于证明启动。原子指令采用本地提交后测试、先推证据分支、再推被测 feature SHA 的顺序；不新建产品提交、不自动强推。若代码已经提前推送，证明发布后需要重试原失败 CI。流水线应排除证据分支的产品构建触发。

## 实施与兼容

保留原脚本两个 worker、超时、调度、SQLite 替换及兼容安装；增加锁文件不变约束和完整执行记录。初始化、依赖或测试失败均不签发成功证明。证据有效期 90 天，不自动改写远端历史。

Docker HTTP Debian 镜像下载曾遇到 502，改为 HTTPS。Apple Silicon 上 amd64 QEMU 启动 uv 发生 SIGSEGV，实际验证设置 QEMU_GUEST_BASE=0x800000000000 后可启动；设置仅作用于工具镜像，不改宿主全局 Docker 配置。

## 验证记录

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

上述验证只操作本地临时 fork / upstream。当前变更提交为草稿 PR 供框架检视，全量验收尚未通过，真实远端流水线及保护规则尚未配置。实际平台需采用当前 source/base 的必需检查、批准框架/策略及镜像分发；本地模拟只覆盖 Git、容器与验证入口，不代表 GitCode API/权限配置已验收。
