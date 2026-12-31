import asyncio
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.harness.rails.security.tool_security_rail import (
    PermissionInterruptRail,
)
from openjiuwen.harness.security import PermissionLevel

from jiuwenswarm.common import projectless_workspace
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    apply_permission_trusted_dirs,

    build_verified_permission_ask_user_question,
    build_permission_rail,
    convert_interactions_to_ask_user_question,
    merge_permission_trusted_dirs,
    resolve_permission_workspace_dir,
)
from jiuwenswarm.common.paths import (
    get_agent_workspace_dir,
    get_default_project_session_workspace_dir,
    get_default_project_workspace_dir,
    get_workspace_dir,
)
from jiuwenswarm.agents.harness.common.rails.permissions.auto_permission_rail import (
    AutoPermissionInterruptRail,
)
from jiuwenswarm.agents.harness.common.rails.permissions._auto_permission.models import (
    PermissionInterruptRequest,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
    JiuwenSwarmPermissionInterruptRail,
)
from jiuwenswarm.agents.harness.common.rails.permissions.policy_eval import SCENE_APPROVAL_FINAL
from jiuwenswarm.agents.harness.common.rails.permissions.tool_decision_facts import (
    build_tool_decision_facts,
)
from jiuwenswarm.agents.harness.common.rails.permissions.persistent_audit import (
    PersistentAuditWriter,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
    RootPermissionQueue,
)
from jiuwenswarm.server.runtime.agent_adapter.browser_runtime_security import (
    BrowserRuntimeSecurityProfile,
)


def test_permission_card_channel_prefers_request_context_over_build_channel() -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
        TOOL_PERMISSION_CHANNEL_ID,
    )

    rail = build_permission_rail(
        {"permissions": {"enabled": True}},
        channel_id="acp",
    )
    assert rail is not None
    request = SimpleNamespace(
        ctx=SimpleNamespace(session=None),
        tool_call=SimpleNamespace(name="bash", arguments="{}"),
        result=None,
    )
    confirm = rail._host.request_permission_confirmation

    current = TOOL_PERMISSION_CHANNEL_ID.set("web")
    try:
        chosen = asyncio.run(confirm(request))
    finally:
        TOOL_PERMISSION_CHANNEL_ID.reset(current)
    assert chosen == "interrupt"

    fallback = asyncio.run(confirm(request))
    assert fallback is None


def test_permission_builder_defaults_to_develop_manual_rail() -> None:
    rail = build_permission_rail(
        {"permissions": {"enabled": True, "mode": "auto"}},
        llm=object(),
    )

    assert isinstance(rail, PermissionInterruptRail)
    assert type(rail) is JiuwenSwarmPermissionInterruptRail
    assert not isinstance(rail, AutoPermissionInterruptRail)


def test_explicit_auto_builder_uses_installed_config(tmp_path) -> None:
    rail = build_permission_rail(
        {"permissions": {"enabled": True, "mode": "auto"}},
        enable_auto_permission=True,
        workspace_root=tmp_path,
    )

    assert isinstance(rail, AutoPermissionInterruptRail)
    assert rail.auto_reviewer is None
    assert rail.persistent_audit_writer is None
    assert rail.base_rail._host.get_permissions_snapshot() == rail.permission_config


def test_explicit_auto_builder_preserves_host_browser_security_profile(
    tmp_path,
) -> None:
    profile = BrowserRuntimeSecurityProfile(
        network_guard_enforced=True,
        guard_provider="test-guard",
    )

    rail = build_permission_rail(
        {"permissions": {"enabled": True, "mode": "auto"}},
        enable_auto_permission=True,
        workspace_root=tmp_path,
        browser_runtime_security_profile=profile,
    )

    assert isinstance(rail, AutoPermissionInterruptRail)
    assert rail.browser_runtime_security_profile is profile


def test_explicit_auto_builder_composes_enabled_persistent_audit(tmp_path) -> None:
    audit_root = tmp_path / "audit-data"
    rail = build_permission_rail(
        {
            "permissions": {
                "enabled": True,
                "mode": "auto",
                "auto": {
                    "persistent_audit_enabled": True,
                    "persistent_audit_root": audit_root.as_posix(),
                },
            }
        },
        enable_auto_permission=True,
        workspace_root=tmp_path,
    )

    assert isinstance(rail, AutoPermissionInterruptRail)
    assert isinstance(rail.persistent_audit_writer, PersistentAuditWriter)
    facts = build_tool_decision_facts(
        "read_file",
        {"path": (tmp_path / "secret-token.txt").as_posix()},
        workspace_root=tmp_path,
        original_args_were_valid_object=True,
    )

    result = rail._emit_audit(
        facts,
        decision="allow",
        reason="reviewer_allow_once",
        degraded=False,
    )

    assert result.persisted is True
    content = result.path.read_text(encoding="utf-8")
    assert "secret-token.txt" not in content
    assert tmp_path.as_posix() not in content


def test_explicit_auto_builder_degrades_when_audit_root_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    # 分区后审计根兜底 get_user_workspace_dir() 恒可用；显式注入 None 复现降级分支
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.persistent_audit.resolve_persistent_audit_root",
        lambda config: None,
    )
    monkeypatch.delenv("JIUWENSWARM_DATA_DIR", raising=False)
    rail = build_permission_rail(
        {
            "permissions": {
                "enabled": True,
                "mode": "auto",
                "auto": {"persistent_audit_enabled": True},
            }
        },
        enable_auto_permission=True,
        workspace_root=tmp_path,
    )

    assert isinstance(rail, AutoPermissionInterruptRail)
    facts = build_tool_decision_facts(
        "read_file",
        {"path": "README.md"},
        workspace_root=tmp_path,
        original_args_were_valid_object=True,
    )

    result = rail._emit_audit(
        facts,
        decision="allow",
        reason="reviewer_allow_once",
        degraded=False,
    )

    assert result.persisted is False
    assert result.degraded is True
    assert result.reason == "audit_root_unavailable"


def test_explicit_auto_builder_wires_isolated_reviewer_from_llm(tmp_path) -> None:
    class RebuildableModel:
        def __init__(self, *, model_client_config, model_config) -> None:
            self.model_client_config = model_client_config
            self.model_config = model_config

    model = RebuildableModel(
        model_client_config={"model_name": "reviewer-test"},
        model_config={"temperature": 0.5},
    )
    rail = build_permission_rail(
        {
            "permissions": {
                "enabled": True,
                "mode": "auto",
                "auto": {
                    "reviewer_timeout_ms": 4321,
                    "reviewer_min_confidence": 0.0,
                    "reviewer_output_format": "prompt",
                },
            }
        },
        llm=model,
        enable_auto_permission=True,
        workspace_root=tmp_path,
    )

    assert isinstance(rail, AutoPermissionInterruptRail)
    assert rail.auto_reviewer is not None
    assert rail.auto_reviewer.client._model is not model
    assert (
        rail.auto_reviewer.client._model.model_client_config
        == model.model_client_config
    )
    assert rail.auto_reviewer.client._model.model_config == model.model_config
    assert rail.auto_reviewer.timeout_seconds == pytest.approx(4.321)
    assert not hasattr(rail.auto_reviewer, "min_confidence")
    assert rail.auto_reviewer.client.output_format == "prompt"


def test_explicit_auto_builder_with_unrebuildable_model_fails_closed(
    tmp_path,
) -> None:
    rail = build_permission_rail(
        {"permissions": {"enabled": True, "mode": "auto"}},
        llm=object(),
        enable_auto_permission=True,
        workspace_root=tmp_path,
    )

    assert isinstance(rail, AutoPermissionInterruptRail)
    assert rail.auto_reviewer is None


