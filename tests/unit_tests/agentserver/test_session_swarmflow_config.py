# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Swarmflow 企业策略:解析 / 归一化 / 合并的单元测试(企业最小接入设计方案 §4.2)。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.enterprise.config.config_provider import (
    _apply_enterprise_policy,
    _merge_swarmflow_policy,
)
from jiuwenswarm.enterprise.config.effective import db_queries
from jiuwenswarm.enterprise.config.effective.schemas import (
    EffectiveEnterpriseConfig,
    RoutingContext,
)
from jiuwenswarm.server.runtime.agent_adapter import team_helpers

_POLICY_FULL = {
    "allowed": True,
    "default_enabled": True,
    "max_workflows": 2,
    "agents_per_run": 3,
    "max_agents_total": 4,
    "swarmflow_budget": 1000,
}


def _config_base(*, enable_swarmflow=False, swarmflow_budget=None, policy=None) -> dict:
    team_cfg: dict = {"enable_swarmflow": enable_swarmflow}
    if swarmflow_budget is not None:
        team_cfg["swarmflow_budget"] = swarmflow_budget
    if policy is not None:
        team_cfg["swarmflow"] = policy
    return {"modes": {"team": {"jiuwen_team": team_cfg}}}


# ---------------------------------------------------------------------------
# _resolve_session_swarmflow_config:企业策略 + 会话偏好的解析
# ---------------------------------------------------------------------------


def test_resolver_new_session_uses_policy_default_enabled(monkeypatch) -> None:
    """无 params / 无持久化时,企业 default_enabled 作为新会话缺省。"""
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {},
        _config_base(enable_swarmflow=False, policy={"allowed": True, "default_enabled": True}),
        session_id="s1",
    )
    assert result["enable_swarmflow"] is True


def test_resolver_new_session_falls_back_to_yaml_without_policy_default(monkeypatch) -> None:
    """企业未下发 default_enabled(旧 advanced_config 行)时回落 config.yaml。"""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {}, _config_base(enable_swarmflow=True), session_id="s1"
    )
    assert result["enable_swarmflow"] is True


@pytest.mark.parametrize("value", ["false", "0", "no", "off"])
def test_resolver_config_yaml_string_false_disables(monkeypatch, value) -> None:
    """A quoted YAML ``"false"`` must switch swarmflow off, not on."""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    config = {"modes": {"team": {"jiuwen_team": {"enable_swarmflow": value}}}}
    result = team_helpers._resolve_session_swarmflow_config({}, config, session_id="s1")
    assert result["enable_swarmflow"] is False
    assert result["swarmflow_user_enable"] is False


@pytest.mark.parametrize("value", ["false", "0", "no", "off"])
def test_resolver_request_params_string_false_disables(monkeypatch, value) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {"enable_swarmflow": value}, _config_base(), session_id="s1",
    )
    assert result["enable_swarmflow"] is False
    assert result["swarmflow_user_enable"] is False


@pytest.mark.parametrize("value", ["false", "0", "no", "off"])
def test_resolver_persisted_string_false_disables(monkeypatch, value) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(
        team_helpers,
        "restore_session_swarmflow_config",
        lambda sid: {"enable_swarmflow": value},
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {}, _config_base(enable_swarmflow=True), session_id="s1",
    )
    assert result["enable_swarmflow"] is False
    assert result["swarmflow_user_enable"] is False


def test_gate_snapshot_parses_string_booleans(monkeypatch) -> None:
    """The persisted mirror must not turn ``"false"`` into an enabled toggle."""
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config",
        lambda sid: {"enable_swarmflow": "false"},
    )
    captured = {}
    monkeypatch.setattr(
        team_helpers, "persist_session_swarmflow_config",
        lambda sid, cfg: captured.update(cfg),
    )
    team_helpers._persist_swarmflow_gate_snapshot("s1", {
        "enable_swarmflow": "false",
        "swarmflow_user_enable": "false",
        "swarmflow_allowed": True,
    })
    assert captured["enable_swarmflow"] is False
    assert captured["swarmflow_default_enabled"] is False

    team_helpers._persist_swarmflow_gate_snapshot("s1", {
        "enable_swarmflow": "true",
        "swarmflow_user_enable": "false",
        "swarmflow_allowed": True,
    })
    assert captured["swarmflow_default_enabled"] is True


