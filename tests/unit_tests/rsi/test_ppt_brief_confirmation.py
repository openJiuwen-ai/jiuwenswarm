import asyncio
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_highest_scoring_available_deck_overrides_legacy_latest_version(tmp_path):
    from jiuwenswarm.agents.harness.common.rsi.artifact_adapter import provider_best_artifact
    from jiuwenswarm.agents.harness.common.rsi.presentation_provider import PresentationArtifactProvider
    from jiuwenswarm.server.rsi.ppt_workbench import locate_deck, workbench_get

    task_id = "ppt-best"
    run_dir = tmp_path / task_id / "run"
    flow = run_dir / "ppt_flow"
    decks = flow / "artifacts"
    decks.mkdir(parents=True)
    for version in (0, 1, 3, 5, 6):
        with zipfile.ZipFile(decks / f"ppt-v{version}.pptx", "w") as package:
            package.writestr("ppt/presentation.xml", "<presentation/>")
            package.writestr("ppt/slides/slide1.xml", f"<a:t>Deck V{version}</a:t>")
    (flow / "task.json").write_text(json.dumps({
        "status": "COMPLETED", "best_artifact_id": "ppt-v5", "best_artifact": {"artifact_id": "ppt-v5"},
        "current_artifact": {"artifact_id": "ppt-v6"},
        "versions": {"ppt-v0": {"score": 91.6}, "ppt-v3": {"score": 95.2},
                     "ppt-v5": {"score": 93.1}, "ppt-v9": {"score": 99}},
    }), encoding="utf-8")
    trial = flow / "rounds" / "2" / "trials" / "ppt-v1"
    trial.mkdir(parents=True)
    (trial / "evaluation_report.json").write_text(json.dumps({
        "artifact_id": "ppt-v1", "total_score": 95.2, "issues": [],
    }), encoding="utf-8")
    (run_dir / "presentation_report.json").write_text(json.dumps({
        "status": "completed", "best_node_id": "node-art_v5", "best_score": 93.1,
    }), encoding="utf-8")
    (run_dir / "presentation_state.json").write_text(json.dumps({
        "status": "completed", "best_node_id": "node-art_v5", "score": 93.1,
    }), encoding="utf-8")
    task = SimpleNamespace(task_id=task_id, run_dir=run_dir, config={}, scenario="ARTIFACT",
                           artifact_type="PRESENTATION", artifact_path=None)
    context = SimpleNamespace(store=SimpleNamespace(get=lambda _: task))

    chosen = workbench_get(context, {"task_id": task_id})
    assert (chosen["artifact_id"], chosen["evaluation_summary"]["total_score"]) == ("art_v1", 95.2)
    chosen_path = locate_deck(context, task_id)
    assert chosen_path.read_bytes() == (decks / "ppt-v1.pptx").read_bytes()
    explicit = workbench_get(context, {"task_id": task_id, "artifact_id": "art_v5"})
    assert (explicit["artifact_id"], explicit["evaluation_summary"]["total_score"]) == ("art_v5", 93.1)
    provider = PresentationArtifactProvider(tmp_path)
    report = provider.read_report(task_id)
    assert provider_best_artifact(report)["artifact_id"] == "art_v1"
    assert report.best_score == provider.read_state(task_id).score == 95.2
    assert Path(provider.locate_artifact(task_id).path).read_bytes() == chosen_path.read_bytes()


def test_finalize_persists_its_version_score_and_open_issues(tmp_path):
    from jiuwenswarm.agents.harness.common.rsi.presentation_provider import _finalize

    rounds = tmp_path / "ppt_flow" / "rounds"
    for version, score in [(1, 75), (2, 65)]:
        trial = rounds / str(version) / "trials" / f"ppt-v{version}"
        trial.mkdir(parents=True)
        (trial / "evaluation_report.json").write_text(json.dumps({
            "artifact_id": f"ppt-v{version}", "total_score": score,
            "issues": [{"status": status} for status in ("open", "regressed", "closed", "rejected")],
        }), encoding="utf-8")
    budget = tmp_path / "ppt_flow" / "budget"
    budget.mkdir()
    (budget / "ledger.json").write_text(json.dumps({
        "used_tokens": 12, "used_runtime_seconds": 6, "complete": True,
        "analysis_attempts": {
            "draft": {"kind": "generate", "iteration": 0, "artifact_id": None,
                      "output_artifact_id": "ppt-v0", "elapsed_seconds": 4, "status": "completed"},
        },
        "calls": {"one": {"attempt_id": "draft", "tokens": 12, "status": "done"}},
    }), encoding="utf-8")
    asyncio.run(_finalize(
        tmp_path, SimpleNamespace(task_id="rsi-test", max_iterations=2),
        on_event=None, artifact_id="art_v1", version_label="V1", summary="done",
        deck_path=None, status="completed", error_code=None, error_message=None, instruction="",
    ))

    workbench = json.loads((tmp_path / "ppt_workbench.json").read_text(encoding="utf-8"))
    assert workbench["evaluation_summary"] == {"total_score": 75}
    assert workbench["versions"][0]["score"] == 75
    assert workbench["open_issue_count"] == 2
    analysis = json.loads((tmp_path / "presentation_analysis.json").read_text(encoding="utf-8"))
    assert analysis["total_tokens"] == 12
    assert analysis["stages"][0]["duration_seconds"] == 4


