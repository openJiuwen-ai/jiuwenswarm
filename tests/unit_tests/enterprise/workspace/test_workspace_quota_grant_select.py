# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Agent quota cache prefers an enabled grant over admin policies."""

from unittest.mock import AsyncMock, patch

import pytest

from jiuwenswarm.enterprise.capabilities.workspace.quota import (
    _is_admin_policy,
    _pick_leftover_approval_policy,
    _pick_policy,
    _snapshot_for_used,
    get_db_grant_cache,
    set_db_policy_cache,
)

_TRIPLE = {
    "user_id": "u_123",
    "group_id": "g_sales",
    "bot_id": "bot_writer",
}
_PERSONAL_EXPR = (
    "user_id == 'u_123' and group_id == 'g_sales' and bot_id == 'bot_writer'"
)


def _admin_policy(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "policy_id": "wide",
        "priority": 100,
        "enabled": True,
        "source": "manual",
        "match_expr": [],
        "limit_bytes": 1000,
        "soft_percent": 80,
        "hard_percent": 100,
    }
    row.update(overrides)
    return row


def _leftover_approval(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "policy_id": "qp_apr",
        "priority": -1,
        "enabled": True,
        "source": "approval",
        "match_expr": _PERSONAL_EXPR,
        "limit_bytes": 5000,
        "soft_percent": 80,
        "hard_percent": 100,
    }
    row.update(overrides)
    return row


def test_snapshot_uses_grant_limit_and_grant_id() -> None:
    set_db_policy_cache(
        [
            {
                "policy_id": "wide",
                "priority": 1,
                "enabled": True,
                "source": "manual",
                "match_expr": [],
                "limit_bytes": 1000,
                "soft_percent": 80,
                "hard_percent": 100,
            }
        ],
        [
            {
                "grant_id": "qp_grant",
                "user_id": "u_123",
                "group_id": "g_sales",
                "bot_id": "bot_writer",
                "enabled": True,
                "limit_bytes": 5000,
                "soft_percent": 80,
                "hard_percent": 100,
            }
        ],
    )
    snap = _snapshot_for_used(
        100, user_id="u_123", group_id="g_sales", bot_id="bot_writer",
    )
    assert snap.limit_bytes == 5000
    assert snap.source_policy_id == "qp_grant"


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ({"source": "manual"}, True),
        ({"source": "MANUAL", "source_order_num": "ORD-1"}, True),
        ({"source": ""}, True),
        ({"source": "approval"}, False),
        ({"source": "Approval"}, False),
        ({"source": "", "source_order_num": "ORD-1"}, False),
        ({"source": "legacy", "source_order_num": "ORD-1"}, False),
        ({"source": "legacy"}, True),
    ],
)
def test_is_admin_policy_branches(row: dict[str, str], expected: bool) -> None:
    assert _is_admin_policy(row) is expected


def test_leftover_approval_policy_overrides_admin_policy() -> None:
    leftover = _leftover_approval()
    admin = _admin_policy()
    set_db_policy_cache([admin, leftover], [])

    picked = _pick_leftover_approval_policy([admin, leftover], **_TRIPLE)
    assert picked is not None
    assert picked["policy_id"] == "qp_apr"
    assert _pick_policy([admin, leftover], **_TRIPLE)["policy_id"] == "wide"

    snap = _snapshot_for_used(100, **_TRIPLE)
    assert snap.limit_bytes == 5000
    assert snap.source_policy_id == "qp_apr"


def test_leftover_row_with_source_order_num_still_overrides_admin_policy() -> None:
    leftover = _leftover_approval(
        policy_id="qp_legacy",
        source="",
        source_order_num="ORD-9",
        limit_bytes=8000,
    )
    set_db_policy_cache([_admin_policy(), leftover], [])

    snap = _snapshot_for_used(100, **_TRIPLE)
    assert snap.limit_bytes == 8000
    assert snap.source_policy_id == "qp_legacy"