def test_resolver_gate_forces_disable_when_forbidden(monkeypatch) -> None:
    """企业 allowed=false 时,即使请求要求开启也强制关闭,但保留用户意图。"""
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {"enable_swarmflow": True}, _config_base(policy={"allowed": False}), session_id="s1",
    )
    assert result["enable_swarmflow"] is False
    assert result["swarmflow_allowed"] is False
    assert result["swarmflow_user_enable"] is True


def test_resolver_policy_absent_keeps_spec_base(monkeypatch) -> None:
    """无企业策略(legacy 行)时门禁放行,并发键不注入,由 spec 沿用 yaml 底座。"""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config({}, _config_base(), session_id="s1")
    assert result["swarmflow_allowed"] is True
    assert "swarmflow_max_workflows" not in result
    assert "swarmflow_agents_per_run" not in result
    assert "swarmflow_max_agents_total" not in result
    assert result["swarmflow_budget"] is None
    assert result["swarmflow_budget_cap"] is None
    assert result["swarmflow_user_budget"] is None


def test_resolver_partial_policy_only_carries_provided_keys(monkeypatch) -> None:
    """企业只下发部分并发键时,未下发的键不进结果(spec 底座兜底)。"""
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {},
        _config_base(policy={"allowed": True, "max_workflows": 4}),
        session_id="s1",
    )
    assert result["swarmflow_max_workflows"] == 4
    assert "swarmflow_agents_per_run" not in result
    assert "swarmflow_max_agents_total" not in result


def test_resolver_params_win_over_persisted_and_yaml(monkeypatch) -> None:
    """优先级:请求 params > 会话持久化 > 缺省。"""
    monkeypatch.setattr(
        team_helpers,
        "restore_session_swarmflow_config",
        lambda sid: {"enable_swarmflow": False, "swarmflow_budget": 50},
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {"enable_swarmflow": True, "swarmflow_budget": 100},
        _config_base(policy=_POLICY_FULL),
        session_id="s1",
    )
    assert result["enable_swarmflow"] is True
    assert result["swarmflow_budget"] == 100


def test_resolver_persisted_budget_capped_by_enterprise(monkeypatch) -> None:
    """会话持久化预算超出企业上限时按上限封顶,用户意图保留原值。"""
    monkeypatch.setattr(
        team_helpers,
        "restore_session_swarmflow_config",
        lambda sid: {"enable_swarmflow": True, "swarmflow_budget": 5000},
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {}, _config_base(policy={"allowed": True, "swarmflow_budget": 1000}), session_id="s1",
    )
    assert result["swarmflow_budget"] == 1000
    assert result["swarmflow_budget_cap"] == 1000
    assert result["swarmflow_user_budget"] == 5000


def test_resolver_budget_cap_min_of_user_and_enterprise(monkeypatch) -> None:
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {"enable_swarmflow": True, "swarmflow_budget": 500},
        _config_base(policy={"allowed": True, "swarmflow_budget": 200}), session_id="s1",
    )
    assert result["swarmflow_budget"] == 200
    assert result["swarmflow_budget_cap"] == 200
    assert result["swarmflow_user_budget"] == 500


def test_resolver_concurrency_clamps_engine_invariants(monkeypatch) -> None:
    """agents_per_run 钳到 max_agents_total;max_workflows 向下收敛到 max_agents_total。"""
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {},
        _config_base(
            policy={"allowed": True, "max_workflows": 2, "agents_per_run": 10, "max_agents_total": 4}
        ),
        session_id="s1",
    )
    assert result["swarmflow_max_workflows"] == 2
    assert result["swarmflow_agents_per_run"] == 4
    assert result["swarmflow_max_agents_total"] == 4


def test_resolver_concurrency_clamps_workflows_down_to_agents_total(monkeypatch) -> None:
    """企业 max_agents_total 是硬上限：max_workflows 向下收敛，L3 绝不被抬高。"""
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {},
        _config_base(policy={"allowed": True, "max_workflows": 100, "max_agents_total": 4}),
        session_id="s1",
    )
    assert result["swarmflow_max_workflows"] == 4
    assert result["swarmflow_max_agents_total"] == 4


