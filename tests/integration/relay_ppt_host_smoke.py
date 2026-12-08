"""Real MCP generation/revision/inspection smoke; deterministic agent, no model calls.

Run with a test-owned host descriptor and an empty temporary workspace.
"""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace, MethodType

from openjiuwen.rsi.artifact_rsi.ppt_opt.backend import (
    GenerateRequest, ReviseRequest, backend_entry, publish_candidate,
)
from openjiuwen.rsi.artifact_rsi.ppt_opt.versions import resolve_artifact
from jiuwenswarm.server.rsi.relay_ppt_backend import RelayPptBackend
from jiuwenswarm.server.rsi.relay_ppt_host import RelayPptConnection


async def main(descriptor, directory):
    root = Path(directory).resolve()
    root.mkdir(parents=True)
    for name in ("brief.json", "outline.json", "content.json", "task.json"):
        (root / name).write_text("{}", encoding="utf-8")
    backend = RelayPptBackend(RelayPptConnection.load(descriptor))
    revision = False

    async def agent_factory(self, session, workspace, model):
        class Agent:
            async def invoke(self, inputs):
                payload = json.JSONDecoder().raw_decode(inputs["query"].split("\n", 1)[1])[0]
                if not revision:
                    await session.json("open_pptx", {"workingPath": payload["output_pptx"], "requestId": "smoke-generate", "createIfMissing": True})
                caps = await session.json("get_native_capabilities", {})
                await session.call("apply_ops", {"ops": [{"op": "setNotes", "target": {"slide": 0}, "text": "revised" if revision else "generated"}], "expectedRevision": caps["revision"]})
                if revision:
                    (Path(payload["output_dir"]) / "edit_plan.json").write_text(json.dumps({
                        "plan_id": "smoke-plan", "base_artifact_id": "ppt-v0", "edits": [{
                            "edit_id": "edit-1", "target": {"slide": 1}, "action": "update_notes",
                            "instruction": "Update speaker notes", "acceptance_criteria": ["Notes contain revised"],
                        }],
                    }), encoding="utf-8")
                return {"output": "saved"}

            async def aclose(self):
                pass
        return Agent()

    backend._agent = MethodType(agent_factory, backend)

    @backend_entry
    async def publish(candidate, operation, plan_id="", *, artifact_backend):
        return publish_candidate(root, candidate, operation, plan_id)

    candidate = await backend.generate(GenerateRequest(None, root, None))
    generated = await publish(candidate, "generate", artifact_backend=backend)
    baseline = resolve_artifact(root, generated.artifact.file_uri)
    original = baseline.read_bytes()
    evidence = await backend.inspect(baseline, root / "inspection-v0", 1)
    assert len(evidence.snapshots) == 1 and not evidence.errors, evidence.errors
    review = root / "rounds" / "1"
    review.mkdir(parents=True)
    revision = True
    result = await backend.revise(ReviseRequest(root, SimpleNamespace(artifact_id="ppt-v0"), review, baseline, None))
    assert result.candidate is not None
    revised = await publish(result.candidate, "modify", result.plan.plan_id, artifact_backend=backend)
    updated = resolve_artifact(root, revised.artifact.file_uri)
    assert updated.read_bytes() != original
    assert baseline.read_bytes() == original
    evidence = await backend.inspect(updated, root / "inspection-v1", 1)
    assert len(evidence.snapshots) == 1 and not evidence.errors, evidence.errors
    print("RELAY_PPT_SMOKE_OK: generated V0, revised V1, preserved V0, captured native PNGs")


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
