"""ADX tool environments use the AgentOS workspace and deployment configuration."""
from pathlib import Path

import pytest


@pytest.mark.parametrize('runtime', ['conch', 'runsc'])
def test_adx_tool_card_uses_shared_agentos_workspace(monkeypatch, tmp_path, runtime):
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder as builder

    home = tmp_path / 'agentos'
    workspace = home / '.jiuwenswarm/agent/workspace'
    tasks = home / 'Documents/JiuwenSwarm'
    agent_teams = home / '.jiuwenswarm/profile/.agent_teams'
    monkeypatch.setenv('JIUWENSWARM_RUNTIME_PROFILE', 'agentos')
    monkeypatch.setenv('JIUWENSWARM_USER_DIRECTORY', '/home/agentos/users/alice')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(builder, '_resolve_workspace_dir', lambda: workspace)
    monkeypatch.setattr(builder, 'get_agent_teams_dir', lambda: agent_teams)
    monkeypatch.setattr(builder, 'get_projectless_tasks_dir', lambda: tasks)
    source = {'type': 'adx-environment', 'url': 'https://adx.example', 'image': 'tools:v1',
              'runtime': runtime, 'idle_timeout': 60, 'user': '1000', 'group': '1000',
              'cpu': 750, 'memory': 1024, 'restart_policy': None,
              'network': {'block_network': True}, 'connection': {'token': 'previous-node-token'}}
    if runtime == 'runsc':
        source['rootfs'] = {'type': 'local', 'path': '/objects/prepared/rootfs'}
    monkeypatch.setenv('ADX_TOKEN', 'node-token')
    monkeypatch.setattr(builder, 'get_sandbox_endpoint', lambda: source)
    card = builder.create_sandbox_sysop_card('https://adx.example', 'adx-environment')
    assert card is not None
    assert card.gateway_config.isolation.custom_id.startswith('project_')
    launch = card.gateway_config.launcher_config
    assert launch.sandbox_type == 'adx-environment'
    extra = launch.extra_params
    assert card.gateway_config.auth_headers == {}
    assert extra['token_env'] == 'ADX_TOKEN'
    assert extra['network'] == {'blockNetwork': True}
    assert extra['restart_policy'] is None
    assert (extra['runtime'], extra['cpu'], extra['memory']) == (runtime, 750, 1024)
    if runtime == 'runsc':
        assert extra['rootfs'] == source['rootfs'] and 'image' not in extra
    else:
        assert extra['image'] == 'tools:v1'
    assert launch.extra_params['idle_timeout'] == 60
    assert launch.extra_params['user'] == '1000'
    assert launch.extra_params['group'] == '1000'
    assert launch.extra_params['mounts'] == [
        {'host_path': '/home/agentos/users/alice/.tool-home',
         'target': str(home), 'options': ['rw']},
        {'host_path': '/home/agentos/users/alice/.jiuwenswarm/agent/workspace',
         'target': str(workspace), 'options': ['rw']},
        {'host_path': '/home/agentos/users/alice/.jiuwenswarm/profile/.agent_teams',
         'target': str(agent_teams), 'options': ['rw']},
        {'host_path': '/home/agentos/users/alice/Documents/JiuwenSwarm',
         'target': str(tasks), 'options': ['rw']},
    ]


