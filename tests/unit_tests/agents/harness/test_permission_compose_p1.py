# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""P1 compose: Global ⊕ User ⊕ Session, no Agent overlay.

Session cannot write deny/ask. User/Session allow may relax a higher-layer
whole-tool ask; deny still wins.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from agent_shield.tool_permission import get_permission_manager
from openjiuwen.harness.security import PermissionLevel

from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
    compose_host_effective_permissions,
)


async def _tiered(effective: dict, tool: str, args: dict):
    """Tiered-layer raw verdict via the shield manager; ``config`` is a one-off engine."""
    return await get_permission_manager().evaluate_tiered_policy_directly(
        tool, args, config=effective,
    )


def test_missing_user_and_session_are_empty() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "tools": {"bash": "ask"},
            "defaults": {"*": "allow"},
        },
        user_permissions=None,
        session_permissions=None,
    )
    assert effective["enabled"] is True
    assert effective["tools"]["bash"] == "ask"


def test_session_drops_deny_and_ask_and_enabled() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={"enabled": True, "defaults": {"*": "allow"}},
        user_permissions={"ask_tools": ["bash"]},
        session_permissions={
            "enabled": False,
            "deny_tools": ["python"],
            "ask_tools": ["write_file"],
            "allow_tools": ["bash", "python"],
        },
    )
    assert effective["tools"].get("bash") == "allow"
    assert "python" not in effective.get("deny_tools", [])
    assert "write_file" not in effective.get("ask_tools", [])
    assert effective.get("enabled") is True


def test_session_allow_relaxes_user_ask() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={"enabled": True, "defaults": {"*": "allow"}},
        user_permissions={"ask_tools": ["bash"]},
        session_permissions={"allow_tools": ["bash"]},
    )
    assert effective["tools"]["bash"] == "allow"


def test_session_allow_relaxes_global_ask() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "tools": {"mcp_fetch_webpage": "ask"},
            "defaults": {"*": "allow"},
        },
        user_permissions={},
        session_permissions={"allow_tools": ["mcp_fetch_webpage"]},
    )
    assert effective["tools"]["mcp_fetch_webpage"] == "allow"


def test_user_allow_relaxes_global_ask() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "tools": {"mcp_fetch_webpage": "ask"},
            "defaults": {"*": "allow"},
        },
        user_permissions={"allow_tools": ["mcp_fetch_webpage"]},
        session_permissions={},
    )
    assert effective["tools"]["mcp_fetch_webpage"] == "allow"


def test_session_allow_cannot_relax_user_deny() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={"enabled": True, "defaults": {"*": "allow"}},
        user_permissions={"deny_tools": ["bash"]},
        session_permissions={"allow_tools": ["bash"]},
    )
    assert effective["tools"]["bash"] == "deny"


def test_user_allow_cannot_relax_global_deny() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "tools": {"bash": "deny"},
            "defaults": {"*": "allow"},
        },
        user_permissions={"allow_tools": ["bash"]},
        session_permissions={"allow_tools": ["bash"]},
    )
    assert effective["tools"]["bash"] == "deny"


def test_user_ask_still_tightens_global_allow() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "tools": {"bash": "allow"},
            "defaults": {"*": "allow"},
        },
        user_permissions={"ask_tools": ["bash"]},
    )
    assert effective["tools"]["bash"] == "ask"


def test_session_allow_relaxes_unlisted_tool() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "defaults": {"*": "ask"},
        },
        user_permissions={},
        session_permissions={"allow_tools": ["bash"]},
    )
    assert effective["tools"]["bash"] == "allow"


async def test_user_severity_only_rule_still_judged_ask() -> None:
    """Severity-only rules keep their tiered judgment: HIGH maps to ASK.

    P3 d2 后 compose 不再注入 severity→action（旧引擎 severity_to_action 随
    引擎退场）；HIGH/MEDIUM/LOW 的动作映射由 shield tiered 组件按
    permission_mode 在判定时完成。
    """
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "tools": {"bash": "allow"},
            "defaults": {"*": "allow"},
            "rules": [
                {
                    "id": "user_rm_severity_only",
                    "tools": ["bash"],
                    "match_type": "command",
                    "pattern": "re:(?i)compose-p1-severity-marker",
                    "severity": "HIGH",
                }
            ],
        }
    )
    user = next(r for r in effective["rules"] if r.get("id") == "user_rm_severity_only")
    assert user["severity"] == "HIGH"
    level, matched = await _tiered(
        effective, "bash", {"command": "echo compose-p1-severity-marker"},
    )
    assert level == PermissionLevel.ASK
    assert "user_rm_severity_only" in matched


