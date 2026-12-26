# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import os
from pathlib import Path

import pytest

from jiuwenswarm.dotenv_early import load_dotenv_runtime


def test_load_dotenv_runtime_handles_utf8_bom(tmp_path: Path, monkeypatch):
    """A UTF-8 BOM must not become part of the first key name.

    Regression: a .env saved as UTF-8-with-BOM used to produce
    ``\ufeffOTEL_ENABLED`` instead of ``OTEL_ENABLED``, so observation
    onboarding silently read the flag as unset.

    Discrimination note: python-dotenv >= 1.2.3 already strips the BOM in
    ``dotenv.parser.Reader.__init__``, and both current lock files pin 1.2.4.
    This case therefore only turns red on python-dotenv <= 1.2.2 (the version
    reported in issue #7896), where the BOM survives the parser. On 1.2.4 it
    passes with or without the explicit ``encoding="utf-8-sig"`` and guards
    against a downgrade/testing the wrong interpreter rather than against the
    current regression.
    """
    env_file = tmp_path / ".env"
    env_file.write_bytes(
        (
            "\ufeffOTEL_ENABLED=true\n"
            "AGENT_INSIGHT_OTLP_ENDPOINT=http://localhost:3000/api/ingest/otel/v1/traces\n"
        ).encode("utf-8")
    )
    for key in ("OTEL_ENABLED", "\ufeffOTEL_ENABLED", "AGENT_INSIGHT_OTLP_ENDPOINT"):
        monkeypatch.delenv(key, raising=False)

    try:
        load_dotenv_runtime(env_file, override=True)

        assert os.environ["OTEL_ENABLED"] == "true"
        assert "\ufeffOTEL_ENABLED" not in os.environ
        assert os.environ["AGENT_INSIGHT_OTLP_ENDPOINT"].endswith("/v1/traces")
    finally:
        for key in ("OTEL_ENABLED", "\ufeffOTEL_ENABLED", "AGENT_INSIGHT_OTLP_ENDPOINT"):
            os.environ.pop(key, None)


def test_harmony_entry_manual_dotenv_fallback_strips_bom(tmp_path: Path, monkeypatch):
    """The ImportError fallback must strip the BOM itself.

    scripts/harmony_entry.py has a handwritten parser that runs only when
    ``dotenv`` is not importable. That path never reaches python-dotenv's
    ``Reader``, so it is version-independent: it has to strip the BOM on its
    own, otherwise ``\\ufeffOTEL_ENABLED`` reappears under every dependency
    version. ``str.strip()`` does not treat U+FEFF as whitespace, so decoding
    with ``utf-8-sig`` is what makes this work.
    """
    import importlib.util

    repo_root = Path(__file__).resolve().parents[2]
    entry_path = repo_root / "scripts" / "harmony_entry.py"
    spec = importlib.util.spec_from_file_location("harmony_entry_under_test", entry_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    env_file = tmp_path / ".env"
    env_file.write_bytes("\ufeffOTEL_ENABLED=true\nMODEL_NAME=m\n".encode("utf-8"))
    for key in ("OTEL_ENABLED", "\ufeffOTEL_ENABLED", "MODEL_NAME"):
        monkeypatch.delenv(key, raising=False)

    # Force the ImportError branch: make `dotenv` unimportable for this call.
    monkeypatch.setitem(__import__("sys").modules, "dotenv", None)

    try:
        module.load_dotenv_with_fallback(env_file)
        assert os.environ["OTEL_ENABLED"] == "true"
        assert "\ufeffOTEL_ENABLED" not in os.environ
    finally:
        for key in ("OTEL_ENABLED", "\ufeffOTEL_ENABLED", "MODEL_NAME"):
            os.environ.pop(key, None)
