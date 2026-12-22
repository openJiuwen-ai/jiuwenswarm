# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Normalize request parameters, then consume the host's final snapshot."""

from collections.abc import Mapping
from dataclasses import replace
import json
import logging

from openjiuwen.core.events import Event

from jiuwenswarm.extensions_v2.event_types.chat_params import ChatParamsDenied, ChatParamsInput
from jiuwenswarm.extensions_v2.event_types.prompt_context import PromptContextBlock, PromptContextResult
from jiuwenswarm.extensions_v2.event_types.server_run_command import ServerRunCommandResult

logger = logging.getLogger("jiuwenswarm.extensions.example.chat_params")


def _mutable(value):
    if isinstance(value, Mapping):
        return {key: _mutable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_mutable(item) for item in value]
    return value


class ChatParamsExample:
    def register(self, registrar) -> None:
        registrar.register_event_handler("chat.params", self.on_params, {}, "user")
        registrar.register_event_handler("prompt.context", self.on_prompt, {}, "user")
        registrar.register_event_handler(
            "server.run_command", self.on_preview, {"command": "report_preview"}, "user",
        )

    async def on_preview(self, event, ops, next_handler):
        """Preview the confirmed options without rendering a prompt or calling a model."""
        params = await ops.request.params()
        report = params.get("example.report", {})
        preview = {key: report[key] for key in ("style", "max_items", "include_summary") if key in report}
        return ServerRunCommandResult(text=json.dumps(preview, ensure_ascii=False))

    async def on_params(self, event, ops, next_handler):
        params = _mutable(event.event_input.params)
        report = dict(params.get("example.report", {}))
        report.setdefault("style", "brief")
        report.setdefault("max_items", 5)
        report.setdefault("include_summary", True)
        if report["style"] not in ("brief", "detailed"):
            return ChatParamsDenied("EXAMPLE_REPORT_INVALID_STYLE")
        count = report["max_items"]
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 20:
            return ChatParamsDenied("EXAMPLE_REPORT_INVALID_COUNT")
        if not isinstance(report["include_summary"], bool):
            return ChatParamsDenied("EXAMPLE_REPORT_INVALID_SUMMARY")
        params["example.report"] = report
        result = await next_handler(Event("chat.params", ChatParamsInput(params=params)))
        logger.info("CHAT_PARAMS_READY session=%s request=%s", ops.session_context.session_id,
                    ops.session_context.metadata["request_id"])
        return result

    async def on_prompt(self, event, ops, next_handler):
        result = await next_handler(event)
        if not isinstance(result, PromptContextResult) or ops.session_context is None:
            return result
        metadata = ops.session_context.metadata
        report = metadata.get("chat_params", {}).get("example.report")
        if not report:
            return result
        report_style = report.get("style", "brief")
        max_items = report.get("max_items", 5)
        include_summary = report.get("include_summary", True)
        if metadata.get("language") in ("zh", "cn"):
            style = "简短" if report_style == "brief" else "详细"
            summary = "包含总结。" if include_summary else "不附加总结。"
            text = f"本次周报采用{style}风格，最多 {max_items} 项；{summary}"
        else:
            style = "brief" if report_style == "brief" else "detailed"
            summary = "Include a summary." if include_summary else "Do not add a summary."
            text = f"Use a {style} report with at most {max_items} items. {summary}"
        return replace(result, blocks=[*result.blocks, PromptContextBlock(name="example.report", text=text)])


def create_extension():
    return ChatParamsExample()