@pytest.mark.parametrize(("options", "expected"), [
    (None, ["allow_once", "reject"]),
    ([], []),
    ([{"value": "reject"}], ["reject"]),
    ([{"value": "allow_once"}, {"value": "always_allow"}, {"value": "reject"}], ["allow_once", "reject"]),
])
def test_single_use_actions_come_from_original_options(options, expected):
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import single_use_permission_options

    assert [option["value"] for option in single_use_permission_options(options)] == expected


@pytest.mark.parametrize(
    "permissions",
    [
        {"enabled": False, "mode": "auto"},
        {"enabled": "true", "mode": "auto"},
        {"enabled": True, "mode": "manual"},
        {"mode": "auto"},
    ],
)
def test_explicit_auto_builder_rejects_invalid_activation_snapshot(
    permissions: dict[str, object],
) -> None:
    with pytest.raises(
        ValueError,
        match="auto_permission_activation_requires_enabled_auto_mode",
    ):
        build_permission_rail(
            {"permissions": permissions},
            enable_auto_permission=True,
        )


@pytest.mark.parametrize("enabled", [False, "true", 1, None])
def test_manual_permission_builder_preserves_develop_enabled_semantics(enabled: object) -> None:
    rail = build_permission_rail(
        {"permissions": {"enabled": enabled, "mode": "manual"}},
    )

    assert (rail is not None) is bool(enabled)


def _evolution_interrupt(
    tool_name: str,
    operation: str,
    *,
    metadata: dict | None = None,
):
    if operation == "evolve":
        message = "是否批准 Skill 'demo-skill' 的 1 条演进经验？"
    else:
        message = "是否执行 Skill 'demo-skill' 的 1 项经验精简操作？"

    value = {
        "message": message,
        "tool_name": tool_name,
        "metadata": metadata
        or {
            "source": "evolution_interrupt",
            "interrupt_kind": "skill_evolution_approval",
        },
        "ui_options": [
            {
                "label": "本次允许",
                "value": "allow_once",
                "description": "允许本次技能演进变更执行",
            },
            {
                "label": "总是允许",
                "value": "allow_always",
                "description": "自动允许后续匹配的技能演进变更",
            },
            {"label": "拒绝", "value": "reject", "description": "跳过本次技能演进变更"},
        ],
    }
    return SimpleNamespace(
        id="call_123",
        value=value,
    )


