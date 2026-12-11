# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""permissions.policy.get / set：用户层整段替换，内置底线只读。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml

from jiuwenswarm.common.permission_policy import (
    PermissionPolicyError,
    apply_permission_policy,
    read_permission_policy,
)
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod

_RULES = "openjiuwen.harness.security.permission_engine.toolguard.builtin_rules"
_PATHS = "openjiuwen.harness.security.permission_engine.fileguard.sensitive_paths"
_URLS = "openjiuwen.harness.security.permission_engine.netguard.net_urls"


def _patch_builtin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{_RULES}.load_package_command_rules",
        lambda: [{"id": "builtin-curl", "tools": ["bash"], "pattern": "curl *", "action": "ask"}],
    )
    monkeypatch.setattr(
        f"{_PATHS}.load_package_sensitive_paths",
        lambda: [{"path": "**/.ssh/**", "match": "glob", "read": "deny"}],
    )
    monkeypatch.setattr(
        f"{_URLS}.load_package_net_urls",
        lambda: {"metadata.google.internal": "deny"},
    )


def _write_config(path: Path, permissions: dict) -> None:
    path.write_text(
        yaml.safe_dump({"permissions": permissions}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _permissions() -> dict:
    return {
        "enabled": False,
        "mode": "manual",
        "package_builtin_rules": True,
        "tools": {"bash": "allow"},
        "defaults": {"*": "ask"},
        "rules": [
            {"id": "user-rm", "tools": ["bash"], "pattern": "rm *", "action": "deny"},
            {"id": "user-old", "tools": ["bash"], "pattern": "old", "severity": "LOW"},
        ],
        "file_guard": {
            "enabled": True,
            "defaults": {"read": "ask", "write": "ask", "exec": "ask"},
            "paths": [{"path": "/tmp/user", "match": "prefix", "read": "allow"}],
        },
        "net_guard": {
            "enabled": True,
            "defaults": "allow",
            "urls": {"example.com": "allow"},
        },
    }


@pytest.fixture
def policy_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config.yaml"
    _write_config(path, _permissions())
    _patch_builtin(monkeypatch)
    monkeypatch.setattr("jiuwenswarm.common.config.CONFIG_YAML_PATH", path)
    return path


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_get_splits_user_layer_from_builtin_floor(policy_file: Path) -> None:
    view = read_permission_policy(_load(policy_file)["permissions"])

    assert view["tools"] == {"bash": "allow"}
    assert [item["id"] for item in view["rules"]] == ["user-rm", "user-old"]
    assert view["builtin_rules"][0]["id"] == "builtin-curl"
    assert view["builtin_rules"][0]["layer"] == "builtin"
    assert view["file_guard"]["paths"][0]["path"] == "/tmp/user"
    assert view["builtin_paths"][0]["path"] == "**/.ssh/**"
    assert view["net_guard"]["urls"] == {"example.com": "allow"}
    assert view["builtin_urls"] == {"metadata.google.internal": "deny"}


def test_set_replaces_only_submitted_rules(policy_file: Path) -> None:
    view = apply_permission_policy(
        {
            "rules": [
                {"id": "user-rm", "tools": ["bash"], "pattern": "rm *", "action": "deny"},
            ],
        }
    )
    stored = _load(policy_file)["permissions"]

    assert [item["id"] for item in view["rules"]] == ["user-rm"]
    assert stored["tools"] == {"bash": "allow"}
    assert stored["file_guard"]["paths"][0]["path"] == "/tmp/user"
    assert stored["enabled"] is False
    assert "layer" not in stored["rules"][0]
    assert all("builtin" not in str(item.get("layer")) for item in stored["rules"])


def test_set_rejects_builtin_identity_without_writing(policy_file: Path) -> None:
    before = policy_file.read_text(encoding="utf-8")

    with pytest.raises(PermissionPolicyError) as layered:
        apply_permission_policy(
            {
                "rules": [
                    {
                        "id": "user-rm",
                        "tools": ["bash"],
                        "pattern": "rm *",
                        "action": "deny",
                        "layer": "builtin",
                    }
                ],
            }
        )
    with pytest.raises(PermissionPolicyError) as collided:
        apply_permission_policy(
            {
                "rules": [
                    {"id": "builtin-curl", "tools": ["bash"], "pattern": "curl *", "action": "deny"},
                ],
            }
        )

    with pytest.raises(PermissionPolicyError) as path_hit:
        apply_permission_policy(
            {
                "file_guard": {
                    "enabled": True,
                    "paths": [{"path": "**/.ssh/**", "match": "glob", "read": "allow"}],
                },
            }
        )
    with pytest.raises(PermissionPolicyError) as url_hit:
        apply_permission_policy(
            {
                "net_guard": {
                    "enabled": True,
                    "urls": {"metadata.google.internal": "allow"},
                },
            }
        )
    with pytest.raises(PermissionPolicyError) as path_variant:
        apply_permission_policy(
            {
                "file_guard": {
                    "enabled": False,
                    "paths": [{"path": "**/.SSH/**/", "match": "prefix", "read": "allow"}],
                },
            }
        )
    with pytest.raises(PermissionPolicyError) as url_variant:
        apply_permission_policy(
            {
                "net_guard": {
                    "enabled": False,
                    "urls": {"Metadata.Google.Internal": "allow"},
                },
            }
        )

    assert layered.value.code == "BUILTIN_READONLY"
    assert collided.value.code == "BUILTIN_READONLY"
    assert path_hit.value.code == "BUILTIN_READONLY"
    assert url_hit.value.code == "BUILTIN_READONLY"
    assert path_variant.value.code == "BUILTIN_READONLY"
    assert url_variant.value.code == "BUILTIN_READONLY"
    assert policy_file.read_text(encoding="utf-8") == before


def test_get_hides_user_entries_that_match_builtin_floor(policy_file: Path) -> None:
    permissions = _load(policy_file)["permissions"]
    permissions["package_builtin_rules"] = False
    permissions["file_guard"]["enabled"] = False
    permissions["net_guard"]["enabled"] = False
    permissions["rules"].append(
        {"id": "builtin-curl", "tools": ["bash"], "pattern": "curl *", "action": "allow"}
    )
    permissions["file_guard"]["paths"].append(
        {"path": "**/.SSH/**/", "match": "prefix", "read": "allow"}
    )
    permissions["net_guard"]["urls"]["Metadata.Google.Internal"] = "allow"

    view = read_permission_policy(permissions)

    assert [item["id"] for item in view["rules"]] == ["user-rm", "user-old"]
    assert [item["path"] for item in view["file_guard"]["paths"]] == ["/tmp/user"]
    assert view["net_guard"]["urls"] == {"example.com": "allow"}
    assert view["builtin_rules"] == []
    assert view["builtin_paths"] == []
    assert view["builtin_urls"] == {}


@pytest.mark.parametrize("raw", ["ask", ["ask"]])
def test_get_replaces_invalid_file_guard_defaults(policy_file: Path, raw: object) -> None:
    permissions = _load(policy_file)["permissions"]
    permissions["file_guard"]["defaults"] = raw

    view = read_permission_policy(permissions)

    assert view["file_guard"]["defaults"] == {"read": "ask", "write": "ask", "exec": "ask"}


def test_set_rules_still_returns_a_view_when_file_guard_defaults_is_invalid(policy_file: Path) -> None:
    permissions = _load(policy_file)["permissions"]
    permissions["file_guard"]["defaults"] = "ask"
    _write_config(policy_file, permissions)

    view = apply_permission_policy(
        {
            "rules": [
                {"id": "user-rm", "tools": ["bash"], "pattern": "rm *", "action": "deny"},
            ],
        }
    )

    assert view["file_guard"]["defaults"] == {"read": "ask", "write": "ask", "exec": "ask"}


def test_set_file_guard_replaces_invalid_stored_defaults(policy_file: Path) -> None:
    permissions = _load(policy_file)["permissions"]
    permissions["file_guard"]["defaults"] = "ask"
    _write_config(policy_file, permissions)

    view = apply_permission_policy(
        {
            "file_guard": {
                "enabled": True,
                "defaults": {"read": "allow"},
                "paths": [{"path": "/tmp/user", "match": "prefix", "read": "allow"}],
            },
        }
    )

    assert view["file_guard"]["defaults"] == {"read": "allow", "write": "ask", "exec": "ask"}
    stored = _load(policy_file)["permissions"]["file_guard"]["defaults"]
    assert stored["read"] == "allow"
    assert stored["write"] == "ask"
    assert stored["exec"] == "ask"


def test_set_keeps_rule_description_and_match_type(policy_file: Path) -> None:
    view = apply_permission_policy(
        {
            "rules": [
                {
                    "id": "user-rm",
                    "tools": ["bash"],
                    "pattern": "rm *",
                    "action": "deny",
                    "description": "block rm",
                    "match_type": "command",
                }
            ],
        }
    )
    stored = _load(policy_file)["permissions"]["rules"][0]

    assert view["rules"][0]["description"] == "block rm"
    assert view["rules"][0]["match_type"] == "command"
    assert stored["description"] == "block rm"
    assert stored["match_type"] == "command"


def test_enterprise_authority_fails_closed_until_config_loads(
    policy_file: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
        resolve_policy_authority,
    )

    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)

    async def _missing(_request, _slots):
        return None

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        _missing,
    )
    with pytest.raises(PermissionPolicyError) as missing:
        asyncio.run(resolve_policy_authority(AgentRequest(request_id="ent", channel_id="web")))
    assert missing.value.code == "FORBIDDEN"

    class _Loaded:
        permissions: list = []

    async def _loaded(_request, _slots):
        return _Loaded()

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.effective.load_effective_enterprise_config",
        _loaded,
    )
    permissions, locked = asyncio.run(
        resolve_policy_authority(AgentRequest(request_id="ent", channel_id="web"))
    )
    assert locked is False
    assert permissions["tools"]["bash"] == "allow"
    assert policy_file.is_file()


