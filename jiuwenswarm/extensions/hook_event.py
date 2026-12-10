from jiuwenswarm.common.schema.event_base import HookEventBase


class GatewayHookEvents(HookEventBase):
    """Gateway 和 AgentServer 交互事件

    这些事件定义了 Gateway 与 AgentServer 之间的消息传递生命周期。
    """

    scope: str = "gateway"

    GATEWAY_STARTED = HookEventBase.get_event("gateway_started")
    GATEWAY_STOPPED = HookEventBase.get_event("gateway_stopped")
    BEFORE_CHAT_REQUEST = HookEventBase.get_event("before_chat_request")


class AgentServerHookEvents(HookEventBase):
    """AgentServer 事件

    这些事件定义了 AgentServer 的内部事件。
    """

    scope: str = "agent_server"

    AGENT_SERVER_STARTED = HookEventBase.get_event("agent_server_started")
    AGENT_SERVER_STOPPED = HookEventBase.get_event("agent_server_stopped")
    BEFORE_CHAT_REQUEST = HookEventBase.get_event("before_chat_request")
    BEFORE_WS_SERVER_START = HookEventBase.get_event("before_ws_server_start")
    MEMORY_BEFORE_CHAT = HookEventBase.get_event("memory_before_chat")
    MEMORY_AFTER_CHAT = HookEventBase.get_event("memory_after_chat")
    BEFORE_SYSTEM_PROMPT_BUILD = HookEventBase.get_event("before_system_prompt_build")
    BEFORE_MODEL_HTTP = HookEventBase.get_event("before_model_http")
    BEFORE_MCP_HTTP = HookEventBase.get_event("before_mcp_http")
    IMAGE_ARTIFACT_POST_PROCESS = HookEventBase.get_event("image_artifact_post_process")
    ARTIFACT_POST_PROCESS = HookEventBase.get_event("artifact_post_process")
    ARTIFACT_NOTIFY = HookEventBase.get_event("artifact_notify")
    AGENT_RELOAD_CONFIG = HookEventBase.get_event("agent_reload_config")
