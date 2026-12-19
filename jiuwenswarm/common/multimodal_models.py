# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Multimodal catalogue rules, independent of transport and persistence."""

from copy import deepcopy
import re
from typing import Any
from uuid import UUID

CAPABILITIES = ("vision", "audio", "video", "visual_gen", "video_gen")
UNDERSTANDING = CAPABILITIES[:3]
PURPOSES = {tool: "understanding" if tool in UNDERSTANDING else "generation" for tool in CAPABILITIES}
CONNECTION_FIELDS = ("provider", "protocol", "api_base", "api_key", "model_name")
UNDERSTANDING_FIELDS = ("endpoint_profile", "vendor_key", "plan", "context_window_tokens")
MAX_SAFE_INTEGER = 9007199254740991


class MultimodalError(Exception):
    """A public error whose payload never includes connection values."""

    def __init__(self, code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.payload = {"code": code, "message_key": f"settingsPanel.multimodal.errors.{code}", **(details or {})}


def config_read_error(field: str, key: str = "invalid", **details: Any) -> MultimodalError:
    """Build a catalogue error naming the broken field, never a connection value."""
    entry: dict[str, Any] = {"field": field, "key": key}
    entry.update({name: value for name, value in details.items() if value is not None})
    return MultimodalError("MM_CONFIG_READ_FAILED", {"field_errors": [entry]})


def describe_error(error: MultimodalError) -> str:
    """Render one log line: ``<code>: <field> [<reason>] ...`` without secrets."""
    entries = error.payload.get("field_errors")
    parts: list[str] = []
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            text = str(entry.get("field") or "multimodal")
            key = entry.get("key")
            if isinstance(key, str) and key not in ("", "invalid"):
                text += f" [{key}]"
            if "model_id" in entry:
                text += f" model_id={entry['model_id']}"
            if "actual" in entry:
                text += f" actual={entry['actual']}"
            if "missing" in entry:
                text += f" missing={entry['missing']}"
            parts.append(text)
    return f"{error.code}: " + "; ".join(parts) if parts else str(error.code)


def valid_model_id(value: Any) -> bool:
    if not isinstance(value, str) or not value.startswith("mm_"):
        return False
    try:
        parsed = UUID(value[3:])
        return parsed.version == 4 and str(parsed) == value[3:]
    except ValueError:
        return False


def _length(value: str) -> int:
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def _valid_capabilities(caps: Any, purpose: Any) -> bool:
    if purpose == "realtime":
        return caps == [] or (isinstance(caps, list) and "realtime" in caps
                              and all(cap in ("realtime", "realtime_vision") for cap in caps)
                              and len(set(caps)) == len(caps))
    if not isinstance(caps, list) or not caps:
        return False
    if any(not isinstance(cap, str) or PURPOSES.get(cap) != purpose for cap in caps):
        return False
    return len(set(caps)) == len(caps)


def validate_model(model: Any) -> dict[str, Any]:
    """Validate new edits; deliberately never used to validate migrated fields."""
    errors = []

    def invalid(field: str, key: str = "invalid") -> None:
        errors.append({"field": field, "key": key})

    if not isinstance(model, dict):
        raise MultimodalError("MM_VALIDATION_FAILED", {"field_errors": [{"field": "model", "key": "invalid"}]})
    result = deepcopy(model)
    if set(result) - {"model_id", "display_name", "purpose", "capabilities", "connection"}:
        invalid("model")
    if not valid_model_id(result.get("model_id")):
        invalid("model_id")
    name = result.get("display_name")
    if not isinstance(name, str) or not 1 <= _length(name.strip()) <= 100:
        invalid("display_name")
    else:
        result["display_name"] = name.strip()
    purpose = result.get("purpose")
    if purpose not in ("understanding", "generation", "realtime"):
        invalid("purpose")
    caps = result.get("capabilities")
    if not _valid_capabilities(caps, purpose):
        invalid("capabilities")
    else:
        allowed_caps = ("realtime", "realtime_vision") if purpose == "realtime" else CAPABILITIES
        result["capabilities"] = [tool for tool in allowed_caps if tool in caps]
    connection = result.get("connection")
    if not isinstance(connection, dict):
        invalid("connection")
        connection = {}
    allowed = CONNECTION_FIELDS + (UNDERSTANDING_FIELDS if purpose == "understanding" else ())
    if purpose == "realtime":
        allowed += ("voice",)
    if set(connection) - set(allowed):
        invalid("connection")
    protocol = connection.get("protocol")
    optional_credentials = purpose == "generation" and isinstance(protocol, str) and protocol.strip() == "vllm-omni"
    for field, maximum in (
        ("provider", 100), ("protocol", 100), ("api_base", 512), ("api_key", 2048), ("model_name", 100),
    ):
        value = connection.get(field, "")
        if not isinstance(value, str):
            invalid(f"connection.{field}")
            continue
        value = value.strip()
        optional = (optional_credentials and field in ("api_key", "model_name")) or (
            purpose == "realtime" and connection.get("provider") == "vllm_omni_ws" and field == "api_key"
        )
        if _length(value) > maximum or (not optional and not value):
            invalid(f"connection.{field}")
        elif field == "api_base" and not re.match(
            r"^wss?://" if purpose == "realtime" else r"^https?://", value, re.IGNORECASE,
        ):
            invalid("connection.api_base")
        else:
            connection[field] = value
    if purpose == "realtime":
        from urllib.parse import urlsplit

        try:
            endpoint = urlsplit(connection.get("api_base", ""))
            valid_endpoint = bool(endpoint.hostname) and not endpoint.username and not endpoint.password
        except (TypeError, ValueError):
            valid_endpoint = False
        if not valid_endpoint:
            invalid("connection.api_base")
        if connection.get("provider") not in {"qwen_omni", "doubao", "vllm_omni_ws"}:
            invalid("connection.provider")
        if connection.get("protocol") != "realtime":
            invalid("connection.protocol")
        voice = connection.get("voice", "")
        if not isinstance(voice, str) or _length(voice) > 100:
            invalid("connection.voice")
    if purpose == "understanding":
        if connection.get("protocol") != "openai":
            invalid("connection.protocol")
        for field in UNDERSTANDING_FIELDS[:-1]:
            if not isinstance(connection.get(field, ""), str):
                invalid(f"connection.{field}")
        tokens = connection.get("context_window_tokens", 262144)
        if type(tokens) is not int or not 1 <= tokens <= MAX_SAFE_INTEGER:
            invalid("connection.context_window_tokens")
        else:
            connection["context_window_tokens"] = tokens
    elif connection.get("protocol") == "modelark":
        api_base = connection.get("api_base")
        match = re.fullmatch(r"https://ark\.[\w-]+\.(?:volces\.com|bytepluses\.com)(/.*)?",
                             api_base.rstrip("/"), re.IGNORECASE) if isinstance(api_base, str) else None
        if not match or match[1] not in (None, "/api/v3"):
            invalid("connection.api_base")
    result["connection"] = connection
    if errors:
        raise MultimodalError("MM_VALIDATION_FAILED", {"field_errors": errors})
    return result


def validate_catalogue(state: Any) -> None:
    """Check stored identity/references and name the exact broken field."""
    if not isinstance(state, dict):
        raise config_read_error("multimodal", "type", expected="mapping",
                                actual=type(state).__name__)
    schema_version = state.get("schema_version")
    if type(schema_version) is not int:
        raise MultimodalError("MM_UNSUPPORTED_SCHEMA", {"field_errors": [
            {"field": "multimodal.schema_version", "key": "type", "expected": "integer",
             "actual": type(schema_version).__name__},
        ]})
    if schema_version != 1:
        raise MultimodalError("MM_UNSUPPORTED_SCHEMA", {"field_errors": [
            {"field": "multimodal.schema_version", "key": "unsupported", "actual": schema_version},
        ]})
    models, tools = state.get("models"), state.get("tools")
    if not isinstance(models, list):
        raise config_read_error("multimodal.models", "type", expected="list",
                                actual=type(models).__name__)
    if not isinstance(tools, dict):
        raise config_read_error("multimodal.tools", "type", expected="mapping",
                                actual=type(tools).__name__)
    missing = [tool for tool in CAPABILITIES if tool not in tools]
    if missing:
        raise config_read_error("multimodal.tools", "missing", missing=", ".join(missing))
    unexpected = sorted(set(tools) - set(CAPABILITIES))
    if unexpected:
        # 手写坏 YAML 的键可能是数字/布尔：非字符串键直接 join 会抛 TypeError，被
        # _load 兜底成 parse_failed，恰好丢掉本条要给的字段级定位。
        raise config_read_error(
            "multimodal.tools", "unexpected",
            unexpected=", ".join(str(key) for key in unexpected),
        )
    ids: set[str] = set()
    for index, model in enumerate(models):
        prefix = f"multimodal.models[{index}]"
        if not isinstance(model, dict):
            raise config_read_error(prefix, "type", expected="mapping",
                                    actual=type(model).__name__)
        model_id = model.get("model_id")
        if not valid_model_id(model_id):
            raise config_read_error(f"{prefix}.model_id", "invalid", actual=model_id)
        if model_id in ids:
            raise config_read_error(f"{prefix}.model_id", "duplicate", model_id=model_id)
        purpose = model.get("purpose")
        if purpose not in ("understanding", "generation", "realtime"):
            raise config_read_error(f"{prefix}.purpose", "invalid", actual=purpose)
        if not _valid_capabilities(model.get("capabilities"), purpose):
            raise config_read_error(f"{prefix}.capabilities", "invalid",
                                    actual=model.get("capabilities"))
        if not isinstance(model.get("connection"), dict):
            raise config_read_error(f"{prefix}.connection", "type", expected="mapping",
                                    actual=type(model.get("connection")).__name__)
        if not isinstance(model.get("display_name"), str):
            raise config_read_error(f"{prefix}.display_name", "type", expected="string",
                                    actual=type(model.get("display_name")).__name__)
        if not isinstance(model.get("legacy_options", {}), dict):
            raise config_read_error(f"{prefix}.legacy_options", "type", expected="mapping",
                                    actual=type(model.get("legacy_options")).__name__)
        ids.add(model_id)
    for tool in CAPABILITIES:
        binding = tools[tool]
        if not isinstance(binding, dict):
            raise config_read_error(f"multimodal.tools.{tool}", "type", expected="mapping",
                                    actual=type(binding).__name__)
        if not isinstance(binding.get("enabled"), bool):
            raise config_read_error(f"multimodal.tools.{tool}.enabled", "type", expected="boolean",
                                    actual=type(binding.get("enabled")).__name__)
        model_id = binding.get("model_id")
        if model_id is None:
            continue
        model = next((item for item in models if item["model_id"] == model_id), None)
        if model is None:
            raise config_read_error(f"multimodal.tools.{tool}.model_id", "not_found",
                                    model_id=model_id)
        if tool not in model["capabilities"]:
            raise config_read_error(f"multimodal.tools.{tool}.model_id", "capability_mismatch",
                                    model_id=model_id, purpose=model.get("purpose"))


def references(state: dict, model_id: str) -> list[str]:
    return [tool for tool in CAPABILITIES if state["tools"][tool]["model_id"] == model_id]


def normalize_legacy_model(model: dict) -> dict:
    """Keep effective legacy addresses/names in the editable connection fields."""
    result = deepcopy(model)
    if result["purpose"] != "understanding":
        return result
    legacy = result.get("legacy_options", {})
    overrides = legacy.get("environment_overrides", {})
    for alias, field in (("base_url", "api_base"), ("model", "model_name")):
        value = overrides.pop(alias, None)
        if value:
            result["connection"][field] = value
    if not overrides:
        legacy.pop("environment_overrides", None)
    return result


def _matches_tools(confirmed: Any, tools: list[str]) -> bool:
    return (isinstance(confirmed, list) and all(isinstance(tool, str) for tool in confirmed)
            and sorted(confirmed) == sorted(tools))


def _confirm(params: dict, affected: list[str], activation_tools: list[str] | None = None) -> None:
    confirmed = params.get("confirmed_tools", [])
    activation = params.get("tool_activation")
    references_confirmed = not affected or _matches_tools(confirmed, affected)
    activation_confirmed = not activation_tools or (
        isinstance(activation, dict) and isinstance(activation.get("enabled"), bool)
        and _matches_tools(activation.get("tools"), activation_tools)
    )
    if not references_confirmed or not activation_confirmed:
        details = {"affected_tools": affected}
        if activation_tools is not None:
            details["activation_tools"] = activation_tools
        raise MultimodalError("MM_CONFIRM_REQUIRED", details)


def transition(state: dict, operation: str, params: dict) -> tuple[dict, dict]:
    """Calculate a complete candidate; no mutation happens before confirmation."""
    candidate = deepcopy(state)
    models, tools = candidate["models"], candidate["tools"]
    result = {}
    if operation == "models.upsert":
        model = validate_model(params.get("model"))
        model_id = model["model_id"]
        old = next((item for item in models if item["model_id"] == model_id), None)
        mode = params.get("mode")
        if mode not in ("create", "update"):
            raise MultimodalError("MM_VALIDATION_FAILED", {"field_errors": [{"field": "mode", "key": "invalid"}]})
        if mode == "update" and old is None:
            raise MultimodalError("MM_MODEL_NOT_FOUND", {"model_id": model_id})
        previous = normalize_legacy_model(old) if old and old["purpose"] == model["purpose"] else None
        model["legacy_options"] = deepcopy(previous.get("legacy_options", {})) if previous else {}
        if previous and previous["connection"].get("model_name") != model["connection"].get("model_name"):
            overrides = model["legacy_options"].get("environment_overrides", {})
            for alias in ("transcription_model", "question_answering_model"):
                overrides.pop(alias, None)
            if not overrides:
                model["legacy_options"].pop("environment_overrides", None)
        if mode == "create" and old is not None and old != model:
            raise MultimodalError("MM_MODEL_ID_CONFLICT", {"model_id": model_id})
        affected = [tool for tool in references(state, model_id) if tool not in model["capabilities"]]
        added = [
            tool for tool in CAPABILITIES
            if tool in model["capabilities"] and (old is None or tool not in old["capabilities"])
        ]
        activation_tools = [tool for tool in added if not tools[tool]["enabled"]]
        _confirm(params, affected, activation_tools)
        if old is None:
            models.append(model)
        else:
            models[models.index(old)] = model
        for tool in affected:
            replacement = next((m for m in models if tool in m["capabilities"]), None)
            tools[tool]["model_id"] = replacement["model_id"] if replacement else None
            if replacement is None:
                tools[tool]["enabled"] = False
        for tool in added:
            if tools[tool]["model_id"] is None:
                tools[tool]["model_id"] = model_id
            if tool in activation_tools and params["tool_activation"]["enabled"]:
                tools[tool] = {"model_id": model_id, "enabled": True}
        result["model_id"] = model_id
    elif operation == "models.delete":
        model_id = params.get("model_id")
        if not valid_model_id(model_id):
            raise MultimodalError("MM_VALIDATION_FAILED")
        affected = references(state, model_id)
        _confirm(params, affected)
        candidate["models"] = models = [m for m in models if m["model_id"] != model_id]
        for tool in affected:
            replacement = next((m for m in models if tool in m["capabilities"]), None)
            tools[tool]["model_id"] = replacement["model_id"] if replacement else None
            if replacement is None:
                tools[tool]["enabled"] = False
        result["deleted"] = True
    elif operation == "tools.update":
        tool = params.get("tool_id")
        if tool not in CAPABILITIES or not ({"model_id", "enabled"} & params.keys()):
            raise MultimodalError("MM_VALIDATION_FAILED")
        binding = tools[tool]
        if "model_id" in params:
            model = next((m for m in models if m["model_id"] == params["model_id"]), None)
            if model is None:
                raise MultimodalError("MM_MODEL_NOT_FOUND")
            if tool not in model["capabilities"]:
                raise MultimodalError("MM_CAPABILITY_MISMATCH", {"tool_id": tool, "model_id": model["model_id"]})
            binding["model_id"] = model["model_id"]
        if "enabled" in params:
            if not isinstance(params["enabled"], bool):
                raise MultimodalError("MM_VALIDATION_FAILED")
            if params["enabled"] and binding["model_id"] is None:
                raise MultimodalError("MM_MODEL_REQUIRED", {"tool_id": tool})
            binding["enabled"] = params["enabled"]
    elif operation != "config.apply":
        raise MultimodalError("MM_VALIDATION_FAILED")
    changed_tools = []
    for tool in CAPABILITIES:
        if tools[tool] != state["tools"][tool]:
            changed_tools.append(tool)
            continue
        model_id = tools[tool]["model_id"]
        current_model = next((model for model in models if model["model_id"] == model_id), None)
        previous_model = next((model for model in state["models"] if model["model_id"] == model_id), None)
        if current_model != previous_model:
            changed_tools.append(tool)
    result["changed_tools"] = changed_tools
    result["changed"] = candidate != state
    validate_catalogue(candidate)
    return candidate, result


def public_snapshot(state: dict) -> dict:
    result = {key: deepcopy(state[key]) for key in ("schema_version", "models", "tools")}
    result["models"] = [
        {"model_id": m["model_id"], "display_name": m["display_name"], "purpose": m["purpose"],
         "capabilities": m["capabilities"], "references": references(state, m["model_id"]),
         **{key: m["connection"].get(key, "") for key in ("provider", "protocol", "api_base", "model_name")},
         "api_key_configured": bool(m["connection"].get("api_key"))}
        for m in state["models"]
    ]
    return result
