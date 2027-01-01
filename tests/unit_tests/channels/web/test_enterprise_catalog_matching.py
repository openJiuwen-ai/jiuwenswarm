"""Regression tests for the enterprise user-plane catalog match rules.

The user-plane projection used to evaluate an Agent access rule without the
row's ``bot_id``, so any rule mentioning that field never matched and the
Agent disappeared from the Web user plane.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.channels.web.enterprise_web_server.enterprise_catalog import (
    Catalog,
    User,
    _matches_agent_rule,
)


def _user() -> User:
    return User(user_id="u1", orgs={"g1": "研发部"})


def _agent_row(match_expr: str, *, resource_id: str = "bot-1"):
    return SimpleNamespace(
        cluster_id="cluster-1",
        resource_id=resource_id,
        resource_name="Expert A",
        match_expr=match_expr,
        enabled=True,
        expires_at=None,
        ref_template_id="",
        upload_local_skill=False,
        allow_skill_publish=False,
        allow_custom_connector=False,
        upload_local_expert=False,
        cluster_name="Cluster",
    )


def _grant_row():
    return SimpleNamespace(
        cluster_id="cluster-1",
        subject_type="user",
        subject_id="u1",
        login_policy="allow",
        enabled=True,
        expires_at=None,
    )


def _runtime_scope_row():
    return SimpleNamespace(
        cluster_id="cluster-1",
        resource_id="service-1",
        ref_template_id="",
        priority=0,
        match_expr="user_id in ('u1')",
        enabled=True,
        expires_at=None,
    )


def _instance_row():
    return SimpleNamespace(cluster_id="cluster-1", cluster_name="Cluster")


def test_matches_agent_rule_accepts_bot_id_identity():
    expr = "user_id in ('u1') and bot_id in ('bot-1')"

    assert _matches_agent_rule(expr, "u1", "g1", "bot-1") is True
    assert _matches_agent_rule(expr, "u1", "g1") is False


def test_catalog_matches_passes_the_row_bot_id():
    expr = "user_id in ('u1') and bot_id in ('bot-1')"
    row = _agent_row(expr)

    assert Catalog._matches(row, _user(), "g1", bot_id="bot-1") is True
    assert Catalog._matches(row, _user(), "g1") is False


class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def one_or_none(self):
        return self._rows[0] if self._rows else None


class _FakeConnection:
    """Answer the catalog queries in call order with prepared row lists."""

    def __init__(self, results):
        self._results = list(results)

    async def execute(self, _query):
        return _FakeResult(self._results.pop(0))


@pytest.mark.asyncio
async def test_contexts_exposes_agent_whose_rule_needs_bot_id():
    agent_row = _agent_row("user_id in ('u1') and bot_id in ('bot-1')")
    db = _FakeConnection([[_grant_row()], [_runtime_scope_row()], [agent_row]])

    contexts, matched = await Catalog(schema=None).contexts(db, _user())

    assert matched == 1
    assert [item["bot_id"] for item in contexts] == ["bot-1"]


@pytest.mark.asyncio
async def test_resolve_admits_bot_named_by_rule():
    agent_row = _agent_row("user_id in ('u1') and bot_id in ('bot-1')")
    instance_row = _instance_row()
    db = _FakeConnection([[_grant_row()], [agent_row], [instance_row]])

    assert await Catalog(schema=None).resolve(
        db, _user(), "cluster-1", bot="bot-1", group="g1",
    ) is instance_row


@pytest.mark.asyncio
async def test_resolve_denies_bot_excluded_by_rule():
    agent_row = _agent_row("user_id in ('u1') and bot_id not in ('bot-1')")
    db = _FakeConnection([[_grant_row()], [agent_row], [_instance_row()]])

    assert await Catalog(schema=None).resolve(
        db, _user(), "cluster-1", bot="bot-1", group="g1",
    ) is None
