# vLLM-Omni duplex sessions

Add a realtime model from the full-duplex model selector and choose **vLLM-Omni WebSocket**. Enter the served model name and WebSocket URL, such as `ws://localhost:8000/v1/duplex`. Supply an API key if required. Save and select that model, test the connection, and open a new duplex session. Realtime models use the shared model catalogue; the key may be empty and the upstream deployment controls the voice. The deployment must support two declared tools and either automatic or client-requested continuation.

For managed installations use `VIDEO_LIVE_MODE=realtime`, `VIDEO_REALTIME_PROVIDER=vllm_omni_ws`, `VLLM_OMNI_REALTIME_URL`, `VLLM_OMNI_MODEL_NAME`, and optionally `VLLM_OMNI_API_KEY`. The `/v1/realtime?duplex=1` alias is also supported. The default uses committed speech turns. Set `VLLM_OMNI_NATIVE_TURNS=true` for deployments that require continuous native responses.

The model can delegate background work with `jiuwen_delegate` and manage tasks with `jiuwen_queue_manage`. Use the on-screen card for approvals. Each connection runs one tool at a time. The default 120-second timeout (`VLLM_OMNI_TOOL_TIMEOUT_S`) includes approval wait time. Disconnecting cancels in-flight calls. Check the task panel before retrying.
