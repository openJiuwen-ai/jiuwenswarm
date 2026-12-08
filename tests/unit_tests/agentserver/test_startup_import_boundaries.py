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
