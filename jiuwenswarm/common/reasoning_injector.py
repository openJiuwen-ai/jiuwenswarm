# coding: utf-8
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jiuwenswarm.common.custom_reasoning import (
    check_no_overrides,
    client_plan,
    invalid_profile,
    without_null_controls,
)
from jiuwenswarm.common.reasoning_config import (
    normalize_reasoning_level,
    reasoning_config_for_level,
    resolve_sampling_override,
)
from jiuwenswarm.common.llm_provider_compat_patch import apply_provider_compat_patches


def core_has_context_window_field() -> bool:
    """core 的 ``ModelRequestConfig`` 是否已声明 ``context_window`` 正式字段。

    用于决定 jiuwenswarm 是否需要在出口 pop 掉 ``context_window``
    （任意模型条目的，含 defaults / agentos / video / audio / vision / image_gen）：

    - **False（过渡期，core 未加正式字段）**：``context_window`` 进
      ``ModelRequestConfig`` 的 extra，core 的
      ``base_model_client._build_request_params`` 会把 extra 经
      ``model_dump(exclude={model_name,model,temperature,top_p,max_tokens,stop})``
      透传给厂商 SDK（base_model_client.py:444-449），SDK 不认该 kwarg 报
      unexpected keyword argument -> jiuwenswarm 需在出口 pop 防发厂商。
    - **True（core 已加正式字段）**：``context_window`` 作为正式字段进
      ``ModelRequestConfig``，core 自行决定是否发厂商（按 core 现有 max_tokens
      模式，"不发厂商"语义的字段会被 core 纳入上述 exclude、不进 params），
      ``self.model_config.context_window`` 可被 core 读取 -> jiuwenswarm
      **不得** pop，否则会切掉 core 想读的值。

    自动适配 core 两种状态，无需 jiuwenswarm 与 core 人工同步去 pop。
    """
    try:
        from openjiuwen.core.foundation.llm.schema.config import ModelRequestConfig
        return "context_window" in ModelRequestConfig.model_fields
    except Exception:
        # core 不可用（如独立测试环境）按过渡期处理：pop 防发厂商
        return False


def _model_config_to_dict(model_config_obj: Any) -> dict[str, Any]:
    if model_config_obj is None:
        return {}
    if isinstance(model_config_obj, dict):
        return dict(model_config_obj)
    if hasattr(model_config_obj, "model_dump"):
        return model_config_obj.model_dump(exclude_none=True)
    if isinstance(model_config_obj, Mapping):
        return dict(model_config_obj)
    return {}


def _resolve_model_name(model_name: str, model_config_obj: Any) -> str:
    if model_name:
        return str(model_name).strip()
    if isinstance(model_config_obj, Mapping):
        configured_name = model_config_obj.get("model") or model_config_obj.get("model_name")
        return str(configured_name or "").strip()
    return ""


def _runtime_config_copy(model_config_dict: dict[str, Any]) -> dict[str, Any]:
    runtime_model_config = dict(model_config_dict)
    # Internal hint only; must not be sent as a raw OpenAI SDK parameter.
    runtime_model_config.pop("reasoning_level", None)
    return runtime_model_config


def _merge_template_switch(
    runtime: dict[str, Any],
    remaining: dict[str, Any],
    switch: Mapping[str, Any],
    client: dict[str, Any],
) -> None:
    """Preserve unrelated template arguments, including when the pinned Core merges only top-level fields."""
    key = "chat_template_kwargs"
    extra = runtime.get("extra_body")
    if extra is not None and not isinstance(extra, Mapping):
        raise invalid_profile()
    extra = extra or {}
    existing = extra.get(key)
    if existing is not None and not isinstance(existing, Mapping):
        raise invalid_profile()
    nested = dict(existing or {})
    if nested.get("enable_thinking") is switch["enable_thinking"]:
        nested.pop("enable_thinking")
    remaining["extra_body"] = {**extra, key: nested}
    check_no_overrides(remaining)
    direct = runtime.pop(key, None) or {}
    defaults = client["extensions"].get("request_extra_body") or {}
    inherited = defaults.get(key) if isinstance(defaults, Mapping) else None
    # Chat moves top-level template options into extra_body last.
    merged = {**(inherited or {}), **nested, **direct, **switch}
    runtime["extra_body"] = {**extra, key: merged}


def _merge_output_effort(runtime: dict[str, Any], effort: str, client: dict[str, Any]) -> None:
    """Messages SDK replaces the entire output_config when it also appears in extra_body."""
    defaults = client["extensions"].get("request_extra_body") or {}
    inherited = defaults.get("output_config") if isinstance(defaults, Mapping) else None
    extra = runtime.get("extra_body") or {}
    nested = extra.pop("output_config", None)
    runtime["output_config"] = {
        **(inherited or {}),
        **(runtime.get("output_config") or {}),
        **(nested or {}),
        "effort": effort,
    }