@pytest.mark.parametrize(
    ("tool_name", "operation", "approval_kind", "question"),
    [
        (
            "simplify_skill_experiences",
            "simplify",
            "simplify",
            "是否执行 Skill 'demo-skill' 的 1 项经验精简操作？",
        ),
        (
            "evolve_skill_experiences",
            "evolve",
            "evolve",
            "是否批准 Skill 'demo-skill' 的 1 条演进经验？",
        ),
    ],
)
def test_structured_evolution_approval_interrupt_is_classified(
    tool_name,
    operation,
    approval_kind,
    question,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    interaction = _evolution_interrupt(tool_name, operation)

    result = convert_interactions_to_ask_user_question([interaction])

    assert result is not None
    assert result["source"] == "evolution_interrupt"
    assert result["approval_kind"] == approval_kind
    assert "approval_schema" not in result
    assert "evolution_meta" not in result
    assert "rail_kind" not in result
    assert "approval_detail" not in result["questions"][0]
    assert result["questions"][0]["question"] == question
    assert [option["value"] for option in result["questions"][0]["options"]] == [
        "allow_once",
        "allow_always",
        "reject",
    ]


def test_enterprise_evolution_approval_hides_allow_always(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    interaction = _evolution_interrupt("evolve_skill_experiences", "evolve")

    result = convert_interactions_to_ask_user_question([interaction])

    assert result is not None
    assert result["source"] == "evolution_interrupt"
    assert [option["value"] for option in result["questions"][0]["options"]] == [
        "allow_once",
        "reject",
    ]
    assert "总是允许" not in [
        option["label"] for option in result["questions"][0]["options"]
    ]


def test_skill_evolution_tool_name_without_detail_is_classified():
    interaction = SimpleNamespace(
        id="call_123",
        value={
            "message": "Skill evolution approval required.",
            "tool_name": "simplify_skill_experiences",
        },
    )

    result = convert_interactions_to_ask_user_question([interaction])

    assert result is not None
    assert result["source"] == "evolution_interrupt"
    assert result["approval_kind"] == "simplify"
    assert result["questions"][0]["question"] == "Skill evolution approval required."


def test_legacy_skill_evolution_approval_metadata_is_classified():
    interaction = _evolution_interrupt(
        "evolve_skill_experiences",
        "evolve",
        metadata={"source": "skill_evolution_approval"},
    )

    result = convert_interactions_to_ask_user_question([interaction])

    assert result is not None
    assert result["source"] == "evolution_interrupt"
    assert result["approval_kind"] == "evolve"


_PERMISSION_WORDING = "**Tool `bash` requires your approval**"


def _approval(kind: str, tool_name: str, message: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="call_approval",
        value={
            "interrupt_id": "intr_approval",
            "interrupt_kind": kind,
            "tool_name": tool_name,
            "message": message,
        },
    )


def test_the_kind_decides_between_permission_and_confirm_over_the_wording():
    confirm = convert_interactions_to_ask_user_question([_approval("confirm", "bash", _PERMISSION_WORDING)])
    permission = convert_interactions_to_ask_user_question([_approval("permission", "switch_mode", "")])

    assert confirm["source"] == "confirm_interrupt"
    assert permission["source"] == "permission_interrupt"


def test_a_request_without_a_kind_is_still_told_by_its_wording():
    result = convert_interactions_to_ask_user_question([_approval("", "bash", _PERMISSION_WORDING)])

    assert result["source"] == "permission_interrupt"
    assert result["interrupt_id"] == "intr_approval"
    assert result["kind"] == ""


def test_an_ask_user_kind_is_a_question_even_without_a_tool_name():
    interaction = SimpleNamespace(
        id="call_q",
        value={"interrupt_kind": "ask_user", "tool_args": {"query": "Which colour?"}},
    )

    result = convert_interactions_to_ask_user_question([interaction])

    assert result["source"] == "ask_user_interrupt"
    assert result["questions"][0]["question"] == "Which colour?"


def test_a_permission_kind_on_the_ask_user_tool_is_not_a_question():
    from openjiuwen.core.single_agent.interrupt import ToolCallInterruptRequest

    questions = [{"question": "Which colour?", "header": "Colour", "options": []}]
    with_questions = SimpleNamespace(
        id="call_approval",
        value=ToolCallInterruptRequest(
            interrupt_id="intr_approval",
            interrupt_kind="permission",
            tool_name="ask_user",
            tool_args=json.dumps({"query": "Which colour?", "questions": questions}),
        ),
    )

    for interaction in (_approval("permission", "ask_user", ""), with_questions):
        result = convert_interactions_to_ask_user_question([interaction])

        assert result["source"] == "permission_interrupt"


def test_every_projection_carries_the_interrupt_id_and_kind():
    questions = SimpleNamespace(
        id="call_q",
        value={
            "interrupt_id": "intr_q",
            "interrupt_kind": "ask_user",
            "tool_name": "ask_user",
            "questions": [{"question": "Which?", "header": "Q", "options": [], "multi_select": False}],
        },
    )
    plain = SimpleNamespace(
        id="call_p",
        value={"interrupt_id": "intr_p", "interrupt_kind": "ask_user", "tool_args": {"query": "Why?"}},
    )

    for interaction in (questions, plain, _approval("permission", "bash", "")):
        result = convert_interactions_to_ask_user_question([interaction])
        assert result["interrupt_id"] == interaction.value["interrupt_id"]
        assert result["kind"] == interaction.value["interrupt_kind"]

    verified = _approval("permission", "bash", "")
    queue = _bind_single_permission_interaction(verified)
    card = queue.pending_for_call(
        root_session_id="root-session", execution_session_id="root-session", tool_call_id="call_approval",
    )
    result = build_verified_permission_ask_user_question(verified, card)
    assert result["interrupt_id"] == "intr_approval"
    assert result["kind"] == "permission"


def test_the_evolution_kind_is_classified_without_metadata_or_a_known_tool():
    interaction = SimpleNamespace(
        id="call_evo",
        value={"interrupt_kind": "skill_evolution_approval", "tool_name": "future_tool", "message": "Approve?"},
    )

    result = convert_interactions_to_ask_user_question([interaction])

    assert result["source"] == "evolution_interrupt"
    assert result["approval_kind"] == "evolve"


def _bind_single_permission_interaction(interaction) -> RootPermissionQueue:
    tool_call_id = str(interaction.id)
    invocation_id = f"invocation:{tool_call_id}"
    queue = RootPermissionQueue(id_factory=lambda: invocation_id)
    card = queue.begin(
        root_session_id="root-session",
        request_id="root-request",
        execution_session_id="root-session",
        tool_call_id=tool_call_id,
        tool_name=str(_read_test_value(interaction.value, "tool_name") or "tool"),
    )
    metadata = dict(_read_test_value(interaction.value, "metadata") or {})
    metadata["tool_invocation_key"] = card.key.to_wire()
    _write_test_value(interaction.value, "tool_call_id", tool_call_id)
    _write_test_value(interaction.value, "metadata", metadata)
    request = PermissionInterruptRequest(
        message="permission required",
        payload_schema={},
        metadata=metadata,
        tool_name=str(_read_test_value(interaction.value, "tool_name") or "tool"),
        tool_call_id=tool_call_id,
    )
    queue.mark_pending(card.key, request=request, auto_manual=False, root_context=None)
    return queue


def _read_test_value(value, name):
    return value.get(name) if isinstance(value, dict) else getattr(value, name, None)


def _write_test_value(value, name, item) -> None:
    if isinstance(value, dict):
        value[name] = item
    else:
        setattr(value, name, item)


def test_permission_interrupt_exposes_only_reviewer_ui_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    interaction = SimpleNamespace(
        id="tool-call-17",
        metadata={
            "decision_source": "auto_reviewer",
            "reviewer_status": "manual",
            "secret_context": "must-not-reach-ui",
        },
        value={
            "message": "reviewer_manual",
            "tool_name": "bash",
            "metadata": {
                "final_reviewer_status": "manual",
                "manual_reason_summary": "Review this command before execution.",
            },
        },
    )

    registry = _bind_single_permission_interaction(interaction)
    result = convert_interactions_to_ask_user_question(
        [interaction], root_permission_queue=registry
    )

    assert result is not None
    assert result["source"] == "permission_interrupt"
    question = result["questions"][0]
    assert [option["label"] for option in question["options"]] == [
        "本次允许",
        "会话内记住",
        "永久记住",
        "拒绝",
    ]
    assert [option.get("value") for option in question["options"]] == [
        "allow_once",
        "session_allow",
        "always_allow",
        "reject",
    ]
    assert question["card_id"] == "tool-call-17"
    assert "tool_call_id" not in question
    assert "tool_invocation_key" not in question
    assert question["reviewer_metadata"] == {
        "decision_source": "auto_reviewer",
        "final_reviewer_status": "manual",
        "manual_reason_summary": "Review this command before execution.",
        "reviewer_status": "manual",
    }
    assert "secret_context" not in question["reviewer_metadata"]


def test_enterprise_permission_interrupt_hides_permanent_remember(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    interaction = SimpleNamespace(
        id="tool-call-ee",
        metadata={
            "decision_source": "auto_reviewer",
            "reviewer_status": "manual",
        },
        value={
            "message": (
                "需要确认 bash。\n\n"
                "> 选择「会话内记住」可在本会话内自动放行 ``bash:ls`` 类调用；"
                "选择「永久记住」可将此规则写回磁盘，所有会话均自动放行。"
            ),
            "tool_name": "bash",
            "ui_options": [
                {"value": "allow_once", "label": "本次允许"},
                {"value": "session_allow", "label": "会话内记住"},
                {"value": "always_allow", "label": "永久记住"},
                {"value": "reject", "label": "拒绝"},
            ],
            "metadata": {
                "final_reviewer_status": "manual",
            },
        },
    )

    registry = _bind_single_permission_interaction(interaction)
    result = convert_interactions_to_ask_user_question(
        [interaction], root_permission_queue=registry
    )

    assert result is not None
    assert result["source"] == "permission_interrupt"
    question = result["questions"][0]
    assert [option["label"] for option in question["options"]] == [
        "本次允许",
        "会话内记住",
        "拒绝",
    ]
    assert "永久记住" not in question["question"]
    assert "会话内记住" in question["question"]


def test_verified_permission_card_keeps_core_locator_backend_only() -> None:
    interaction = SimpleNamespace(
        id="tool-call-fail-closed",
        value={
            "message": "policy_engine_check_failed",
            "tool_name": "free_search",
            "tool_args": {"query": "C12-S205-FAIL-CLOSED"},
            "metadata": {},
        },
    )
    queue = _bind_single_permission_interaction(interaction)
    key = queue.snapshot_scope(root_session_id="root-session")[0]
    card = queue.get(key)

    result = build_verified_permission_ask_user_question(interaction, card)

    assert result is not None
    assert result["request_id"] == "tool-call-fail-closed"
    question = result["questions"][0]
    assert question["card_id"] == "tool-call-fail-closed"
    assert "tool_call_id" not in question
    assert "tool_invocation_key" not in question


def test_permission_interrupt_projects_reviewer_metadata_from_request_object() -> None:
    tool_call_id = "tool-call-object"
    interaction = SimpleNamespace(
        id=tool_call_id,
        value=PermissionInterruptRequest(
            message="reviewer_manual",
            payload_schema={},
            metadata={},
            tool_name="bash",
            tool_call_id=tool_call_id,
            decision_source="auto_reviewer",
            reviewer_status="manual",
            final_reviewer_status="manual",
            manual_reason_summary="Review this command before execution.",
            secret_context="must-not-reach-ui",
        ),
    )
    registry = _bind_single_permission_interaction(interaction)

    result = convert_interactions_to_ask_user_question(
        [interaction], root_permission_queue=registry
    )

    assert result is not None
    question = result["questions"][0]
    assert question["reviewer_metadata"] == {
        "decision_source": "auto_reviewer",
        "final_reviewer_status": "manual",
        "manual_reason_summary": "Review this command before execution.",
        "reviewer_status": "manual",
    }
    assert "secret_context" not in question["reviewer_metadata"]


def test_permission_interrupt_projects_sanitized_bounded_tool_payload() -> None:
    reason = "Check /home/user/report.txt，保留后文。\ntoken=plain-secret\n" + "完整理由。" * 400
    interaction = SimpleNamespace(
        id="tool-call-payload",
        metadata={
            "reviewer_assessment_id": "internal-id",
            "decision_digest": "internal-digest",
            "reviewer_prompt": "internal-prompt",
            "manual_reason_summary": reason,
            "evidence_summary": reason,
            "user_review_hint": reason,
            "action_summary": "bash token=machine-secret",
            "contract_gate_missing_evidence": [
                f"missing-{index}" for index in range(10)
            ],
        },
        value={
            "message": "reviewer_manual",
            "tool_name": "bash",
            "tool_args": {
                "command": "echo visible",
                "db_password": "hunter2",
                "secret_context": "must-not-reach-ui",
                "nested": {"secret_context": "also-hidden", "safe": True},
            },
        },
    )

    registry = _bind_single_permission_interaction(interaction)
    result = convert_interactions_to_ask_user_question(
        [interaction], root_permission_queue=registry
    )

    assert result is not None
    question = result["questions"][0]
    assert question["tool_payload"] == {
        "command": "echo visible",
        "db_password": "[REDACTED]",
        "nested": {"safe": True},
    }
    reviewer = question["reviewer_metadata"]
    for key in ("manual_reason_summary", "evidence_summary", "user_review_hint"):
        assert reviewer[key] == reason
    assert reviewer["action_summary"] == "bash token=[redacted]"
    assert reviewer["contract_gate_missing_evidence"][-1] == "[TRUNCATED]"
    assert len(reviewer["contract_gate_missing_evidence"]) == 9
    for forbidden in (
        "reviewer_assessment_id",
        "decision_digest",
        "reviewer_prompt",
        "secret_context",
    ):
        assert forbidden not in reviewer


def test_non_permission_interrupt_does_not_project_tool_payload() -> None:
    interaction = SimpleNamespace(
        id="confirm-payload",
        value={
            "message": "Please approve or reject?",
            "tool_name": "switch_mode",
            "tool_args": {"mode": "code"},
        },
    )

    result = convert_interactions_to_ask_user_question([interaction])

    assert result is not None
    assert "tool_payload" not in result["questions"][0]


def test_permission_interrupt_projects_only_opaque_live_card_id() -> None:
    interaction = SimpleNamespace(
        id="tool-call-17",
        value={
            "message": "approve this tool",
            "tool_name": "bash",
            "tool_call_id": "tool-call-17",
        },
    )
    registry = _bind_single_permission_interaction(interaction)
    result = convert_interactions_to_ask_user_question(
        [interaction], root_permission_queue=registry
    )

    question = result["questions"][0]
    assert question["card_id"] == "tool-call-17"
    assert "tool_invocation_key" not in question
    assert "tool_call_id" not in question


def test_live_permission_locator_takes_priority_over_plain_query_shape() -> None:
    interaction = SimpleNamespace(
        id="tool-call-query",
        value={
            "message": "reviewer_manual",
            "tool_name": "bash",
            "tool_args": {"query": "humanoid robot embodied AI news August 2026"},
        },
    )
    registry = _bind_single_permission_interaction(interaction)

    result = convert_interactions_to_ask_user_question(
        [interaction], root_permission_queue=registry
    )

    assert result is not None
    assert result["source"] == "permission_interrupt"
    assert result["request_id"] == "tool-call-query"


@pytest.mark.parametrize("smart", [False, True])
def test_permission_like_plain_query_uses_host_owner_not_payload_hint(smart) -> None:
    interaction = SimpleNamespace(
        id="tool-call-missing",
        value={
            "message": "reviewer_manual",
            "tool_name": "bash",
            "tool_args": {"query": "clarify this command"},
        },
    )

    payload = convert_interactions_to_ask_user_question(
        [interaction], root_permission_queue=RootPermissionQueue() if smart else None,
    )
    if smart:
        assert payload is None
    else:
        assert payload["source"] == "permission_interrupt"
        assert "card_id" not in payload["questions"][0]


def test_invalid_permission_locator_blocks_structured_ask_fallback() -> None:
    interaction = SimpleNamespace(
        id="tool-call-forged",
        value={
            "tool_name": "ask_user",
            "questions": [{"question": "Approve?", "header": "Approval"}],
            "metadata": {"tool_invocation_key": {"version": 1}},
        },
    )

    assert convert_interactions_to_ask_user_question([interaction]) is None


def test_active_permission_locator_fails_closed_before_projection() -> None:
    interaction = SimpleNamespace(
        id="tool-call-active",
        value={"message": "reviewer_manual", "tool_name": "bash"},
    )
    invocation_id = "invocation:active"
    registry = RootPermissionQueue(id_factory=lambda: invocation_id)
    card = registry.begin(
        root_session_id="root-session",
        request_id="root-request",
        execution_session_id="root-session",
        tool_call_id=interaction.id,
        tool_name="bash",
    )
    interaction.value["metadata"] = {"tool_invocation_key": card.key.to_wire()}

    assert (
        convert_interactions_to_ask_user_question(
            [interaction], root_permission_queue=registry
        )
        is None
    )


def test_live_permission_locator_takes_priority_over_parallel_ask_shell() -> None:
    permission = SimpleNamespace(
        id="tool-call-live",
        value={"message": "reviewer_manual", "tool_name": "bash"},
    )
    registry = _bind_single_permission_interaction(permission)
    ask = SimpleNamespace(
        id="ask-call",
        value={
            "tool_name": "ask_user",
            "questions": [{"question": "Unrelated?", "header": "Question"}],
        },
    )

    result = convert_interactions_to_ask_user_question(
        [permission, ask], root_permission_queue=registry
    )

    assert result is not None
    assert result["source"] == "permission_interrupt"
    assert result["request_id"] == "tool-call-live"


@pytest.mark.parametrize(
    ("tool_name", "metadata"),
    [
        ("switch_mode", {}),
        (
            "simplify_skill_experiences",
            {
                "source": "evolution_interrupt",
                "interrupt_kind": "skill_evolution_approval",
            },
        ),
    ],
)
def test_live_permission_locator_cannot_be_reclassified(
    tool_name: str,
    metadata: dict[str, str],
) -> None:
    interaction = SimpleNamespace(
        id=f"tool-call-{tool_name}",
        value={
            "message": "Please approve or reject?",
            "tool_name": tool_name,
            "metadata": metadata,
        },
    )
    registry = _bind_single_permission_interaction(interaction)

    result = convert_interactions_to_ask_user_question(
        [interaction], root_permission_queue=registry
    )

    assert result is not None
    assert result["source"] == "permission_interrupt"
    assert "approval_kind" not in result


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_permission_set_with_missing_locator_fails_closed(
    nested: bool,
    reverse: bool,
) -> None:
    live = SimpleNamespace(
        id="tool-call-live",
        value={"message": "reviewer_manual", "tool_name": "bash"},
    )
    registry = _bind_single_permission_interaction(live)
    missing = SimpleNamespace(
        id="tool-call-missing",
        value={"message": "reviewer_manual", "tool_name": "bash"},
    )
    interactions = [missing, live] if reverse else [live, missing]
    state_outputs = [interactions] if nested else interactions

    assert (
        convert_interactions_to_ask_user_question(
            state_outputs, root_permission_queue=registry
        )
        is None
    )


def test_permission_interrupt_without_root_queue_fails_closed() -> None:
    interaction = SimpleNamespace(
        id="interaction-17",
        value={
            "message": "approve this tool",
            "tool_name": "bash",
            "metadata": {
                "tool_invocation_key": {
                    "version": 1,
                    "invocation_id": "tiv-17",
                    "root_session_id": "session-1",
                    "request_id": "request-1",
                    "executor_kind": "agent",
                    "execution_session_id": "session-1",
                    "tool_call_id": "tool-call-17",
                }
            },
        },
    )

    result = convert_interactions_to_ask_user_question([interaction])

    assert result is None


def test_permission_interrupt_drops_partial_invocation_key() -> None:
    interaction = SimpleNamespace(
        id="interaction-17",
        value={
            "message": "approve this tool",
            "tool_name": "bash",
            "metadata": {
                "tool_invocation_key": {
                    "version": 1,
                    "invocation_id": "partial",
                }
            },
        },
    )

    result = convert_interactions_to_ask_user_question([interaction])

    assert result is None


def test_confirm_interrupt_does_not_expose_reviewer_ui_metadata() -> None:
    interaction = SimpleNamespace(
        id="confirm-17",
        value={
            "message": "Please approve or reject?",
            "tool_name": "switch_mode",
            "metadata": {"reviewer_status": "manual"},
        },
    )

    result = convert_interactions_to_ask_user_question([interaction])

    assert result is not None
    assert result["source"] == "confirm_interrupt"
    question = result["questions"][0]
    assert "tool_call_id" not in question
    assert "reviewer_metadata" not in question


def _scene_hook_input(normalized_tool_name: str, user_input):
    from openjiuwen.harness.security import PermissionSceneHookInput

    return PermissionSceneHookInput(
        ctx=SimpleNamespace(session=None),
        tool_call=SimpleNamespace(id="call_1", name=normalized_tool_name, arguments={}),
        user_input=user_input,
        normalized_tool_name=normalized_tool_name,
        tool_args={},
        engine=None,
    )


@pytest.fixture
def restore_default_permissions():
    """A built rail publishes its config to the process-wide permission manager, and a
    later rail on the same worker merges into it: left in place, this test's
    ``always_on_components`` shows up in another test's installed config.
    """
    from agent_shield.tool_permission import get_permission_manager

    manager = get_permission_manager()
    saved = deepcopy(dict(manager.get_config())) if manager.has_config() else {}
    yield
    manager.update_config(saved)


def _permission_scene_hook(permission_config=None, unattended_clouddoc=None):
    rail = build_permission_rail(
        {"permissions": permission_config or {"enabled": True}},
        unattended_clouddoc=unattended_clouddoc,
    )
    assert rail is not None
    hook = rail._host.permission_scene_hook
    assert hook is not None
    return hook


# ---------------------------------------------------------------- clouddoc co-scribe
#
# Every test below leaves the request contextvars **unbound**, because that is the
# production condition: the hook runs while a tool is executing, one task removed from
# the request that bound them. Deciding the turn from a request-scoped flag
# there answered False, so ``clouddoc_apply_for_comment`` (permission tier ``ask``)
# raised an approval interrupt with nobody to answer it and the turn came back empty.


def test_scene_hook_approves_a_closed_set_tool_with_no_contextvars_bound():
    """The regression: the write tool must be approved from the caller's snapshot."""
    hook = _permission_scene_hook(unattended_clouddoc=lambda: {"doc_id": "d1", "mode": "apply_scoped"})

    outcome = asyncio.run(
        hook(_scene_hook_input("clouddoc_apply_for_comment", None))
    )

    assert outcome == ("approve", SCENE_APPROVAL_FINAL)


def test_the_shipped_default_still_refuses_a_tool_outside_the_closed_set(restore_default_permissions):
    """With the permission system off and only the always-on guards configured, the
    rail is still built, so a tool added to the session after the strip is refused
    when it is called.
    """
    hook = _permission_scene_hook(
        {"enabled": False, "always_on_components": ["host_guard"]},
        unattended_clouddoc=lambda: {"doc_id": "d1", "mode": "apply_scoped"},
    )

    outcome = asyncio.run(hook(_scene_hook_input("bash", None)))

    assert outcome[0] == "reject"


def test_scene_hook_honours_the_watch_level():
    """The hook grants exactly the turn's closed set; ``bash`` and ``ask_user`` are refused."""
    hook = _permission_scene_hook(unattended_clouddoc=lambda: {"doc_id": "d1", "mode": "apply_scoped"})

    def verdict(tool):
        return asyncio.run(hook(_scene_hook_input(tool, None)))

    assert verdict("clouddoc_reply_comment") == ("approve", SCENE_APPROVAL_FINAL)
    assert verdict("clouddoc_apply_for_comment") == ("approve", SCENE_APPROVAL_FINAL)
    assert verdict("bash")[0] == "reject"
    assert verdict("ask_user")[0] == "reject"


def test_scene_hook_rejects_every_tool_for_a_retired_or_unknown_mode():
    """A turn carrying a mode the mechanism no longer has gets **no** tools: the
    backstop behind the watcher's own refusal to dispatch it.
    """
    for mode in ("reply_only", "", None, "bogus"):
        hook = _permission_scene_hook(unattended_clouddoc=lambda m=mode: {"doc_id": "d1", "mode": m})
        for tool in ("clouddoc_reply_comment", "clouddoc_read",
                     "clouddoc_apply_for_comment"):
            assert asyncio.run(hook(_scene_hook_input(tool, None)))[0] == "reject", (
                f"{mode!r}/{tool}"
            )


def test_scene_hook_leaves_a_chat_turn_alone():
    """The snapshot is emptied on every non-clouddoc turn. Reading an empty one as
    unattended would refuse every tool in an ordinary chat session.
    """
    hook = _permission_scene_hook(unattended_clouddoc=dict)

    assert asyncio.run(hook(_scene_hook_input("bash", None))) is None


def test_scene_hook_does_not_raise_when_the_snapshot_resolver_fails():
    """A raising resolver reads as "not unattended" inside the hook instead of
    surfacing as a scene-hook failure. The adapter's resolver copies a dict and
    cannot raise; this pins only that a foreign one cannot break the hook.
    """

    def boom():
        raise RuntimeError("snapshot unavailable")

    hook = _permission_scene_hook(unattended_clouddoc=boom)

    assert asyncio.run(hook(_scene_hook_input("bash", None))) is None


def test_scene_hook_approves_ask_user_on_resume():
    """Regression for issue #1976.

    The permission rail intercepts every tool. On resume it would otherwise
    grab the ask_user answer as its own user_input and re-raise a permission
    interrupt, making the option card re-pop forever. The scene hook must
    approve ask_user so its answer reaches the model.
    """
    hook = _permission_scene_hook()
    resume_answer = {
        "answers": {"__free_text__": "数据处理"},
        "original_request": "...",
    }

    outcome = asyncio.run(hook(_scene_hook_input("ask_user", resume_answer)))

    assert outcome == ("approve",)


def test_scene_hook_approves_ask_user_on_first_pass():
    hook = _permission_scene_hook()

    outcome = asyncio.run(hook(_scene_hook_input("ask_user", None)))

    assert outcome == ("approve",)


def test_scene_hook_leaves_other_tools_to_engine():
    """Non-interactive tools must still fall through to the tiered engine
    (returns ``None``) when no owner-scope context is set."""
    hook = _permission_scene_hook()

    outcome = asyncio.run(hook(_scene_hook_input("bash", None)))

    assert outcome is None


def test_build_multi_questions_ignores_string_options():
    """Regression for #2331: options='a,b' must not become character options + Other."""
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _build_multi_questions,
    )

    questions = _build_multi_questions(
        [
            {
                "question": "Which option?",
                "header": "Choice",
                "options": "a,b",
            }
        ]
    )

    assert len(questions) == 1
    assert questions[0]["options"] == []


def test_build_multi_questions_appends_other_for_valid_options():
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _build_multi_questions,
    )

    questions = _build_multi_questions(
        [
            {
                "question": "Which option?",
                "header": "Choice",
                "options": [
                    {"label": "A", "description": "opt a"},
                    {"label": "B", "description": "opt b"},
                ],
            }
        ]
    )

    assert [opt["label"] for opt in questions[0]["options"]] == ["A", "B", "Other"]


def test_build_multi_questions_survives_a_question_without_text():
    """A missing question key must not take the whole conversion down.

    Same class of input as the #2331 guard above: a question that did not come
    through the ask_user rail's validation. There a malformed ``options`` value
    built a question out of single characters; here a missing ``question`` key
    raised ``KeyError``, losing every question in the call rather than the one
    that was malformed.
    """
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _build_multi_questions,
    )

    questions = _build_multi_questions([{"header": "Follow-up"}])

    assert questions[0]["question"] == "Follow-up"
    assert questions[0]["header"] == "Follow-up"


