# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Argument errors shared by the Flash web tool and its permission projection.

Kept dependency-free (mirrors ``todo_arguments.py``) so the permission rail can
distinguish "the model sent arguments the tool cannot act on" from "policy denied
the operation" without importing the harness web backends.
"""

WEB_ARGUMENTS_EXAMPLE = '{"search": {"query": "...", "max_results": 8}}'


class WebFlashArgumentError(ValueError):
    """Invalid model input for a Flash ``web_flash`` call.

    Raised by ``normalize_web_action`` for anything the tool could not execute
    (no action, several actions, an empty action, a nested object that breaks
    its published schema). The permission rail reports
    it as ``[INVALID_ARGUMENT]`` instead of ``[PERMISSION_DENIED]``: no policy
    was consulted, and a permission wording makes the model ask the user to
    "grant network access" for what is a parameter mistake.
    """

    def __init__(self, message: str, example: str = WEB_ARGUMENTS_EXAMPLE):
        super().__init__(
            f"[INVALID_ARGUMENT] web_flash: {message} "
            f"Expected e.g. {example}; "
            '{"search": "query words"} and {"fetch": "https://..."} are also accepted. '
            "This call did not run the web tool."
        )