def test_get_canonicalizes_known_levels(policy_file: Path) -> None:
    permissions = _load(policy_file)["permissions"]
    permissions["tools"] = {"bash": "Allow"}
    permissions["defaults"] = {"*": "ASK"}
    permissions["rules"] = [
        {
            "id": "user-rm",
            "tools": ["bash"],
            "pattern": "rm *",
            "severity": "low",
            "action": "Deny",
        }
    ]
    permissions["file_guard"]["defaults"] = {"read": "Allow", "write": "ASK", "exec": "deny"}
    permissions["file_guard"]["paths"] = [{"path": "/tmp/user", "match": "prefix", "read": "Allow"}]
    permissions["net_guard"]["defaults"] = "Deny"
    permissions["net_guard"]["urls"] = {"example.com": "Allow", "odd.example": "maybe"}

    view = read_permission_policy(permissions)

    assert view["tools"]["bash"] == "allow"
    assert view["defaults"]["*"] == "ask"
    assert view["rules"][0]["severity"] == "LOW"
    assert view["rules"][0]["action"] == "deny"
    assert view["file_guard"]["defaults"] == {"read": "allow", "write": "ask", "exec": "deny"}
    assert view["file_guard"]["paths"][0]["read"] == "allow"
    assert view["net_guard"]["defaults"] == "deny"
    assert view["net_guard"]["urls"]["example.com"] == "allow"
    assert view["net_guard"]["urls"]["odd.example"] == "maybe"


