---
id: F_20261202_2305_vllm-omni-duplex-protocol
type: F
title: vLLM-Omni Web 双工与服务端工具执行
author: chickeyton
author_email: ngton2014@gmail.com
designs: [D-20261202-2112-vllm-omni-duplex-protocol]
modules: [jiuwenswarm/extensions/video_duplex, jiuwenswarm/runtime/tool_calls, jiuwenswarm/common, jiuwenswarm/channels/web/frontend/src/features/settings]
files:
  - jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/vllmOmniDuplexProtocol.ts
  - jiuwenswarm/extensions/video_duplex/backend/duplex_session_bridge.py
  - jiuwenswarm/extensions/video_duplex/backend/duplex_task_executor.py
  - jiuwenswarm/extensions/video_duplex/backend/tool_adapters/vllm_omni.py
  - jiuwenswarm/runtime/tool_calls/coordinator.py
  - jiuwenswarm/extensions/video_duplex/backend/tool_adapters/qwen_rpc.py
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/experimental/VideoDuplexModelSettings.tsx
  - jiuwenswarm/extensions/video_duplex/tests/backend/test_vllm_omni_live.py
  - jiuwenswarm/extensions/video_duplex/tests/backend/test_vllm_omni_tool_adapter.py
  - jiuwenswarm/extensions/video_duplex/tests/backend/test_task_diagnostics.py
  - jiuwenswarm/common/multimodal_models.py
  - jiuwenswarm/common/multimodal_store.py
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/RealtimeModelDialog.tsx
  - jiuwenswarm/extensions/video_duplex/extension.py
path_time: '23:05'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261202_2305_vllm-omni-duplex-protocol.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: vllm-omni-duplex-protocol
path_date: '2026-12-02'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261202_2305_vllm-omni-duplex-protocol.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 1cb8aa9d8241b428d6b5f972f88f21367b6bf0b3
  migration_sha256: 97e6ab13edcec6b8dcf07a99edead48042d709fbb583d7ea315b9b0cdbf1a558
- migration_source: .agents/agent-docs/features/F_20261202_2305_vllm-omni-duplex-protocol.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 1cb8aa9d8241b428d6b5f972f88f21367b6bf0b3
  migration_sha256: 97e6ab13edcec6b8dcf07a99edead48042d709fbb583d7ea315b9b0cdbf1a558
migration_source: .agents/agent-docs/features/F_20261202_2305_vllm-omni-duplex-protocol.md
migration_revision: c00546704a147e0364155407a446d2f5a50cdf01
migration_blob: 1cb8aa9d8241b428d6b5f972f88f21367b6bf0b3
migration_sha256: 97e6ab13edcec6b8dcf07a99edead48042d709fbb583d7ea315b9b0cdbf1a558
---

# vLLM-Omni Web 双工与服务端工具执行

在 JiuwenSwarm 基线 `3b5f438ed` 上用 `VllmOmniDuplexProtocol` 接入 #11152 的工厂与共享音视频会话。配置页保存部署名、WS 地址及可选密钥。网关凭一次性票据绑定调用者和任务范围，执行委托和队列管理；同一响应的完成事件和播放回执共同决定显式续答时机。原生连续响应可在部署环境中开启。协议约束见 [当前契约](../specs/jiuwenswarm/extensions/video_duplex/S_01_vllm-omni-duplex.md)。

## 验证结果

实机使用 L20X 的 GPU 1、2，由 canhazgpu 分配。验证记录保存在独立任务目录中。加载工作区 venv 和 profile 后，应用与模型分别使用任务专属 venv。应用基线与三个 Git 依赖按仓库锁定提交取源，应用代码覆盖本次候选。模型端从用户指定的 vLLM-Omni 提交 `f0e6d4ec7ba43449a6686a968c82c1603fd5eb3c` 以 editable 方式导入，使用本地 Qwen3-Omni-30B-A3B-Instruct 权重。CPFS 上首次预热产生缓存竞争，重试时为 worker 分开缓存目录。

