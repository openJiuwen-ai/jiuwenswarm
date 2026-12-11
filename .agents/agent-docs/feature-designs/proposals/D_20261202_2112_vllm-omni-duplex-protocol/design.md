---
id: D-20261202-2112-vllm-omni-duplex-protocol
type: D
title: 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用
slug: vllm-omni-duplex-protocol
stage: proposals
status: in-review
author: chickeyton
reviewers: []
created: 2026-12-02
updated: 2026-12-03
domain: protocol
modules:
- agent-runtime
- multimodal-duplex
- web-ui
- session-management
related: []
scope: 已登录的 Web 双工会话、模型协议适配、任务委托与队列管理
files: []
legacy_path: .agents/agent-docs/designs/proposals/D-20261202-2112-vllm-omni-duplex-protocol/design.md
legacy_module_refs:
- jiuwenswarm/extensions/video_duplex
- jiuwenswarm/channels/web/frontend/src/features/settings
- jiuwenswarm/runtime
module_note: 按文档描述的主要职责归类，原实现范围见 legacy_module_refs 和 files。
path_topic: vllm-omni-duplex-protocol
legacy_related:
- D-20261116-1104-duplex-tool-call-adapter
related_note: 原稿所列标识在当前仓库中未找到对应设计，保留原始引用待核实。
author_email: ngton2014@gmail.com
legacy_module_decisions:
  jiuwenswarm/extensions/video_duplex:
    disposition: mapped
    targets:
    - multimodal-duplex
    reason: 新增 multimodal-duplex，父级 agent-runtime，承接实时音视频双工会话、模型协议适配、工具调用桥接及配套界面和配置；通用工具调用协调器仍归 agent-runtime。
  jiuwenswarm/runtime:
    disposition: mapped
    targets:
    - agent-runtime
    - session-management
    reason: 包公开导出与 service.py 明确 AgentRuntime 为生命周期所有者；按每份文档的执行、插件运行和会话事务范围关联已有 agent-runtime/session-management，不把整个 runtime 根目录视为单一全局别名。
---

# 在 OmniModelProtocol 下接入 vLLM-Omni 双工与工具调用

用户在聊天中打开双工，说“请委托后台测量这个值”。模型可以继续接收声音，在后台任务完成后用实际测量值回答。这个场景有两个独立的成功条件：Jiuwen 只执行一次委托，vLLM-Omni 接纳这次调用的结果并完成续答。任务卡上的“已创建”只满足流程的第一步。

## 基线与取舍

JiuwenSwarm 基线为 `3b5f438ed`。GitCode #11152（`4128361cd`）将各模型的前端报文交给 `OmniModelProtocol`，保留共享麦克风、播放和聊天生命周期。#10512 的 `origin/tool_adapter` 分支已有受管 WebSocket、一次性票据、任务执行器和真实模型测试。替代 PR 复用这些后端行为和测试场景；旧分支在 `qwenOmniSession.ts` 另写的一套消息循环由新适配器接管。旧设计及其测试数字仅作历史依据。[旧 PR](https://gitcode.com/openJiuwen/jiuwenswarm/pull/10512) · [框架 PR](https://gitcode.com/openJiuwen/jiuwenswarm/pull/11152)