def test_grant_still_overrides_leftover_approval_policy() -> None:
    set_db_policy_cache(
        [_admin_policy(), _leftover_approval()],
        [
            {
                "grant_id": "qp_grant",
                **_TRIPLE,
                "enabled": True,
                "limit_bytes": 20000,
                "soft_percent": 80,
                "hard_percent": 100,
            }
        ],
    )

    snap = _snapshot_for_used(100, **_TRIPLE)
    assert snap.limit_bytes == 20000
    assert snap.source_policy_id == "qp_grant"


def test_disabled_or_unmatched_leftover_falls_back_to_admin_policy() -> None:
    disabled = _leftover_approval(enabled=False)
    other = _leftover_approval(
        policy_id="qp_other",
        match_expr="user_id == 'u_other' and group_id == 'g_sales' and bot_id == 'bot_writer'",
    )
    set_db_policy_cache([_admin_policy(), disabled, other], [])

    snap = _snapshot_for_used(100, **_TRIPLE)
    assert snap.limit_bytes == 1000
    assert snap.source_policy_id == "wide"


def test_snapshot_picks_latest_grant_when_triple_duplicates_exist() -> None:
    older = {
        "grant_id": "qp_old",
        "user_id": "u_123",
        "group_id": "g_sales",
        "bot_id": "bot_writer",
        "enabled": True,
        "limit_bytes": 5000,
        "soft_percent": 80,
        "hard_percent": 100,
        "updated_at": "2026-12-30T10:00:00+00:00",
    }
    newer = {
        "grant_id": "qp_new",
        "user_id": "u_123",
        "group_id": "g_sales",
        "bot_id": "bot_writer",
        "enabled": True,
        "limit_bytes": 20000,
        "soft_percent": 80,
        "hard_percent": 100,
        "updated_at": "2026-12-31T10:00:00+00:00",
    }
    for grants in ([older, newer], [newer, older]):
        set_db_policy_cache([], grants)
        snap = _snapshot_for_used(
            100, user_id="u_123", group_id="g_sales", bot_id="bot_writer",
        )
        assert snap.limit_bytes == 20000
        assert snap.source_policy_id == "qp_new"


@pytest.mark.asyncio
async def test_reload_orders_grants_by_grant_id() -> None:
    from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
        reload_quota_policies_from_gateway_db,
    )

    seen: list[tuple[str, str | None]] = []

    async def _list(table, **kwargs):
        seen.append((table, kwargs.get("order_by")))
        return []

    with (
        patch(
            "jiuwenswarm.enterprise.capabilities.workspace.policy_reload.is_enterprise",
            return_value=True,
        ),
        patch(
            "agent_gateway.enterprise.config.effective.db_queries.list_records",
            new=AsyncMock(side_effect=_list),
        ),
    ):
        await reload_quota_policies_from_gateway_db(force=True)

    assert seen == [
        ("workspace_quota_policy", "priority"),
        ("workspace_quota_grant", "grant_id"),
    ]


@pytest.mark.asyncio
async def test_reload_keeps_previous_grants_when_grant_table_read_fails() -> None:
    from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
        reload_quota_policies_from_gateway_db,
    )

    set_db_policy_cache(
        [{"policy_id": "wide", "enabled": True, "source": "manual", "match_expr": []}],
        [
            {
                "grant_id": "qp_keep",
                "user_id": "u_123",
                "group_id": "g_sales",
                "bot_id": "bot_writer",
                "enabled": True,
                "limit_bytes": 5000,
            }
        ],
    )

    async def _list(table, **_kwargs):
        if table == "workspace_quota_grant":
            raise RuntimeError("grant table unavailable")
        return [{"policy_id": "wide", "enabled": True, "source": "manual"}]

    with (
        patch(
            "jiuwenswarm.enterprise.capabilities.workspace.policy_reload.is_enterprise",
            return_value=True,
        ),
        patch(
            "agent_gateway.enterprise.config.effective.db_queries.list_records",
            new=AsyncMock(side_effect=_list),
        ),
    ):
        await reload_quota_policies_from_gateway_db(force=True)

    grants = get_db_grant_cache()
    assert grants[0]["grant_id"] == "qp_keep"


