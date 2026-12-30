from __future__ import annotations

from types import SimpleNamespace

import pytest
from a4p.user_authorizer import approve_user_mandate
from openjiuwen.harness.security.host import PermissionConfirmationRequest

from jiuwenswarm.agents.harness.common.a4p import runtime as a4p_runtime
from jiuwenswarm.agents.harness.common.a4p.execution_context import (
    AUTHORIZATION_EXECUTION_CONTEXTS,
    AuthorizationExecutionContext,
    AuthorizerRoute,
)
from jiuwenswarm.agents.harness.common.a4p.runtime import (
    A4PIdentity,
    A4PRuntime,
    INTERNAL_A4P_USER_ID,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
from jiuwenswarm.agents.harness.common.tools.a4p_tools import _normalize_actions


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(a4p_runtime, "get_config_dir", lambda: tmp_path)
    return A4PRuntime({"a4p": {"enabled": True}})


async def issue(runtime, actions):
    return await issue_signed_actions(runtime, _normalize_actions(actions))


async def issue_signed_actions(runtime, actions):
    prepared = await runtime.server.prepare_intent_authorization({
        "agentId": "agent-1", "userId": INTERNAL_A4P_USER_ID,
        "intent": {"actions": actions}, "validitySeconds": 60,
    })
    result = await runtime.server.complete_intent_authorization({
        "signedMandate": approve_user_mandate(prepared.mandate),
    })
    assert result.intentToken is not None
    runtime.store_intent_token("session", result.intentToken)
    await runtime.store_cron_intent_token("job", result.intentToken)
    return result.intentToken


async def matches(runtime, action, params, cron=False):
    kwargs = {"identity": A4PIdentity(agent_id="agent-1"), "action": action, "params": params}
    if cron:
        return await runtime.find_valid_cron_intent_token(cron_job_id="job", **kwargs)
    return await runtime.find_valid_intent_token(session_id="session", **kwargs)


@pytest.mark.parametrize("action,field", [
    ("read_file", "file_path"), ("list_files", "path"), ("glob", "path"), ("grep", "path"),
])
@pytest.mark.parametrize("path", [None, "", ".", "relative/file.md", "*", "/tmp/../secret", "/tmp/*/file"])
def test_invalid_read_scope(action, field, path):
    with pytest.raises(ValueError):
        _normalize_actions([{"name": action, "params": {field: path}}])


@pytest.mark.parametrize("action,field,pattern", [
    ("list_files", "path", "*"),
    ("list_files", "path", "**/*.md"),
    ("list_files", "path", "*/**"),
    ("glob", "path", "**"),
    ("grep", "path", "**"),
    ("read_file", "file_path", "**/sub/*.md"),
    ("read_file", "file_path", "*/**/*.md"),
    ("write_file", "file_path", "../**"),
    ("write_file", "file_path", "**/**/file.md"),
    ("edit_file", "file_path", "sub?/**/*.md"),
])
def test_invalid_directory_patterns(tmp_path, action, field, pattern):
    with pytest.raises(ValueError):
        _normalize_actions([{"name": action, "params": {field: str(tmp_path / pattern)}}])


@pytest.mark.parametrize("action,field", [
    ("list_files", "path"), ("read_file", "file_path"), ("write_file", "file_path"), ("edit_file", "file_path"),
])
def test_recursive_scope_requires_a_fixed_absolute_directory_below_root(tmp_path, action, field):
    for pattern in ["**", "reports/**", r"reports\**", str(tmp_path.parents[-1] / "**")]:
        with pytest.raises(ValueError):
            _normalize_actions([{"name": action, "params": {field: pattern}}])


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [False, True])
@pytest.mark.parametrize("action,field,extras", [
    ("read_file", "file_path", {"offset": 1, "limit": 5}),
    ("list_files", "path", {"show_hidden": True}),
    ("glob", "path", {"pattern": "**/*.md"}),
    ("grep", "path", {"pattern": "changed keyword", "head_limit": 10}),
])
async def test_real_token_read_tools(runtime, tmp_path, cron, action, field, extras):
    root = tmp_path / "reports"
    root.mkdir()
    target = root / "notes.md" if action == "read_file" else root
    if action == "read_file":
        target.write_text("notes")
    await issue(runtime, [{"name": action, "params": {field: str(target)}}])
    assert await matches(runtime, action, {field: str(target), **extras}, cron)
    assert await matches(runtime, action, {field: str(tmp_path / "other"), **extras}, cron) is None
    assert await matches(runtime, action, extras, cron) is None
    assert await matches(runtime, "write_file", {"file_path": str(target), "content": "x"}, cron) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["read_file", "write_file", "edit_file"])
