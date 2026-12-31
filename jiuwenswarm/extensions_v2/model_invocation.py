"""Non-streaming invocation on the authorized attempt's model without agent history."""

import logging
from copy import deepcopy
from time import monotonic

logger = logging.getLogger(__name__)


def isolated_model(source):
    client = getattr(source, "model_client_config", None)
    if client is None:
        raise PermissionError("model cannot be isolated")
    model = type(source)(
        model_client_config=deepcopy(client), model_config=deepcopy(source.model_config)
    )
    if model is source:
        raise PermissionError("shared client")
    return model


def _authorize(ops):
    from openjiuwen.core.events.builtins.event_types.output_checkpoint import checked

    request = checked(ops)
    controller = request.controller
    if not request.background or not request.active:
        raise PermissionError("no authorized background model")
    request.validate(request.data.channel)
    return controller


async def invoke(ops, messages, *, stream=False, max_tokens=512):
    controller = _authorize(ops)
    if (
        stream is not False
        or type(max_tokens) is not int
        or not 1 <= max_tokens <= 2048
        or not isinstance(messages, list)
        or not 1 <= len(messages) <= 16
        or any(
            not isinstance(item, dict)
            or set(item) != {"role", "content"}
            or item["role"] not in ("system", "user", "assistant")
            or not isinstance(item["content"], str)
            for item in messages
        )
        or sum(len(item["content"]) for item in messages) > 65536
    ):
        raise ValueError("invalid model invocation")
    slots = controller.bus.output.slots
    if slots.locked():
        raise TimeoutError("background capacity exhausted")
    async with slots:
        started = monotonic()
        model = isolated_model(controller.llm)
        response = await model.invoke(
            messages=deepcopy(messages),
            model=controller.model,
            tools=None,
            max_tokens=max_tokens,
        )
        _authorize(ops)
        logger.info(
            "Background model completed in %.3fs, total_tokens=%s",
            monotonic() - started,
            getattr(response.usage_metadata, "total_tokens", None),
        )
        return {
            "content": response.content,
            "finish_reason": response.finish_reason,
            "usage": response.usage_metadata,
        }