@pytest.mark.asyncio
async def test_grant_read_failure_applies_policies_and_backs_off() -> None:
    from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
        reload_quota_policies_from_gateway_db,
    )
    from jiuwenswarm.enterprise.capabilities.workspace.quota import (
        get_db_policy_cache,
    )

    set_db_policy_cache(
        [{"policy_id": "old", "enabled": True, "source": "manual", "match_expr": []}],
        [
            {
                "grant_id": "qp_keep",
                "user_id": "u_123",
                "group_id": "g_sales",
                "bot_id": "bot_writer",
                "enabled": True,
                "limit_bytes": 5000,
            }
        ],
    )
    calls: list[str] = []

    async def _list(table, **kwargs):
        calls.append(table)
        if table == "workspace_quota_grant":
            raise RuntimeError("grant table unavailable")
        assert kwargs.get("order_by") == "priority"
        return [
            {
                "policy_id": "wide",
                "enabled": True,
                "source": "manual",
                "match_expr": [],
            }
        ]

    with (
        patch(
            "jiuwenswarm.enterprise.capabilities.workspace.policy_reload.is_enterprise",
            return_value=True,
        ),
        patch(
            "agent_gateway.enterprise.config.effective.db_queries.list_records",
            new=AsyncMock(side_effect=_list),
        ),
    ):
        await reload_quota_policies_from_gateway_db(force=True)
        await reload_quota_policies_from_gateway_db()

    assert get_db_policy_cache()[0]["policy_id"] == "wide"
    assert get_db_grant_cache()[0]["grant_id"] == "qp_keep"
    assert calls == ["workspace_quota_policy", "workspace_quota_grant"]


@pytest.mark.asyncio
async def test_policy_read_failure_backs_off_until_ttl() -> None:
    from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
        reload_quota_policies_from_gateway_db,
    )
    from jiuwenswarm.enterprise.capabilities.workspace.quota import (
        get_db_policy_cache,
    )

    stale = [
        {"policy_id": "old", "enabled": True, "source": "manual", "match_expr": []},
    ]
    set_db_policy_cache(stale, [])
    calls = 0

    async def _list(table, **_kwargs):
        nonlocal calls
        calls += 1
        raise RuntimeError("gateway db unavailable")

    with (
        patch(
            "jiuwenswarm.enterprise.capabilities.workspace.policy_reload.is_enterprise",
            return_value=True,
        ),
        patch(
            "agent_gateway.enterprise.config.effective.db_queries.list_records",
            new=AsyncMock(side_effect=_list),
        ),
    ):
        await reload_quota_policies_from_gateway_db(force=True)
        await reload_quota_policies_from_gateway_db()

    assert get_db_policy_cache() == stale
    assert calls == 1


@pytest.mark.asyncio
async def test_grant_read_failure_still_raises_when_requested() -> None:
    from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
        reload_quota_policies_from_gateway_db,
    )
    from jiuwenswarm.enterprise.capabilities.workspace.quota import (
        get_db_policy_cache,
    )

    stale = [
        {"policy_id": "old", "enabled": True, "source": "manual", "match_expr": []},
    ]
    set_db_policy_cache(stale, [{"grant_id": "qp_keep", "enabled": True}])

    async def _list(table, **_kwargs):
        if table == "workspace_quota_grant":
            raise RuntimeError("grant table unavailable")
        return [{"policy_id": "wide", "enabled": True, "source": "manual"}]

    with (
        patch(
            "jiuwenswarm.enterprise.capabilities.workspace.policy_reload.is_enterprise",
            return_value=True,
        ),
        patch(
            "agent_gateway.enterprise.config.effective.db_queries.list_records",
            new=AsyncMock(side_effect=_list),
        ),
        pytest.raises(RuntimeError, match="grant table unavailable"),
    ):
        await reload_quota_policies_from_gateway_db(force=True, raise_on_error=True)

    assert get_db_policy_cache() == stale
    assert get_db_grant_cache()[0]["grant_id"] == "qp_keep"