@pytest.mark.parametrize("pattern", ["*", "*.md"])
async def test_filename_glob_does_not_cover_descendants_or_outward_links(runtime, tmp_path, action, pattern):
    root = tmp_path / "reports"
    root.mkdir()
    child = root / "nested"
    child.mkdir()
    outside = tmp_path / "secret.md"
    outside.write_text("secret")
    (root / "link.md").symlink_to(outside)
    await issue(runtime, [{"name": action, "params": {"file_path": str(root / pattern)}}])
    assert await matches(runtime, action, {"file_path": str(root / "notes.md")})
    for path in [child / "notes.md", root / "link.md", root / ".." / "secret.md"]:
        assert await matches(runtime, action, {"file_path": str(path)}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [False, True])
@pytest.mark.parametrize("action", ["read_file", "write_file", "edit_file"])
async def test_legacy_double_star_filename_is_still_single_level(runtime, tmp_path, cron, action):
    # The old issuer treated a literal "**" filename constraint like "*".
    await issue_signed_actions(runtime, [{
        "name": action, "params": {"file_path": str(tmp_path.resolve() / "**")}, "allowExtraParams": True,
    }])
    assert await matches(runtime, action, {"file_path": str(tmp_path / "notes.md")}, cron)
    assert await matches(runtime, action, {"file_path": str(tmp_path / "nested" / "notes.md")}, cron) is None
    summary = await runtime.cron_intent_authorization_summary("job")
    assert summary["actions"][0]["params"]["file_path"] == str(tmp_path.resolve() / "*")


@pytest.mark.asyncio
@pytest.mark.parametrize("pattern", ["*.md", "**", "**/*.md"])
@pytest.mark.parametrize("action", ["read_file", "write_file", "edit_file"])
async def test_replacing_approved_directory_cannot_redirect_grant(runtime, tmp_path, action, pattern):
    root = tmp_path / "reports"
    root.mkdir()
    outside = tmp_path / "other"
    outside.mkdir()
    await issue(runtime, [{"name": action, "params": {"file_path": str(root / pattern)}}])
    params = {"file_path": str(root / "report.md")}
    assert await matches(runtime, action, params)
    root.rename(tmp_path / "moved")
    root.symlink_to(outside, target_is_directory=True)
    assert await matches(runtime, action, params) is None


@pytest.mark.asyncio
async def test_recursive_grant_still_requires_valid_token_and_identity(runtime, tmp_path):
    token = await issue(runtime, [{"name": "write_file", "params": {"file_path": str(tmp_path / "**")}}])
    params = {"file_path": str(tmp_path / "nested" / "report.md")}
    assert await runtime.find_valid_intent_token(
        session_id="session", identity=A4PIdentity(agent_id="other"), action="write_file", params=params,
    ) is None
    changed = {**token, "signature": ""}
    runtime.store_intent_token("session", changed)
    assert await matches(runtime, "write_file", params) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [False, True])
async def test_recursive_listing_includes_root_without_granting_file_access(runtime, tmp_path, cron):
    root = tmp_path / "reports"
    nested = root / "2026" / "december"
    nested.mkdir(parents=True)
    note = nested / "notes.md"
    note.write_text("notes")
    await issue(runtime, [{"name": "list_files", "params": {"path": str(root / "**")}}])
    for directory in [root, nested.parent, nested]:
        assert await matches(runtime, "list_files", {"path": str(directory), "show_hidden": True}, cron)
    for path in [tmp_path, tmp_path / "reports-old", root / "2026" / ".." / "2026", note, root / "**"]:
        assert await matches(runtime, "list_files", {"path": str(path)}, cron) is None
    assert await matches(runtime, "read_file", {"file_path": str(note)}, cron) is None
    assert await matches(runtime, "glob", {"path": str(root), "pattern": "*.md"}, cron) is None


