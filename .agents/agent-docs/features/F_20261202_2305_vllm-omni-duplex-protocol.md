---
id: F_20261202_2305_vllm-omni-duplex-protocol
type: F
title: vLLM-Omni Web 双工与服务端工具执行
author: chickeyton
author_email: ngton2014@gmail.com
designs: [D-20261202-2112-vllm-omni-duplex-protocol]
modules: [jiuwenswarm/extensions/video_duplex, jiuwenswarm/runtime/tool_calls, jiuwenswarm/channels/web/frontend/src/features/settings]
files:
  - jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/vllmOmniDuplexProtocol.ts
  - jiuwenswarm/extensions/video_duplex/backend/duplex_session_bridge.py
  - jiuwenswarm/extensions/video_duplex/backend/duplex_task_executor.py
  - jiuwenswarm/extensions/video_duplex/backend/tool_adapters/vllm_omni.py
  - jiuwenswarm/runtime/tool_calls/coordinator.py
  - jiuwenswarm/extensions/video_duplex/backend/tool_adapters/qwen_rpc.py
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/experimental/VideoDuplexModelSettings.tsx
  - jiuwenswarm/extensions/video_duplex/tests/backend/test_vllm_omni_live.py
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