async def test_strict_mode_maps_medium_rules_to_ask() -> None:
    """Issue #45: strict + bash allow + MEDIUM pwd/ls rules → ask card."""
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "permission_mode": "strict",
            "package_builtin_rules": False,
            "tools": {"bash": "allow"},
            "defaults": {"*": "allow"},
            "rules": [
                {
                    "id": "pwd_medium",
                    "tools": ["bash"],
                    "pattern": "pwd *",
                    "severity": "MEDIUM",
                },
                {
                    "id": "ls_medium",
                    "tools": ["bash"],
                    "pattern": "ls *",
                    "severity": "MEDIUM",
                },
            ],
        }
    )
    by_id = {r["id"]: r for r in effective["rules"]}
    assert by_id["pwd_medium"]["severity"] == "MEDIUM"
    for command, rule_id in (("pwd", "pwd_medium"), ("ls", "ls_medium")):
        level, matched = await _tiered(
            effective, "bash", {"command": command},
        )
        assert level == PermissionLevel.ASK
        assert rule_id in matched


async def test_normal_mode_maps_medium_rules_to_allow() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "permission_mode": "normal",
            "package_builtin_rules": False,
            "tools": {"bash": "allow"},
            "defaults": {"*": "allow"},
            "rules": [
                {
                    "id": "pwd_medium",
                    "tools": ["bash"],
                    "pattern": "pwd *",
                    "severity": "MEDIUM",
                },
            ],
        }
    )
    assert effective["rules"][0]["severity"] == "MEDIUM"
    level, matched = await _tiered(
        effective, "bash", {"command": "pwd"},
    )
    assert level == PermissionLevel.ALLOW
    assert "pwd_medium" in matched


async def test_explicit_action_ignores_permission_mode() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "permission_mode": "strict",
            "package_builtin_rules": False,
            "tools": {"bash": "allow"},
            "rules": [
                {
                    "id": "explicit_allow",
                    "tools": ["bash"],
                    "pattern": "pwd *",
                    "severity": "MEDIUM",
                    "action": "allow",
                },
            ],
        }
    )
    assert effective["rules"][0]["action"] == "allow"
    level, _ = await _tiered(effective, "bash", {"command": "pwd"})
    assert level == PermissionLevel.ALLOW


def test_compose_drops_session_net_guard() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={"enabled": True, "defaults": {"*": "allow"}},
        session_permissions={
            "net_guard": {
                "enabled": False,
                "defaults": "deny",
                "urls": {"example.com": "deny"},
            }
        },
    )
    ng = effective["net_guard"]
    assert ng["enabled"] is True
    assert ng["defaults"] == "allow"
    assert "example.com" not in ng["urls"]


def test_user_cannot_disable_net_guard_or_widen_deny() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "defaults": {"*": "allow"},
            "net_guard": {
                "enabled": True,
                "defaults": "deny",
                "urls": {"evil.example": "deny"},
            },
        },
        user_permissions={
            "net_guard": {
                "enabled": False,
                "defaults": "allow",
                "urls": {"evil.example": "allow", "corp.example": "deny"},
            }
        },
    )
    ng = effective["net_guard"]
    assert ng["enabled"] is True
    assert ng["defaults"] == "deny"
    assert ng["urls"]["evil.example"] == "deny"
    assert ng["urls"]["corp.example"] == "deny"


def test_compose_defaults_shell_guard_both_on() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={"enabled": True, "defaults": {"*": "allow"}},
    )
    sg = effective["shell_guard"]
    assert sg["unknown_structure"] is True
    assert sg["interpreter_sink"] is True


def test_compose_drops_session_shell_guard() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={"enabled": True, "defaults": {"*": "allow"}},
        session_permissions={
            "shell_guard": {"unknown_structure": False, "interpreter_sink": False},
        },
    )
    sg = effective["shell_guard"]
    assert sg["unknown_structure"] is True
    assert sg["interpreter_sink"] is True


