"""The shared consultation Skill follows normal sandbox resource permissions."""

from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.sys_operation import SysOperation
from openjiuwen.extensions.sys_operation.sandbox.providers.adx import _adx_create_body
from jiuwenswarm.server.runtime.agent_adapter import sysop_builder as builder
from jiuwenswarm.server.runtime.moa_policy import ConsultationPolicyStore


@pytest.fixture
def skill_dir(tmp_path):
    return ConsultationPolicyStore(tmp_path / "moa").initialize()


def test_consultation_skill_uses_normal_sandbox_mount_and_fallback(skill_dir, tmp_path):
    kwargs = {"project_dir": tmp_path / "project", "fallback_on_failure": True,
              "excluded_commands": ["host-command"]}
    kwargs["project_dir"].mkdir()
    ordinary = builder.create_sandbox_sysop_card("http://unused", "jiuwenbox", **kwargs)
    moa = builder.create_sandbox_sysop_card(
        "http://unused", "jiuwenbox", consultation_skill_dir=str(skill_dir), **kwargs,
    )
    assert ordinary is not None and moa is not None
    isolation_key = SysOperation(moa).isolation_key_template
    assert isolation_key != SysOperation(ordinary).isolation_key_template
    assert "_moa_skill_" in isolation_key
    assert "_moa_ro_" not in isolation_key
    params = moa.gateway_config.launcher_config.extra_params
    assert params["fallback_on_failure"] is True
    assert params["excluded_commands"] == ["host-command"]
    assert {"host_path": str(skill_dir), "sandbox_path": str(skill_dir), "mode": "rw"} in (
        params["policy"]["filesystem_policy"]["bind_mounts"]
    )


@pytest.mark.parametrize("deny_parent", [False, True])
def test_explicit_deny_applies_to_consultation_skill(skill_dir, deny_parent):
    denied = skill_dir.parent if deny_parent else skill_dir
    policy, _ = builder.build_filesystem_policy(
        {"deny": [str(denied)], "allow": [str(skill_dir / "SKILL.md"), str(skill_dir)]},
        consultation_skill_dir=str(skill_dir),
    )
    assert str(skill_dir) in policy["filesystem_policy"]["read_only"]
    assert str(skill_dir) not in policy["filesystem_policy"].get("read_write", [])
    assert str(skill_dir / "SKILL.md") not in policy["filesystem_policy"].get("read_write", [])
    scoped = [mount for mount in policy["filesystem_policy"]["bind_mounts"]
              if Path(mount["sandbox_path"]).is_relative_to(skill_dir)]
    assert scoped == [{"host_path": str(skill_dir), "sandbox_path": str(skill_dir), "mode": "ro"}]


@pytest.mark.parametrize("configured_mode", [None, "ro"])
def test_adx_skill_mount_preserves_existing_scope_and_permissions(
    skill_dir, tmp_path, monkeypatch, configured_mode,
):
    endpoint = {"type": "adx-environment", "url": "http://unused"}
    monkeypatch.setattr(builder, "is_agentos_runtime", lambda: True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_USER_DIRECTORY", "/host/user")
    monkeypatch.setattr(builder, "get_sandbox_endpoint", lambda: endpoint)
    normal = {"host_path": "/host/user/workspace", "target": str(tmp_path / "workspace"), "options": ["rw"]}
    existing = [normal]
    if configured_mode is not None:
        existing.append({"host_path": "/host/user/moa", "target": str(skill_dir.parent), "options": ["ro"]})
    monkeypatch.setattr(
        builder, "_build_adx_extra_params", lambda: {"image": "fixture", "mounts": list(existing)},
    )
    ordinary = builder.create_sandbox_sysop_card(endpoint["url"], endpoint["type"], isolation_custom_id="same-entry")
    moa = builder.create_sandbox_sysop_card(
        endpoint["url"], endpoint["type"], isolation_custom_id="same-entry",
        consultation_skill_dir=str(skill_dir),
    )
    assert ordinary is not None and moa is not None
    assert SysOperation(ordinary).isolation_key_template != SysOperation(moa).isolation_key_template
    assert ordinary.gateway_config.launcher_config.extra_params["mounts"] == existing
    body = _adx_create_body(moa.gateway_config.launcher_config.extra_params, "supervisor")
    assert body["mounts"] == [
        *[{"type": "bind", **mount} for mount in existing],
        {"type": "bind", "host_path": "/host/user/moa/consult-reference-models",
         "target": str(skill_dir), "options": [configured_mode or "rw"]},
    ]



@pytest.mark.asyncio
@pytest.mark.parametrize("conch", [False, True])
async def test_jev_sandbox_patch_recreates_only_its_own_scope(skill_dir, tmp_path, monkeypatch, conch):
    from openjiuwen.extensions.sys_operation.sandbox.providers import jiuwenbox
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    sandbox_type = "jiuwenbox-conch" if conch else "jiuwenbox"
    monkeypatch.setattr(builder, "get_sandbox_endpoint", lambda: {
        "type": sandbox_type, "template_name": "temporary-test-template",
    })
    card = builder.create_sandbox_sysop_card(
        "http://unused", sandbox_type, files_runtime={}, consultation_skill_dir=str(skill_dir),
        project_dir=tmp_path,
    )
    assert card is not None
    launcher = card.gateway_config.launcher_config
    scoped_key = jiuwenbox.build_jiuwenbox_shared_scope_key(launcher.base_url, SysOperation(card).isolation_key_template)
    recreate = AsyncMock(return_value="new-scoped-sandbox")
    monkeypatch.setattr(jiuwenbox, "force_recreate_jiuwenbox_sandbox", recreate)
    instance = SimpleNamespace(
        _sys_operation_card=card,
        _consultation_skill_dir=lambda: str(skill_dir),
        _resolve_project_dir_for_sandbox=lambda: str(tmp_path),
        _resolve_windows_sandbox_task_workspace=lambda project_dir, startup_mode: None,
        _sys_operation_isolation_key=lambda current: SysOperation(current).isolation_key_template,
        _is_code_agent=False,
    )
    await JiuWenSwarmDeepAdapter.apply_sandbox_runtime_patch(
        instance, {"files": {}, "fallback_on_failure": True}, files_changed=True,
    )
    assert recreate.await_args.kwargs["shared_key"] == scoped_key
    # Windows hosts pin the windows runtime for internal-startup jiuwenbox
    # cards; other platforms leave the runtime unset.
    expected_runtime = "conch" if conch else ("windows" if sys.platform == "win32" else None)
    assert recreate.await_args.kwargs["sandbox_runtime"] == expected_runtime
    assert launcher.extra_params["fallback_on_failure"] is not conch
    assert launcher.extra_params["sandbox_id"] == "new-scoped-sandbox"