| 范围 | 结果与证据 |
| --- | --- |
| 真实模型 `/v1/duplex` | 1 项通过。独立记录 1 次 Core 测量动作、JPEG 随委托到达、1 个完成任务、工具输出被接纳。最终回答为 “The measured test value is 17 degrees.”。见任务目录 `live-duplex/` 下的 `e2e-evidence.json`、`tool-executions.jsonl`、`tasks.sqlite` 和 `protocol-events.json`。 |
| 兼容入口 `/v1/realtime?duplex=1` | 同一端到端用例另行执行并通过，记录在 `live-alias/`。两个入口均使用受控 Core 动作返回数值 17，模型使用真实推理，headless 客户端消费 PCM 并回执。 |
| 后端协议、连接、票据 | 56 项通过。覆盖两种续答方式、调用去重、非法参数、结果接纳、取消清理、提供商缺失与单次票据。见 `provider-final.log`。 |
| 前端 | 双工套件 210 项通过；设置和双语资源 12 项通过。Vite 生产构建通过。独立 Edge 组件测试在模拟设置 RPC 上从空白配置选择提供商、保留空密钥、保存、重载并打开已保存的模型。按 1100 与 390 像素视口检查设置对话框。 |
| 扩展后端全量 | 761 项通过、8 项失败、1 项默认跳过（实机用例另行运行）。相同基线复现任务栏用例 2 项、文件历史 1 项、登录凭据队列 4 项；历史重试顺序的另 1 项在基线上重复三次，2 次失败、1 次通过。详见 `backend-final.log`、`backend-base.log`、`title-base-*.log`。 |
| 任务全双工前端回归 | 71 项通过；原始基线和候选均在 `designerDuplex.test.mjs` 打包时失败，sessionStore 测试替身缺少 `isModelCatalogPending` 导出。 |

实机验证覆盖 Qwen3-Omni 的显式续答；automatic 模式使用协议测试覆盖。交互测试使用浏览器设置组件和模拟 RPC，实机端到端使用无界面媒体端；实体麦克风、扬声器和摄像头体验留待设备验证。模型服务已停止，GPU 1、2 的占用经核对已释放。

## 评审与共享执行接口

首版协议、网关、执行器与实机用例随本 PR 的 `a14cda1a0` 提交交付。上表记录该版实现的验证，类图由后续文档提交补充。评审后，Qwen 的浏览器 RPC 与 vLLM-Omni 受管会话共用服务端的调用、等待及清理接口。各入口分别保留受理回执或最终工具结果的交付时机。网关对下行突发消息施加背压，工具容量缺省、缺失播放确认及未知任务终态均有定向回归用例。

在 `c6230097f` 上，相关后端用例 70 项、双工前端用例 211 项全部通过。L20X 上再次分别运行两个 vLLM-Omni 端点的实机用例，两次均通过，证据保存在任务目录的 `review-e2e-duplex/` 和 `review-e2e-realtime/`。Qwen 云端入口的验证覆盖浏览器 RPC 和 Jiuwen 后端，未连接云端模型。扩展后端及相邻单测共 790 项通过、8 项失败、1 项默认跳过，详见 `review11604-finalall.log`。其中 7 项失败已在基线复现，另一项是跨进程 JSONL 轮转用例。

## 2026-12-07 合并与评审修复

PR #11604 先合入 `develop` 的 `20a42f3e376dac73f368f0dea03ae9e02cf75c3b`，合并提交为 `63301b1e394c24779e0977b8170513c5767b99c3`，后续 CI 与测试隔离修复为 `8be617afe`；交付整理时再合入 `46017d7e7f1903a04de8b6f74381aa18e9d6c163`。上游没有 main 分支，使用 PR 实际目标 develop。上游将共享媒体会话迁至 `realtimeDuplexSession.ts`，保留 Qwen 兼容导出；本次将受管双工扩展迁至共享实现。模型设置沿用上游共用目录，新增 vLLM-Omni 提供商、可选密钥、旧配置导入及实时选取投影。

未解决评审的两项问题分别是实际 `VideoSearchManager` 不接受 `allow_answers`，以及提供商取消响应后仍可能播放缓存音频。前者补齐真实管理器和嵌套队列的权限传递、工具过滤与执行前校验，并将权限模式纳入去重签名；后者规范化取消终态并保留有界响应取消记录。回归覆盖真实管理器调用链、拒绝伪造答复操作，以及旧音频、旧取消不影响新响应。

