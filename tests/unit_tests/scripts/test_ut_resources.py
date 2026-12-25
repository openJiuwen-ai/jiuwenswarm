"""Exercise selection through the same CLI used by CodeArts."""

import json
from pathlib import Path
from shutil import copyfile, which
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[3]
RULES = json.loads((ROOT / 'scripts/ut_selection.json').read_text(encoding='utf-8'))
BASELINE = set(RULES['baseline'])
DOCUMENT_TESTS = set(RULES['features']['documentation-tools']['tests'])
DOCUMENT_TEST_ROOT = '.agents/skills/jw-design/tests'
DOCUMENT_MODULE_MAP = '.agents/agent-docs/architecture/DOCUMENT_MODULE_MAP.yaml'
SELECTOR_TESTS = set(RULES['features']['ut-selection']['tests'])
FULL = {'tests/unit_tests'}
ICON = 'jiuwenswarm/channels/web/frontend/public/favicon.png'
SVG = 'jiuwenswarm/channels/web/frontend/public/slack.svg'
MODELS = 'jiuwenswarm/resources/realtime_models.json'
FIXTURE = 'tests/unit_tests/agentserver/fixtures/diagnostic_worker.py'


@pytest.fixture
def select_changes(tmp_path):
    executable = which('git')
    assert executable
    git_path = str(Path(executable).absolute())

    def git(*args):
        subprocess.run(
            [git_path, '-c', 'user.name=UT', '-c', 'user.email=ut@example.invalid', *args],
            cwd=tmp_path, check=True, capture_output=True,
        )

    def commit():
        git('add', '-A')
        git('commit', '--no-gpg-sign', '-qm', 'fixture')

    def select(files):
        for name, content in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if content is None:
                path.unlink()
            else:
                path.write_bytes(content)
        commit()
        result = subprocess.run(
            [sys.executable, 'scripts/select_ut.py', 'HEAD^'], cwd=tmp_path,
            capture_output=True, text=True, check=True,
        )
        paths = set(result.stdout.splitlines())
        assert ('UT full suite:' in result.stderr) == FULL.issubset(paths)
        return paths

    git('init', '-q', '--template=')
    copyfile(ROOT / '.gitignore', tmp_path / '.gitignore')
    for name in (
        'scripts/select_ut.py', 'scripts/ut_resources.py', 'scripts/ut_imports.py',
        'scripts/ut_selection.json', 'scripts/build_config.py', 'jiuwenswarm/common/_build_config.py',
        'packages/jiuwenswarm-tui/pyproject.toml', 'pyproject.toml', ICON, MODELS, FIXTURE,
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(ROOT / name, target)
    for name in BASELINE.union(
        RULES['features']['dependency-metadata']['tests'],
        RULES['features']['diagnostic-worker-fixture']['tests'],
        RULES['features']['translation-catalog']['tests'],
        DOCUMENT_TESTS,
        SELECTOR_TESTS,
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / SVG).write_bytes(b'<svg><path fill="#FFFFFF"/></svg>')
    (tmp_path / 'uv.lock').write_bytes(b'version = 1\n')
    commit()
    return select


def test_image_does_not_hide_catalog_changes(select_changes):
    assert select_changes({
        ICON: (ROOT / 'jiuwenswarm/channels/browser/frontend/icons/icon-32.png').read_bytes(),
        'jiuwenswarm/common/i18n/catalog/zh.yaml': b'key: value',
    }) == BASELINE | {'tests/unit_tests/common/test_i18n_translate.py'}


def test_fixture_selects_both_worker_consumers(select_changes):
    assert select_changes({FIXTURE: b'# updated'}) == BASELINE | {
        'tests/unit_tests/agentserver/test_ipc_backpressure.py',
        'tests/unit_tests/agentserver/test_inflight_stream_recovery.py',
    }


def test_description_and_lock_format_select_build_checks(select_changes):
    project = (ROOT / 'pyproject.toml').read_bytes()
    updated = project.replace(b'description = "', b'description = "New ', 1)
    assert select_changes({'pyproject.toml': updated, 'uv.lock': b'version=1\n'}) == (
        BASELINE | set(RULES['features']['dependency-metadata']['tests'])
    )


def test_model_whitespace_uses_baseline(select_changes):
    assert select_changes({MODELS: b'\n' + (ROOT / MODELS).read_bytes()}) == BASELINE


def test_image_alone_uses_baseline(select_changes):
    image = ROOT / 'jiuwenswarm/channels/browser/frontend/icons/icon-32.png'
    assert select_changes({ICON: image.read_bytes()}) == BASELINE


@pytest.mark.parametrize('path', [
    '.agents/skills/jw-coding-flow/SKILL.md',
    '.agents/skills/jw-design/references/document-metadata.md',
    '.agents/skills/jw-dev/assets/templates/feature.md',
    'jiuwenswarm/AGENTS.md',
    'jiuwenswarm/extensions_v2/AGENTS.md',
])
def test_workflow_document_changes_use_baseline(select_changes, path):
    assert select_changes({path: b'# Instructions'}) == BASELINE
    assert select_changes({path: None}) == BASELINE


@pytest.mark.parametrize('path', [
    '.agents/skills/jw-design/scripts/sync_documents.py',
    '.agents/skills/jw-design/scripts/module_indexes.py',
    '.agents/skills/jw-design/tests/test_document_sync.py',
    '.agents/skills/jw-design/tests/test_feature_paths.py',
])
def test_document_tool_changes_select_real_regressions(select_changes, path):
    assert select_changes({path: b'# Updated tool or regression'}) == BASELINE | DOCUMENT_TESTS
    expected = FULL | {DOCUMENT_TEST_ROOT} if path in DOCUMENT_TESTS else BASELINE | DOCUMENT_TESTS
    assert select_changes({path: None}) == expected


@pytest.mark.parametrize('path', ['scripts/select_ut.py', 'scripts/ut_imports.py', 'scripts/ut_resources.py'])
def test_selector_changes_select_all_selector_regressions(select_changes, path):
    # Keep the temporary CLI runnable while changing its source bytes.
    assert select_changes({path: (ROOT / path).read_bytes() + b'\n# Updated selector\n'}) == (
        BASELINE | SELECTOR_TESTS
    )


def test_document_module_map_selects_document_regressions(select_changes):
    assert select_changes({DOCUMENT_MODULE_MAP: b'documents: {}'}) == BASELINE | DOCUMENT_TESTS
    assert select_changes({
        DOCUMENT_MODULE_MAP: b'documents: {}\n',
        '.agents/agent-docs/feature-impl/F_20261222_1000_example.md': b'# Example',
        '.agents/agent-docs/feature-impl/assets/document-assets-20261105/migration-map.json': b'{}',
    }) == BASELINE | DOCUMENT_TESTS


def test_document_module_map_keeps_business_regressions(select_changes):
    assert select_changes({
        DOCUMENT_MODULE_MAP: b'documents: {}',
        'jiuwenswarm/common/i18n/catalog/zh.yaml': b'key: value',
    }) == BASELINE | DOCUMENT_TESTS | {'tests/unit_tests/common/test_i18n_translate.py'}


def test_document_and_selector_changes_combine_regressions(select_changes):
    assert select_changes({
        '.agents/skills/jw-dev/SKILL.md': b'# Instructions',
        '.agents/skills/jw-design/scripts/sync_documents.py': b'# Updated tool',
        '.agents/skills/jw-design/tests/test_feature_paths.py': b'# Updated regression',
        'jiuwenswarm/AGENTS.md': b'# Instructions',
        'scripts/ut_selection.json': (ROOT / 'scripts/ut_selection.json').read_bytes() + b'\n',
        'tests/unit_tests/scripts/test_ut_resources.py': b'# Updated selector regression',
    }) == BASELINE | DOCUMENT_TESTS | SELECTOR_TESTS


def test_document_source_prefix_keeps_regressions_on_full_fallback(select_changes):
    rules = json.loads((ROOT / 'scripts/ut_selection.json').read_text(encoding='utf-8'))
    rules['features']['documentation-tools']['sources'].append('scripts/doc-tools/')
    assert select_changes({'scripts/ut_selection.json': json.dumps(rules).encode()}) == BASELINE | SELECTOR_TESTS

    tool = 'scripts/doc-tools/render.py'
    assert select_changes({tool: b'# New tool'}) == BASELINE | DOCUMENT_TESTS
    assert select_changes({'.unknown.yaml': b'{}', tool: b'# Updated tool'}) == FULL | {DOCUMENT_TEST_ROOT}


def test_missing_document_regression_runs_full_suite(select_changes):
    assert select_changes({
        '.agents/skills/jw-design/scripts/sync_documents.py': b'# Updated tool',
        '.agents/skills/jw-design/tests/test_document_sync.py': None,
    }) == FULL | {DOCUMENT_TEST_ROOT}


@pytest.mark.parametrize('changes', [
    {DOCUMENT_MODULE_MAP: b'documents: {}', 'jiuwenswarm/common/config.py': b'# Shared source'},
    {DOCUMENT_MODULE_MAP: b'documents: {}', '.agents/agent-docs/architecture/AAA.yaml': b'unknown: true'},
    {DOCUMENT_MODULE_MAP: b'documents: {}', '.agents/skills/jw-design/tests/test_module_indexes.py': None},
    {'.agents/skills/jw-design/scripts/new_tool.py': b'# Unregistered tool'},
    {'.agents/skills/jw-design/tests/test_unknown.py': b'# Unregistered regression'},
    {'.agents/skills/jw-design/tests/conftest.py': b'# Shared fixture'},
    {'.agents/skills/jw-design/scripts/sync_documents.py': b'# Updated tool',
     'jiuwenswarm/common/config.py': b'# Shared business source'},
    {'.agents/skills/jw-design/scripts/sync_documents.py': b'# Updated tool',
     'scripts/unknown.py': b'# Unknown source'},
])
def test_full_fallback_keeps_document_regressions(select_changes, changes):
    assert select_changes(changes) == FULL | {DOCUMENT_TEST_ROOT}


@pytest.mark.parametrize('legacy,current', [
    ('.agents/agent-docs/implementation-records/assets/document-assets-20261105/migration-map.json',
     '.agents/agent-docs/feature-impl/assets/document-assets-20261105/migration-map.json'),
    ('jiuwenswarm/agents/harness/minimal/docs/features/F_01_minimal-mode.md',
     '.agents/agent-docs/feature-impl/F_minimal_minimal-mode.md'),
    ('jiuwenswarm/agents/harness/minimal/docs/features/INDEX.md',
     '.agents/agent-docs/feature-impl/INDEX.md'),
    ('jiuwenswarm/channels/web/frontend/src/components/teamArea/docs/features/F_01_member-conversation-mode.md',
     '.agents/agent-docs/feature-impl/F_team-area_member-conversation-mode.md'),
])
def test_feature_migration_map_move_uses_baseline(select_changes, legacy, current):
    assert select_changes({legacy: b'{}'}) == BASELINE
    assert select_changes({legacy: None}) == BASELINE
    assert select_changes({current: b'{}'}) == BASELINE
    assert select_changes({current: None, legacy: b'{}'}) == BASELINE
    assert select_changes({legacy: None, current: b'{}'}) == BASELINE


def test_generated_bytecode_is_ignored_between_selector_calls(select_changes, tmp_path, monkeypatch):
    monkeypatch.delenv('PYTHONDONTWRITEBYTECODE', raising=False)
    monkeypatch.delenv('PYTHONPYCACHEPREFIX', raising=False)
    legacy = '.agents/agent-docs/implementation-records/assets/document-assets-20261105/migration-map.json'
    assert select_changes({legacy: b'{}'}) == BASELINE
    bytecode = list((tmp_path / 'scripts/__pycache__').glob('*.pyc'))
    assert bytecode, 'The real selector subprocess must exercise normal bytecode generation'
    assert select_changes({legacy: None}) == BASELINE
    executable = which('git')
    assert executable
    tracked = subprocess.check_output(
        [str(Path(executable).absolute()), 'ls-files', '-z'], cwd=tmp_path,
    ).decode().split('\0')
    assert '.gitignore' in tracked
    assert not any('__pycache__' in name or name.endswith('.pyc') for name in tracked)


def test_image_with_shared_change_runs_full(select_changes):
    image = ROOT / 'jiuwenswarm/channels/browser/frontend/icons/icon-32.png'
    assert select_changes({ICON: image.read_bytes(), 'jiuwenswarm/common/config.py': b'# shared'}) == FULL


def test_changed_svg_color_uses_baseline(select_changes):
    updated = b'<svg><path fill="#aabbcc"/></svg>'
    assert select_changes({SVG: updated}) == BASELINE


def test_missing_build_marker_runs_full(select_changes):
    original = (ROOT / 'pyproject.toml').read_bytes()
    assert select_changes({'pyproject.toml': original.replace(b'# build-config: tui-source', b'')}) == FULL


@pytest.mark.parametrize('changes', [
    {ICON: None},
    {ICON: b'broken'},
    {SVG: b'<svg><script/></svg>'},
    {SVG: b'<svg'},
    {FIXTURE: None},
    {FIXTURE: b'# updated', 'tests/unit_tests/conftest.py': b'# shared'},
    {'tests/fixtures/unknown.json': b'{}'},
    {'.agents/skills/jw-design/config.json': b'{}'},
    {'.agents/unknown.md': b'# Unknown path'},
    {'.agents/agent-docs/architecture/OTHER.yaml': b'unknown: true'},
    {'.agents/skills/jw-dev/SKILL.md': b'# Instructions',
     'jiuwenswarm/common/config.py': b'# Shared business source'},
    {'.agents/agent-docs/feature-impl/assets/unregistered/migration-map.json': b'{}'},
    {'.agents/agent-docs/feature-impl/assets/document-assets-20261105/other.json': b'{}'},
    {'jiuwenswarm/agents/harness/minimal/docs/features/F_unknown.md': b'# Other'},
    {'.agents/agent-docs/feature-impl/assets/document-assets-20261105/migration-map.json': b'{}',
     'jiuwenswarm/common/config.py': b'# shared'},
    {'uv.lock': b'version = true'},
    {'uv.lock': b'['},
    {MODELS: b'{"provider": 1, "provider": 2}'},
    {MODELS: b'{"provider": 1}'},
])
def test_unsafe_changes_run_full_suite(select_changes, changes):
    assert select_changes(changes) == FULL
