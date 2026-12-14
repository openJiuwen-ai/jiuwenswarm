import json
from pathlib import Path
from shutil import copyfile
import subprocess
import sys

import pytest

from scripts.ut_imports import import_test_hits, include_worker_peers, normalize_ut_paths


def test_directory_selection_removes_redundant_child_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = 'tests/unit_tests/group'
    child = f'{directory}/test_leaf.py'
    Path(directory).mkdir(parents=True)
    Path(child).touch()

    assert normalize_ut_paths({directory, child}) == [directory]


def test_directory_selection_includes_ordered_worker_peers():
    directory = 'tests/unit_tests/group'
    child = f'{directory}/test_leaf.py'
    peer = 'tests/unit_tests/other/test_peer.py'
    selected = {directory}

    include_worker_peers(selected, {'ordered': [child, peer]})

    assert selected == {directory, child, peer}


def test_import_selection_follows_at_most_two_edges(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    files = {
        'jiuwenswarm/example/changed.py': '',
        'jiuwenswarm/example/wrapper.py': 'from . import changed',
        'jiuwenswarm/bridge.py': 'from .example import wrapper',
        'tests/support.py': 'import jiuwenswarm.example.changed as changed',
        'tests/unit_tests/test_direct.py': 'from jiuwenswarm.example import changed',
        'tests/unit_tests/test_via_source.py': 'import jiuwenswarm.example.wrapper',
        'tests/unit_tests/test_via_helper.py': 'from .. import support',
        'tests/unit_tests/test_too_far.py': 'from jiuwenswarm import bridge',
        'tests/unit_tests/test_unrelated.py': 'import json',
        'tests/system_tests/conftest.py': '    unrelated invalid syntax',
    }
    for name, body in files.items():
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8')

    source = 'jiuwenswarm/example/changed.py'
    direct, chained = import_test_hits([source], list(files))[source]

    assert direct == {'tests/unit_tests/test_direct.py'}
    assert chained == {'tests/unit_tests/test_via_source.py', 'tests/unit_tests/test_via_helper.py'}


@pytest.mark.parametrize(
    ('changes', 'expected'),
    [
        (('jiuwenswarm/leaf.py',), 'impacted'),
        (('jiuwenswarm/leaf.py',), 'ordered'),
        (('jiuwenswarm/mirrored.py',), 'mirrored'),
        (('jiuwenswarm/leaf.py', 'jiuwenswarm/uncovered.py'), 'full'),
        (('jiuwenswarm/common/config.py',), 'full'),
        (('tests/unit_tests/conftest.py',), 'full'),
        (('.gitcode/ISSUE_TEMPLATE.zh/001-bug-report.yml',), 'baseline'),
        (('.gitcode/PULL_REQUEST_TEMPLATE.en.md',), 'baseline'),
        (('tests/README.md',), 'baseline'),
        (('docs/assets/screenshot.png',), 'baseline'),
        (('jiuwenswarm/extensions_v2/docs/specs/feature.md',), 'baseline'),
        (('jiuwenswarm/extensions_v2/docs/specs/config.json',), 'full'),
        (('jiuwenswarm/resources/agent/workspace/skills/example/README.md',), 'full'),
        (('docs/assets/screenshot.png', 'jiuwenswarm/leaf.py'), 'impacted'),
        (('docs/assets/screenshot.png', 'jiuwenswarm/common/config.py'), 'full'),
        (('jiuwenswarm/leaf.py',), 'diverged'),
    ],
)
def test_selector_requires_evidence_for_each_unmapped_source(tmp_path, changes, expected):
    repo_root = Path(__file__).resolve().parents[3]
    baseline = 'tests/unit_tests/test_base.py'
    impacted = 'tests/unit_tests/test_leaf_consumer.py'
    mirrored = 'tests/unit_tests/test_mirrored.py'
    peer = 'tests/unit_tests/test_leaf_setup.py'
    initial_files = {
        baseline: '',
        impacted: 'from jiuwenswarm import leaf',
        mirrored: '',
        peer: '',
        'tests/unit_tests/test_shared.py': 'from jiuwenswarm.common import config',
        'jiuwenswarm/leaf.py': '',
        'jiuwenswarm/mirrored.py': '',
        'jiuwenswarm/uncovered.py': '',
        'jiuwenswarm/common/config.py': '',
    }
    for name, content in initial_files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')

    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    for name in ('select_ut.py', 'ut_imports.py'):
        copyfile(repo_root / 'scripts' / name, scripts / name)
    selection_rules = json.loads((repo_root / 'scripts' / 'ut_selection.json').read_text(encoding='utf-8'))
    (scripts / 'ut_selection.json').write_text(
        json.dumps({
            'baseline': [baseline],
            'features': {},
            'full_run': ['jiuwenswarm/common/config.py'],
            'metadata': selection_rules['metadata'],
            'worker_groups': {'leaf': [peer, impacted]} if expected == 'ordered' else {},
        }),
        encoding='utf-8',
    )

    def git(*args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=UT', '-c', 'user.email=ut@example.invalid', *args],
            cwd=tmp_path, text=True,
        ).strip()

    git('init', '-q', '--template=')
    git('add', '.')
    git('commit', '--no-gpg-sign', '-qm', 'base')
    for name in changes:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# changed', encoding='utf-8')
    git('add', '.')
    git('commit', '--no-gpg-sign', '-qm', 'change')

    base_ref = 'HEAD^'
    if expected == 'diverged':
        base_ref = git('commit-tree', '--no-gpg-sign', 'HEAD^{tree}', '-p', 'HEAD^', '-m', 'comparison')

    result = subprocess.run(
        [sys.executable, 'scripts/select_ut.py', base_ref], cwd=tmp_path,
        check=True, capture_output=True, text=True,
    )
    expected_paths = {
        'impacted': {baseline, impacted},
        'ordered': {baseline, peer, impacted},
        'mirrored': {baseline, mirrored},
        'baseline': {baseline},
        'full': {'tests/unit_tests'},
        'diverged': {'tests/unit_tests'},
    }
    assert set(result.stdout.splitlines()) == expected_paths[expected]
    assert ('UT full suite:' in result.stderr) == (expected in {'full', 'diverged'})
    if expected == 'diverged':
        assert 'UT_BASE_SHA is not an ancestor of HEAD' in result.stderr


@pytest.mark.parametrize(('changes', 'groups'), [
    (('examples/extensions_v2/session_tags/README.md',
      'examples/extensions_v2/session_tags/README_EN.md'), ('session-tags',)),
    (('examples/extensions_v2/session_tags/extension.py',
      'examples/extensions_v2/session_tags/manifest.json'), ('session-tags',)),
    (('jiuwenswarm/extensions_v2/assembly.py', 'jiuwenswarm/extensions_v2/bootstrap.py',
      'jiuwenswarm/extensions_v2/handler_ops/session_ops.py',
      'jiuwenswarm/extensions_v2/event_types/context_usage.py'), ('extensions-v2',)),
    (('jiuwenswarm/extensions_v2/session_tags/__init__.py',
      'jiuwenswarm/extensions_v2/session_tags/dispatch.py',
      'jiuwenswarm/extensions_v2/event_handlers/session_tags.py',
      'jiuwenswarm/extensions_v2/event_types/session_tags.py',
      'jiuwenswarm/extensions_v2/handler_ops/session_tags.py'), ('extensions-v2',)),
    (('jiuwenswarm/server/runtime/session/session_tags.py',), ('session-tags',)),
    (('jiuwenswarm/server/runtime/session/session_metadata.py',), ('session-metadata',)),
    (('scripts/ut_selection.json',), ('ut-selection',)),
    (('examples/extensions_v2/session_tags/extension.py',
      'jiuwenswarm/extensions_v2/session_tags/__init__.py',
      'jiuwenswarm/server/runtime/session/session_tags.py',
      'jiuwenswarm/server/runtime/session/session_metadata.py',
      'scripts/ut_selection.json'), ('session-tags', 'extensions-v2', 'session-metadata', 'ut-selection')),
    (('examples/extensions_v2/unmapped/extension.py',), ('full',)),
])
def test_session_tag_changes_select_required_regressions_without_full_suite(tmp_path, changes, groups):
    """Use the committed selection rules; retain the fallback for unknown examples."""
    repo_root = Path(__file__).resolve().parents[3]
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    for name in ('select_ut.py', 'ut_imports.py', 'ut_selection.json'):
        copyfile(repo_root / 'scripts' / name, scripts / name)
    rules = json.loads((scripts / 'ut_selection.json').read_text(encoding='utf-8'))
    expected_groups = {
        'extensions-v2': ['tests/unit_tests/extensions_v2'],
        'session-tags': [
            'tests/unit_tests/extensions_v2/test_session_tags.py',
            'tests/unit_tests/extensions_v2/test_session_tag_rename.py',
            'tests/unit_tests/extensions_v2/test_session_tag_review_regressions.py',
        ],
        'session-metadata': rules['features']['session-metadata']['tests'],
        'ut-selection': ['tests/unit_tests/scripts/test_ut_imports.py'],
        'full': ['tests/unit_tests'],
    }
    files = set(rules['baseline'])
    for paths in expected_groups.values():
        files.update(path for path in paths if path.endswith('.py'))
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def git(*args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=UT', '-c', 'user.email=ut@example.invalid', *args],
            cwd=tmp_path, text=True,
        ).strip()

    git('init', '-q', '--template=')
    git('add', '.')
    git('commit', '--no-gpg-sign', '-qm', 'base')
    for name in changes:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name == 'scripts/ut_selection.json':
            path.write_text(json.dumps(rules) + '\n', encoding='utf-8')
        else:
            path.write_text('# changed', encoding='utf-8')
    git('add', '.')
    git('commit', '--no-gpg-sign', '-qm', 'change')

    result = subprocess.run(
        [sys.executable, 'scripts/select_ut.py', 'HEAD^'], cwd=tmp_path,
        check=True, capture_output=True, text=True, timeout=30,
    )
    selected = set(result.stdout.splitlines())
    if groups == ('full',):
        assert selected == {'tests/unit_tests'}
        assert 'no safe mapping' in result.stderr
        return
    expected = set(rules['baseline'])
    for group in groups:
        expected.update(expected_groups[group])
    expected = {
        path for path in expected
        if not any(parent.as_posix() in expected for parent in Path(path).parents)
    }
    assert selected == expected
    assert 'UT full suite:' not in result.stderr