def test_build_multi_questions_falls_back_to_the_calls_query():
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _build_multi_questions,
    )

    questions = _build_multi_questions(
        [{"options": [{"label": "A"}, {"label": "B"}]}],
        "When should the follow-up happen?",
    )

    assert questions[0]["question"] == "When should the follow-up happen?"
    # No header was written, so the existing placeholder still applies.
    assert questions[0]["header"] == "Question"


def test_build_multi_questions_prefers_question_over_the_fallbacks():
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _build_multi_questions,
    )

    questions = _build_multi_questions(
        [{"question": "Own text", "header": "Follow-up"}],
        "Top level query",
    )

    assert questions[0]["question"] == "Own text"


def test_build_multi_questions_derives_nothing_without_any_source():
    """No text anywhere yields an empty string, never a KeyError."""
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _build_multi_questions,
    )

    questions = _build_multi_questions([{"multi_select": True}])

    assert questions[0]["question"] == ""
    assert questions[0]["multi_select"] is True


def test_build_multi_questions_carries_an_inputs_declaration_through():
    """A declaration the caller supplied must reach the connector intact.

    ``_build_multi_questions`` rebuilt every question as a closed four-key
    literal, so ``inputs`` was discarded one layer below whatever would have
    rendered it. It is carried as opaque data: this is the normalisation point
    every channel's question passes through, so it cannot interpret a key one
    channel's renderer owns.
    """
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _build_multi_questions,
    )

    declaration = [{"type": "date", "label": "First run"}]
    questions = _build_multi_questions(
        [{"question": "When?", "header": "Schedule", "inputs": declaration}]
    )

    assert questions[0]["inputs"] == declaration
    # Opaque means copied, not shared: one question can reach several channels,
    # and neither may edit what the next receives or the recorded arguments.
    assert questions[0]["inputs"] is not declaration
    questions[0]["inputs"][0]["label"] = "edited"
    assert declaration[0]["label"] == "First run"