def inject_reasoning_params(
    *,
    model_client_config: dict[str, Any],
    model_config_obj: Any,
) -> dict[str, Any]:
    model_config_dict = _model_config_to_dict(model_config_obj)
    level = normalize_reasoning_level(model_config_dict.get("reasoning_level"))
    runtime_model_config = _runtime_config_copy(model_config_dict)
    override = resolve_sampling_override(
        model_client_config.get("api_base") or model_client_config.get("base_url"),
        model_client_config.get("model_name") or model_client_config.get("model"),
    )
    if override:
        runtime_model_config.update(override)
    plan = client_plan(model_client_config)
    if plan is not None:
        from openjiuwen.core.foundation.llm.reasoning import apply_reasoning_plan

        # Team setup can reprocess a request already built from the same model.
        # Check only controls not produced by this exact plan on the first pass.
        runtime_model_config = without_null_controls(runtime_model_config)
        body = runtime_model_config.get("extra_body")
        if isinstance(body, Mapping):
            runtime_model_config["extra_body"] = without_null_controls(body)
        remaining = dict(model_config_dict)
        for key, value in plan.sdk_params.items():
            if remaining.get(key) == value:
                remaining.pop(key)
        output = remaining.get("output_config")
        effort = plan.sdk_params.get("output_config", {}).get("effort")
        if effort and isinstance(output, Mapping) and output.get("effort") == effort:
            remaining.pop("output_config")
        extra = remaining.get("extra_body")
        switch = plan.extra_body.get("chat_template_kwargs")
        if switch:
            _merge_template_switch(runtime_model_config, remaining, switch, model_client_config)
        else:
            if isinstance(extra, Mapping):
                remaining["extra_body"] = {k: v for k, v in extra.items() if plan.extra_body.get(k) != v}
            check_no_overrides(remaining)
        if effort:
            _merge_output_effort(runtime_model_config, effort, model_client_config)
        apply_reasoning_plan(runtime_model_config, plan)
        return runtime_model_config
    if level is None:
        return runtime_model_config
    runtime_model_config["reasoning"] = reasoning_config_for_level(level)
    return runtime_model_config


def _build_model_request_kwargs(
    *,
    model_name: str,
    model_config_obj: Any,
) -> dict[str, Any]:
    request_kwargs = _model_config_to_dict(model_config_obj)
    is_agentos = request_kwargs.get("_source") == "agentos"
    # 兼容老用户配置：旧版 AgentOS 使用 max_tokens 表示模型上下文窗口，
    # 而 core 中同名字段表示最大输出 token 数。构建 ModelRequestConfig 前将
    # 旧值迁移到 context_window，避免误限输出；新旧字段并存时以新字段为准。
    # 两个字段都未配置时不注入任何值，由 JiuwenSwarm 使用固定默认上下文窗口。
    if is_agentos:
        legacy_context_window = request_kwargs.pop("max_tokens", None)
        if "context_window" not in request_kwargs and legacy_context_window is not None:
            request_kwargs["context_window"] = legacy_context_window
    request_kwargs.pop("model", None)
    request_kwargs.pop("model_name", None)
    request_kwargs.pop("reasoning_level", None)
    # _source 是 jiuwenswarm 内部标记（如 agentos 备份模型），不得进入 core 的
    # ModelRequestConfig；core 侧 extra="allow" 会静默收下它，但下游 SDK 调
    # AsyncCompletions.create(**params) 时不认该 kwarg 会抛 "unexpected keyword
    # argument"。统一在此清理，覆盖 build_model_from_entry / config.validate_model
    # / image_modality_warmup 等所有走本函数的路径。
    request_kwargs.pop("_source", None)
    # context_window（模型支持的上下文总长度）可配在任意模型条目的 model_config_obj
    # 里（defaults / agentos / video / audio / vision / image_gen 均可），供 core
    # 从 ModelRequestConfig 取值。是否在出口 pop 取决于 core 是否已把 context_window
    # 加为 ModelRequestConfig 正式字段（见 core_has_context_window_field）：
    # - core 未加字段（过渡期）：context_window 进 extra，会被 base_model_client
    #   经 model_dump 透传给厂商 SDK 报 unexpected keyword argument -> 需 pop。
    # - core 已加字段：context_window 作正式字段，core 自行 exclude 不发厂商、
    #   self.model_config.context_window 可读 -> 不得 pop（否则切掉 core 想读的值）。
    if "context_window" in request_kwargs:
        if not core_has_context_window_field():
            request_kwargs.pop("context_window", None)
        else:
            raw_context_window = request_kwargs.get("context_window")
            if raw_context_window is not None:
                try:
                    normalized_context_window = (
                        None
                        if isinstance(raw_context_window, bool)
                        else int(raw_context_window)
                    )
                except (TypeError, ValueError):
                    normalized_context_window = None
                if normalized_context_window is None or normalized_context_window <= 0:
                    request_kwargs.pop("context_window", None)
                else:
                    request_kwargs["context_window"] = normalized_context_window
    request_kwargs["model"] = _resolve_model_name(model_name, model_config_obj)
    return request_kwargs


def build_reasoning_model_request_kwargs(
    *,
    model_client_config: dict[str, Any],
    model_config_obj: Any,
    model_name: str,
) -> dict[str, Any]:
    # This is the shared model-construction path used by AgentServer, Gateway
    # validation, TUI validation, AgentOS, and team models. Installing here
    # also covers processes that never import app_agentserver.
    apply_provider_compat_patches()
    effective_model_name = _resolve_model_name(model_name, model_config_obj)
    reasoning_client_config = dict(model_client_config or {})
    if effective_model_name:
        reasoning_client_config["model_name"] = effective_model_name
    runtime_model_config = inject_reasoning_params(
        model_client_config=reasoning_client_config,
        model_config_obj=model_config_obj,
    )
    return _build_model_request_kwargs(
        model_name=effective_model_name,
        model_config_obj=runtime_model_config,
    )


__all__ = [
    "build_reasoning_model_request_kwargs",
    "inject_reasoning_params",
]
