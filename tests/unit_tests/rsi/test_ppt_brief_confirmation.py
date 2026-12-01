import asyncio
import json
import zipfile
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.rsi.ppt_brief_confirmation import load_brief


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


def test_workbench_returns_brief_and_matching_revision(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench
    task = SimpleNamespace(run_dir=waiting.parent, task_id="test", config={})
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {"render_status": "pending"})
    monkeypatch.setattr(ppt_workbench, "_sync_flow_versions", lambda task, data: data)
    monkeypatch.setattr(ppt_workbench, "_merge_live_flow_evaluation", lambda task, data: data)
    monkeypatch.setattr(ppt_workbench, "_deck_for_artifact", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_evaluation_report_for_artifact", lambda *args: None)
    result = ppt_workbench.workbench_get(None, {"task_id": "test"})
    assert result["brief"]["topic"] == "旧主题"
    assert result["brief_revision"] == 1
    assert result["flow_status"] == "WAIT_USER"


@pytest.mark.parametrize("artifact_id", ["art_v0", "art_v1"])
@pytest.mark.parametrize("active_statuses", [["open", "planned", "regressed"], []])
def test_workbench_excludes_resolved_and_rejected_issues(waiting, monkeypatch, artifact_id, active_statuses):
    from jiuwenswarm.server.rsi import ppt_workbench

    round_dir = waiting / "rounds" / "1"
    round_dir.mkdir(parents=True)
    (round_dir / "evaluation_report.json").write_text(json.dumps({
        "artifact_id": "ppt-v0",
        "issues": [{"status": status} for status in [*active_statuses, "resolved", "rejected", "closed"]],
        "ppt_bench": {"dynamic": {"passed": 10, "total": 18}, "fixed": {"passed": 12, "total": 15}},
    }), encoding="utf-8")
    task = SimpleNamespace(run_dir=waiting.parent, task_id="test", config={})
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {"open_issue_count": 53})

    result = ppt_workbench.workbench_get(None, {"task_id": "test", "artifact_id": artifact_id})

    assert result["open_issue_count"] == len(active_statuses)
    assert result["evaluated_open_issue_count"] == (
        len(active_statuses) if artifact_id == "art_v0" else None
    )


def test_workbench_compares_only_versions_after_baseline(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench

    versions = [{"version": f"V{i}", "artifact_id": f"art_v{i}"} for i in range(4)]
    for version, changes in [(0, ["new"]), (1, ["new", "continued", "resolved"]), (3, ["reopened"])]:
        trial = waiting / "rounds" / str(version + 1) / "trials" / f"ppt-v{version}"
        trial.mkdir(parents=True)
        (trial / "evaluation_report.json").write_text(json.dumps({
            "artifact_id": f"ppt-v{version}",
            "tracking_version": 2,
            "coverage_complete": version != 3,
            "issues": [{"change": change, "description": change} for change in changes],
        }), encoding="utf-8")
    task = SimpleNamespace(run_dir=waiting.parent, task_id="test", config={})
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {"versions": versions})

    params = {"task_id": "test", "artifact_id": "art_v3"}
    assert "comparison_rounds" not in ppt_workbench.workbench_get(None, params)
    result = ppt_workbench.workbench_get(None, {**params, "compare_from_artifact_id": "art_v0"})
    first, missing, last = result["comparison_rounds"]
    assert [first["version"], missing["version"], last["version"]] == ["V1", "V2", "V3"]
    assert (first["new_count"], first["resolved_count"], first["reopened_count"]) == (1, 1, 0)
    assert [item["change"] for item in first["highlights"]] == ["new", "resolved"]
    assert missing["new_count"] is None and missing["resolved_count"] is None
    assert last["reopened_count"] == 1 and last["coverage_incomplete"]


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


