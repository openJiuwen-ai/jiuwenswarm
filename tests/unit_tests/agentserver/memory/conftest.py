# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Memory package test markers / shared state.

Path stub coordination for `test_external_memory_*.py` now lives in
`tests/unit_tests/conftest.py` (``pytest_runtest_setup``) so
``jiuwenswarm.utils`` is not left pointing at test doubles for the rest of the
session. Do not reintroduce a second capture/restore of the same callables
here, or import order can save the *stub* as the "real" function to restore.
"""

import warnings
from importlib import import_module

import pytest


@pytest.fixture
def sdk_jieba_tokenizer():
    """Load the SDK's real tokenizer before its HTTP worker imports it.

    jieba 0.42.1 uses non-raw regex literals. A cold Python 3.11 install
    emits DeprecationWarning while compiling jieba itself. Keep the project's
    strict escape policy for the remainder of the test.
    """
    with warnings.catch_warnings():
        for warning_type in (DeprecationWarning, SyntaxWarning):
            warnings.filterwarnings("default", message=r"invalid escape sequence '\\[.s]'", category=warning_type)
        import_module("jieba")