def test_user_can_disable_shell_guard_flags() -> None:
    effective = compose_host_effective_permissions(
        global_permissions={
            "enabled": True,
            "defaults": {"*": "allow"},
            "shell_guard": {"unknown_structure": True, "interpreter_sink": True},
        },
        user_permissions={
            "shell_guard": {"unknown_structure": False, "interpreter_sink": False},
        },
    )
    sg = effective["shell_guard"]
    assert sg["unknown_structure"] is False
    assert sg["interpreter_sink"] is False


async def test_high_risk_command_asks_with_master_switch_off() -> None:
    """Once enabled, the guard asks before account and privilege commands even with the switch off."""
    resource = Path(__file__).parents[4] / "jiuwenswarm/resources/config.yaml"
    template = yaml.safe_load(resource.read_text(encoding="utf-8"))["permissions"]
    manager = get_permission_manager()

    async def verdict(global_permissions: dict, command: str) -> str:
        effective = compose_host_effective_permissions(global_permissions=global_permissions)
        result = await manager.check_permission("bash", {"command": command}, config=effective)
        return str(result.permission.value)

    # The guard ships disabled, so the default config keeps its behaviour.
    assert template["high_risk_command"]["enabled"] is False
    shipped = {
        "enabled": False,
        "always_on_components": template["always_on_components"],
        "high_risk_command": template["high_risk_command"],
    }
    assert await verdict(shipped, "useradd -m test") == "allow"

    # Turning it on is enough: it joins the always-on components although the list omits it.
    enabled = {**shipped, "high_risk_command": {**template["high_risk_command"], "enabled": True}}
    effective = compose_host_effective_permissions(global_permissions=enabled)
    assert effective["always_on_components"] == ["host_guard", "high_risk_command"]
    for command in (
        "useradd -m test",
        "/usr/sbin/useradd -m test",
        "sudo -n useradd x",
        "sudo -u root passwd u",
        "env X=1 groupadd g",
        "sh -c 'passwd u'",
        "bash -c \"useradd -m test\"",
        "echo `useradd x`",
        "echo 'x ALL=(ALL) NOPASSWD:ALL' >> /etc/sudoers",
        "echo x >| /etc/sudoers",
        "cp new-sudoers /etc/sudoers",
        "tee /etc/passwd < f",
        "cp a /etc/sudoers 2>/dev/null",
        "sed -i s/a/b/ /etc/passwd",
        "echo x > /etc//sudoers",
        "echo x > /etc/./sudoers",
        "cp x /etc//sudoers",
        "tee /etc//passwd",
        "net user test /add",
        "echo x\nnet user test /add",
        "New-LocalUser -Name test",
        'bash.exe -c "useradd -m test"',
        "bash -c 'cp a /etc/passwd'",
    ):
        assert await verdict(enabled, command) == "ask"
    # PowerShell launched as bash is asked or denied; it must not run unchecked.
    for command in (
        'powershell.exe -Command "net user x /add"',
        'pwsh.exe -Command "net user x /add"',
    ):
        assert await verdict(enabled, command) in {"ask", "deny"}
    # Only an invoked command counts; mentioning or reading the same names does not.
    for command in (
        "ls -la",
        "cat /etc/passwd",
        "echo $PASSWD",
        "sed -n 1,5p /etc/passwd",
        "cp /etc/passwd /tmp/passwd.bak",
        "cp /etc/passwd /tmp/x 2>/dev/null",
        "ls -l /usr/sbin/useradd",
        "sudo -n ls /usr/sbin/useradd",
        'echo "useradd -m x"',
        'Write-Host "Set-LocalUser"',
        "Get-Help New-LocalUser",
        "cp /etc/passwd /tmp/x\ncat /etc/sudoers",
        "cat > Dockerfile <<EOF\nRUN useradd -m app\nEOF",
        'echo "cp x /etc/passwd"',
        'Write-Host "sudo tee /etc/sudoers"',
        "echo remember to cp a /etc/passwd",
        'echo "x > /etc/sudoers"',
    ):
        assert await verdict(enabled, command) == "allow"

    # An explicitly empty list keeps no always-on component.
    empty = {**enabled, "always_on_components": []}
    assert compose_host_effective_permissions(global_permissions=empty)["always_on_components"] == []