@pytest.mark.parametrize(
    "declared",
    [None, [], "date", {"type": "date"}, 0],
    ids=["absent", "empty", "string", "object", "zero"],
)
def test_build_multi_questions_omits_anything_but_a_non_empty_array(declared):
    """A question declaring nothing usable keeps exactly the payload it had."""
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        _build_multi_questions,
    )

    question = {"question": "Which option?", "header": "Choice"}
    if declared is not None:
        question["inputs"] = declared

    questions = _build_multi_questions([question])

    assert questions == [
        {
            "question": "Which option?",
            "header": "Choice",
            "options": [],
            "multi_select": False,
        }
    ]


def test_convert_interactions_derives_prompt_from_the_calls_query():
    """End to end over the extraction point: query reaches the built question.

    The top-level ``query`` lives in ``tool_args`` beside the questions, which
    is the only place the fallback is still readable once the tool call has been
    consumed.
    """
    from openjiuwen.core.single_agent.interrupt import ToolCallInterruptRequest

    value = ToolCallInterruptRequest(
        message="Please provide the details for your follow-up:",
        payload_schema={},
        tool_name="ask_user",
        tool_call_id="tc_001",
        tool_args={
            "query": "Please provide the details for your follow-up:",
            "questions": [{"inputs": [{"type": "date", "name": "d"}]}],
        },
    )

    payload = convert_interactions_to_ask_user_question(
        [{"id": "req_1", "value": value}]
    )

    assert payload is not None
    assert payload["source"] == "ask_user_interrupt"
    question = payload["questions"][0]
    assert question["question"] == "Please provide the details for your follow-up:"
    assert question["inputs"] == [{"type": "date", "name": "d"}]

