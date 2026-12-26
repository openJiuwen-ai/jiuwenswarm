---
id: S_01_vllm-omni-duplex
title: vLLM-Omni 受管双工会话与工具调用契约
type: S
author: chickeyton
author_email: ngton2014@gmail.com
modules: [jiuwenswarm/extensions/video_duplex, jiuwenswarm/runtime/tool_calls, jiuwenswarm/common]
files:
  - jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/vllmOmniDuplexProtocol.ts
  - jiuwenswarm/extensions/video_duplex/backend/duplex_session_bridge.py
  - jiuwenswarm/extensions/video_duplex/backend/tool_adapters/vllm_omni.py
  - jiuwenswarm/extensions/video_duplex/backend/duplex_task_executor.py
  - jiuwenswarm/runtime/tool_calls/coordinator.py
  - jiuwenswarm/extensions/video_duplex/backend/settings.py
  - jiuwenswarm/extensions/video_duplex/frontend/VideoLivePanel/realtimeDuplexSession.ts
  - jiuwenswarm/common/multimodal_models.py
  - jiuwenswarm/common/multimodal_store.py
  - jiuwenswarm/extensions/video_duplex/extension.py
---

# vLLM-Omni 受管双工会话与工具调用契约

## 连接与能力

提供商标识为 `vllm_omni_ws`。设置包括上游 WebSocket URL、部署模型和可选密钥。配置 RPC 根据调用者身份和会话范围签发 30 秒内有效的一次性票据。浏览器连接 `/ws/video/vllm-omni`，密钥随网关到上游的握手发送。票据兑换后和插件关闭后均失效。

模型配置由共用实时模型目录保存和选取；部署模型与 WebSocket 地址必填，API key 可为空。已有环境变量配置可在首次目录迁移时导入。运行时按所选模型的最新连接信息投影上游设置，设置回显不返回密钥。连接探测和正式连接均接受 `session.created` 或 `session.updated` 确认，并校验相同工具能力。

选取不存在的模型或目录读取失败时，设置 RPC 返回 `BAD_REQUEST`，payload 保留目录错误码和本地化键（`message_key`、`detail_key`），不修改当前选取和持久化设置。

网关以 `autostart=0` 打开双工连接，发送模型、音频格式和工具声明。上游须支持声明式工具、两个工具槽位和可识别的续答方式。浏览器收到 `duplex.ready` 后按能力选择输入。分轮模式发送 16 kHz PCM16 和每轮一次的 commit；原生模式持续发送 PCM。视频帧或替代的图像消息按能力发送。播放进度来自实际执行的 worklet，回执按响应 ID 归属。

## 工具与任务状态

| 输入或状态 | 网关行为 |
| --- | --- |
| 完整的 `response.output_item.done` | 仅接收 `function_call`；同一次调用的参数片段与重复投影不会再次执行。JSON 参数错误且 ID 有效时，仅终止此调用。 |
| `jiuwen_delegate` 或 `jiuwen_queue_manage` | 在已绑定的 owner 和 scope 内运行；审批答复保留原生交互路径。任务命令的去重标识包含上游会话、连接代次和调用 ID。 |
| 挂起或并发 | 执行与媒体收发独立；单连接同时执行一个调用。并发的额外调用返回失败，超时默认 120 秒。 |
| 任务成功 | 发送含相同 call_id 的 `function_call_output`，等待模型服务回显匹配的 item ID 和 call_id。 |
| 结果已接纳 | automatic 由服务端续答；client_response_create 在原应答结束且所需播放确认到齐后才允许显式续答。 |
| 调用结算、超时、会话断开或归档 | 取消对应的本地在途工作并抑制迟到的结果和续答；已结算 ID 在该连接的有界记录中保留。 |

浏览器可提交媒体、能力允许的用户文本或打断、播放回执和停止命令。工具声明、执行结果与主动续答由网关产生。

受管队列管理的嵌套模型不能调用任务审批或表单答复工具：工具目录和执行前校验共同限制，调用去重包含该权限模式。云端原有队列入口保持其答复能力。

上游 `response.done` 的 `cancelled` 状态按取消事件处理，立即清空对应响应的待播放音频。共享会话保留有界取消记录，忽略该响应迟到的音频；旧响应的取消和终止事件不得清空新响应的播放。

## Qwen 与 vLLM-Omni 的执行边界

`video.qwen.tool` 和受管 WebSocket 共用 `ToolCallAdapter`、`ToolExecutor`、`ToolExecution` 及单次调用的 `ToolInvocation`。Qwen 与使用同一 RPC 的豆包保持原调用 ID、保存的会话权限、任务受理回执、队列与表单行为。浏览器转发请求并向模型提供回执，Jiuwen 任务服务执行操作。选择 vLLM-Omni 时，该 RPC 拒绝调用；受管适配器只允许会话声明的两个工具。

上游省略工具数量上限时，按声明式工具及续答能力握手；显式上限必须容纳声明的工具。响应生成结束后仍等待所需的播放确认。若已接纳工具结果且等待播放阻塞显式续答超过配置的工具超时，网关报告会话错误并清理。任务返回 unknown 时结束该调用，不重复提交任务。