def test_slide_titles_cache_invalidates_after_the_deck_changes(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.rsi import presentation_provider

    deck = tmp_path / "deck.pptx"
    open_zip = zipfile.ZipFile
    opens = []

    def counted_zip(path, *args, **kwargs):
        opens.append(path)
        return open_zip(path, *args, **kwargs)

    def write_deck(title):
        with open_zip(deck, "w") as package:
            package.writestr("ppt/slides/slide1.xml", f"<a:t>{title}</a:t>")

    monkeypatch.setattr(presentation_provider.zipfile, "ZipFile", counted_zip)
    write_deck("Before")
    assert presentation_provider._slide_titles(str(deck)) == ["Before"]
    assert presentation_provider._slide_titles(str(deck)) == ["Before"]
    assert len(opens) == 1
    write_deck("After rebuilding")
    assert presentation_provider._slide_titles(str(deck)) == ["After rebuilding"]
    assert len(opens) == 2


@pytest.fixture
def waiting(tmp_path):
    root = tmp_path / "ppt_flow"
    root.mkdir()
    (root / "task.json").write_text(json.dumps({
        "status": "WAIT_USER", "wait_reason": "brief_confirmation", "brief_revision": 1,
    }), encoding="utf-8")
    (root / "brief.json").write_text(json.dumps({"topic": "旧主题"}), encoding="utf-8")
    return root


@pytest.mark.asyncio
async def test_comparison_summary_uses_configured_model_and_review_evidence(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_comparison_summary

    rounds = waiting / "rounds" / "2" / "trials" / "ppt-v1"
    rounds.mkdir(parents=True)
    (rounds / "evaluation_report.json").write_text(json.dumps({
        "artifact_id": "ppt-v1",
        "tracking_version": 2,
        "issues": [
            {"change": "new", "description": "Distance label differs between slides"},
            {"change": "resolved", "description": "Caption overlaps",
             "verification": "PPT-V1 puts the caption below the graphic"},
        ],
    }), encoding="utf-8")
    task = SimpleNamespace(run_dir=waiting.parent, model_refs={"optimizer": "ppt-model"})
    versions = [{"artifact_id": "art_v0", "version": "V0"}, {"artifact_id": "art_v1", "version": "V1"}]
    monkeypatch.setattr(ppt_comparison_summary, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_comparison_summary, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_comparison_summary, "_flow_version_entries", lambda *args: versions)

    class Model:
        async def invoke(self, *, messages, max_tokens, extra_body):
            assert extra_body == {"thinking": {"type": "disabled"}}
            evidence = json.loads(messages[1]["content"])
            assert evidence["new"][0]["record"] == "Distance label differs between slides"
            assert "PPT-V1 puts the caption below the graphic" in evidence["resolved"][0]["record"]
            summary = json.dumps({
                "new_issues": ["不同页面的距离标签不统一。"],
                "resolved_issues": ["图注已移到图形下方，消除了重叠。"],
            })
            return SimpleNamespace(content=[
                {"text": "<think>内部推理</think>\n摘要如下\n"},
                {"text": f"```json\n{summary}\n```"},
            ])

    def build_model(resolver, model_ref):
        assert model_ref == "ppt-model"
        return Model()

    monkeypatch.setattr(ppt_comparison_summary.RsiModelConfigResolver, "build_model", build_model)
    result = await ppt_comparison_summary.generate_comparison_summary(None, {
        "task_id": "test", "compare_from_artifact_id": "art_v0", "artifact_id": "art_v1",
    })
    assert result["comparison_summary"]["new_issues"] == ["不同页面的距离标签不统一。"]
    assert result["comparison_summary"]["resolved_issues"] == ["图注已移到图形下方，消除了重叠。"]