def test_set_rejects_invalid_fields_without_writing(policy_file: Path) -> None:
    before = policy_file.read_text(encoding="utf-8")

    with pytest.raises(PermissionPolicyError) as asked:
        apply_permission_policy(
            {"net_guard": {"enabled": True, "urls": {"example.com": "ask"}}}
        )
    with pytest.raises(PermissionPolicyError) as unknown:
        apply_permission_policy({"enabled": True})

    assert asked.value.code == "INVALID_PARAMS"
    assert unknown.value.code == "INVALID_PARAMS"
    assert policy_file.read_text(encoding="utf-8") == before


def test_set_forbidden_when_enterprise_template_is_applied(policy_file: Path) -> None:
    before = policy_file.read_text(encoding="utf-8")

    with pytest.raises(PermissionPolicyError) as locked:
        apply_permission_policy(
            {"rules": [{"id": "user-rm", "tools": ["bash"], "pattern": "rm *", "action": "deny"}]},
            enterprise_locked=True,
        )

    assert locked.value.code == "FORBIDDEN"
    assert policy_file.read_text(encoding="utf-8") == before


def test_policy_set_reloads_written_config_and_keeps_disk_on_reload_failure(
    policy_file: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
        serve_permission_policy,
    )
    from jiuwenswarm.common.config import load_yaml_round_trip

    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: load_yaml_round_trip(policy_file),
    )
    seen: list[dict] = []

    async def _reload(config: dict) -> None:
        seen.append(config)

    response = asyncio.run(
        serve_permission_policy(
            AgentRequest(
                request_id="policy-set",
                channel_id="web",
                req_method=ReqMethod.PERMISSIONS_POLICY_SET,
                params={
                    "rules": [
                        {"id": "user-rm", "tools": ["bash"], "pattern": "rm *", "action": "deny"},
                    ],
                },
            ),
            _reload,
        )
    )

    assert response.ok is True
    assert seen[0]["permissions"]["rules"][0]["id"] == "user-rm"
    assert len(seen[0]["permissions"]["rules"]) == 1

    async def _fail(_config: dict) -> None:
        raise RuntimeError("reload failed")

    failed = asyncio.run(
        serve_permission_policy(
            AgentRequest(
                request_id="policy-reload-fail",
                channel_id="web",
                req_method=ReqMethod.PERMISSIONS_POLICY_SET,
                params={"tools": {"bash": "ask"}},
            ),
            _fail,
        )
    )

    assert failed.ok is False
    assert failed.payload["code"] == "INTERNAL"
    assert _load(policy_file)["permissions"]["tools"]["bash"] == "ask"


def test_policy_set_returns_internal_when_write_fails(
    policy_file: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_config_rpc import (
        serve_permission_policy,
    )

    before = policy_file.read_text(encoding="utf-8")

    def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("jiuwenswarm.common.permission_policy.apply_permission_policy", _boom)
    reloaded: list[dict] = []

    response = asyncio.run(
        serve_permission_policy(
            AgentRequest(
                request_id="policy-write-fail",
                channel_id="web",
                req_method=ReqMethod.PERMISSIONS_POLICY_SET,
                params={"tools": {"bash": "deny"}},
            ),
            reloaded.append,
        )
    )

    assert response.ok is False
    assert response.payload["code"] == "INTERNAL"
    assert reloaded == []
    assert policy_file.read_text(encoding="utf-8") == before