通过 OpenLibing 只读 REST 查询核对 CI 的具体诊断，修正 import 顺序、父子例外重复捕捉、无状态适配方法的 staticmethod 声明、长行和多行推导式，并让新增管理器测试使用公开 service 属性。没有运行本地格式化或静态检查工具。

本轮验证与前述历史结果分开记录。服务器使用独立候选目录和 venv，按最新基线锁定的 Core `15aacd524`、Gateway `1055ba299`、E2A `151460040` 和 runtime foundation `70548ece1` 安装依赖；GitCode 下载受到 HTTP 418 阻断时仅将传输切换到相同提交的 GitHub 镜像。模型源码为独立 editable 的 vLLM-Omni `f0e6d4ec7`，使用 vLLM 0.34 的 V2 runner 和已缓存的 Qwen3-Omni-30B-A3B-Instruct 权重，由 canhazgpu 分配 GPU 0、2。

| 本轮范围 | 实际结果 |
| --- | --- |
| 定向后端与模型目录 | 319 项通过；包含真实 VideoSearchManager、嵌套权限、配置投影、迁移、连接及协议回归。 |
| 扩展后端全量及相邻目录测试 | 最终 808 项通过、0 失败、1 项默认跳过。实机用例在下一行独立执行。 |
| 两个真实模型入口 | `/v1/duplex` 与 `/v1/realtime?duplex=1` 各通过 1 项。两次均独立核对 JSONL 中仅一次数值 17 的执行、SQLite 完成状态、JPEG 委托与上游结果接纳，模型回答均为 “The measured test value is 17 degrees.”。 |
| 前端 | 共享媒体、vLLM 协议和模型对话框共 267 项、相邻媒体 43 项、双语资源 7 项全部通过。Vite 最终生产构建通过。 |

首轮组合回归暴露设置测试没有还原生产配置投影直接写入的环境变量，导致后续目录用例导入额外模型；补齐测试隔离后同组 319 项通过。全量的唯一剩余失败来自既有多进程 JSONL 测试：子进程在竞争创建工作区兼容软链时退出，还没有执行被测日志写入。相关生产路径、日志函数和测试主体相对上游未变；仅在测试启动并行写入前完成一次子进程导入初始化，最终全量通过，不修改生产迁移逻辑。

证据位于测试任务目录 `<workspace>/pr11604-review-20261207/`，包括 `targeted-ci-fixes.log`、`full-backend-bot-fix.log`、`e2e.log` 以及 `e2e-duplex/`、`e2e-realtime/` 下的 JSON、JSONL 和 SQLite。两个未解决评审讨论已分别回复修复与回归依据并解决。模型进程已停止，canhazgpu 预约和 GPU 0、2 的显存占用已核对释放。本轮沿用 headless 媒体端与受控 Core 动作边界，未新增实体设备或云端模型验证。

交付时将真实队列管理器用例并入既有 `test_vllm_omni_tool_adapter.py`，不删减回归场景；撤回文档同步工具造成的无关 bugfix 索引清理，使 PR 保持 50 个变更文件。CI 的静态检查、打包与 Ruff 已通过；新一轮 UT 标记失败时，公开及下载的报告仍标识旧提交 `63301b1e3`、33285 通过、287 跳过和 0 失败，不能据此推断新一轮失败根因，需核对对应作业日志。

bot 对 `8be617afe` 的复检结论为 PASS，无 Must Fix、Should Fix 或 Nice to Have。用户要求一并处理 bot 意见后，对报告风险说明中的既有设置 RPC 缺口补充修复：`MultimodalError` 不继承 `ValueError`，现在单独捕获并返回 `BAD_REQUEST`，保留目录错误码和本地化键；回归分别覆盖模型已删除和目录读取失败，核对原环境选择与配置文件不被改写。两项定向回归通过，合并 `46017d7e7` 后的完整套件为 808 通过、1 默认跳过。

- [关联设计 D-20261202-2112-vllm-omni-duplex-protocol](../designs/proposals/D_20261202_2112_vllm-omni-duplex-protocol/design.md)
