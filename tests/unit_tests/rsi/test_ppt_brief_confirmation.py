import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest
from jiuwenswarm.server.rsi.ppt_brief_confirmation import load_brief, normalize_brief, save_confirmed_brief


@pytest.fixture
def waiting(tmp_path):
    root = tmp_path / "ppt_flow"
    root.mkdir()
    (root / "task.json").write_text(json.dumps({
        "status": "WAIT_USER", "wait_reason": "brief_confirmation", "brief_revision": 1,
    }), encoding="utf-8")
    (root / "brief.json").write_text(json.dumps({"input_kind": "topic", "topic": "旧主题"}), encoding="utf-8")
    return root


def test_only_topic_required_and_source_clear_falls_back():
    brief = normalize_brief({"topic": " 新主题 ", "input_kind": "template", "material_paths": [" "], "template_branch": "fill"})
    assert brief["topic"] == "新主题"
    assert brief["input_kind"] == "topic"
    assert brief["template_branch"] is None
    assert brief["slide_count"] is None


@pytest.mark.parametrize("payload", [{"topic": " "}, {"topic": "有效", "slide_count": {"min": 5, "max": 2}}])
def test_invalid_fields_rejected(payload):
    with pytest.raises(RsiBadRequest):
        normalize_brief(payload)


def test_edit_saved_and_confirmed_without_model(waiting):
    save_confirmed_brief(waiting, 1, {"topic": "用户主题", "audience": "客户"})
    save_confirmed_brief(waiting, 2, {"topic": "用户主题", "audience": "客户"})
    assert load_brief(waiting)["topic"] == "用户主题"
    task = json.loads((waiting / "task.json").read_text(encoding="utf-8"))
    assert task["brief_revision"] == 2
    assert task["brief_confirmation"]["revision"] == 2
    assert json.loads((waiting / "briefs/revision-2.json").read_text(encoding="utf-8"))["audience"] == "客户"
    save_confirmed_brief(waiting, 1, {"topic": "用户主题", "audience": "客户"})
    with pytest.raises(RsiBadRequest):
        save_confirmed_brief(waiting, 1, {"topic": "不同请求"})


def test_stale_revision_does_not_overwrite(waiting):
    with pytest.raises(RsiBadRequest, match="版本已过期"):
        save_confirmed_brief(waiting, 0, {"topic": "错误版本"})
    assert load_brief(waiting)["topic"] == "旧主题"


def test_disk_failure_rolls_back(waiting, monkeypatch):
    from openjiuwen.rsi.artifact_rsi.ppt_opt import state
    original = state.write_json

    def fail(path, value):
        if path.name == "task.json" and value.get("brief_confirmation"):
            raise OSError("disk full")
        original(path, value)

    monkeypatch.setattr(state, "write_json", fail)
    with pytest.raises(OSError):
        save_confirmed_brief(waiting, 1, {"topic": "新主题"})
    assert load_brief(waiting)["topic"] == "旧主题"
    assert not (waiting / "briefs/revision-2.json").exists()


def test_endpoint_saves_before_resume_and_can_retry(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench
    task = SimpleNamespace(run_dir=waiting.parent)
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {})
    monkeypatch.setattr(ppt_workbench, "_write_workbench", lambda *args: None)
    calls = []

    def resume(*args, **kwargs):
        calls.append(load_brief(waiting)["topic"])
        if len(calls) == 1:
            raise RuntimeError("worker unavailable")
        return {"status": "QUEUED"}

    context = SimpleNamespace(task_service=SimpleNamespace(resume=resume), worker=object())
    params = {"task_id": "test", "brief_revision": 1, "brief": {"topic": "最终主题"}}
    with pytest.raises(RuntimeError):
        ppt_workbench.brief_answer(context, params)
    assert ppt_workbench.brief_answer(context, params)["status"] == "QUEUED"
    assert calls == ["最终主题", "最终主题"]


def test_legacy_answer_still_confirms(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench
    from openjiuwen.rsi.artifact_rsi.ppt_opt import controller
    task = SimpleNamespace(run_dir=waiting.parent)
    monkeypatch.setattr(ppt_workbench, "_task", lambda *args: task)
    monkeypatch.setattr(ppt_workbench, "_assert_presentation", lambda *args: None)
    monkeypatch.setattr(ppt_workbench, "_load_workbench", lambda *args: {})
    monkeypatch.setattr(ppt_workbench, "_write_workbench", lambda *args: None)
    calls = []
    monkeypatch.setattr(controller, "confirm_brief", lambda root, revision: calls.append(revision))
    context = SimpleNamespace(task_service=SimpleNamespace(resume=lambda *args, **kwargs: {"status": "QUEUED"}), worker=None)
    ppt_workbench.brief_answer(context, {"task_id": "test", "brief_revision": 1, "answer": "确认"})
    assert calls == [1]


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


def test_answers_confirm_brief_and_resume_worker(waiting, monkeypatch):
    from jiuwenswarm.server.rsi import ppt_workbench
    from openjiuwen.rsi.artifact_rsi.ppt_opt.state import FlowConfig
    state = {"status": "WAIT_USER", "wait_reason": "brief_questions", "brief_revision": 1,
             "config": FlowConfig(brief_questionnaire_enabled=True).model_dump(),
             "brief_draft": {"topic": "季度汇报", "input_kind": "topic"},
             "brief_questions": [{"id": "style", "title": "视觉风格", "options": [
                 {"id": name, "label": name, "updates": {"visual_requirements": name}}
                 for name in ["简洁商务", "科技现代", "沿用原风格"]]}]}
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
                                                "question_answers": {"style": "科技现代"}})
    assert result["status"] == "RUNNING" and resumed == [1]
    assert load_brief(waiting)["visual_requirements"] == "科技现代"
    current = json.loads((waiting / "task.json").read_text(encoding="utf-8"))
    assert current["status"] == "GENERATE"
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


def test_snapshot_read_does_not_contend_with_generation_lock(waiting):
    from openjiuwen.rsi.artifact_rsi.ppt_opt.state import task_lock
    from jiuwenswarm.server.rsi.ppt_brief_confirmation import load_brief_snapshot
    with task_lock(waiting):
        task, brief = load_brief_snapshot(waiting)
    assert task["brief_revision"] == 1 and brief["topic"] == "旧主题"
