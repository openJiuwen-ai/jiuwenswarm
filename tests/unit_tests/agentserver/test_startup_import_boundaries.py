"""First-use imports must not prepare unrelated adapters or planning rails."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from jiuwenswarm.agents.harness.common.rails.interrupt.resume_protocol import (
    has_interrupt_resume_payload,
    is_interrupt_resume_payload,
)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (None, False),
        ({}, False),
        ({"request_id": "r", "answers": []}, False),
        ({"request_id": "r", "answers": ["yes"]}, False),
        ({"request_id": "r", "answers": ["yes"], "source": "skill_evolution_approval",
          "evolution_meta": {"approval_transport": "interrupt"}}, True),
        ({"request_id": "r", "answers": ["yes"], "source": "skill_evolution_approval",
          "evolution_meta": {"approval_transport": "chat"}}, False),
    ],
)
def test_resume_protocol_retains_legacy_transport_boundary(payload, expected):
    assert is_interrupt_resume_payload(payload) is expected


def test_resume_payload_requires_request_id_and_nonempty_answers():
    assert has_interrupt_resume_payload({"request_id": "r", "answers": ["yes"]})
    assert not has_interrupt_resume_payload({"request_id": " ", "answers": ["yes"]})
    assert not has_interrupt_resume_payload({"request_id": "r", "answers": "yes"})


def _fresh_python(tmp_path, body):
    root = Path(__file__).resolve().parents[3]
    env = os.environ.copy()
    env.update({
        "PYTHONPATH": str(root),
        "PYTHONIOENCODING": "utf-8",
        "JIUWENSWARM_HOME": str(tmp_path / "home"),
        "JIUWENSWARM_DATA_DIR": str(tmp_path / "data"),
        "JIUWENSWARM_CONFIG_DIR": str(tmp_path / "config"),
        "JIUWENSWARM_DATA_LAYOUT": "legacy",
    })
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(body)], cwd=tmp_path, env=env,
        text=True, encoding="utf-8", capture_output=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_agent_manager_import_does_not_materialize_interrupt_rails(tmp_path):
    _fresh_python(tmp_path, """
        import importlib.abc
        import sys
        class BlockUnrelated(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname in {
                    'jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers',
                    'jiuwenswarm.agents.harness.code.rails.code_task_planning_rail',
                }:
                    raise AssertionError('Unexpected startup dependency: ' + fullname)
        sys.meta_path.insert(0, BlockUnrelated())
        from jiuwenswarm.server.runtime.agent_manager import AgentManager
        assert callable(AgentManager)
    """)


def test_minimal_context_does_not_import_work_or_code_adapters(tmp_path):
    _fresh_python(tmp_path, """
        import importlib.abc
        import sys
        from types import SimpleNamespace
        class BlockUnrelated(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname in {
                    'jiuwenswarm.server.runtime.agent_adapter.interface_deep',
                    'jiuwenswarm.server.runtime.agent_adapter.interface_code',
                    'jiuwenswarm.agents.harness.code.rails.code_task_planning_rail',
                    'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail',
                }:
                    raise AssertionError('Unexpected Minimal dependency: ' + fullname)
        sys.meta_path.insert(0, BlockUnrelated())
        from jiuwenswarm.server.runtime.agent_adapter.interface_minimal import MinimalAdapter
        adapter = MinimalAdapter()
        adapter._config_cache = {'react': {'context_engine_config': {}}}
        model = SimpleNamespace(
            model_config=SimpleNamespace(model_name='probe', context_window=32768),
            model_client_config=SimpleNamespace(client_provider='OpenAI', model_name='probe'),
        )
        config = adapter._context_config(model)
        assert config.model_name == 'probe'
        assert not config.compression_recall_config.enabled
        adapter._affinity_config(model)
    """)


def test_lazy_interrupt_exports_keep_real_function_identity():
    from jiuwenswarm.agents.harness.common.rails.interrupt import interrupt_helpers as helpers
    from jiuwenswarm.agents.harness.common.rails.interrupt import resume_protocol
    from jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail import (
        is_plan_approval_message,
    )
    assert helpers.is_interrupt_resume_payload is resume_protocol.is_interrupt_resume_payload
    assert helpers.EVOLUTION_INTERRUPT_METADATA_SOURCES is resume_protocol.EVOLUTION_INTERRUPT_METADATA_SOURCES
    assert helpers.is_plan_approval_message is is_plan_approval_message


def test_code_rail_exports_keep_class_identity():
    from jiuwenswarm.agents.harness.code import rails
    from jiuwenswarm.agents.harness.code.rails.code_task_planning_rail import CodeTaskPlanningRail
    assert rails.CodeTaskPlanningRail is CodeTaskPlanningRail
    assert 'CodeTaskPlanningRail' in dir(rails)
    with pytest.raises(AttributeError):
        getattr(rails, 'missing_rail')


def test_interrupt_wildcard_exports_are_stable_in_a_fresh_process(tmp_path):
    _fresh_python(tmp_path, """
        import importlib
        import sys
        from jiuwenswarm.agents.harness.common.rails.interrupt import interrupt_helpers as helpers
        plan = 'jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail'
        cua = 'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail'
        assert plan not in sys.modules
        assert cua not in sys.modules
        early = {}
        exec('from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import *', early)
        sources = {
            'build_plan_approval_actions': 'jiuwenswarm.agents.harness.code.prompt.plan_approval',
            'build_plan_approval_options_from_message': plan,
            'extract_plan_approval_content': plan,
            'is_plan_approval_message': plan,
            'strip_inline_plan_approval_choices': plan,
            'CUA_SUBAGENT_TYPE': cua,
            'is_cua_delegation_approval_message': cua,
        }
        for name, module in sources.items():
            assert early[name] is getattr(importlib.import_module(module), name)
            assert early[name] is getattr(helpers, name)
        assert early['has_interrupt_resume_payload'] is helpers.has_interrupt_resume_payload
        assert early['RootPermissionQueue'] is helpers.RootPermissionQueue
        assert early['Path'] is helpers.Path
        late = {}
        exec('from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import *', late)
        assert early.keys() == late.keys()
        assert all(early[name] is late[name] for name in early if name != '__builtins__')
    """)


@pytest.mark.parametrize('kind', ['cua', 'plan'])
def test_approval_import_and_initialization_failures_abort_composition(tmp_path, kind):
    module, builder, attr, cls = {
        'cua': (
            'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail',
            '_build_cua_delegation_approval_rail', '_cua_delegation_approval_rail',
            'CuaDelegationApprovalRail',
        ),
        'plan': (
            'jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail',
            '_build_work_plan_approval_rail', '_work_plan_approval_rail',
            'PlanApprovalInterruptRail',
        ),
    }[kind]
    body = """
        import importlib
        import importlib.abc
        import sys
        from unittest.mock import patch
        target = TARGET_MODULE
        class BlockApproval(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == TARGET_MODULE:
                    raise ImportError('injected approval import failure')
        blocker = BlockApproval()
        sys.meta_path.insert(0, blocker)
        from jiuwenswarm.server.runtime.agent_adapter import interface_deep as deep
        adapter = deep.JiuWenSwarmDeepAdapter()
        adapter._is_cron_execution = False
        recipe = deep._RailBuildInfo(ATTR_NAME, getattr(adapter, BUILDER_NAME))
        try:
            adapter._instantiate_rails([recipe], {})
        except ImportError as exc:
            assert str(exc) == 'injected approval import failure'
        else:
            raise AssertionError('Composition silently omitted approval after import failure')
        sys.meta_path.remove(blocker)
        module = importlib.import_module(target)
        assert isinstance(recipe.build_func(), getattr(module, CLASS_NAME))
        failure = OSError('injected approval initialization failure')
        with patch.object(module, CLASS_NAME, side_effect=failure):
            try:
                adapter._instantiate_rails([recipe], {})
            except OSError as exc:
                assert exc is failure
            else:
                raise AssertionError('Composition silently omitted approval after initialization failure')
    """
    for name, value in {
        'TARGET_MODULE': module, 'BUILDER_NAME': builder, 'ATTR_NAME': attr, 'CLASS_NAME': cls,
    }.items():
        body = body.replace(name, repr(value))
    _fresh_python(tmp_path, body)


def test_cron_can_skip_cua_approval_without_importing_it(tmp_path):
    _fresh_python(tmp_path, """
        import importlib.abc
        import sys
        target = 'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail'
        class BlockApproval(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == 'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail':
                    raise AssertionError('Cron unnecessarily loaded CUA approval')
        sys.meta_path.insert(0, BlockApproval())
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
        adapter = JiuWenSwarmDeepAdapter()
        adapter._is_cron_execution = True
        assert adapter._build_cua_delegation_approval_rail() is None
        assert target not in sys.modules
    """)


def test_minimal_facade_does_not_load_skill_management_or_team_storage(tmp_path):
    _fresh_python(tmp_path, """
        import asyncio
        import importlib.abc
        import sys
        blocked = {
            'jiuwenswarm.server.runtime.skill.skill_manager',
            'jiuwenswarm.agents.harness.team.bootstrap',
        }
        class BlockOptional(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname in blocked:
                    raise AssertionError('Unexpected Minimal startup dependency: ' + fullname)
        sys.meta_path.insert(0, BlockOptional())
        from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
        facade = JiuWenSwarm(_defer_skill_manager=True)
        assert facade._skill_manager_instance is None
        assert not blocked.intersection(sys.modules)
        asyncio.run(facade.cleanup())
    """)


def test_lazy_facade_skill_exports_preserve_cold_wildcard_and_identity(tmp_path):
    _fresh_python(tmp_path, """
        namespace = {}
        exec('from jiuwenswarm.server.runtime.agent_adapter.interface import *', namespace)
        from jiuwenswarm.server.runtime.agent_adapter import interface
        from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, SkillRpcError
        assert namespace['SkillManager'] is SkillManager is interface.SkillManager
        assert namespace['SkillRpcError'] is SkillRpcError is interface.SkillRpcError
        assert namespace['JiuWenSwarm'] is interface.JiuWenSwarm
    """)


def test_cli_prompt_render_does_not_load_web_a2ui_integration(tmp_path):
    _fresh_python(tmp_path, """
        import importlib.abc
        import json
        import sys
        class BlockWebIntegration(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == 'jiuwenswarm.server.runtime.a2ui.integration':
                    raise AssertionError('CLI loaded Web-only A2UI integration')
        sys.meta_path.insert(0, BlockWebIntegration())
        from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn
        from jiuwenswarm.server.runtime.agent_adapter.prompt_context import build_user_prompt_if_a2ui_event
        turn = UserTurn(text='cli prompt', channel='process_cli', language='en', files={})
        rendered = turn.render()
        envelope = json.loads(rendered[rendered.index('{'):])
        assert envelope['content'] == 'cli prompt'
        assert build_user_prompt_if_a2ui_event({}, channel='process_cli', language='en') is None
    """)


def test_code_rail_exports_keep_class_identity():
    from jiuwenswarm.agents.harness.code import rails
    from jiuwenswarm.agents.harness.code.rails.code_task_planning_rail import CodeTaskPlanningRail
    assert rails.CodeTaskPlanningRail is CodeTaskPlanningRail
    assert 'CodeTaskPlanningRail' in dir(rails)
    with pytest.raises(AttributeError):
        getattr(rails, 'missing_rail')


def test_interrupt_wildcard_exports_are_stable_in_a_fresh_process(tmp_path):
    _fresh_python(tmp_path, """
        import importlib
        import sys
        from jiuwenswarm.agents.harness.common.rails.interrupt import interrupt_helpers as helpers
        plan = 'jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail'
        cua = 'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail'
        assert plan not in sys.modules
        assert cua not in sys.modules
        early = {}
        exec('from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import *', early)
        sources = {
            'build_plan_approval_actions': 'jiuwenswarm.agents.harness.code.prompt.plan_approval',
            'build_plan_approval_options_from_message': plan,
            'extract_plan_approval_content': plan,
            'is_plan_approval_message': plan,
            'strip_inline_plan_approval_choices': plan,
            'CUA_SUBAGENT_TYPE': cua,
            'is_cua_delegation_approval_message': cua,
        }
        for name, module in sources.items():
            assert early[name] is getattr(importlib.import_module(module), name)
            assert early[name] is getattr(helpers, name)
        assert early['has_interrupt_resume_payload'] is helpers.has_interrupt_resume_payload
        assert early['RootPermissionQueue'] is helpers.RootPermissionQueue
        assert early['Path'] is helpers.Path
        late = {}
        exec('from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import *', late)
        assert early.keys() == late.keys()
        assert all(early[name] is late[name] for name in early if name != '__builtins__')
    """)


@pytest.mark.parametrize('kind', ['cua', 'plan'])
def test_approval_import_and_initialization_failures_abort_composition(tmp_path, kind):
    module, builder, attr, cls = {
        'cua': (
            'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail',
            '_build_cua_delegation_approval_rail', '_cua_delegation_approval_rail',
            'CuaDelegationApprovalRail',
        ),
        'plan': (
            'jiuwenswarm.agents.harness.code.rails.code_plan_approval_interrupt_rail',
            '_build_work_plan_approval_rail', '_work_plan_approval_rail',
            'PlanApprovalInterruptRail',
        ),
    }[kind]
    body = """
        import importlib
        import importlib.abc
        import sys
        from unittest.mock import patch
        target = TARGET_MODULE
        class BlockApproval(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == TARGET_MODULE:
                    raise ImportError('injected approval import failure')
        blocker = BlockApproval()
        sys.meta_path.insert(0, blocker)
        from jiuwenswarm.server.runtime.agent_adapter import interface_deep as deep
        adapter = deep.JiuWenSwarmDeepAdapter()
        adapter._is_cron_execution = False
        recipe = deep._RailBuildInfo(ATTR_NAME, getattr(adapter, BUILDER_NAME))
        try:
            adapter._instantiate_rails([recipe], {})
        except ImportError as exc:
            assert str(exc) == 'injected approval import failure'
        else:
            raise AssertionError('Composition silently omitted approval after import failure')
        sys.meta_path.remove(blocker)
        module = importlib.import_module(target)
        assert isinstance(recipe.build_func(), getattr(module, CLASS_NAME))
        failure = OSError('injected approval initialization failure')
        with patch.object(module, CLASS_NAME, side_effect=failure):
            try:
                adapter._instantiate_rails([recipe], {})
            except OSError as exc:
                assert exc is failure
            else:
                raise AssertionError('Composition silently omitted approval after initialization failure')
    """
    for name, value in {
        'TARGET_MODULE': module, 'BUILDER_NAME': builder, 'ATTR_NAME': attr, 'CLASS_NAME': cls,
    }.items():
        body = body.replace(name, repr(value))
    _fresh_python(tmp_path, body)


def test_cron_can_skip_cua_approval_without_importing_it(tmp_path):
    _fresh_python(tmp_path, """
        import importlib.abc
        import sys
        target = 'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail'
        class BlockApproval(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == 'jiuwenswarm.agents.harness.common.rails.cua_delegation_approval_rail':
                    raise AssertionError('Cron unnecessarily loaded CUA approval')
        sys.meta_path.insert(0, BlockApproval())
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
        adapter = JiuWenSwarmDeepAdapter()
        adapter._is_cron_execution = True
        assert adapter._build_cua_delegation_approval_rail() is None
        assert target not in sys.modules
    """)


def test_minimal_facade_does_not_load_skill_management_or_team_storage(tmp_path):
    _fresh_python(tmp_path, """
        import asyncio
        import importlib.abc
        import sys
        blocked = {
            'jiuwenswarm.server.runtime.skill.skill_manager',
            'jiuwenswarm.agents.harness.team.bootstrap',
        }
        class BlockOptional(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname in blocked:
                    raise AssertionError('Unexpected Minimal startup dependency: ' + fullname)
        sys.meta_path.insert(0, BlockOptional())
        from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
        facade = JiuWenSwarm(_defer_skill_manager=True)
        assert facade._skill_manager_instance is None
        assert not blocked.intersection(sys.modules)
        asyncio.run(facade.cleanup())
    """)


def test_lazy_facade_skill_exports_preserve_cold_wildcard_and_identity(tmp_path):
    _fresh_python(tmp_path, """
        namespace = {}
        exec('from jiuwenswarm.server.runtime.agent_adapter.interface import *', namespace)
        from jiuwenswarm.server.runtime.agent_adapter import interface
        from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, SkillRpcError
        assert namespace['SkillManager'] is SkillManager is interface.SkillManager
        assert namespace['SkillRpcError'] is SkillRpcError is interface.SkillRpcError
        assert namespace['JiuWenSwarm'] is interface.JiuWenSwarm
    """)

