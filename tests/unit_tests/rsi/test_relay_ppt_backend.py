"""External host selection and native evidence cannot affect default HTML tasks."""
import json
import os
from pathlib import Path

import pytest

from jiuwenswarm.server.rsi.relay_ppt_host import RelayPptConnection
from jiuwenswarm.server.rsi.relay_ppt_backend import make_ppt_backend, _operation, _layout_validity


def descriptor(tmp_path, endpoint="http://127.0.0.1:27201/mcp"):
    skill = tmp_path / "pptx-craft"
    skill.mkdir()
    (skill / "SKILL.md").write_text("---\nname: pptx-craft\ndescription: test\n---\n")
    credential = tmp_path / "credential"
    credential.write_text("a" * 32)
    credential.chmod(0o600)
    path = tmp_path / "connection.json"
    path.write_text(json.dumps({"protocol_version": 1, "endpoint": endpoint,
        "credential_file": str(credential), "skill_dir": str(skill),
        "node_path": __import__('sys').executable, "instance_id": "test", "host_build_id": "b" * 64}))
    return path


def test_html_never_loads_or_connects_to_relay(monkeypatch):
    monkeypatch.setattr(RelayPptConnection, "load", lambda: pytest.fail("default backend accessed Relay"))
    assert make_ppt_backend("html") is None
    assert make_ppt_backend(None) is None


@pytest.mark.parametrize("endpoint", ["https://example.com/mcp", "http://localhost:27201/mcp", "http://127.0.0.1:27201/mcp?token=x"])
def test_connection_refuses_nonlocal_or_ambiguous_endpoints(tmp_path, endpoint):
    with pytest.raises(ValueError):
        RelayPptConnection.load(descriptor(tmp_path, endpoint))


