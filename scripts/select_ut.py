"""Select PR unit tests."""

import json
import logging
from pathlib import Path
import shutil
import subprocess
import sys

from ut_resources import dependency_metadata_only, same_image_format, same_model_presets
from ut_imports import (
    SOURCE_ROOT, UNIT_ROOT, import_test_hits, include_worker_peers, is_unit_test,
    mirrored_tests, normalize_ut_paths, worker_groups,
)


RULES = Path(__file__).with_name('ut_selection.json')
DOC_PREFIXES = ('docs/', '.agents/agent-docs/')
DOCUMENT_TEST_ROOT = '.agents/skills/jw-design/tests'
TEMPLATE_PREFIXES = ('.gitcode/ISSUE_TEMPLATE.zh/', '.gitcode/ISSUE_TEMPLATE.en/')
LOGGER = logging.getLogger(__name__)


def git_bytes(*args: str) -> bytes:
    executable = shutil.which('git')
    if not executable:
        raise FileNotFoundError('git not found')
    command = [str(Path(executable).absolute()), *args]
    return subprocess.check_output(command, stderr=subprocess.PIPE)


def git(*args: str) -> str:
    return git_bytes(*args).decode()


def blob_pair(base: str, head: str, path: str) -> tuple[bytes, bytes]:
    return git_bytes('cat-file', 'blob', f'{base}:{path}'), git_bytes('cat-file', 'blob', f'{head}:{path}')


def changed_files(base: str, head: str) -> dict[str, bool]:
    """Only in-place edits to ordinary files qualify for narrow exceptions."""
    raw = git('diff', '--raw', '-z', '--no-renames', base, head, '--')
    fields = raw.split(chr(0))[:-1]
    changes = {}
    if len(fields) % 2:
        raise ValueError('incomplete Git change record')
    for record, path in zip(fields[::2], fields[1::2]):
        old_mode, new_mode, _, _, status = record.split()
        changes[path] = status == 'M' and old_mode == ':100644' and new_mode == '100644'
    return changes


def fallback(reason: str) -> list[str]:
    LOGGER.warning('UT full suite: %s', reason)
    return [UNIT_ROOT]


def matches(path: str, rules: list[str]) -> bool:
    return any(path == rule or (rule.endswith('/') and path.startswith(rule)) for rule in rules)


def is_metadata(path: str) -> bool:
    if path.endswith('.md'):
        return path.startswith(DOC_PREFIXES) or path in {'README.md', 'README_CN.md'}
    return path.startswith(TEMPLATE_PREFIXES) and path.endswith(('.yml', '.yaml'))


def matches_metadata(path: str, metadata: dict) -> bool:
    if path in metadata.get('files', []):
        return True
    suffixes_by_prefix = metadata.get('suffixes_by_prefix', {})
    return any(
        path.startswith(prefix) and path.endswith(tuple(suffixes))
        for prefix, suffixes in suffixes_by_prefix.items()
    )