def test_workbench_returns_thought_while_questions_are_forming(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench
    state = json.loads((waiting / "task.json").read_text(encoding="utf-8"))
    state.update(status="BRIEF_ALIGN", wait_reason=None)
    (waiting / "task.json").write_text(json.dumps(state), encoding="utf-8")
    (waiting / "stage_thought.txt").write_text("先确认受众", encoding="utf-8")
    task = SimpleNamespace(run_dir=waiting.parent, task_id="test", config={})
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {"render_status": "pending"})
    monkeypatch.setattr(ppt_workbench, "_sync_flow_versions", lambda task, data: data)
    monkeypatch.setattr(ppt_workbench, "_merge_live_flow_evaluation", lambda task, data: data)
    monkeypatch.setattr(ppt_workbench, "_deck_for_artifact", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_evaluation_report_for_artifact", lambda *args: None)
    result = ppt_workbench.workbench_get(None, {"task_id": "test"})
    assert result["stage_thought"] == "先确认受众"


def test_answers_confirm_brief_and_resume_worker(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import FlowConfig
    state = {"status": "WAIT_USER", "wait_reason": "brief_questions", "brief_revision": 1,
             "config": FlowConfig(brief_questionnaire_enabled=True).model_dump(),
             "brief_draft": {"topic": "季度汇报"},
             "brief_questions": [{"id": "style", "field": "visual_style", "title": "视觉风格", "kind": "single", "options": [
                 {"id": "plain", "label": "简洁商务", "value": "简洁商务"},
                 {"id": "tech", "label": "科技现代", "value": "科技现代"},
             ]}]}
    (waiting / "task.json").write_text(json.dumps(state), encoding="utf-8")
    task = SimpleNamespace(run_dir=waiting.parent)
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {})
    monkeypatch.setattr(ppt_workbench, "_write_workbench", lambda *args: None)
    resumed = []
    context = SimpleNamespace(
        task_service=SimpleNamespace(resume=lambda *args, **kwargs: resumed.append(1) or {"status": "RUNNING"}),
        worker=None,
    )
    result = ppt_workbench.brief_answer(context, {"task_id": "test", "brief_revision": 1,
                                                "question_answers": {"style": "tech"}})
    assert result["status"] == "RUNNING" and resumed == [1]
    assert load_brief(waiting)["visual_style"] == "科技现代"
    current = json.loads((waiting / "task.json").read_text(encoding="utf-8"))
    assert current["status"] == "OUTLINE"
    assert current["brief_confirmation"]["source"] == "questionnaire"


def test_workbench_hides_candidate_during_question_stage(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench
    state = json.loads((waiting / "task.json").read_text(encoding="utf-8"))
    state.update(wait_reason="brief_questions", brief_questions=[{"id": "style", "title": "风格", "options": [
        {"id": "a", "label": "商务", "updates": {"visual_requirements": "商务"}}]}])
    (waiting / "task.json").write_text(json.dumps(state), encoding="utf-8")
    task = SimpleNamespace(run_dir=waiting.parent, task_id="test", config={})
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {"render_status": "pending"})
    monkeypatch.setattr(ppt_workbench, "_sync_flow_versions", lambda task, data: data)
    monkeypatch.setattr(ppt_workbench, "_merge_live_flow_evaluation", lambda task, data: data)
    monkeypatch.setattr(ppt_workbench, "_deck_for_artifact", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_evaluation_report_for_artifact", lambda *args: None)
    result = ppt_workbench.workbench_get(None, {"task_id": "test"})
    assert result["brief"] is None
    assert "updates" not in result["brief_questions"][0]["options"][0]


def test_workbench_keeps_earlier_stages_for_review(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench
    state = json.loads((waiting / "task.json").read_text(encoding="utf-8"))
    state.update(
        status="WAIT_USER",
        wait_reason="content",
        brief_questions=[{"id": "style", "title": "风格", "kind": "single", "options": [
            {"id": "a", "label": "商务"},
        ]}],
        brief_answers={"style": "a"},
    )
    (waiting / "task.json").write_text(json.dumps(state), encoding="utf-8")
    (waiting / "outline.json").write_text(
        json.dumps({"slides": [{"index": 1, "title": "封面", "description": "开场"}]}),
        encoding="utf-8",
    )
    (waiting / "content.json").write_text(
        json.dumps({"pages": [{"index": 1, "title": "封面", "body": "你好"}]}),
        encoding="utf-8",
    )
    task = SimpleNamespace(run_dir=waiting.parent, task_id="test", config={})
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {"render_status": "pending"})
    monkeypatch.setattr(ppt_workbench, "_sync_flow_versions", lambda task, data: data)
    monkeypatch.setattr(ppt_workbench, "_merge_live_flow_evaluation", lambda task, data: data)
    monkeypatch.setattr(ppt_workbench, "_deck_for_artifact", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_evaluation_report_for_artifact", lambda *args: None)
    result = ppt_workbench.workbench_get(None, {"task_id": "test"})
    assert result["brief"] is None
    assert result["brief_questions"][0]["id"] == "style"
    assert result["brief_answers"] == {"style": "a"}
    assert result["outline"][0]["title"] == "封面"
    assert result["content_pages"][0]["body"] == "你好"


def test_snapshot_read_does_not_contend_with_generation_lock(waiting):
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import task_lock
    from jiuwenswarm.server.rsi.ppt_brief_confirmation import load_brief_snapshot
    with task_lock(waiting):
        task, brief = load_brief_snapshot(waiting)
    assert task["brief_revision"] == 1 and brief["topic"] == "旧主题"
