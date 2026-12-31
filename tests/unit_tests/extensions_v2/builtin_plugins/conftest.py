# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Make the built-in feedback plugin importable for its unit tests.

The plugin is loaded through the real extension loader in the flow tests. The
pure-function tests import its modules directly, so the package directory is
put on the import path for this test package only.
"""

from __future__ import annotations

import sys
from pathlib import Path

_PACKAGE_DIR = (
    Path(__file__).resolve().parents[4] / "jiuwenswarm" / "resources" / "builtin_extension_pks" / "user-feedback"
)


def pytest_configure(config) -> None:
    if str(_PACKAGE_DIR) in sys.path:
        return
    # The provenance guard accepts only path expressions it can resolve inside
    # the repository, so the path is written out again at the call itself.
    sys.path.insert(
        0,
        str(
            Path(__file__).resolve().parents[4]
            / "jiuwenswarm"
            / "resources"
            / "builtin_extension_pks"
            / "user-feedback"
        ),
    )