@pytest.mark.asyncio
async def test_exact_directory_does_not_grant_recursive_listing(runtime, tmp_path):
    child = tmp_path / "nested"
    child.mkdir()
    await issue(runtime, [{"name": "list_files", "params": {"path": str(tmp_path)}}])
    assert await matches(runtime, "list_files", {"path": str(tmp_path)})
    assert await matches(runtime, "list_files", {"path": str(child)}) is None


@pytest.mark.asyncio
async def test_recursive_literal_filename_cannot_match_a_different_basename(runtime, tmp_path):
    await issue(runtime, [{"name": "read_file", "params": {"file_path": str(tmp_path / "**" / "notes.md")}}])
    for directory in [tmp_path, tmp_path / "nested"]:
        assert await matches(runtime, "read_file", {"file_path": str(directory / "notes.md")})
        assert await matches(runtime, "read_file", {"file_path": str(directory / "old-notes.md")}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [False, True])
@pytest.mark.parametrize("action,extras", [
    ("read_file", {"offset": 1}),
    ("write_file", {"content": "report"}),
    ("edit_file", {"old_string": "notes", "new_string": "report"}),
])
@pytest.mark.parametrize("pattern", ["**", "**/*.md"])
async def test_recursive_file_scope_stays_within_directory_and_tool(runtime, tmp_path, cron, action, extras, pattern):
    root = tmp_path / "reports"
    nested = root / "2026" / "december"
    nested.mkdir(parents=True)
    await issue(runtime, [{"name": action, "params": {"file_path": str(root / pattern)}}])
    for directory in [root, nested.parent, nested]:
        assert await matches(runtime, action, {"file_path": str(directory / "notes.md"), **extras}, cron)
        txt = await matches(runtime, action, {"file_path": str(directory / "notes.txt"), **extras}, cron)
        assert (txt is not None) == (pattern == "**")
    for path in [
        tmp_path / "notes.md", tmp_path / "reports-old" / "notes.md",
        nested / ".." / "notes.md", nested, root / "*.md",
    ]:
        assert await matches(runtime, action, {"file_path": str(path), **extras}, cron) is None
    for other in {"read_file", "write_file", "edit_file"} - {action}:
        assert await matches(runtime, other, {"file_path": str(nested / "notes.md")}, cron) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [False, True])
async def test_recursive_scope_rechecks_outward_links_created_after_approval(runtime, tmp_path, cron):
    root = tmp_path / "reports"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "notes.md").write_text("notes")
    tools = ["read_file", "write_file", "edit_file"]
    await issue(runtime, [
        {"name": name, "params": {"file_path": str(root / "**")}} for name in tools
    ] + [{"name": "list_files", "params": {"path": str(root / "**")}}])
    (root / "link").symlink_to(outside, target_is_directory=True)
    (root / "notes.md").symlink_to(outside / "notes.md")
    assert await matches(runtime, "list_files", {"path": str(root / "link")}, cron) is None
    for name in tools:
        for path in [root / "notes.md", root / "link" / "notes.md", root / "link" / "new.md"]:
            assert await matches(runtime, name, {"file_path": str(path)}, cron) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["write_file", "edit_file"])
async def test_relative_file_grants_keep_their_original_scope(runtime, action):
    await issue(runtime, [
        {"name": action, "params": {"file_path": "notes.md"}},
        {"name": action, "params": {"file_path": "reports/*.md"}},
    ])
    for path in ["notes.md", "reports/notes.md"]:
        assert await matches(runtime, action, {"file_path": path})
    for path in ["other.md", "reports/nested/notes.md", "reports/../secret.md"]:
        assert await matches(runtime, action, {"file_path": path}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("pattern", ["*.md", "**/*.md"])
async def test_constraints_cannot_be_combined_across_different_actions(runtime, tmp_path, pattern):
    await issue(runtime, [
        {"name": "read_file", "params": {"file_path": str(tmp_path / "*.md"), "offset": 1}},
        {"name": "read_file", "params": {"file_path": str(tmp_path / "nested" / pattern), "offset": 10}},
    ])
    path = str(tmp_path / "nested" / "notes.md")
    assert await matches(runtime, "read_file", {"file_path": path, "offset": 1}) is None
    assert await matches(runtime, "read_file", {"file_path": path, "offset": 10})


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["list_files", "glob"])
async def test_discovery_is_not_read_permission(runtime, tmp_path, action):
    await issue(runtime, [{"name": action, "params": {"path": str(tmp_path)}}])
    assert await matches(runtime, "read_file", {"file_path": str(tmp_path / "notes.md")}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["glob", "grep"])
