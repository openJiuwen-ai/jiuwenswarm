"""Keep the frontend slot catalog aligned with the AgentServer slot specs."""

from __future__ import annotations

import json
from pathlib import Path

from jiuwenswarm.extensions_v2.webui.constants import SLOT_SPECS

_FRONTEND_SLOTS = (
    Path(__file__).resolve().parents[4]
    / "jiuwenswarm/resources/extensions_v2/webui/slots.json"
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

# Browser-owned contexts never send a service ready request.
_PAGE_ONLY_SLOTS = frozenset({
    "conversation.input.footer.actions",
    "conversation.list.item.prefix",
    "conversation.list.item.suffix",
})

# The input hosts limit visibility, while the backend intentionally allows
# additional instances for consumers that choose their own presentation.
_DISPLAY_ONLY_LIMITS = {"conversation.input.above": 3, "conversation.input.below": 2}

def _frontend_rules() -> dict[str, dict[str, object]]:
    entries = json.loads(_FRONTEND_SLOTS.read_text(encoding="utf-8"))
    rules = {entry["id"]: entry for entry in entries}
    assert len(rules) == len(entries), "duplicate slot in shared catalog"
    return rules


def test_frontend_slot_catalog_matches_backend_specs() -> None:
    rules = _frontend_rules()
    assert rules, f"could not parse frontend slot catalog: {_FRONTEND_SLOTS}"
    assert _GATEWAY_ONLY_SLOTS <= set(rules), "gateway-only slots disappeared from the frontend catalog"
    assert not (_GATEWAY_ONLY_SLOTS & set(SLOT_SPECS)), "a backend slot was incorrectly marked gateway-only"

    assert {key for key, rule in rules.items() if rule["scopes"] == ["draft"] or "pageContext" in rule} == _PAGE_ONLY_SLOTS
    assert not (_PAGE_ONLY_SLOTS & set(SLOT_SPECS))
    draft_slots = {key for key, rule in rules.items() if "draft" in rule["scopes"]}
    assert draft_slots == {
        "conversation.input.below",
        "conversation.input.footer.actions",
        "conversation.input.model.before",
    }
    missing = sorted(set(SLOT_SPECS) - set(rules))
    assert not missing, f"backend slots missing from frontend catalog: {missing}"
    unexpected = sorted(set(rules) - set(SLOT_SPECS) - _GATEWAY_ONLY_SLOTS - _PAGE_ONLY_SLOTS)
    assert not unexpected, f"frontend slots missing from backend spec: {unexpected}"

    for slot_id, spec in SLOT_SPECS.items():
        rule = rules[slot_id]
        assert rule["display"] == spec.capacity, (
            f"{slot_id}: display={rule['display']!r}, capacity={spec.capacity!r}"
        )
        assert rule["scopes"][0] == spec.scope.value, (
            f"{slot_id}: scope={rule['scopes'][0]!r}, expected={spec.scope.value!r}"
        )
        expected_scopes = {scope.value for scope in spec.additional_scopes}
        assert set(rule["scopes"][1:]) - {"draft"} == expected_scopes, (
            f"{slot_id}: additionalScopes={rule['scopes'][1:]!r}, expected={expected_scopes!r}"
        )
        if slot_id in _DISPLAY_ONLY_LIMITS:
            assert spec.max_instances is None
            assert rule.get("maxVisible") == _DISPLAY_ONLY_LIMITS[slot_id]
        else:
            assert rule.get("maxVisible") == spec.max_instances, (
                f"{slot_id}: maxVisible={rule.get('maxVisible')!r}, max_instances={spec.max_instances!r}"
            )