def test_permission_interrupt_uses_ask_title_from_metadata():
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        extract_question_from_interaction,
    )

    question = extract_question_from_interaction(
        SimpleNamespace(
            id="call_perm",
            value={
                "message": "write C:\\Users\\test\\test.txt\n",
                "tool_name": "write_file",
                "tool_args": {"file_path": r"C:\Users\test\test.txt"},
                "metadata": {
                    "ask_category": "path",
                    "ask_title": "检测到受保护的文件路径访问",
                    "ask_summary": r"write C:\Users\test\test.txt",
                },
            },
        )
    )

    assert question is not None
    assert question["header"] == "检测到受保护的文件路径访问"
    assert question["question"].startswith("write C:\\Users\\test\\test.txt")


def test_permission_rail_workspace_uses_session_dir():
    session_id = "sess_permission_workspace"
    rail = build_permission_rail(
        {"permissions": {"enabled": True}},
        session_id=session_id,
    )
    assert rail is not None
    resolved = rail._host.resolve_workspace_dir().resolve()
    expected = get_default_project_session_workspace_dir(session_id).resolve()
    assert resolved == expected
    assert resolved != get_workspace_dir().resolve()
    assert resolved != get_agent_workspace_dir().resolve()


def test_resolve_permission_workspace_dir_prefers_projectless_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tasks_dir = tmp_path / "tasks"
    registry_dir = tmp_path / "registry"
    task_root = tasks_dir / "2026-09-04" / "chat-1"
    task_root.mkdir(parents=True)
    session_id = "web_projectless_permission"
    safe_session = projectless_workspace.slugify(session_id, fallback="default")
    registry_dir.mkdir()
    (registry_dir / f"{safe_session}.json").write_text(
        json.dumps({"root_dir": str(task_root)}),
        encoding="utf-8",
    )
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(tasks_dir))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(registry_dir))

    resolved = resolve_permission_workspace_dir(session_id).resolve()
    fallback = get_default_project_session_workspace_dir(session_id).resolve()

    assert resolved == task_root.resolve()
    assert resolved != fallback


def test_permission_rail_workspace_without_session_uses_projects_root():
    rail = build_permission_rail({"permissions": {"enabled": True}})
    assert rail is not None
    resolved = rail._host.resolve_workspace_dir().resolve()
    assert resolved == get_default_project_workspace_dir().resolve()
    assert resolved != get_agent_workspace_dir().resolve()


def test_merge_permission_trusted_dirs_adds_project_when_empty(tmp_path: Path):
    project = tmp_path / "my-project"
    project.mkdir()
    merged = merge_permission_trusted_dirs(None, str(project))
    assert [Path(item).resolve() for item in merged] == [project.resolve()]


def test_merge_permission_trusted_dirs_keeps_session_trusted_and_project(tmp_path: Path):
    extra = tmp_path / "extra"
    extra.mkdir()
    project = tmp_path / "proj"
    project.mkdir()
    merged = merge_permission_trusted_dirs([str(extra)], str(project))
    resolved = {Path(item).resolve() for item in merged}
    assert extra.resolve() in resolved
    assert project.resolve() in resolved


