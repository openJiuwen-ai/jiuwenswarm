import asyncio
import json
import zipfile
from types import SimpleNamespace

import pytest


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
    asyncio.run(_finalize(
        tmp_path, SimpleNamespace(task_id="rsi-test", max_iterations=2),
        on_event=None, artifact_id="art_v1", version_label="V1", summary="done",
        deck_path=None, status="completed", error_code=None, error_message=None, instruction="",
    ))

    workbench = json.loads((tmp_path / "ppt_workbench.json").read_text(encoding="utf-8"))
    assert workbench["evaluation_summary"] == {"total_score": 75}
    assert workbench["versions"][0]["score"] == 75
    assert workbench["open_issue_count"] == 2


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
