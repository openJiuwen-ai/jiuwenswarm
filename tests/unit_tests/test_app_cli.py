import json
import sys
from types import SimpleNamespace

from jiuwenswarm.channels.acp.app_acp import run_acp
from jiuwenswarm.common.e2a.constants import (
    E2A_RESPONSE_KIND_ACP_PROMPT_RESULT,
    E2A_RESPONSE_KIND_E2A_CHUNK,
)
from jiuwenswarm.common.e2a.models import E2AProvenance, E2AResponse, utc_now_iso


class FakeStdin:
    def __init__(self):
        self.writes = []
        self.closed = False

    def write(self, data):
        self.writes.append(data)

    @staticmethod
    def flush():
        return None

    def close(self):
        self.closed = True


class FakeProc:
    def __init__(self, stdout_lines):
        self.stdin = FakeStdin()
        self.stdout = iter(stdout_lines)
        self.terminated = False

    def poll(self):
        if self.terminated:
            return 0
        return None

    def terminate(self):
        self.terminated = True

    @staticmethod
    def wait(timeout=None):
        return 0

    def kill(self):
        self.terminated = True


def build_final_response(jsonrpc_id, content, session_id):
    return E2AResponse(
        response_id="resp-1",
        request_id="req-1",
        jsonrpc_id=jsonrpc_id,
        is_final=True,
        status="succeeded",
        response_kind=E2A_RESPONSE_KIND_ACP_PROMPT_RESULT,
        timestamp=utc_now_iso(),
        provenance=E2AProvenance(
            source_protocol="e2a",
            converter="test",
            converted_at=utc_now_iso(),
            details={},
        ),
        channel="acp",
        session_id=session_id,
        body={"content": content, "session_id": session_id},
    )


def test_run_acp_starts_gateway_and_prints_final_jsonrpc(monkeypatch):
    captured = {}
    response = build_final_response("rpc-1", "hello back", "sess-1")
    fake_proc = FakeProc([json.dumps(response.to_dict(), ensure_ascii=False) + "\n"])

    def _fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        captured["proc"] = fake_proc
        return fake_proc

    monkeypatch.setattr("subprocess.Popen", _fake_popen)
    monkeypatch.setattr(
        "jiuwenswarm.channels.acp.app_acp.write_json_stdout",
        lambda payload: captured.setdefault("output", payload),
    )

    exit_code = run_acp(
        SimpleNamespace(
            agent_server_url=None,
            session_id="sess-1",
            args=["hello", "world"],
        )
    )

    assert exit_code == 0
    assert captured.get("cmd") == [sys.executable, "-m", "jiuwenswarm.gateway.channel_manager.protocol.acp.acp_connect"]
    proc = captured.get("proc")
    assert proc is not None
    outbound = json.loads("".join(proc.stdin.writes).strip())
    assert outbound.get("method") == "session/prompt"
    params = outbound.get("params")
    assert isinstance(params, dict)
    assert params.get("content") == "hello world"
    output = captured.get("output")
    assert isinstance(output, dict)
    result = output.get("result")
    assert isinstance(result, dict)
    assert result.get("content") == "hello back"


def test_run_acp_passes_agent_server_url(monkeypatch):
    captured = {}
    response = build_final_response("rpc-2", "ok", "sess-2")

    def _fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        return FakeProc([json.dumps(response.to_dict()) + "\n"])

    monkeypatch.setattr("subprocess.Popen", _fake_popen)
    monkeypatch.setattr("jiuwenswarm.channels.acp.app_acp.write_json_stdout", lambda payload: None)

    exit_code = run_acp(
        SimpleNamespace(
            agent_server_url="ws://127.0.0.1:18092",
            session_id="sess-2",
            args=["hello"],
        )
    )

    assert exit_code == 0
    assert captured.get("cmd") == [
        sys.executable,
        "-m",
        "jiuwenswarm.gateway.channel_manager.protocol.acp.acp_connect",
        "--gateway-url",
        "ws://127.0.0.1:18092",
    ]


def build_ack_chunk(jsonrpc_id, request_id, session_id):
    return E2AResponse(
        response_id=f"{request_id}:1",
        request_id=request_id,
        jsonrpc_id=jsonrpc_id,
        sequence=1,
        is_final=False,
        status="in_progress",
        response_kind=E2A_RESPONSE_KIND_E2A_CHUNK,
        timestamp=utc_now_iso(),
        provenance=E2AProvenance(
            source_protocol="e2a",
            converter="test",
            converted_at=utc_now_iso(),
            details={},
        ),
        channel="acp",
        session_id=session_id,
        is_stream=True,
        body={
            "event_type": "chat.invocation_ack",
            "ack_only": True,
            "accepted_request_id": request_id,
        },
    )


def test_run_acp_ack_only_chunk_prints_result_instead_of_hanging(monkeypatch):
    captured = {}
    response = build_ack_chunk("rpc-ack", "req-ack", "sess-ack")
    fake_proc = FakeProc([json.dumps(response.to_dict(), ensure_ascii=False) + "\n"])

    monkeypatch.setattr("subprocess.Popen", lambda cmd, **kwargs: fake_proc)
    monkeypatch.setattr(
        "jiuwenswarm.channels.acp.app_acp.write_json_stdout",
        lambda payload: captured.setdefault("output", payload),
    )

    exit_code = run_acp(
        SimpleNamespace(
            agent_server_url=None,
            session_id="sess-ack",
            args=["continue"],
        )
    )

    assert exit_code == 0
    output = captured.get("output")
    assert isinstance(output, dict)
    assert output.get("id") == "rpc-ack"
    result = output.get("result")
    assert isinstance(result, dict)
    assert result.get("ack_only") is True
    assert result.get("accepted_request_id") == "req-ack"
