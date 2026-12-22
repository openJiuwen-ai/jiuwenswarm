# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A command caller and three extension-defined JSON methods."""

from collections.abc import Mapping
import json
import math

from jiuwenswarm.extensions_v2.event_types.request_method import RequestMethodError
from jiuwenswarm.extensions_v2.event_types.server_run_command import ServerRunCommandResult


class RequestMethodDemo:
    def register(self, registrar) -> None:
        registrar.register_event_handler(
            "server.run_command", self.on_command, {"command": "request_method_demo"}, "user",
        )
        for method in ("example.sum", "example.echo", "example.session"):
            registrar.register_event_handler("request.method", self.on_method, {"method": method}, "user")

    async def on_command(self, event, ops, next_handler):
        name, separator, source = event.event_input.args.strip().partition(" ")
        try:
            args = json.loads(source) if separator else None
            result = {"value": await ops.request.method(name, args)}
        except json.JSONDecodeError:
            result = {"error": {"code": "INVALID_JSON", "message": "Arguments must be JSON"}}
        except RequestMethodError as failure:
            result = {"error": {"code": failure.code, "message": failure.message or failure.code}}
        return ServerRunCommandResult(text=json.dumps(result, ensure_ascii=False, allow_nan=False))

    async def on_method(self, event, ops, next_handler):
        request = event.event_input
        if request.method == "example.echo":
            return {"value": request.args}
        if request.method == "example.session":
            context = ops.session_context
            return {"value": {"session_id": None if context is None else context.session_id, "args": request.args}}
        if request.method == "example.sum":
            values = request.args.get("values") if isinstance(request.args, Mapping) else None
            if (not isinstance(values, (list, tuple)) or len(values) > 100
                    or any(not isinstance(value, (int, float)) or isinstance(value, bool) for value in values)):
                return {"error": {"code": "INVALID_VALUES", "message": "values must contain at most 100 numbers"}}
            try:
                total = sum(values)
            except (OverflowError, ValueError):
                return {"error": {"code": "INVALID_VALUES", "message": "The sum must be finite"}}
            if isinstance(total, float) and not math.isfinite(total):
                return {"error": {"code": "INVALID_VALUES", "message": "The sum must be finite"}}
            return {"value": {"total": total}}
        return await next_handler(event)


def create_extension():
    return RequestMethodDemo()
