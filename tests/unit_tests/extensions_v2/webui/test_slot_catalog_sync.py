"""Keep the frontend slot catalog aligned with the AgentServer slot specs."""

from __future__ import annotations

import re
from pathlib import Path

from jiuwenswarm.extensions_v2.webui.constants import SLOT_SPECS

_FRONTEND_SLOTS = (
    Path(__file__).resolve().parents[4]
    / "jiuwenswarm/channels/web/frontend/src/features/webui/catalog/slots.ts"
)

# Gateway-only slots are declared by the same frontend catalog but have no
# AgentServer SlotSpec. Keep this list explicit so a new gateway slot cannot
# silently hide a missing AgentServer declaration.
_GATEWAY_ONLY_SLOTS = frozenset({
    "application.appearance",
    "application.background",
    "application.presentation",
    "application.splash",
})

# The input hosts limit visibility, while the backend intentionally allows
# additional instances for consumers that choose their own presentation.
_DISPLAY_ONLY_LIMITS = {"conversation.input.above": 3, "conversation.input.below": 2}

_ENTRY = re.compile(r"\{([^{}]*)\}")
_STRING_FIELD = re.compile(r"\b(id|display|scope):\s*'([^']*)'")
_MAX_VISIBLE = re.compile(r"\bmaxVisible:\s*(\d+)")
_ADDITIONAL_SCOPES = re.compile(r"\badditionalScopes:\s*\[([^\]]*)\]")
_QUOTED = re.compile(r"'([^']*)'")


def _frontend_rules() -> dict[str, dict[str, object]]:
    source = _FRONTEND_SLOTS.read_text(encoding="utf-8")
    rules: dict[str, dict[str, object]] = {}
    for body in _ENTRY.findall(source):
        fields = dict(_STRING_FIELD.findall(body))
        slot_id = fields.get("id")
        if slot_id is None:
            continue
        max_visible = _MAX_VISIBLE.search(body)
        additional_scopes = _ADDITIONAL_SCOPES.search(body)
        rules[slot_id] = {
            **fields,
            "maxVisible": int(max_visible.group(1)) if max_visible is not None else None,
            "additionalScopes": (
                tuple(_QUOTED.findall(additional_scopes.group(1)))
                if additional_scopes is not None
                else ()
            ),
        }
    return rules


def test_frontend_slot_catalog_matches_backend_specs() -> None:
    rules = _frontend_rules()
    assert rules, f"could not parse frontend slot catalog: {_FRONTEND_SLOTS}"
    assert _GATEWAY_ONLY_SLOTS <= set(rules), "gateway-only slots disappeared from the frontend catalog"
    assert not (_GATEWAY_ONLY_SLOTS & set(SLOT_SPECS)), "a backend slot was incorrectly marked gateway-only"

    missing = sorted(set(SLOT_SPECS) - set(rules))
    assert not missing, f"backend slots missing from frontend catalog: {missing}"
    unexpected = sorted(set(rules) - set(SLOT_SPECS) - _GATEWAY_ONLY_SLOTS)
    assert not unexpected, f"frontend slots missing from backend spec: {unexpected}"

    for slot_id, spec in SLOT_SPECS.items():
        rule = rules[slot_id]
        assert rule["display"] == spec.capacity, (
            f"{slot_id}: display={rule['display']!r}, capacity={spec.capacity!r}"
        )
        assert rule.get("scope", "session") == spec.scope.value, (
            f"{slot_id}: scope={rule.get('scope', 'session')!r}, expected={spec.scope.value!r}"
        )
        expected_scopes = {scope.value for scope in spec.additional_scopes}
        assert set(rule["additionalScopes"]) == expected_scopes, (
            f"{slot_id}: additionalScopes={rule['additionalScopes']!r}, expected={expected_scopes!r}"
        )
        if slot_id in _DISPLAY_ONLY_LIMITS:
            assert spec.max_instances is None
            assert rule["maxVisible"] == _DISPLAY_ONLY_LIMITS[slot_id]
        else:
            assert rule["maxVisible"] == spec.max_instances, (
                f"{slot_id}: maxVisible={rule['maxVisible']!r}, max_instances={spec.max_instances!r}"
            )
