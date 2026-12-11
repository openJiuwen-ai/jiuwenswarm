# vLLM-Omni 双工会话

在设置的全双工模型选择器中新增实时模型，提供商选择 **vLLM-Omni WebSocket**，填写部署模型名和 WebSocket 地址（例如 `ws://localhost:8000/v1/duplex`），按部署需要填写 API 密钥。保存后选中该实时模型，运行连接测试，然后打开新的聊天双工会话。实时模型由共享模型目录保存，密钥可留空；语音音色由上游部署决定。上游须支持两个声明式工具以及 `automatic` 或 `client_response_create` 续答。

部署也可设置 `VIDEO_LIVE_MODE=realtime`、`VIDEO_REALTIME_PROVIDER=vllm_omni_ws`、`VLLM_OMNI_REALTIME_URL`、`VLLM_OMNI_MODEL_NAME` 和可选的 `VLLM_OMNI_API_KEY`。兼容 `/v1/realtime?duplex=1`。默认按语音轮次提交；需要原生连续响应的部署可设置 `VLLM_OMNI_NATIVE_TURNS=true`。

请求后台工作时，模型可调用 `jiuwen_delegate`，通过 `jiuwen_queue_manage` 管理任务。审批在原生卡片上完成。每个连接同时执行一个工具，默认超时为 120 秒（`VLLM_OMNI_TOOL_TIMEOUT_S`），包含审批等待时间。断开会取消在途调用；重试前可在任务面板核对已有结果。
