"""Credential-bearing normalization of ``model_client_config``.

``_build_model_from_entry`` 构建 ``Model`` 前对 ``model_client_config`` 做凭证归一
（MaaS 回填、``client_provider`` 默认、stream 超时默认、tip ``default_headers`` 合并）。
models.list 计算 ``model_key`` 与 ``_infer_is_default`` 判定实例身份需要看到同一份
实际凭证，因此共享本模块的实现；``model_identity`` 保持 credential-free。
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

from jiuwenswarm.common.stream_timeout_defaults import apply_stream_timeout_defaults

_logger = logging.getLogger(__name__)
# 配置解析路径（_infer_is_default）只需指纹、不应产生日志噪声。
_NULL_LOGGER = logging.getLogger(f"{__name__}.silent")
_NULL_LOGGER.disabled = True


def normalize_model_client_config_for_identity(
    mcc: dict[str, Any],
    *,
    logger: logging.Logger | None = None,
    emit_logs: bool = True,
) -> dict[str, Any]:
    """归一 ``model_client_config``，使列表侧与 adapter 侧看到同一份实际凭证。

    承载 ``_build_model_from_entry`` 的凭证归一逻辑：MaaS ``api_base`` / ``api_key``
    原位回填、``client_provider`` 默认、stream 超时默认、tip ``default_headers`` 合并。
    MaaS 回填**原位修改** ``mcc``（使调用方随后用 ``mcc`` 计算的 identity 引用与
    注入后一致）；返回值是不含 ``model_name`` 的字段字典，即实际构建
    ``ModelClientConfig`` 的输入，凭证指纹应取自它。

    ``emit_logs=False`` 时关闭全部日志输出（配置解析/指纹计算路径使用）。
    """
    if emit_logs:
        log = logger or _logger
    else:
        log = _NULL_LOGGER
    name = mcc.get("model_name", "")
    # models.json 在 relay spawn 前落盘；未登录时 maas 条目 api_base/api_key 为空，
    # Model 构建会失败（整批跳过，四档路由只能 keep current）。登录后 invoke 同步
    # 把官方通道凭证 env（API_BASE/API_KEY/default_headers）注入 tip，这里在 api_base
    # 缺失时原位回填：仅当候选 base 命中官方通道端点标记才填，避免把自定义 OpenAI
    # 网关误配给官方通道模型。原位修改 mcc 使 identity 引用哈希与注入后的一致。
    if not str(mcc.get("api_base") or "").strip():
        try:
            from jiuwenswarm.common.local_env_config import read_env
            from jiuwenswarm.llm_sse_patch import _is_huawei_maas_api_base

            for _base_key in (
                "OFFICE_CLAW_HUAWEI_MAAS_BASE_URL",
                "API_BASE",
                "OPENAI_BASE_URL",
                "OPENAI_API_BASE",
            ):
                _base_val = read_env(_base_key, "").strip()
                if _base_val and _is_huawei_maas_api_base(_base_val):
                    mcc["api_base"] = _base_val
                    # 仅「候选 base 命中 maas 端点标记」时才回填 api_key，与注释承诺一致；
                    # 避免把 OPENAI_API_KEY/API_KEY/huawei-maas-session 假凭证写进
                    # 任意 api_base 为空的非 maas 条目（本方法被全部模型缓存构建复用）。
                    if not str(mcc.get("api_key") or "").strip():
                        mcc["api_key"] = (
                            read_env("OPENAI_API_KEY", "").strip()
                            or read_env("API_KEY", "").strip()
                            or "huawei-maas-session"
                        )
                    break
        except Exception as exc:
            log.debug(
                "[JiuWenSwarmDeepAdapter] MaaS credential backfill skipped: %s", exc
            )
    mcc_fields = {k: v for k, v in mcc.items() if k != "model_name"}
    if not mcc_fields.get("client_provider"):
        mcc_fields["client_provider"] = "OpenAI"
    mcc_fields = apply_stream_timeout_defaults(mcc_fields, model_name=name)
    # 真实鉴权在 tip ``default_headers`` 里同步过来
    # (Authorization: Basic ...). api_key is only the placeholder
    # ``huawei-maas-session``. Merge into custom_headers; llm_sse_patch keeps
    # Authorization through openjiuwen sanitize_headers (otherwise APIG.0303).
    tip_headers = None
    try:
        from jiuwenswarm.common.local_env_config import read_default_headers

        tip_headers = read_default_headers()
    except Exception:
        log.warning(
            "[JiuWenSwarmDeepAdapter] failed to read tip default_headers",
            exc_info=True,
        )
    if tip_headers:
        from jiuwenswarm.llm_sse_patch import should_merge_tip_default_headers

        api_base = str(mcc_fields.get("api_base") or "")
        if not should_merge_tip_default_headers(mcc_fields):
            log.info(
                "[JiuWenSwarmDeepAdapter] skip tip default_headers for "
                "non-MaaS model with own api_key: model=%s host=%s",
                name,
                urlparse(api_base).hostname or "",
            )
        else:
            existing = mcc_fields.get("custom_headers")
            merged = dict(existing) if isinstance(existing, dict) else {}
            for header_name, header_value in tip_headers.items():
                key = str(header_name)
                # Tip credentials must win for Authorization (MaaS Basic auth).
                if key.lower() == "authorization":
                    merged[key] = str(header_value)
                else:
                    merged.setdefault(key, str(header_value))
            mcc_fields["custom_headers"] = merged
            has_authorization = any(
                str(k).lower() == "authorization" for k in merged
            )
            log.info(
                "[JiuWenSwarmDeepAdapter] merged tip default_headers into "
                "custom_headers: keys=%s has_authorization=%s",
                sorted(str(k) for k in merged),
                has_authorization,
            )
    else:
        api_key = str(mcc_fields.get("api_key", "") or "").strip()
        if api_key == "huawei-maas-session":
            log.warning(
                "[JiuWenSwarmDeepAdapter] tip default_headers empty; "
                "Huawei MaaS calls may fail with APIG.0303"
            )
        else:
            log.debug(
                "[JiuWenSwarmDeepAdapter] tip default_headers empty "
                "(api_key_present=%s)",
                bool(api_key),
            )
    return mcc_fields