def select(base_ref: str) -> list[str]:
    if not base_ref:
        return fallback('UT_BASE_SHA is missing')
    base = git('rev-parse', '--verify', '--end-of-options', f'{base_ref}^{{commit}}').strip()
    head = git('rev-parse', 'HEAD').strip()
    try:
        git('merge-base', '--is-ancestor', base, head)
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 1:
            return fallback('UT_BASE_SHA is not an ancestor of HEAD')
        raise
    changes = changed_files(base, head)
    changed = list(changes)
    if not changed:
        return fallback('no committed diff against the supplied base')

    rules = json.loads(RULES.read_text(encoding='utf-8'))
    features = rules['features']
    document_sources = features.get('documentation-tools', {}).get('sources', [])

    def full(reason: str) -> list[str]:
        paths = fallback(reason)
        if any(
            matches(path, document_sources)
            or path.startswith(('.agents/skills/jw-design/scripts/', f'{DOCUMENT_TEST_ROOT}/'))
            for path in changed
        ):
            # Full UT does not discover the hidden document regressions on its own.
            paths.append(DOCUMENT_TEST_ROOT)
        return paths

    baseline = set(rules['baseline'])
    if not baseline or not all(map(is_unit_test, baseline)):
        return full('baseline test list is empty or invalid')

    metadata = rules.get('metadata', {})
    direct = set()
    affected = set()
    groups = set()
    needs_import_evidence = set()
    for path in changed:
        candidate = Path(path)
        if matches(path, rules['full_run']) or candidate.name == 'conftest.py':
            return full(f'shared file changed: {path!r}')
        if is_metadata(path) or matches_metadata(path, metadata):
            continue

        if path in metadata.get('images', []):
            if not changes[path] or not same_image_format(path, *blob_pair(base, head, path)):
                return full(f'image path, mode or format changed: {path!r}')
            continue

        if path in ('pyproject.toml', 'uv.lock'):
            if not changes[path] or not dependency_metadata_only(path, *blob_pair(base, head, path)):
                return full(f'dependency configuration changed: {path!r}')

        if path == 'jiuwenswarm/resources/realtime_models.json':
            if not changes[path] or not same_model_presets(*blob_pair(base, head, path)):
                return full('realtime model presets changed')
            continue

        if path.startswith('tests/'):
            fixtures = [name for name, feature in features.items() if path in feature['sources']]
            if fixtures and changes[path]:
                groups.update(fixtures)
                continue
            if not is_unit_test(path):
                return full(f'test infrastructure, non-UT, or removed test changed: {path!r}')
            direct.add(path)
            for name, feature in features.items():
                if matches(path, feature['tests']):
                    groups.add(name)
            continue

        hit_groups = [
            name for name, feature in features.items()
            if matches(path, feature['sources'])
        ]
        mirrors = mirrored_tests(path)
        if not hit_groups:
            if not path.startswith(SOURCE_ROOT) or candidate.suffix != '.py' or not candidate.is_file():
                return full(f'no safe mapping for {path!r}')
            if candidate.name == '__init__.py':
                return full(f'unmapped package initializer: {path!r}')
            if not mirrors:
                needs_import_evidence.add(path)
        groups.update(hit_groups)
        direct.update(mirrors)

    for name in groups:
        if not features[name]['tests']:
            return full(f'feature {name!r} has no regression tests')
        affected.update(path.rstrip('/') for path in features[name]['tests'])

    if any(path.startswith(SOURCE_ROOT) and path.endswith('.py') for path in changed):
        tracked = git('ls-files', '-z', '--', 'jiuwenswarm', 'tests').split(chr(0))
        hits = import_test_hits(changed, tracked)
        for source in sorted(needs_import_evidence):
            if not any(hits[source]):
                return full(f'no related UT found for {source!r}')
        import_direct = {test for first, _ in hits.values() for test in first}
        import_chained = {test for _, second in hits.values() for test in second} - import_direct
        LOGGER.info('UT import hits: direct=%d, chained=%d', len(import_direct), len(import_chained))
        direct.update(import_direct | import_chained)
    selected = baseline | direct | affected
    include_worker_peers(selected, worker_groups(rules))
    try:
        paths = normalize_ut_paths(selected, extra_test_roots=(DOCUMENT_TEST_ROOT,))
    except ValueError as exc:
        return full(str(exc))
    LOGGER.info('UT %.12s..%.12s: %d changes, %d test paths', base, head, len(changed), len(paths))
    LOGGER.info('UT feature groups: %s', ', '.join(sorted(groups)) or 'none')
    return paths


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    # The shell reads one test path per line from stdout.
    path_output = logging.getLogger('ut.paths')
    path_output.setLevel(logging.INFO)
    path_output.propagate = False
    path_output.addHandler(logging.StreamHandler(sys.stdout))
    try:
        paths = select(sys.argv[1] if len(sys.argv) > 1 else '')
    except SyntaxError as exc:
        paths = fallback(f'Python parse failed: {exc.filename!r}')
    except (
        OSError, ValueError, TypeError, KeyError, ImportError, RecursionError, subprocess.CalledProcessError
    ) as exc:
        paths = fallback(f'{type(exc).__name__}: {exc}')
    path_output.info('%s', '\n'.join(paths))
