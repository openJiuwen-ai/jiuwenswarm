# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Project native model answers into one AG-UI run's text message."""

from dataclasses import replace

from jiuwenswarm.common.schema.agent import AgentResponseChunk


class ApplicationTextStream:
    """Stream each model call's text once, including its final-only suffix."""

    def __init__(self) -> None:
        self._model_deltas: list[str] = []
        self._completed_model_text: str | None = None
        self._client_tools_started = False

    def project(self, chunk: AgentResponseChunk) -> AgentResponseChunk | None:
        payload = chunk.payload or {}
        kind = payload.get("event_type")
        if kind == "chat.llm_call_start":
            # A backend tool call may have streamed a preamble without an answer.
            self._model_deltas.clear()
            self._completed_model_text = None
        elif kind == "context.usage":
            if (
                payload.get("phase") == "post_call"
                and not payload.get("depth")
                and not payload.get("parent_invocation_id")
            ):
                # The native post-call event also delimits calls without the stream
                # event rail. The SDK can deliver the answer after this event.
                self._completed_model_text = "".join(self._model_deltas)
                self._model_deltas.clear()
        if kind == "chat.client_tool_request":
            self._client_tools_started = True
        if kind not in ("chat.delta", "chat.final"):
            return chunk

        content = payload.get("content", "")
        if not isinstance(content, str):
            return self._protocol_error(chunk, "host returned non-text output")
        if kind == "chat.final":
            streamed = self._completed_model_text or "".join(self._model_deltas)
            self._model_deltas.clear()
            self._completed_model_text = None
            if not content.startswith(streamed):
                return self._protocol_error(chunk, "final text conflicts with streamed output")
            content = content[len(streamed):]
        if not content:
            return None
        if self._client_tools_started:
            return self._protocol_error(chunk, "text output after client tool request")
        if kind == "chat.delta":
            self._completed_model_text = None
            self._model_deltas.append(content)
            return chunk
        # Gateway closes the message at the client-tool or execution boundary.
        return replace(chunk, payload={**payload, "event_type": "chat.delta", "content": content})

    @staticmethod
    def _protocol_error(chunk: AgentResponseChunk, message: str) -> AgentResponseChunk:
        return replace(chunk, payload={"event_type": "chat.error", "code": "HOST_PROTOCOL_ERROR", "error": message})