def test_resolver_worktree_follows_project_dir(monkeypatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config({}, _config_base(), session_id="s1")
    assert result["swarmflow_worktree"] is False
    result = team_helpers._resolve_session_swarmflow_config(
        {}, _config_base(), session_id="s1", project_dir="/tmp/proj"
    )
    assert result["swarmflow_worktree"] is True


# ---------------------------------------------------------------------------
# 企业部署 fail-closed 缺省：未下发策略 = 门禁关（resolver 单点判定）
# ---------------------------------------------------------------------------


def test_resolver_enterprise_policy_absent_denies(monkeypatch) -> None:
    """企业部署 + 未下发策略：门禁缺省关，请求要求开启也强制关闭、意图保留。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {"enable_swarmflow": True}, _config_base(), session_id="s1",
    )
    assert result["swarmflow_allowed"] is False
    assert result["enable_swarmflow"] is False
    assert result["swarmflow_user_enable"] is True


def test_resolver_enterprise_policy_absent_forces_yaml_switch_off(monkeypatch) -> None:
    """企业部署 + 未下发策略：config.yaml 的 enable_swarmflow=true 也被门禁压住。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {}, _config_base(enable_swarmflow=True), session_id="s1"
    )
    assert result["swarmflow_allowed"] is False
    assert result["enable_swarmflow"] is False