def test_execution_environment_is_local_to_children(tmp_path):
    connection = RelayPptConnection.load(descriptor(tmp_path))
    before = dict(os.environ)
    env = connection.environment()
    assert env["PATH"].split(os.pathsep)[0] == str(connection.node_path.parent)
    assert dict(os.environ) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, target, changed, error", [
    ("generate", None, 1, None),
    ("revise", 1, 1, None),
    ("original", 1, 1, None),
    ("original", None, 1, "有效的目标页码"),
    ("original", 3, 1, "有效的目标页码"),
    ("original", 1, 2, "Edit Plan 范围之外"),
])
async def test_native_execution_with_current_core(tmp_path, monkeypatch, mode, target, changed, error):
    """Exercise Core imports, prompt delivery and candidate validation without a live editor."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from openjiuwen.rsi.artifact_rsi.ppt_opt.backend import GenerateRequest, ReviseRequest
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow import format_repair
    from openjiuwen.rsi.artifact_rsi.ppt_opt.schema.brief import PptTaskSpec
    from jiuwenswarm.server.rsi import relay_ppt_backend as native

    backend = native.RelayPptBackend(RelayPptConnection.load(descriptor(tmp_path)))
    request = "除了第 2 页，其他页都改" if mode == "original" else ""
    brief = PptTaskSpec(topic="培训", edit_request=request)
    (tmp_path / "brief.json").write_text(brief.model_dump_json(), encoding="utf-8")
    baseline = tmp_path / "original.pptx"
    baseline.write_bytes(b"original")
    review = tmp_path / "1"
    review.mkdir()
    saved = {}
    pages = ["first", "second"]
    after = pages.copy()
    after[changed - 1] = "changed"
    monkeypatch.setattr(native, "deck_pages", lambda path: pages if path == baseline else after)
    monkeypatch.setattr(native, "_deck_order", lambda path: [1, 2])
    monkeypatch.setattr(backend, "_prepare_copy", AsyncMock())
    monkeypatch.setattr(backend, "_agent", AsyncMock(return_value=SimpleNamespace(aclose=AsyncMock())))

    @asynccontextmanager
    async def session(root):
        host = AsyncMock()
        host.json.side_effect = ([{}] if mode != "generate" else []) + [
            {"features": {"snapshot": True}, "revision": 1}, saved,
        ] * 3
        yield host

    async def author(agent, message, workspace):
        query = message["query"]
        output = Path(json.loads(query.splitlines()[1])["output_pptx"])
        output.write_bytes(b"candidate")
        saved.update(status="saved", dirty=False, workingPath=str(output), revision=1)
        if mode != "generate":
            if request:
                assert request in query
            plan = {"plan_id": "a", "base_artifact_id": "ppt-v0", "edits": [{
                "edit_id": "1", "target": {"slide": target}, "action": "replace",
                "instruction": "更新标题", "acceptance_criteria": ["标题已更新"],
            }]}
            output.with_name("edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")

    monkeypatch.setattr(backend, "_session", session)
    monkeypatch.setattr(format_repair, "invoke_with_thought", author)
    if mode == "generate":
        candidate = await backend.generate(GenerateRequest(brief, tmp_path, None))
        assert candidate.modified_slides == [1, 2]
    else:
        revision = ReviseRequest(tmp_path, SimpleNamespace(artifact_id="ppt-v0"), review, baseline, None)
        if error:
            with pytest.raises(ValueError, match=error):
                await backend.revise(revision)
            assert not (review / "edit_plan.json").exists()
        else:
            result = await backend.revise(revision)
            assert result.candidate.modified_slides == [1]
            assert result.plan.edits[0].target.slide == 1
    assert baseline.read_bytes() == b"original"


def test_native_page_hashes_follow_presentation_order_and_include_media(tmp_path):
    import zipfile
    from jiuwenswarm.server.rsi.relay_ppt_backend import deck_pages
    def write(path, media):
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("ppt/presentation.xml", '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><p:sldIdLst><p:sldId id="1" r:id="r10"/><p:sldId id="2" r:id="r2"/></p:sldIdLst></p:presentation>')
            archive.writestr("ppt/_rels/presentation.xml.rels", '<Relationships><Relationship Id="r10" Target="slides/slide10.xml"/><Relationship Id="r2" Target="slides/slide2.xml"/></Relationships>')
            archive.writestr("ppt/slides/slide10.xml", "<slide>ten</slide>")
            archive.writestr("ppt/slides/slide2.xml", "<slide>two</slide>")
            archive.writestr("ppt/slides/_rels/slide10.xml.rels", '<Relationships><Relationship Id="image" Target="../media/image.png"/></Relationships>')
            archive.writestr("ppt/media/image.png", media)
    first, second = tmp_path / "first.pptx", tmp_path / "second.pptx"
    write(first, b"old image")
    write(second, b"new image")
    old, new = deck_pages(first), deck_pages(second)
    assert old[0] != new[0]
    assert old[1] == new[1]


@pytest.mark.parametrize("content", [None, b"not a zip"])
def test_missing_or_unreadable_candidate_is_a_repairable_validation_error(tmp_path, content):
    from jiuwenswarm.server.rsi.relay_ppt_backend import deck_pages
    path = tmp_path / "missing.pptx"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(ValueError, match="候选 PPTX"):
        deck_pages(path)


@pytest.mark.asyncio
async def test_sys_operation_injects_child_environment_only(tmp_path):
    import sys
    operation = _operation({"RELAY_RSI_TEST": "native", "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")})
    command = 'python -c "import os; print(os.getenv(\'RELAY_RSI_TEST\'))"'
    result = await operation.shell().execute_cmd(command, shell_type="powershell" if os.name == "nt" else "bash")
    assert "native" in str(result)
    assert "RELAY_RSI_TEST" not in os.environ


def test_absent_native_checks_do_not_pass():
    from openjiuwen.rsi.artifact_rsi.ppt_opt.evaluation.probes import spatial_records
    records = spatial_records(_layout_validity({"issues": ["Out-of-bounds: title"]}), 1)
    assert next(record for record in records if record["probe_id"] == "spatial.overflow")["status"] == "failed"
    assert next(record for record in records if record["probe_id"] == "spatial.connector_occlusion")["status"] == "unavailable"


def test_native_required_coverage_excludes_dom_only_checks_without_passing_them():
    from openjiuwen.rsi.artifact_rsi.ppt_opt.evaluation.probes import spatial_records, summarize
    records = spatial_records(_layout_validity({"issues": []}), 1)
    assert summarize(records)["coverage_complete"] is True
    assert any(record["status"] == "unavailable" and record["required"] is False for record in records)
    assert summarize([])["coverage_complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("code,body,raises", [
    (200, {}, False),
    (409, {"error": {"code": "NO_BOUND_PPT_SESSION"}}, False),
    (401, {"error": {"code": "CAPABILITY_INVALID"}}, True),
])
async def test_lease_renewal_distinguishes_unbound_and_expired(code, body, raises):
    import httpx
    from jiuwenswarm.server.rsi.relay_ppt_host import renew_lease
    def handle(request):
        assert request.url.path == "/renew"
        assert json.loads(request.content)["ttlMs"] == 180000
        return httpx.Response(code, json=body)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        if raises:
            with pytest.raises(httpx.HTTPStatusError):
                await renew_lease(http, "http://127.0.0.1:27201", {})
        else:
            await renew_lease(http, "http://127.0.0.1:27201", {})