async def test_recursive_search_rechecks_new_outward_links(runtime, tmp_path, action):
    root = tmp_path / "reports"
    root.mkdir()
    await issue(runtime, [{"name": action, "params": {"path": str(root)}}])
    args = {"path": str(root), "pattern": "*.md" if action == "glob" else "secret"}
    assert await matches(runtime, action, args, cron=True)
    (root / "external").symlink_to(tmp_path, target_is_directory=True)
    assert await matches(runtime, action, args, cron=True) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("pattern", ["../*.md", "{*.md,../secret/*}", "/etc/*", "{*.md,/etc/*}", "..\\secret\\*"])
async def test_glob_cannot_escape_search_root(runtime, tmp_path, pattern):
    await issue(runtime, [{"name": "glob", "params": {"path": str(tmp_path)}}])
    assert await matches(runtime, "glob", {"path": str(tmp_path), "pattern": pattern}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [False, True])
async def test_meeting_batch_passes_permission_host(runtime, tmp_path, monkeypatch, cron):
    actions = [
        {"name": "read_file", "params": {"file_path": str(tmp_path / name)}}
        for name in ["meeting.md", "progress.md", "todo.md"]
    ] + [
        {"name": "write_file", "params": {"file_path": str(tmp_path / "minutes.md")}},
        {"name": "edit_file", "params": {"file_path": str(tmp_path / "progress.md")}},
        {"name": "edit_file", "params": {"file_path": str(tmp_path / "todo.md")}},
    ]
    await issue(runtime, actions)
    await assert_host_approves(runtime, monkeypatch, cron, actions)


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [False, True])
async def test_one_recursive_grant_covers_multiple_directory_visits(runtime, tmp_path, monkeypatch, cron):
    root = tmp_path / "reports"
    nested = root / "2026" / "december"
    nested.mkdir(parents=True)
    await issue(runtime, [
        {"name": "list_files", "params": {"path": str(root / "**")}},
        {"name": "read_file", "params": {"file_path": str(root / "**" / "*.md")}},
        {"name": "write_file", "params": {"file_path": str(root / "**" / "*.md")}},
        {"name": "edit_file", "params": {"file_path": str(root / "**" / "*.md")}},
    ])
    await assert_host_approves(runtime, monkeypatch, cron, [
        {"name": "list_files", "params": {"path": str(root)}},
        {"name": "read_file", "params": {"file_path": str(root / "summary.md")}},
        {"name": "list_files", "params": {"path": str(nested.parent)}},
        {"name": "list_files", "params": {"path": str(nested)}},
        {"name": "read_file", "params": {"file_path": str(nested / "notes.md")}},
        {"name": "write_file", "params": {"file_path": str(nested / "summary.md"), "content": "notes"}},
        {"name": "edit_file", "params": {
            "file_path": str(nested / "summary.md"), "old_string": "notes", "new_string": "report",
        }},
    ])


async def assert_host_approves(runtime, monkeypatch, cron, actions):
    config = {"a4p": {"enabled": True}, "permissions": {"enabled": True}}
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: config)
    monkeypatch.setattr(a4p_runtime, "get_a4p_runtime", lambda: runtime)
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(AuthorizationExecutionContext(
        request_id="request", session_id="session", channel_id="__cron__" if cron else "web",
        agent_id="agent-1", metadata={"cron": {"job_id": "job"}} if cron else {},
        authorizer_route=None if cron else AuthorizerRoute(
            session_id="session", app_id="default", agent_ref_mode="agent", agent_ref_id="default",
        ),
    ))
    try:
        rail = build_permission_rail(config)
        for action in actions:
            response = await rail._host.request_permission_confirmation(PermissionConfirmationRequest(
                ctx=SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: "session")),
                tool_call=SimpleNamespace(name=action["name"], arguments=action["params"]),
                result=SimpleNamespace(), auto_confirm_key="",
            ))
            assert response.approved is True
            assert response.auto_confirm is False
    finally:
        AUTHORIZATION_EXECUTION_CONTEXTS.clear()