def test_adx_tool_card_uses_project_specific_id_per_project(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder as builder

    monkeypatch.setattr(builder, '_build_adx_extra_params', lambda: {'image': 'tools:v1', 'mounts': []})
    ids = []
    for name in ('project-a', 'project-b'):
        project_dir = tmp_path / name
        project_dir.mkdir()
        card = builder.create_sandbox_sysop_card('https://adx.example', 'adx-environment', project_dir=project_dir)
        assert card is not None
        custom_id = card.gateway_config.isolation.custom_id
        assert custom_id.startswith('project_')
        ids.append(custom_id)
    assert len(set(ids)) == len(ids)


@pytest.mark.parametrize('user_dir', ['', '/', 'relative/path', '/home/users/../other'])
def test_adx_tool_rejects_invalid_workspace_source(monkeypatch, user_dir):
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder as builder

    monkeypatch.setenv('JIUWENSWARM_RUNTIME_PROFILE', 'agentos')
    monkeypatch.setenv('JIUWENSWARM_USER_DIRECTORY', user_dir)
    monkeypatch.setattr(builder, '_resolve_workspace_dir', lambda: Path('/home/agentos/.jiuwenswarm/agent/workspace'))
    monkeypatch.setattr(builder, 'get_sandbox_endpoint', lambda: {'type': 'adx-environment'})
    with pytest.raises(ValueError, match='user directory'):
        builder._build_adx_extra_params()


def test_adx_tool_rejects_workspace_mount_override(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder as builder

    monkeypatch.setenv('JIUWENSWARM_RUNTIME_PROFILE', 'agentos')
    home = tmp_path / 'home'
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('JIUWENSWARM_USER_DIRECTORY', '/home/agentos/users/alice')
    monkeypatch.setattr(builder, '_resolve_workspace_dir', lambda: Path('/home/agentos/.jiuwenswarm/agent/workspace'))
    monkeypatch.setattr(builder, 'get_agent_teams_dir', lambda: home / '.jiuwenswarm/profile/.agent_teams')
    monkeypatch.setattr(builder, 'get_sandbox_endpoint', lambda: {
        'type': 'adx-environment',
        'mounts': [{'host_path': '/other', 'target': '/home/agentos/.jiuwenswarm/agent/workspace'}],
    })
    with pytest.raises(ValueError, match='cannot replace'):
        builder._build_adx_extra_params()


def test_adx_tool_endpoint_preserves_runtime_settings(monkeypatch):
    from jiuwenswarm.common import config

    monkeypatch.setattr(config, 'get_config', lambda: {'sandbox': {
        'type': 'ADX-Environment', 'url': 'https://adx.example', 'image': 'tools:v1',
        'runtime': 'conch', 'idle_timeout': 60, 'user': 1000, 'group': 1000,
    }})
    endpoint = config.get_sandbox_endpoint()
    assert endpoint['type'] == 'adx-environment'
    assert endpoint['image'] == 'tools:v1'
    assert endpoint['runtime'] == 'conch'
    assert endpoint['idle_timeout'] == 60
    assert endpoint['user'] == endpoint['group'] == 1000


def test_adx_tool_endpoint_preserves_idle_lifecycle(monkeypatch, tmp_path):
    """Idle pause, its checkpoint policy and failover must reach create params."""
    from jiuwenswarm.common import config
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder as builder

    lifecycle = {
        'idle_action': 'pause',
        'pause_policy': {'retention': {'kind': 'ttl', 'ttlSeconds': 86400},
                         'timeoutSeconds': 300, 'storage': 'configured'},
        'failover': True,
    }
    source = {'type': 'adx-environment', 'url': 'https://adx.example', 'runtime': 'runsc',
              'idle_timeout': 900, **lifecycle}
    monkeypatch.setattr(config, 'get_config', lambda: {'sandbox': source})
    endpoint = config.get_sandbox_endpoint()
    assert endpoint['idle_timeout'] == 900
    for key, value in lifecycle.items():
        assert endpoint[key] == value
    monkeypatch.setattr(builder, 'get_sandbox_endpoint', lambda: endpoint)
    home = tmp_path / 'agentos'
    workspace = home / '.jiuwenswarm/agent/workspace'
    tasks = home / 'Documents/JiuwenSwarm'
    monkeypatch.setenv('JIUWENSWARM_RUNTIME_PROFILE', 'agentos')
    monkeypatch.setenv('JIUWENSWARM_USER_DIRECTORY', '/home/agentos/users/alice')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(builder, '_resolve_workspace_dir', lambda: workspace)
    monkeypatch.setattr(builder, 'get_agent_teams_dir', lambda: home / '.jiuwenswarm/profile/.agent_teams')
    monkeypatch.setattr(builder, 'get_projectless_tasks_dir', lambda: tasks)
    extra = builder._build_adx_extra_params()
    for key, value in lifecycle.items():
        assert extra[key] == value
