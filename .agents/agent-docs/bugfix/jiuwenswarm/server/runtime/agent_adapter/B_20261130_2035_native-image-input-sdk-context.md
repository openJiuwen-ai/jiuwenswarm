---
id: B_20261130_2035_native-image-input-sdk-context
title: 原生图片输入在 SDK 常驻任务交接时丢失
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/prompt
  - jiuwenswarm/agents/harness/common/rails
files:
  - jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py
  - jiuwenswarm/agents/harness/common/rails/multimodal_image_rail.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - tests/integration/test_native_image_input_sdk.py
  - tests/unit_tests/agents/harness/test_native_image_run_context.py
  - tests/unit_tests/agentserver/test_image_input_status.py
designs: []
design_note: 恢复已有原生图片输入契约，使用当前 SDK 的公开 RunContext 传递本轮资源，不新增配置、协议或独立设计。
---

# 原生图片输入在 SDK 常驻任务交接时丢失

## 现象与影响

关联 [Issue #7295](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7295)。在 `agent.work.normal` 会话同时上传 PNG 与 PDF，正文只用 `@路径` 引用 PDF，模型最终只处理 PDF 并表示没有图片。

未修复版本即使记录了图片提取成功和启用原生图片输入，首个真实模型请求仍没有图片内容块。将图片与 PDF 放在同一目录时，模型可能通过列目录再读取 PNG，偶然掩盖输入丢失；分目录夹具可稳定区分这两条路径。独立直接调用同一视觉模型可以识别同一 PNG 的校验码，排除了夹具本身和模型识图能力。

## 关联设计与当前契约

主模型支持图片、原生输入开启时，附件应进入当前模型窗口，无需用户再次提供图片路径。PDF 仍通过文档工具读取；工具装配、热更新和权限保持 [S_01_multimodal-tool-loading](../../../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_01_multimodal-tool-loading.md) 的现有边界。该规约不单独定义 SDK 异步任务传递细节，本次依据当前锁定 Core 的 `SendInputRequest.inputs`、`RunContext` 及 Rail 回调公开契约修复产品侧资源交接。

## 根因与修复决策

宿主先提取附件，将图片列表绑定到请求任务的 `ContextVar`，再移除内部 `_multimodal_image_files` 字段并执行 SDK `send_input`。SDK 的常驻 interaction supervisor 在请求绑定之前已经启动，入队的 work item 与其调度任务不会继承请求任务随后更新的 ContextVar。`MultimodalImageRail` 因此读到空列表；`RuntimePromptRail` 同时可能生成没有当前图片的提示。

在公共 prompt builder 中，将规范化后的本轮图片快照写入既有 `run.context.extra.jiuwenswarm_multimodal_image_files`。SDK 将 RunContext 随 work item 传到外层 Agent 及内层 ReAct 回调；两个 Rail 读取同一份调用上下文。保留 `run.kind`、会话/目标信息和已有 extra 值的类型，不修改调用方原字典。非原生路径及无图轮次显式携带空快照，屏蔽常驻任务可能继承的旧图片，并清理既有窗口 mutator。

保留进程内 Team 等调用方原有 ContextVar 兼容入口，优先使用明确的当前调用快照。未增加会话全局图片表，避免引入另一套清理和并发所有权；未把 base64 拼进纯文本提示，也未要求模型通过目录探索弥补缺失输入。不修改 Core/Gateway 依赖、E2A、权限或图片大小/MIME 限制。

## 回归证据与适用范围

Windows、Python 3.12，分别固定候选基线及依赖：

- develop：`4908055ae8e5d2548e3141c53ae20f560c8fb620`；Core `4f6a92b48f07da9b483f6eb3d6429c50aa1d3ca1`。
- releases/0.2.10：`902da6a0374d455fac30545a7585e80f2f95cc3a`；Core `0d95413363aa9ce2c0426399d64c808daff80685`。

新增 SDK 集成测试使用真实 `Runner -> DeepAgent.start -> send_input -> Rail -> 模型消息`，仅外部模型使用记录输入的测试实现。supervisor 先于图片绑定启动，断言第一轮最终模型消息中的图片字节；覆盖单图/多图、同一会话连续换图后纯文本清空、并发会话隔离。配套单测覆盖映射和类型化 RunContext、SDK 内层桥接、原始数据不变、非图片元数据类型保持、空快照及工具降级。

定向测试集合为上述新增测试、`test_image_input_status.py`、`test_image_routing_logging.py`：develop 49 项、release 37 项通过。新增首轮图片回归放到未修改基线上失败，实际图片列表为空，可区分修复前后。相邻回归单独与相同未修改基线对照，既有 steering 失败不计为本次通过结果。

真实验收通过 WebSocket 执行 `session.create(mode="agent.work.normal")`、混合 PNG/PDF 的 `chat.send`，正文只引用 PDF，等待 `chat.processing_status.is_processing=false`。沿实际 Gateway、Front、常驻 Worker 调用真实 Qwen3.8-Flash；透明代理只记录图片哈希及请求结构。两个分支首次 provider 请求都包含原 PNG（SHA256 `addcaf535c2c5a6aacbe63d3cb2b8130b6f2cfdb773f3bb02775eecdb7e6d36d`），最终回复同时包含图片独有的 `NOV30-H72K9` 和 PDF 正文。该结论不依赖模型再次查找 PNG 路径。服务正常停止后，核对本次进程、端口及 Worker IPC 均已释放。

## 防错模式与资料同步

进入已经启动的异步任务或队列时，请求资源应随工作项显式传递；ContextVar 只能证明当前任务的绑定，不能证明常驻消费任务收到资源。每轮应同时定义有资源与空资源的语义，防止旧窗口复用。本次以真实 SDK 回归保护该约束，并同步中英文 `multimodal-model-settings.md` 和受管文档索引。

## 遗留与后续

真实验收使用等价生成的 PNG/PDF 夹具，没有取得 issue 原始附件或事故版本的 Linux 安装包；不将 Windows 源码实测等同于原始发布包验收。远端 CI 与其他平台仍需按 PR 执行结果确认。
