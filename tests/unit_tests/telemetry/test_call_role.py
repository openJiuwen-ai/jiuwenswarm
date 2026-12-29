# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""jiuwenclaw.call.role（primary / auxiliary）打标链路单测。

覆盖判定优先级（ContextVar → agent 名注册表 → 执行主体 kind → run root 角色）、
run root 跳过规则、AuxiliaryCallRail 的 ContextVar 生命周期、打开点 stamp 矩阵
与处理器安装幂等性。风格对齐 test_span_identity.py：_FakeSpan/_FakeProvider，
monkeypatch agent-core 的上下文查询函数，不依赖真实 OTel SDK provider。
"""

import asyncio
from types import SimpleNamespace

from jiuwenswarm.telemetry import call_role as cr
from jiuwenswarm.telemetry.attributes import JIUWENCLAW_CALL_ROLE


class _FakeSpan:
    def __init__(self, name="", attributes=None):
        self.name = name
        self.attributes = dict(attributes or {})
        self.set_calls = []

    def set_attribute(self, key, value):
        self.set_calls.append((key, value))
        self.attributes[key] = value


class _FakeProvider:
    def __init__(self):
        self.processors = []

    def add_span_processor(self, processor):
        self.processors.append(processor)


def _isolate(monkeypatch):
    """切断 agent-core 上下文查询：默认无 agent span / 主体 / root。"""
    monkeypatch.setattr(cr, "get_current_agent_span", lambda: None)
    monkeypatch.setattr(cr, "current_execution_subject", lambda: None)
    monkeypatch.setattr(cr, "get_root_span", lambda: None)


def _run(processor, span):
    processor.on_start(span, None)
    return span.attributes.get(JIUWENCLAW_CALL_ROLE)


def test_is_auxiliary_run_matrix():
    # heartbeat 会话（handle_heartbeat 生成 "heartbeat:<request_id>" 前缀）。
    assert cr.is_auxiliary_run("heartbeat:abc123", None) is True
    assert cr.is_auxiliary_run("heartbeat-legacy", None) is True
    # 主动推荐推送经 params.source 识别。
    assert cr.is_auxiliary_run("s1", {"source": "proactive_recommendation"}) is True
    # cron 会话是用户配置的定时任务，保持 primary。
    assert cr.is_auxiliary_run("cron_daily_report", {"source": "cron"}) is False
    assert cr.is_auxiliary_run("normal_session", {"source": "chat"}) is False
    # 防御：params 缺失 / 非 Mapping 不崩。
    assert cr.is_auxiliary_run(None, None) is False
    assert cr.is_auxiliary_run("s1", None) is False
    assert cr.is_auxiliary_run("s1", "not-a-mapping") is False


def test_registry_agent_span_marks_auxiliary(monkeypatch):
    _isolate(monkeypatch)
    processor = cr.CallRoleSpanProcessor()

    # 当前 agent span 的 name 命中注册表 → auxiliary（子 span 继承判定）。
    monkeypatch.setattr(
        cr, "get_current_agent_span", lambda: _FakeSpan("agent.wiki_agent.task_iteration.0")
    )
    assert _run(processor, _FakeSpan("llm.call")) == cr.CALL_ROLE_AUXILIARY

    # gen_ai.agent.name 属性命中注册表同样生效（propagate 后的属性形态）。
    monkeypatch.setattr(
        cr,
        "get_current_agent_span",
        lambda: _FakeSpan("agent.whatever.invoke", {cr.GEN_AI_AGENT_NAME: "statusline-setup"}),
    )
    assert _run(processor, _FakeSpan("tool.read_file")) == cr.CALL_ROLE_AUXILIARY


def test_non_registry_agent_span_is_primary(monkeypatch):
    _isolate(monkeypatch)
    processor = cr.CallRoleSpanProcessor()
    monkeypatch.setattr(cr, "get_current_agent_span", lambda: _FakeSpan("agent.main.invoke"))
    assert _run(processor, _FakeSpan("llm.call")) == cr.CALL_ROLE_PRIMARY


def test_subagent_execution_subject_is_auxiliary(monkeypatch):
    _isolate(monkeypatch)
    processor = cr.CallRoleSpanProcessor()
    # TaskTool 派发子代理（general-purpose / 自定义代理）→ auxiliary。
    monkeypatch.setattr(cr, "current_execution_subject", lambda: SimpleNamespace(kind="subagent"))
    assert _run(processor, _FakeSpan("llm.call")) == cr.CALL_ROLE_AUXILIARY
    # 团队成员主体保持 primary。
    monkeypatch.setattr(
        cr, "current_execution_subject", lambda: SimpleNamespace(kind="team_member")
    )
    assert _run(processor, _FakeSpan("llm.call")) == cr.CALL_ROLE_PRIMARY


def test_root_role_inheritance(monkeypatch):
    _isolate(monkeypatch)
    processor = cr.CallRoleSpanProcessor()

    monkeypatch.setattr(
        cr, "get_root_span", lambda: _FakeSpan("agent.agent.hb", {JIUWENCLAW_CALL_ROLE: "auxiliary"})
    )
    assert _run(processor, _FakeSpan("llm.call")) == cr.CALL_ROLE_AUXILIARY

    monkeypatch.setattr(
        cr, "get_root_span", lambda: _FakeSpan("agent.agent.s1", {JIUWENCLAW_CALL_ROLE: "primary"})
    )
    assert _run(processor, _FakeSpan("llm.call")) == cr.CALL_ROLE_PRIMARY

    # 未打角色的 root（如 agent-core 的 team 容器根）按 primary 处理。
    monkeypatch.setattr(cr, "get_root_span", lambda: _FakeSpan("team.alpha"))
    assert _run(processor, _FakeSpan("llm.call")) == cr.CALL_ROLE_PRIMARY


def test_run_root_span_is_skipped_by_processor(monkeypatch):
    _isolate(monkeypatch)
    # run root（agent.<mode>.<session>，无 invoke/task_iteration 片段）由打开点
    # stamp_agent_run_call_role 打标，处理器跳过避免双重写入。
    monkeypatch.setattr(
        cr, "get_root_span", lambda: _FakeSpan("agent.agent.s1", {JIUWENCLAW_CALL_ROLE: "primary"})
    )
    processor = cr.CallRoleSpanProcessor()
    span = _FakeSpan("agent.agent.session-with.dots")
    assert _run(processor, span) is None
    assert JIUWENCLAW_CALL_ROLE not in span.attributes


def test_agent_span_itself_uses_registry_label(monkeypatch):
    _isolate(monkeypatch)
    processor = cr.CallRoleSpanProcessor()
    # 辅助 agent 自身的 span（名字直接命中注册表）→ auxiliary。
    assert _run(processor, _FakeSpan("agent.proactive_agent.invoke")) == cr.CALL_ROLE_AUXILIARY
    assert (
        _run(processor, _FakeSpan("agent.extractMemoriesCache.task_iteration.2"))
        == cr.CALL_ROLE_AUXILIARY
    )
    assert _run(processor, _FakeSpan("agent.spawn_sub_agent.invoke")) == cr.CALL_ROLE_AUXILIARY
    # 主代理 agent span → primary。
    assert _run(processor, _FakeSpan("agent.main.invoke")) == cr.CALL_ROLE_PRIMARY


def test_no_context_no_stamp(monkeypatch):
    _isolate(monkeypatch)
    processor = cr.CallRoleSpanProcessor()
    # 独立于运行的 span（网关/HTTP）无 agent 上下文，不打标。
    span = _FakeSpan("gateway.request")
    assert _run(processor, span) is None
    assert JIUWENCLAW_CALL_ROLE not in span.attributes


def test_contextvar_priority_beats_registry(monkeypatch):
    _isolate(monkeypatch)
    processor = cr.CallRoleSpanProcessor()
    monkeypatch.setattr(cr, "get_current_agent_span", lambda: _FakeSpan("agent.main.invoke"))
    token = cr._auxiliary_call.set(True)
    try:
        # ContextVar（rail 置位）优先于注册表判定。
        assert _run(processor, _FakeSpan("llm.call")) == cr.CALL_ROLE_AUXILIARY
    finally:
        cr._auxiliary_call.reset(token)


def test_auxiliary_call_rail_lifecycle(monkeypatch):
    _isolate(monkeypatch)
    rail = cr.AuxiliaryCallRail()
    ctx = SimpleNamespace(extra={})
    probe = {}

    async def _scenario():
        await rail.before_invoke(ctx)
        probe["marked"] = cr._auxiliary_call.get(False)
        # invoke 内首个 task iteration 不重复置位（extra 已有 token）。
        await rail.before_task_iteration(ctx)
        probe["single_token"] = len(ctx.extra) == 1
        # 置位期间处理器按 auxiliary 打标。
        processor = cr.CallRoleSpanProcessor()
        probe["stamped"] = _run(processor, _FakeSpan("llm.call"))
        await rail.after_task_iteration(ctx)
        probe["cleared_iteration"] = cr._auxiliary_call.get(False)
        await rail.after_invoke(ctx)
        probe["cleared_invoke"] = cr._auxiliary_call.get(False)

    asyncio.run(_scenario())
    assert probe["marked"] is True
    assert probe["single_token"] is True
    assert probe["stamped"] == cr.CALL_ROLE_AUXILIARY
    assert probe["cleared_iteration"] is False
    assert probe["cleared_invoke"] is False
    assert rail._TOKEN_KEY not in ctx.extra


def test_rail_tolerates_missing_extra():
    rail = cr.AuxiliaryCallRail()
    ctx_without_extra = SimpleNamespace()

    async def _scenario():
        await rail.before_invoke(ctx_without_extra)
        await rail.after_invoke(ctx_without_extra)

    asyncio.run(_scenario())
    # 无 extra：不置位、不崩溃。
    assert cr._auxiliary_call.get(False) is False


def test_stamp_agent_run_call_role_matrix():
    # run_span 为 None（观测未启用等）→ False。
    assert cr.stamp_agent_run_call_role(None, session_id="s1") is False

    # 引擎真实形态：open_agent_run_span 返回原始 OTel span，句柄本身不带
    # root_span 属性——stamp 必须直接写句柄，而不是静默 no-op（回归：
    # 旧实现 getattr(run_span, "root_span") 恒为 None，根 span 永不写入）。
    bare = _FakeSpan("agent.agent.s1")
    assert cr.stamp_agent_run_call_role(bare, session_id="s1") is True
    assert bare.attributes[JIUWENCLAW_CALL_ROLE] == cr.CALL_ROLE_PRIMARY

    bare = _FakeSpan("agent.agent.hb")
    assert cr.stamp_agent_run_call_role(bare, session_id="heartbeat:r9") is True
    assert bare.attributes[JIUWENCLAW_CALL_ROLE] == cr.CALL_ROLE_AUXILIARY

    # wrapper 句柄形态（root_span 属性）：解包后写 root。
    run_span = SimpleNamespace(root_span=_FakeSpan("agent.agent.s1"))
    assert cr.stamp_agent_run_call_role(run_span, session_id="s1") is True
    assert run_span.root_span.attributes[JIUWENCLAW_CALL_ROLE] == cr.CALL_ROLE_PRIMARY

    # heartbeat 会话 → auxiliary。
    run_span = SimpleNamespace(root_span=_FakeSpan("agent.agent.hb"))
    assert cr.stamp_agent_run_call_role(run_span, session_id="heartbeat:r9") is True
    assert run_span.root_span.attributes[JIUWENCLAW_CALL_ROLE] == cr.CALL_ROLE_AUXILIARY

    # 主动推荐推送 → auxiliary。
    run_span = SimpleNamespace(root_span=_FakeSpan("agent.agent.proactive"))
    assert (
        cr.stamp_agent_run_call_role(
            run_span, session_id="proactive_session", params={"source": "proactive_recommendation"}
        )
        is True
    )
    assert run_span.root_span.attributes[JIUWENCLAW_CALL_ROLE] == cr.CALL_ROLE_AUXILIARY

    # wrapper 声明 root_span=None：回退写句柄自身；句柄不可写 → False 且不外抛。
    unwritable = SimpleNamespace(root_span=None)
    assert cr.stamp_agent_run_call_role(unwritable, session_id="s1") is False

    # set_attribute 抛异常 → False 且不外抛（裸句柄与 wrapper 均覆盖）。
    class _BoomSpan(_FakeSpan):
        def set_attribute(self, key, value):
            raise RuntimeError("boom")

    assert cr.stamp_agent_run_call_role(_BoomSpan("agent.agent.s1"), session_id="s1") is False

    class _Boom:
        root_span = SimpleNamespace(set_attribute=lambda *a, **k: (_ for _ in ()).throw(RuntimeError))

    assert cr.stamp_agent_run_call_role(_Boom(), session_id="s1") is False


def test_processor_swallows_resolver_errors(monkeypatch):
    _isolate(monkeypatch)

    def _raise():
        raise RuntimeError("boom")

    monkeypatch.setattr(cr, "get_current_agent_span", _raise)
    processor = cr.CallRoleSpanProcessor()
    span = _FakeSpan("llm.call")
    # 处理器异常必须吞掉：不能破坏宿主 span 创建。
    assert _run(processor, span) is None
    assert JIUWENCLAW_CALL_ROLE not in span.attributes


def test_install_is_idempotent_per_provider():
    provider = _FakeProvider()
    assert cr.install_call_role_span_processor(provider) is True
    assert cr.install_call_role_span_processor(provider) is True
    assert len(provider.processors) == 1
    assert isinstance(provider.processors[0], cr.CallRoleSpanProcessor)

    # 新 provider（telemetry 重启）注册自己的处理器。
    other = _FakeProvider()
    assert cr.install_call_role_span_processor(other) is True
    assert len(other.processors) == 1

    assert cr.install_call_role_span_processor(None) is False
    assert cr.install_call_role_span_processor(object()) is False


def test_processor_passthrough_contract():
    processor = cr.CallRoleSpanProcessor()
    assert processor.force_flush(0) is True
    assert processor.shutdown() is None
    assert processor.on_end(_FakeSpan("llm.call")) is None
