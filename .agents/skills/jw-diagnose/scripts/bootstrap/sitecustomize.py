# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Opt in only via probe_launch. No imports from the application during interpreter startup."""

import os
import sys


def _activate() -> None:
    from pathlib import Path

    scripts = str(Path(__file__).resolve().parents[1])
    sys.path.insert(0, scripts)
    try:
        from jwdiag.roles import role_from_argv

        role = role_from_argv(sys.orig_argv)
        if role:
            from jwdiag.probe import start

            start(role, Path(os.environ["JW_DIAGNOSE_PROBE"]))
    finally:
        sys.path.remove(scripts)


if os.environ.get("JW_DIAGNOSE_PROBE"):
    _activate()