def test_resolver_enterprise_policy_allowed_true_passes(monkeypatch) -> None:
    """企业显式下发 allowed=true：放行，default_enabled 照常生效。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {}, _config_base(policy=_POLICY_FULL), session_id="s1",
    )
    assert result["swarmflow_allowed"] is True
    assert result["enable_swarmflow"] is True


def test_resolver_enterprise_partial_policy_without_allowed_denies(monkeypatch) -> None:
    """企业下发数值键但未显式 allowed：未允许即禁止；并发键照常携带（键独立于门禁）。"""
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config", lambda sid: None
    )
    result = team_helpers._resolve_session_swarmflow_config(
        {}, _config_base(policy={"max_workflows": 4}), session_id="s1",
    )
    assert result["swarmflow_allowed"] is False
    assert result["enable_swarmflow"] is False
    assert result["swarmflow_max_workflows"] == 4


# ---------------------------------------------------------------------------
# 自动恢复路径：企业策略合并（绕过 resolve_agent_config 的补链）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recovery_base_enterprise_policy_hit_merges_and_allows(monkeypatch) -> None:
    """企业已配置 allowed=true 策略：恢复路径合并后放行（防 deny-default 误杀）。"""
    from jiuwenswarm.enterprise.team import swarmflow_policy

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(team_helpers, "get_config", lambda: _config_base(enable_swarmflow=True))

    async def _hit(request):
        return {"allowed": True, "default_enabled": True}

    monkeypatch.setattr(swarmflow_policy, "resolve_enterprise_swarmflow", _hit)
    base = await team_helpers._recovery_swarmflow_config_base()
    assert base["modes"]["team"]["jiuwen_team"]["swarmflow"]["allowed"] is True
    result = team_helpers._resolve_session_swarmflow_config(None, base, session_id="s1")
    assert result["swarmflow_allowed"] is True
    assert result["enable_swarmflow"] is True


@pytest.mark.asyncio
async def test_recovery_base_enterprise_no_policy_leaves_denial_to_resolver(monkeypatch) -> None:
    """企业未命中策略：config_base 不注入键，resolver 企业缺省执行 fail-closed。"""
    from jiuwenswarm.enterprise.team import swarmflow_policy

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(team_helpers, "get_config", lambda: _config_base(enable_swarmflow=True))

    async def _none(request):
        return None

    monkeypatch.setattr(swarmflow_policy, "resolve_enterprise_swarmflow", _none)
    base = await team_helpers._recovery_swarmflow_config_base()
    assert "swarmflow" not in base["modes"]["team"]["jiuwen_team"]
    result = team_helpers._resolve_session_swarmflow_config(None, base, session_id="s1")
    assert result["swarmflow_allowed"] is False
    assert result["enable_swarmflow"] is False


@pytest.mark.asyncio
async def test_recovery_base_enterprise_load_failed_fails_closed(monkeypatch) -> None:
    """恢复路径策略读取失败：显式合并 allowed=false，与 loader fail-closed 语义对齐。"""
    from jiuwenswarm.enterprise.team import swarmflow_policy

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(team_helpers, "get_config", lambda: _config_base())

    async def _boom(request):
        raise RuntimeError("team_swarmflow_policy unavailable")

    monkeypatch.setattr(swarmflow_policy, "resolve_enterprise_swarmflow", _boom)
    base = await team_helpers._recovery_swarmflow_config_base()
    assert base["modes"]["team"]["jiuwen_team"]["swarmflow"] == {"allowed": False}
    result = team_helpers._resolve_session_swarmflow_config(None, base, session_id="s1")
    assert result["swarmflow_allowed"] is False


@pytest.mark.asyncio
async def test_recovery_base_community_edition_skips_policy_resolve(monkeypatch) -> None:
    """个人版恢复路径不读企业策略，config_base 原样返回。"""
    from jiuwenswarm.enterprise.team import swarmflow_policy

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(team_helpers, "get_config", lambda: _config_base(enable_swarmflow=True))

    async def _spy(request):
        raise AssertionError("community edition must not resolve enterprise policy")

    monkeypatch.setattr(swarmflow_policy, "resolve_enterprise_swarmflow", _spy)
    base = await team_helpers._recovery_swarmflow_config_base()
    assert "swarmflow" not in base["modes"]["team"]["jiuwen_team"]


# ---------------------------------------------------------------------------
# db_queries:expert_package_template.swarmflow 的归一化与读取
# ---------------------------------------------------------------------------


def test_normalize_swarmflow_maps_swarmflow_budget_key() -> None:
    assert db_queries._normalize_swarmflow({"swarmflow_budget": 1000}) == {"swarmflow_budget": 1000}


def test_normalize_swarmflow_ignores_legacy_budget_key() -> None:
    assert db_queries._normalize_swarmflow({"budget": 500}) is None


def test_normalize_swarmflow_coerces_bool_and_int() -> None:
    out = db_queries._normalize_swarmflow(
        {"allowed": "false", "default_enabled": "true", "max_workflows": "2", "swarmflow_budget": "999"}
    )
    assert out["allowed"] is False
    assert out["default_enabled"] is True
    assert out["max_workflows"] == 2
    assert out["swarmflow_budget"] == 999


def test_normalize_swarmflow_null_and_empty() -> None:
    assert db_queries._normalize_swarmflow(None) is None
    assert db_queries._normalize_swarmflow({}) is None


def test_normalize_swarmflow_invalid_numeric_keys_absent() -> None:
    """数值键无效 / null / 空串一律视为未下发:键不进结果,保留部署底座。"""
    # 全部数值键无效 → 整体视为无策略
    assert db_queries._normalize_swarmflow({"max_workflows": "x", "agents_per_run": 0}) is None
    assert db_queries._normalize_swarmflow(
        {"max_workflows": None, "max_agents_total": "", "swarmflow_budget": None}
    ) is None
    # 有效键保留,无效键剔除
    out = db_queries._normalize_swarmflow({"allowed": True, "max_workflows": None})
    assert out == {"allowed": True}


# ---------------------------------------------------------------------------
# 集群策略来源：resolve_enterprise_swarmflow（team_swarmflow_policy）
# ---------------------------------------------------------------------------


def _fake_swarmflow_request() -> SimpleNamespace:
    return SimpleNamespace(
        metadata={"user_id": "u1", "routing": {"group_id": "g1", "bot_id": "b1"}},
        params={},
    )


@pytest.mark.asyncio
async def test_resolve_enterprise_swarmflow_normalizes_store_payload(monkeypatch) -> None:
    """命中策略经 _normalize_swarmflow 归一化：非法数值键删除，bool 保留。"""
    from types import SimpleNamespace as _NS

    from jiuwenswarm.enterprise.team import swarmflow_policy

    seen: dict = {}

    class _Store:
        def resolve_swarmflow(self, identity):
            seen["identity"] = identity
            return {"allowed": True, "max_workflows": 0, "swarmflow_budget": 500}

    monkeypatch.setattr(
        swarmflow_policy, "get_team_swarmflow_policy_service", lambda: _Store()
    )
    result = await swarmflow_policy.resolve_enterprise_swarmflow(_fake_swarmflow_request())
    assert result == {"allowed": True, "swarmflow_budget": 500}
    ident = seen["identity"]
    assert (ident.user_id, ident.group_id, ident.bot_id) == ("u1", "g1", "b1")


@pytest.mark.asyncio
async def test_resolve_enterprise_swarmflow_no_policy_returns_none(monkeypatch) -> None:
    from jiuwenswarm.enterprise.team import swarmflow_policy

    class _Store:
        def resolve_swarmflow(self, identity):
            return None

    monkeypatch.setattr(
        swarmflow_policy, "get_team_swarmflow_policy_service", lambda: _Store()
    )
    assert await swarmflow_policy.resolve_enterprise_swarmflow(None) is None


@pytest.mark.asyncio
async def test_resolve_enterprise_swarmflow_without_request_uses_empty_identity(
    monkeypatch,
) -> None:
    """无请求上下文（透传调用）时空身份只命中无条件策略。"""
    from jiuwenswarm.enterprise.team import swarmflow_policy

    seen: dict = {}

    class _Store:
        def resolve_swarmflow(self, identity):
            seen["identity"] = identity
            return {"allowed": False}

    monkeypatch.setattr(
        swarmflow_policy, "get_team_swarmflow_policy_service", lambda: _Store()
    )
    result = await swarmflow_policy.resolve_enterprise_swarmflow(None)
    assert result == {"allowed": False}
    assert (seen["identity"].user_id, seen["identity"].group_id, seen["identity"].bot_id) == (
        "",
        "",
        "",
    )


@pytest.mark.asyncio
async def test_resolve_enterprise_swarmflow_falls_back_to_envelope_user_id(
    monkeypatch,
) -> None:
    """metadata 无 user_id 时回退 envelope 独立 user_id 字段（issue #8769）。

    gateway 对 config.get 等代理请求不写 routing metadata，身份承载在
    envelope.user_id；缺回退时条件策略（user_id in ('test')）全部判空，
    欢迎页门禁恒 fail-closed。
    """
    from types import SimpleNamespace as _NS

    from jiuwenswarm.enterprise.team import swarmflow_policy

    seen: dict = {}

    class _Store:
        def resolve_swarmflow(self, identity):
            seen["identity"] = identity
            return {"allowed": True, "default_enabled": True} if identity.user_id == "test" else None

    monkeypatch.setattr(
        swarmflow_policy, "get_team_swarmflow_policy_service", lambda: _Store()
    )
    matched = await swarmflow_policy.resolve_enterprise_swarmflow(
        _NS(metadata={}, params={}, user_id="test")
    )
    assert matched == {"allowed": True, "default_enabled": True}
    assert seen["identity"].user_id == "test"
    unmatched = await swarmflow_policy.resolve_enterprise_swarmflow(
        _NS(metadata={}, params={}, user_id="other")
    )
    assert unmatched is None


@pytest.mark.asyncio
async def test_resolve_enterprise_swarmflow_metadata_user_id_precedence(monkeypatch) -> None:
    """metadata 已携带 user_id 时仍优先，envelope 回退不改变会话请求语义。"""
    from types import SimpleNamespace as _NS

    from jiuwenswarm.enterprise.team import swarmflow_policy

    seen: dict = {}

    class _Store:
        def resolve_swarmflow(self, identity):
            seen["identity"] = identity
            return {"allowed": True}

    monkeypatch.setattr(
        swarmflow_policy, "get_team_swarmflow_policy_service", lambda: _Store()
    )
    await swarmflow_policy.resolve_enterprise_swarmflow(
        _NS(metadata={"user_id": "meta-user"}, params={}, user_id="envelope-user")
    )
    assert seen["identity"].user_id == "meta-user"


@pytest.mark.asyncio
async def test_resolve_enterprise_swarmflow_request_identity_error_propagates(
    monkeypatch,
) -> None:
    """身份解析异常上抛（loader fail-closed），不得静默退化为空身份跳过条件门禁。"""
    from jiuwenswarm.enterprise.team import swarmflow_policy

    class _BrokenRequest:
        metadata = {"user_id": "u1"}

        @property
        def params(self):
            raise RuntimeError("malformed request wrapper")

    class _Store:
        def resolve_swarmflow(self, identity):
            raise AssertionError("must not resolve with a degraded identity")

    monkeypatch.setattr(
        swarmflow_policy, "get_team_swarmflow_policy_service", lambda: _Store()
    )
    with pytest.raises(RuntimeError, match="malformed request wrapper"):
        await swarmflow_policy.resolve_enterprise_swarmflow(_BrokenRequest())


@pytest.mark.asyncio
async def test_resolve_enterprise_swarmflow_string_payload_parsed(monkeypatch) -> None:
    """字符串载荷先 JSON 解析再归一化（深度防御）。"""
    import json as _json

    from jiuwenswarm.enterprise.team import swarmflow_policy

    class _Store:
        def resolve_swarmflow(self, identity):
            return _json.dumps({"allowed": False}, ensure_ascii=False)

    monkeypatch.setattr(
        swarmflow_policy, "get_team_swarmflow_policy_service", lambda: _Store()
    )
    result = await swarmflow_policy.resolve_enterprise_swarmflow(None)
    assert result == {"allowed": False}


@pytest.mark.asyncio
async def test_resolve_enterprise_swarmflow_non_dict_payload_fails_closed(monkeypatch) -> None:
    """载荷不是 dict（如整行记录）时上抛走 fail-closed，不得静默按未配置放行。"""
    from jiuwenswarm.enterprise.team import swarmflow_policy

    class _Store:
        def resolve_swarmflow(self, identity):
            return ["not", "a", "dict"]

    monkeypatch.setattr(
        swarmflow_policy, "get_team_swarmflow_policy_service", lambda: _Store()
    )
    with pytest.raises(ValueError, match="must be an object"):
        await swarmflow_policy.resolve_enterprise_swarmflow(None)


# ---------------------------------------------------------------------------
# config_provider:策略合并进 config 快照
# ---------------------------------------------------------------------------


def test_apply_enterprise_policy_fails_closed_when_load_failed() -> None:
    """swarmflow 策略加载失败 ≠ 策略缺省:解析侧按 fail-closed 强制关门。"""
    loaded = EffectiveEnterpriseConfig(
        routing=RoutingContext(group_id="g", bot_id="b", user_id="u"),
        swarmflow=None,
        swarmflow_load_failed=True,
    )
    merged = _apply_enterprise_policy({}, loaded)
    swarm = (
        ((merged.get("modes") or {}).get("team") or {}).get("jiuwen_team") or {}
    ).get("swarmflow")
    assert swarm == {"allowed": False}


def test_apply_enterprise_policy_keeps_policy_without_failure_flag() -> None:
    """加载成功且无策略时不注入 allowed=False(缺省放行语义不变)。"""
    loaded = EffectiveEnterpriseConfig(
        routing=RoutingContext(group_id="g", bot_id="b", user_id="u"),
        swarmflow=None,
    )
    merged = _apply_enterprise_policy({}, loaded)
    jiuwen_team = ((merged.get("modes") or {}).get("team") or {}).get("jiuwen_team") or {}
    assert "swarmflow" not in jiuwen_team


def test_merge_swarmflow_policy_writes_nested_config() -> None:
    base = {"modes": {"team": {"jiuwen_team": {}}}}
    merged = _merge_swarmflow_policy(base, {"allowed": False, "max_workflows": 1})
    swarm = merged["modes"]["team"]["jiuwen_team"]["swarmflow"]
    assert swarm == {"allowed": False, "max_workflows": 1}
    # 原 base 不被污染(深拷贝)
    assert "swarmflow" not in base["modes"]["team"]["jiuwen_team"]


def test_merge_swarmflow_policy_preserves_local_keys() -> None:
    base = {"modes": {"team": {"jiuwen_team": {"swarmflow": {"budget": 1}}}}}
    merged = _merge_swarmflow_policy(base, {"allowed": True})
    assert merged["modes"]["team"]["jiuwen_team"]["swarmflow"] == {"budget": 1, "allowed": True}


# ---------------------------------------------------------------------------
# schemas:EffectiveEnterpriseConfig.swarmflow 字段
# ---------------------------------------------------------------------------


def test_effective_enterprise_config_swarmflow_field() -> None:
    routing = RoutingContext(group_id="g", bot_id="b", user_id="u")
    cfg = EffectiveEnterpriseConfig(routing=routing)
    assert cfg.swarmflow is None
    cfg = EffectiveEnterpriseConfig(
        routing=routing, swarmflow={"allowed": True}
    )
    assert cfg.as_dict()["swarmflow"] == {"allowed": True}


def test_effective_enterprise_config_swarmflow_type() -> None:
    import dataclasses

    fields = {f.name: f for f in dataclasses.fields(EffectiveEnterpriseConfig)}
    assert fields["swarmflow"].type.startswith("dict")


# ---------------------------------------------------------------------------
# 未表态会话的门禁快照每轮回写（管理面清空策略后恢复路径收敛）
# ---------------------------------------------------------------------------


def test_gate_snapshot_refresh_keeps_intent_and_mirrors_default(monkeypatch) -> None:
    """未表态回写：门禁/上限刷新，intent 两键沿用旧快照不被生效值覆盖，
    default_enabled 生效开写进独立镜像键（恢复链路不置 touched、每轮跟随）。"""
    written: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        team_helpers, "restore_session_swarmflow_config",
        lambda sid: {"enable_swarmflow": True, "swarmflow_budget": 5000} if sid == "s1" else None,
    )
    monkeypatch.setattr(
        team_helpers, "persist_session_swarmflow_config",
        lambda sid, cfg: written.append((sid, cfg)),
    )
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    # 企业策略预算 50000、本轮解析生效开（default_enabled 档）——意图不被覆盖。
    team_helpers._persist_swarmflow_gate_snapshot(
        "s1", {
            "enable_swarmflow": True,
            "swarmflow_budget": 50000,
            "swarmflow_allowed": True,
            "swarmflow_budget_cap": 50000,
            "swarmflow_user_enable": False,
        },
    )
    sid, cfg = written[0]
    assert sid == "s1"
    assert cfg["enable_swarmflow"] is True        # intent 沿用旧快照（钉死 50000 不发生）
    assert cfg["swarmflow_budget"] == 5000        # intent 沿用旧快照
    assert cfg["swarmflow_allowed"] is True       # 门禁刷新
    assert cfg["swarmflow_budget_cap"] == 50000   # 上限刷新
    assert cfg["swarmflow_default_enabled"] is True   # 镜像键：生效开且非用户表态

    # persisted intent=true（用户此前拨开）：镜像键必须为 False，恢复走第一分支固化。
    team_helpers._persist_swarmflow_gate_snapshot(
        "s1", {"enable_swarmflow": True, "swarmflow_user_enable": True},
    )
    assert written[1][1]["swarmflow_default_enabled"] is False

    # default_enabled 未下发（生效关）：镜像键 False，恢复不误亮。
    team_helpers._persist_swarmflow_gate_snapshot(
        "s2", {"enable_swarmflow": False, "swarmflow_allowed": True},
    )
    assert written[2][1]["swarmflow_default_enabled"] is False
    assert written[2][1]["enable_swarmflow"] is False


def test_gate_snapshot_refresh_defaults_allowed_by_edition(monkeypatch) -> None:
    """快照缺门禁键时按 edition 缺省：企业关、个人开。"""
    written: list[tuple[str, dict]] = []
    monkeypatch.setattr(team_helpers, "restore_session_swarmflow_config", lambda sid: None)
    monkeypatch.setattr(
        team_helpers, "persist_session_swarmflow_config",
        lambda sid, cfg: written.append((sid, cfg)),
    )
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    team_helpers._persist_swarmflow_gate_snapshot("s2", {})
    assert written[0][1]["swarmflow_allowed"] is False
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    team_helpers._persist_swarmflow_gate_snapshot("s2", {})
    assert written[1][1]["swarmflow_allowed"] is True