协议依据为上游仓库 `vllm-project/vllm-omni` 的 `f0e6d4ec7ba43449a6686a968c82c1603fd5eb3c`。模型插件给出的 capability 比文档中的静态模型列表更准确。Qwen3-Omni 声明 `declared/client_response_create`，Nemotron VoiceChat 声明 `declared/automatic`，两者对开场 `auto_response` 的要求也不同。[事件投影](https://github.com/vllm-project/vllm-omni/blob/f0e6d4ec7ba43449a6686a968c82c1603fd5eb3c/vllm_omni/engine/duplex/realtime_events.py) · [上游工具客户端](https://github.com/vllm-project/vllm-omni/blob/f0e6d4ec7ba43449a6686a968c82c1603fd5eb3c/vllm_omni/clients/tool_calls.py)

## 职责与接口

```mermaid
sequenceDiagram
    participant UI as Web 聊天 / VllmOmniDuplexProtocol
    participant GW as 扩展受管 WebSocket
    participant M as vLLM-Omni
    participant T as TaskService / Core
    UI->>GW: video.realtime.config，获取绑定会话的一次性票据
    UI->>GW: 打开同源媒体 WebSocket
    GW->>M: session.update（模型、工具、超时、上下文）
    M-->>GW: session.created / session.updated，生效能力
    GW-->>UI: duplex.ready
    UI->>GW: 音频 / 图像 / 用户文本
    GW->>M: 按协商能力投递输入
    M-->>GW: response.output_item.done（function_call）
    GW->>T: 限定 owner 和 scope，幂等提交
    T-->>GW: 终态业务结果
    GW->>M: conversation.item.create（function_call_output）
    M-->>GW: 带相同 item.id、call_id 的结果条目
    opt client_response_create 且上一响应及对应播放均已结束
        GW->>M: response.create
    end
    M-->>UI: 经网关返回实际回答的文本与音频
```

- 新增 `VllmOmniDuplexProtocol extends OmniModelProtocol`，由现有工厂按 `vllm_omni_ws` 装配。它描述浏览器与受管端点的握手、媒体、文本、播放回执及关闭报文。共享会话继续负责真实音频设备、VAD、消息展示、生命周期。协议扩展点使用缺省行为兼容千问和豆包，Node 测试的适配器发现与 Vite 一起更新。
- vLLM-Omni 的工具调用由受管端点编排。该端点发出上游会话配置，只接受浏览器媒体、用户输入及播放控制。Qwen 由浏览器通过 `onFunctionCall → video.qwen.tool` 转发调用，服务端执行工具，浏览器将回执传回模型。每个提供商使用一个入口，避免重复创建任务。
- `video.realtime.config` 从已认证请求解析 owner、会话和恢复上下文，返回同源 `/ws/video/vllm-omni` 短期单次票据。服务端从保存的设置解析上游和 Bearer 密钥，票据和上游密钥均从前端诊断中去除。设置页、连接测试、实际会话使用同一组配置和能力约束。

## 类继承与接口实现

### 浏览器端（TypeScript）

`VllmOmniDuplexProtocol` 是本次新增的子类。它与千问、豆包的适配器直接继承同一个抽象基类。`RealtimeProtocol` 持有一个 `OmniModelProtocol` 实例，由工厂根据提供商选择具体类型。

```mermaid
classDiagram
    direction TB
    class OmniModelProtocol {
        <<abstract>>
    }
    OmniModelProtocol <|-- QwenOmniProtocol
    OmniModelProtocol <|-- DoubaoOmniProtocol
    OmniModelProtocol <|-- VllmOmniDuplexProtocol
```

### 服务端（Python）

图中的 `Protocol` 指 `typing.Protocol`。实线空心三角表示显式继承，虚线空心三角表示具体类按方法签名满足对应协议。

```mermaid
classDiagram
    direction TB
    Protocol <|-- ToolCallAdapter
    Protocol <|-- ToolExecutor
    Protocol <|-- ToolExecution
    ToolCallAdapter <|-- ManagedToolCallAdapter
    ManagedToolCallAdapter <|.. VllmOmniToolAdapter
    ToolCallAdapter <|.. QwenRpcToolAdapter
    ToolExecutor <|.. QwenRpcToolExecutor
    ToolExecution <|.. QwenRpcToolExecution
    ToolExecutor <|.. JiuwenTaskExecutor
    ToolExecution <|.. JiuwenTaskExecution
```

两个入口都经 `ToolCallAdapter.normalize()` 解析输入，由 `ToolInvocation` 通过 `ToolExecutor.start()` 取得执行句柄，并负责等待与清理。Qwen 的输入是浏览器转发的 RPC 请求，返回原调用 ID 和任务受理回执；后台任务可在 RPC 结束后继续运行。vLLM-Omni 的输入为上游事件流，`ToolCallCoordinator` 额外使用 `ManagedToolCallAdapter` 管理去重、结果接纳、取消和续答。

## 握手、媒体与配置

沿用 #10512 的 `VIDEO_REALTIME_PROVIDER=vllm_omni_ws`、`VLLM_OMNI_REALTIME_URL`、`VLLM_OMNI_MODEL_NAME`、可选 `VLLM_OMNI_API_KEY` 和正数 `VLLM_OMNI_TOOL_TIMEOUT_S`（默认 120 秒）。主路径为 `ws(s)://host/v1/duplex`，兼容 `/v1/realtime?duplex=1`。保留反向代理路径，设置模型及 `autostart=0`，用一次显式更新打开会话。连接测试使用独立短会话，检查工具模式、续答策略和容量后释放连接。

默认使用手动提交模式；原生模型可通过部署配置选择 `auto_response=true`。先确定开场模式再建连，握手回显后再允许发送媒体。工具能力要求 `tool_mode=declared`、容量至少为声明数（`null` 表示不限）和两种受支持的续答策略之一。模型返回的会话 ID 必须稳定。无工具、容量不足或 `next_observation` 均报告配置不兼容。

| 场景 | 输入与输出 |
| --- | --- |
| 分轮语音 | 16 kHz 单声道 PCM16 编码为 base64。保存短前滚，在本地 VAD 结束说话后发一次 `input_audio_buffer.commit`；静音流不生成空轮次。 |
| 原生语音 | 连续送入音频，静音也维持模型时钟。由模型自动回复。只在声明支持时发送中断。 |
| 图像与文本 | 原生视频轨用音频 append 的裸 base64 `video_frames`；支持静态图像的分轮模型用 `input_image` 条目，限制驻留帧。用户文本按 `supports_text_only_turn` 开放。任务可独立携带用户提供的最新 JPEG。 |
| 播放与关闭 | 以 worklet 的实际 `playedMs` 和 `response_id` 形成 `playback.ack`。自然耗尽与人为截断分开处理；未播放部分不记入已播放。停止后关闭上游、清理进行中的调用。新连接以新一代身份开始。 |

## 工具契约

1. 服务端从 `realtime_tools.qwen_omni_tools(queue_manager=True)` 选取 `jiuwen_delegate`、`jiuwen_queue_manage` 两个 schema，展开为 `{type:"function", name, description, parameters}`，使用 `tool_choice:"auto"`。任务审批沿用原生卡片，队列管理也设置 `allow_answers=False`。
2. 唯一执行触发器为 `response.output_item.done` 的完整 `function_call` 条目。标准 `arguments.done` 缺少 name，delta、history 投影、重复 done 及 `duplex.function_call.suppressed` 均不能触发执行。解析对象参数并校验注册表，用原始 `call_id` 回模型，用连接代际、上游会话、调用 ID 派生业务命令，避免跨会话碰撞。
3. 每个连接同时接纳一个运行中的工具。第二个独立调用在繁忙时以 `function_call.cancel(reason="failed")` 结束；已见调用的重复投影直接丢弃。工具工作期间媒体读写继续。委托取得终态结果才回模型，队列管理返回操作回执。失败、超时与断开清理走原任务取消机制，已完成的外部副作用保留。
4. 每个输出分配独立 `event_id` 和 `item.id`。上游投影回相同 `function_call_output` 后才确认接纳；相关 `error.event_id`、`duplex.function_call.settled.event.call_id`、断线或超时会结束等待。迟到结果不得进入下一代。上游开场声明 `function_call_interrupt_policy=keep`，允许用户在等待任务时继续说话。
5. `automatic` 交给模型继续。对 `client_response_create`，等待当前响应终结及 `ack_only` 播放债务解除，合并已接纳的结果，预留一次续答后再发送裸 `response.create`。用户停止、播放截断和上游取消都要释放或清除对应等待；不可在收到音频 delta 时把字节数当作播放进度。

## 验收与交接

| 验收场景 | 判定证据 |
| --- | --- |
| 设置与发现 | 保存、重开、连接测试、真实路由及前端工厂指向同一提供商；空白可选密钥、旧环境配置和移除可选适配器分别覆盖，千问与豆包原测试仍通过。 |
| 握手与媒体 | 首次 ACK 前零媒体；分轮语音只 commit 一次，原生连续静音；图像载体与能力一致。播放回执带正确响应身份。启动错误、提前关闭能结束等待。 |
| 工具端到端 | 让真实 Qwen3-Omni 委托测量任务，受控 Core 动作返回提示中未提供的 17。独立读取任务库、外部写入记录、结果接纳事件和模型最终回答；验证 JPEG 随委托到达。 |
| 竞争与取消 | 同一调用多个投影只执行一次；两次 distinct 调用、拒绝、超时、取消、迟到、断开、相同 ID 新连接分别覆盖。自动续答不额外 create；客户端续答在完整播放确认前为零，之后为一。 |
| 测试环境 | L20X 工作区已有基础 venv、profile、模型目录和 canhazgpu。实测前激活指定环境并加载 profile，另建隔离环境。模型仓库的 editable 安装实际指向 vllm_omni_work；固定本设计的上游 SHA 并核对实际导入路径。源码、缓存、日志和临时文件限于用户工作区，仅在排队获配的 0–3 号 GPU 上执行。 |

实现阶段在插件后端测试、前端真实协议工厂与设置面板测试中保留证据。端到端结果须分别记录候选代码、上游提交、模型和外部动作替身；headless PCM 消费的结果只证明协议播放确认，不证明实体设备体验。

## 2026-12-02 设计自审

对照上游 `_function_call_done_events`、`realtime_session_payload` 所在投影模块、`DuplexToolRunner`，以及本仓 `openSocket`、`handleEvent`、`enqueueOperationResult` 和 worklet 的 drained/cleared 回调，自审确认了三处实现约束。

- 显式建连会依次收到 created、updated；浏览器只接收一次已校验的 ready，并且必须在共享会话的早退分支之前将完整能力交给适配器。
- 上游一次工具调用会派生多种投影。受管端点只消费完整 output item，浏览器只展示消息和媒体，避免构造第二个工具回执。
- Qwen3-Omni 需要显式提交或服务端 VAD，Nemotron 需要在首次更新中打开 auto_response。开场设置由部署指定，能力回显用于校验和选择后续输入、播放与续答策略。

本次为代码与协议自审；真实模型、浏览器和副作用验证留给实现阶段。

## 2026-12-03 评审修订

Qwen 与 vLLM-Omni 共用服务端工具适配和执行接口。共用的边界止于单次调用的运行与清理。Qwen 继续使用浏览器驱动的工具回执与任务通知；vLLM-Omni 等待最终任务结果和上游播放回执。当已接纳的结果因缺少播放确认而无法显式续答，网关在配置的工具超时后结束会话并报告错误。

实施记录 [F_20261202_2305_vllm-omni-duplex-protocol](../../../features/F_20261202_2305_vllm-omni-duplex-protocol.md)