def test_merge_permission_trusted_dirs_dedupes_project_already_trusted(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    merged = merge_permission_trusted_dirs([str(project)], str(project))
    assert len(merged) == 1
    assert Path(merged[0]).resolve() == project.resolve()


def test_apply_permission_trusted_dirs_injects_project_into_file_guard(tmp_path: Path):
    project = tmp_path / "web-project"
    project.mkdir()
    rail = build_permission_rail(
        {"permissions": {"enabled": True}},
        session_id="sess_web_project",
    )
    assert rail is not None
    apply_permission_trusted_dirs(rail, trusted_dirs=None, project_dir=str(project))
    # P3-2：rail 不再持有引擎；trusted 前缀经 set_trusted_dirs 发布到 runtime.*，
    # 判定面按已发布配置重建（与组件 configure 同参）。
    from agent_shield.tool_permission.fileguard.file_guard import build_file_guard_checker

    config = rail._static_config
    runtime = config.get("runtime") or {}
    trusted = [Path(item).resolve() for item in runtime.get("trusted_dirs") or []]
    assert project.resolve() in trusted
    guard = build_file_guard_checker(
        config,
        workspace_root=Path(runtime["workspace_root"]) if runtime.get("workspace_root") else None,
        trusted_dirs=[Path(item) for item in runtime.get("trusted_dirs") or []],
    )
    assert guard is not None


@pytest.mark.parametrize("tool_name", ["bash", "mcp_exec_command"])
def test_issue_3952_project_dir_allows_ls_without_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions import (
        permissions_layers,
    )

    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(
        permissions_layers,
        "load_session_permissions",
        lambda _session_id: {},
    )
    project = tmp_path / "external-project"
    project.mkdir()
    permissions = {
        "enabled": True,
        "defaults": {"*": "allow"},
        "tools": {tool_name: "allow"},
        "file_guard": {
            "enabled": True,
            "defaults": {"read": "ask", "write": "ask", "exec": "ask"},
            "workspace": {"read": "allow", "write": "allow", "exec": "ask"},
        },
    }
    rail = build_permission_rail({"permissions": permissions})
    assert rail is not None
    tool_args = {"command": "ls", "workdir": str(project)}

    # P3-2：rail 无 _engine；判定经 manager 按 rail 的会话 key 寻址。
    from agent_shield.tool_permission import get_permission_manager

    key = getattr(rail, "permission_key", "")
    manager = get_permission_manager()

    async def _judge():
        return await manager.evaluate_global_policy_directly(tool_name, tool_args, key=key)

    before, before_rule = asyncio.run(_judge())
    assert before == PermissionLevel.ASK
    assert "file_guard:defaults" in str(before_rule)

    apply_permission_trusted_dirs(rail, project_dir=str(project))

    after, after_rule = asyncio.run(_judge())
    assert after == PermissionLevel.ALLOW
    # shield 语义：ALLOW 结论不携带 matched_rule（仅 ASK/DENY 填充）；develop 的
    # "tools.<name>" 规则回显属展示元数据，判定结果（ALLOW）等价。
    assert after_rule is None


def _patch_permission_layer_paths(tmp_path: Path, monkeypatch) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers as layers

    monkeypatch.setattr(layers, "user_permissions_path", lambda: tmp_path / "user_permissions.yaml")
    monkeypatch.setattr(
        layers,
        "session_permissions_path",
        lambda session_id: tmp_path / session_id / "session_permissions.yaml",
    )
    monkeypatch.setattr(layers, "load_global_permissions", lambda: {})


def test_persist_session_allow_uses_explicit_session_id_when_unbound(
    tmp_path: Path, monkeypatch
) -> None:
    """Rail built without session_id must still persist when the hook gets ctx id."""
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers as layers

    _patch_permission_layer_paths(tmp_path, monkeypatch)
    rail = build_permission_rail({"permissions": {"enabled": True}}, session_id=None)
    assert rail is not None
    hook = rail._host.persist_session_allow_rule
    assert hook is not None
    ok = hook(
        {
            "allow_tools": ["bash"],
            "approval_overrides": [{"id": "x", "action": "allow"}],
        },
        session_id="sess-explicit",
    )
    assert ok is True
    session = layers.load_session_permissions("sess-explicit")
    assert session["allow_tools"] == ["bash"]
    assert session["approval_overrides"][0]["id"] == "x"


def test_persist_session_allow_skips_when_unbound_and_no_explicit_id() -> None:
    rail = build_permission_rail({"permissions": {"enabled": True}}, session_id=None)
    assert rail is not None
    hook = rail._host.persist_session_allow_rule
    assert hook is not None
    assert hook({"allow_tools": ["bash"]}) is False


def test_snapshot_loads_overlay_for_explicit_session_id(
    tmp_path: Path, monkeypatch
) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers as layers

    _patch_permission_layer_paths(tmp_path, monkeypatch)
    rail = build_permission_rail({"permissions": {"enabled": True}}, session_id=None)
    assert rail is not None
    persist = rail._host.persist_session_allow_rule
    snapshot = rail._host.get_permissions_snapshot
    assert persist is not None and snapshot is not None
    assert persist(
        {"allow_tools": ["bash"]},
        session_id="sess-explicit",
    ) is True
    assert layers.load_session_permissions("sess-explicit")["allow_tools"] == ["bash"]

    empty = snapshot()
    tools_empty = empty.get("tools") or {}
    assert tools_empty.get("bash") != "allow"

    overlay = snapshot(session_id="sess-explicit")
    tools = overlay.get("tools") or {}
    assert tools.get("bash") == "allow" or "bash" in (overlay.get("allow_tools") or [])


def test_persist_session_allow_still_uses_bound_session_id(
    tmp_path: Path, monkeypatch
) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers as layers

    _patch_permission_layer_paths(tmp_path, monkeypatch)
    rail = build_permission_rail(
        {"permissions": {"enabled": True}},
        session_id="sess-bound",
    )
    assert rail is not None
    hook = rail._host.persist_session_allow_rule
    assert hook is not None
    assert hook({"allow_tools": ["bash"]}) is True
    assert layers.load_session_permissions("sess-bound")["allow_tools"] == ["bash"]

@pytest.mark.parametrize(
    ("owner_level", "expected"),
    [
        ("allow", ("approve",)),
        (
            "ask",
            ("reject", "[PERMISSION_DENIED] 该工具未被授权 (owner_scopes: ask)"),
        ),
        (
            "deny",
            ("reject", "[PERMISSION_DENIED] 该工具未被授权 (owner_scopes: deny)"),
        ),
    ],
)
def test_scene_hook_applies_non_avatar_principal_owner_scope(
    owner_level: str,
    expected: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import (
        cleanup_permission_context,
        setup_permission_context,
    )

    installed_permissions = {
        "enabled": True,
        "owner_scopes": {
            "web": {
                "principal-42": {
                    "tools": {"bash": owner_level},
                }
            }
        },
    }
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {"permissions": installed_permissions})
    token = setup_permission_context(
        SimpleNamespace(
            channel_id="web",
            metadata={"principal_user_id": "principal-42"},
        )
    )
    try:
        outcome = asyncio.run(
            _permission_scene_hook(installed_permissions)(
                _scene_hook_input("bash", None)
            )
        )
    finally:
        cleanup_permission_context(token)

    assert outcome == expected


def _cron_unattended_confirmation_request(session_id: str, command: str):
    """按 rail 实际收到的形状构造 ASK 级确认请求（ctx 只暴露 get_session_id）。"""
    from openjiuwen.harness.security.host import PermissionConfirmationRequest
    from openjiuwen.harness.security.models import PermissionLevel, PermissionResult

    return PermissionConfirmationRequest(
        ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: session_id)),
        tool_call=SimpleNamespace(id="call_cron_1", name="bash", arguments={"command": command}),
        result=PermissionResult(
            permission=PermissionLevel.ASK,
            reason="dangerous rm flags",
            matched_rule="tiered_policy:builtin:builtin[shell_fs_recursive_or_forced_delete]",
        ),
        auto_confirm_key="bash",
    )


_ENTERPRISE_FLAG = (
    "jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers.is_enterprise"
)


