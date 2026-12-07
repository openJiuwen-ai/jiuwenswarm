# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the host-gated component SDK example over real subprocess pipes."""

from __future__ import annotations

import importlib.util
import sys
import textwrap
from pathlib import Path

import pytest

from jiuwenswarm_sdk import Client

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples" / "host_gated_component.py"


def _load_example():
    spec = importlib.util.spec_from_file_location("host_gated_component", EXAMPLE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_child_fixture(
    tmp_path: Path,
    output_payload: dict | None,
    *,
    exit_code: int = 0,
    include_output_json: bool = True,
) -> Path:
    script = tmp_path / "gate_fixture_child.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import json, os, sys

            req = json.loads(sys.stdin.buffer.readline())
            rid = req["request_id"]
            seq = 0
            payload_obj = {output_payload!r}

            def emit(kind, **body):
                global seq
                rec = {{
                    "schema_version": "0.1",
                    "type": kind,
                    "sequence": seq,
                    "request_id": rid,
                    "session_id": "gate-session",
                    **body,
                }}
                os.write(1, (json.dumps(rec) + "\\n").encode("utf-8"))
                seq += 1

            if {exit_code} == 0:
                emit(
                    "event",
                    event_type="host_tool.requested",
                    payload={{"name": "lookup_metric", "arguments": {{"key": "vol_20d"}}, "call_id": "c1"}},
                )
                reply = json.loads(sys.stdin.buffer.readline())
                assert reply["type"] == "tool_result"
                assert reply["result"]["found"] is True
                result_body = {{
                    "status": "completed",
                    "exit_code": 0,
                    "output": json.dumps(payload_obj) if payload_obj is not None else "",
                    "usage": {{}},
                    "error": None,
                }}
                if {include_output_json!r}:
                    result_body["output_json"] = payload_obj
                emit("result", **result_body)
            else:
                emit(
                    "result",
                    status="failed",
                    exit_code={exit_code},
                    output="",
                    usage={{}},
                    error={{"code": "OUTPUT_SCHEMA_MISMATCH", "message": "schema mismatch"}},
                )
            sys.exit({exit_code})
            """
        ),
        encoding="utf-8",
    )
    return script


@pytest.mark.asyncio
async def test_host_gated_component_accepts_valid_proposal_with_host_tool(tmp_path):
    mod = _load_example()
    payload = {
        "hypothesis": "Volatility-scaled relative momentum persists over 5 sessions.",
        "expression": "cs_rank(ts_mean(rel_ret, 20) / (ts_std(ret, 20) + 1e-6))",
        "horizon_days": 5,
    }
    child = _write_child_fixture(tmp_path, payload, exit_code=0)
    sdk = Client([sys.executable, str(child)], shutdown_grace_seconds=2)
    outcome = await mod.run_host_gated_component(
        sdk, prompt="Propose a causal factor.", metric_store={"vol_20d": 0.14}, deadline_seconds=15,
    )
    assert outcome.accepted is True
    assert outcome.payload == payload
    assert outcome.errors == ()
    assert outcome.host_tool_calls == ("lookup_metric",)


@pytest.mark.asyncio
async def test_host_gated_component_rejects_forbidden_lookahead_token(tmp_path):
    mod = _load_example()
    bad_payload = {
        "hypothesis": "Retroactive adjusted close signal.",
        "expression": "cs_rank(adjusted_close)",
        "horizon_days": 5,
    }
    child = _write_child_fixture(tmp_path, bad_payload, exit_code=0)
    sdk = Client([sys.executable, str(child)], shutdown_grace_seconds=2)
    outcome = await mod.run_host_gated_component(
        sdk, prompt="Propose a factor.", metric_store={"vol_20d": 0.14}, deadline_seconds=15,
    )
    assert outcome.accepted is False
    assert outcome.payload is None
    assert any("unexpected identifiers" in err and "adjusted_close" in err for err in outcome.errors)


@pytest.mark.parametrize(
    "bad_expression",
    [
        "cs_rank(adjustedClose)",
        "cs_rank(adjusted_ close)",
        "getattr(__builtins__, '__import__')('os')",
        "ret.__class__",
        "ret(5)",
        "cs_rank + 1",
        "cs_rank(ret, axis=0)",
    ],
)
def test_default_invariant_check_rejects_non_allowlisted_expressions(bad_expression):
    mod = _load_example()
    errors = mod.default_invariant_check(
        {
            "hypothesis": "Signal attempting to bypass allowlist.",
            "expression": bad_expression,
            "horizon_days": 5,
        }
    )
    assert errors


@pytest.mark.asyncio
async def test_host_gated_component_fails_closed_on_child_error(tmp_path):
    mod = _load_example()
    child = _write_child_fixture(tmp_path, None, exit_code=1)
    sdk = Client([sys.executable, str(child)], shutdown_grace_seconds=2)
    outcome = await mod.run_host_gated_component(
        sdk, prompt="Propose a factor.", metric_store={"vol_20d": 0.14}, deadline_seconds=15,
    )
    assert outcome.accepted is False
    assert outcome.status == "failed"
    assert outcome.errors == ("child_failed:OUTPUT_SCHEMA_MISMATCH",)


@pytest.mark.asyncio
async def test_host_gated_component_falls_back_to_output_json_text(tmp_path):
    mod = _load_example()
    payload = {
        "hypothesis": "Cross-sectional volatility ratio mean-reverts over 10 sessions.",
        "expression": "cs_rank(-ts_std(ret, 5) / (ts_std(ret, 20) + 1e-6))",
        "horizon_days": 10,
    }
    child = _write_child_fixture(
        tmp_path, payload, exit_code=0, include_output_json=False,
    )
    sdk = Client([sys.executable, str(child)], shutdown_grace_seconds=2)
    outcome = await mod.run_host_gated_component(
        sdk,
        prompt="Propose a causal factor.",
        metric_store={"vol_20d": 0.14},
        timeout_seconds=45.5,
        deadline_seconds=15,
    )
    assert outcome.accepted is True
    assert outcome.payload == payload
    assert outcome.errors == ()
    assert outcome.host_tool_calls == ("lookup_metric",)
