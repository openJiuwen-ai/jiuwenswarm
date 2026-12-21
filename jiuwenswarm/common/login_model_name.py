# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Selection name of a login-granted model that shares its name with a configured one.

Login models have no ``model_id``; every layer selects them by ``model_name``. When the
user configured a model with the same name, the bare name means the configured model, so
the login model is published as ``<model_name>#login`` instead. The Gateway and
``build_login_model_entry`` already drop a ``#`` suffix before matching the login catalog,
therefore the suffix never reaches the upstream provider.
"""

from __future__ import annotations

LOGIN_MODEL_NAME_SUFFIX = "#login"


def qualify_login_model_name(model_name: str) -> str:
    """Return the selection name that can only mean the login model."""
    return f"{strip_login_model_suffix(model_name)}{LOGIN_MODEL_NAME_SUFFIX}"


def is_qualified_login_model_name(model_name: str | None) -> bool:
    """Whether ``model_name`` explicitly selects the login model."""
    name = str(model_name or "").strip()
    return name.endswith(LOGIN_MODEL_NAME_SUFFIX) and name != LOGIN_MODEL_NAME_SUFFIX


def strip_login_model_suffix(model_name: str | None) -> str:
    """Return the upstream model name behind a selection name."""
    return str(model_name or "").strip().removesuffix(LOGIN_MODEL_NAME_SUFFIX)