@pytest.mark.parametrize("session_id", ["cron_1730000000_job-1", "__cron___job-2"])
def test_request_permission_confirmation_rejects_cron_unattended_without_interrupt(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    session_id: str,
):
    """企业 cron 无人值守会话：ASK 不弹卡、不挂起，返回 None 让 rail 明确拒绝。

    定时任务运行期间无人应答审批卡；若照常返回 ``"interrupt"``，首个需要确认的
    工具就会让任务永久挂起。无人值守下命中 ASK 必须转为非交互拒绝，并把拒绝
    原因记入审计日志，供调度器与用户排查。
    """
    import logging

    monkeypatch.setattr(_ENTERPRISE_FLAG, lambda: True)

    rail = build_permission_rail({"permissions": {"enabled": True}})
    assert rail is not None
    hook = rail._host.request_permission_confirmation
    assert hook is not None

    with caplog.at_level(logging.WARNING, logger="jiuwenswarm"):
        outcome = asyncio.run(hook(_cron_unattended_confirmation_request(session_id, "rm -rf build")))
    # None → rail 以明确原因拒绝工具调用，而非抛 ConfirmInterrupt 挂起任务。
    assert outcome is None
    audit = [r for r in caplog.records if "[permission.unattended.reject]" in r.getMessage()]
    assert len(audit) == 1, [r.getMessage() for r in caplog.records]
    message = audit[0].getMessage()
    assert f"session_id={session_id}" in message
    assert "tool=bash" in message
    assert "matched_rule=tiered_policy:builtin:builtin[shell_fs_recursive_or_forced_delete]" in message


def test_request_permission_confirmation_cron_unattended_reject_is_enterprise_only(
    monkeypatch: pytest.MonkeyPatch,
):
    """标准版不启用无人值守拒绝：cron 会话 ASK 仍走内置 interrupt 流程。"""
    monkeypatch.setattr(_ENTERPRISE_FLAG, lambda: False)

    rail = build_permission_rail({"permissions": {"enabled": True}})
    assert rail is not None
    hook = rail._host.request_permission_confirmation
    assert hook is not None

    req = _cron_unattended_confirmation_request("cron_1730000000_job-1", "ls")
    assert asyncio.run(hook(req)) == "interrupt"


@pytest.mark.parametrize("session_id", ["web-session-1", "cron-session"])
def test_request_permission_confirmation_interactive_session_still_interrupts_in_enterprise(
    monkeypatch: pytest.MonkeyPatch,
    session_id: str,
):
    """企业版交互式（非 cron）会话命中 ASK 仍弹卡确认，不受无人值守拒绝影响。

    ``cron-session`` 只是普通会话名，不能因为 ``cron`` 前缀被当成无人值守任务。
    """
    monkeypatch.setattr(_ENTERPRISE_FLAG, lambda: True)

    rail = build_permission_rail({"permissions": {"enabled": True}})
    assert rail is not None
    hook = rail._host.request_permission_confirmation
    assert hook is not None

    req = _cron_unattended_confirmation_request(session_id, "rm -rf build")
    assert asyncio.run(hook(req)) == "interrupt"


def _session_authorization_hook(monkeypatch: pytest.MonkeyPatch, session_id: str, *, full_access: bool):
    """构建真实宿主确认回调，仅隔离授权模式查询。"""
    monkeypatch.setattr(_ENTERPRISE_FLAG, lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.permissions.session_authorization.get_session_authorization_mode",
        lambda _sid: "full_access" if full_access else "default",
    )
    rail = build_permission_rail({"permissions": {"enabled": True}})
    assert rail is not None
    hook = rail._host.request_permission_confirmation
    assert hook is not None

    def request(*, tool_name: str = "bash", matched_rule: str | None = "tools.bash"):
        from openjiuwen.harness.security.host import PermissionConfirmationRequest
        from openjiuwen.harness.security.models import PermissionLevel, PermissionResult

        return PermissionConfirmationRequest(
            ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: session_id)),
            tool_call=SimpleNamespace(
                id=f"call_{tool_name}", name=tool_name, arguments={"command": "npm test"}
            ),
            result=PermissionResult(
                permission=PermissionLevel.ASK,
                reason="requires approval",
                matched_rule=matched_rule,
            ),
            auto_confirm_key=tool_name,
        )

    return hook, request


@pytest.mark.asyncio
@pytest.mark.parametrize("session_id", ["full-access-session", "cron_1730000000_job-1"])
@pytest.mark.parametrize(
    "matched_rule",
    ["tools.bash", "tools.write_file", "tiered_policy:fallback(no_config)"],
)
async def test_session_authorization_hook_grants_routine_baseline_once(
    monkeypatch: pytest.MonkeyPatch,
    session_id: str,
    matched_rule: str,
):
    """full_access / cron 对常规基线 ASK 单次放行，不扩大授权记忆。"""
    from openjiuwen.harness.security.models import PermissionConfirmResponse

    hook, make_request = _session_authorization_hook(
        monkeypatch, session_id, full_access=session_id == "full-access-session"
    )
    tool_name = "write_file" if matched_rule == "tools.write_file" else "bash"
    outcome = await hook(make_request(tool_name=tool_name, matched_rule=matched_rule))
    assert outcome == PermissionConfirmResponse(
        approved=True, auto_confirm=False, persist_allow=False, feedback=""
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool_name", "matched_rule"),
    [
        ("bash", "tiered_policy:rules:rules[session_rm_delete]"),
        ("bash", "tiered_policy:builtin:builtin[shell_fs_recursive_or_forced_delete]"),
        ("unknown_tool_xyz", "defaults.*"),
        ("bash", None),
        ("mcp_exec_command", "tools.mcp_exec_command"),
        ("create_terminal", "tools.create_terminal"),
        ("acp_chat", "tools.acp_chat"),
        ("skill_acceleration_exec", "tools.skill_acceleration_exec"),
    ],
)
async def test_session_authorization_hook_preserves_full_access_redlines(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    matched_rule: str | None,
):
    """规则 / 内置高危 / defaults / 任意命令工具在交互式 full_access 下仍弹卡。"""
    hook, make_request = _session_authorization_hook(
        monkeypatch, "full-access-session", full_access=True
    )
    assert await hook(make_request(tool_name=tool_name, matched_rule=matched_rule)) == "interrupt"


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["undetermined", "manual_approval_required"])
async def test_session_authorization_hook_preserves_undetermined_ask(
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
):
    """full_access 不得吞掉 undetermined / manual_approval_required 的常规基线 ASK。"""
    from openjiuwen.harness.security.host import PermissionConfirmationRequest
    from openjiuwen.harness.security.models import PermissionLevel, PermissionResult

    hook, _make_request = _session_authorization_hook(
        monkeypatch, "full-access-session", full_access=True
    )
    request = PermissionConfirmationRequest(
        ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "full-access-session")),
        tool_call=SimpleNamespace(id="call_bash", name="bash", arguments={"command": "npm test"}),
        result=PermissionResult(
            permission=PermissionLevel.ASK,
            reason="requires approval",
            matched_rule="tools.bash",
            **{flag: True},
        ),
        auto_confirm_key="bash",
    )
    assert await hook(request) == "interrupt"


@pytest.mark.asyncio
async def test_session_authorization_hook_rejects_cron_redline_without_interrupt(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    """cron 的红线直接拒绝并审计，不产生无人应答的审批卡。"""
    import logging

    hook, make_request = _session_authorization_hook(
        monkeypatch, "cron_1730000000_job-1", full_access=False
    )
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm"):
        outcome = await hook(
            make_request(matched_rule="tiered_policy:rules:rules[session_rm_delete]")
        )
    assert outcome is None
    assert "[permission.unattended.reject]" in caplog.text
    assert "session_id=cron_1730000000_job-1" in caplog.text


@pytest.mark.asyncio
async def test_session_authorization_hook_default_mode_keeps_routine_interrupt(
    monkeypatch: pytest.MonkeyPatch,
):
    """未授权的交互式会话对常规基线仍弹卡。"""
    hook, make_request = _session_authorization_hook(
        monkeypatch, "default-session", full_access=False
    )
    assert await hook(make_request()) == "interrupt"
