# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Any, AsyncIterator

from openjiuwen.core.foundation.tool.base import Tool, ToolCard

from support import args_of, ticket_of, node_tools


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


class GenerateShotVideo(Tool):
    """One generation call for this member. A second call returns an error dict."""

    def __init__(self) -> None:
        timeout_s = float(node_tools().video_generate_timeout_seconds())
        super().__init__(
            ToolCard(
                id="generate_shot_video",
                name="generate_shot_video",
                description=(
                    "按票据和提示生成一次产物。服务端按节点调用对应的生成后端，"
                    "参考图、锁定项和画布媒体设置由服务端绑定。失败时返回字典，不抛异常。"
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "shot_ticket": {"type": "string"},
                        "prompt": {"type": "string"},
                        "reuse_history_attempt": {
                            "type": "string",
                            "description": "On explicit request to use an existing take, select its superseded_media ID. Reuses its original local video without a provider call.",
                        },
                        "replay_selected_version": {
                            "type": "boolean",
                            "description": "Only when the user explicitly requests replay of the selected original inputs. Use false for edits and ordinary regeneration.",
                        },
                        "duration_seconds": {
                            "type": "number",
                            "description": "这一镜的时长，秒",
                        },
                    },
                    "required": ["shot_ticket", "prompt"],
                    "additionalProperties": False,
                },
                call_timeout=timeout_s,
                parallel_safe=False,
            )
        )
        self._used = False

    def _failure(self, prompt: str, error: str) -> dict:
        return {
            "success": False,
            "video_uri": None,
            "sent_prompt": prompt,
            "prompt_source": "argument",
            "error": error,
        }

    def _reject(self, data: dict, prompt: str, error: str) -> dict:
        node_tools().note_rejection(data.get("shot_ticket"), "clip", "generate_shot_video", error)
        return self._failure(prompt, error)

    async def invoke(self, inputs: Any, **kwargs: Any) -> dict:
        del kwargs
        prompt = ""
        try:
            data = args_of(inputs)
            prompt = data.get("prompt") if isinstance(data.get("prompt"), str) else ""
            if data.get("__node_guard_reject__") == "generate_already_called" or self._used:
                self._used = True
                return self._reject(data, prompt, "generate_already_called")
            ticket = ticket_of(data)
            if ticket is None:
                return self._reject(data, prompt, "missing_shot_ticket")
            if not prompt.strip():
                return self._reject(data, prompt, "missing_prompt")
            self._used = True
            return await node_tools().generate_node_output(
                ticket,
                member="clip",
                prompt=prompt,
                duration_seconds=_seconds(data.get("duration_seconds")),
                replay_selected_version=data.get("replay_selected_version") is True,
                reuse_history_attempt=str(data.get("reuse_history_attempt") or ""),
            )
        except Exception as exc:  # noqa: BLE001
            return self._failure(prompt, str(exc))

    async def stream(self, inputs: Any, **kwargs: Any) -> AsyncIterator[dict]:
        yield await self.invoke(inputs, **kwargs)
