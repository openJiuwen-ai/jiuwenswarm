from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _load_plugin():
    path = (Path(__file__).resolve().parents[3] / "jiuwenswarm" /
            "resources" / "builtin_extension_pks" / "officeace.usage-tags" /
            "extension.py")
    spec = importlib.util.spec_from_file_location("officeace_usage_tags_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_plugin_message_truncation_and_header_encoding():
    plugin = _load_plugin()
    material = plugin.TurnMaterial(
        scen="research",
        client="pc",
        session_id="sess-1",
        request_id="req-1",
        invocation_id="inv-1",
        message="中|文" * 300,
    )
    headers = plugin._build_headers(material, "https://example.test/v1")
    assert headers["x-officeace-client"] == "pc"
    meta = headers["x-officeace-message-meta"].split("|")
    assert meta[0:3] == ["research", "sess-1", "inv-1"]
    assert "%7C" in meta[3]
    assert "x-span-id" not in headers


def test_plugin_maas_span_is_independent():
    plugin = _load_plugin()
    material = plugin.TurnMaterial("chat", "pc", "s", "r", "i", "m")
    first = plugin._build_headers(material, "https://modelarts-maas.com/v1")
    second = plugin._build_headers(material, "https://modelarts-maas.com/v1")
    assert "x-span-id" in first and "x-span-id" in second
    assert first["x-span-id"] != second["x-span-id"]
