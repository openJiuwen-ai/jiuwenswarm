"""Exercise the delivery scripts as standalone commands outside the skill."""

import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from .system_plugin_skill import SKILL_ROOT, TEMPLATE, load_script

UI_ARGS = ["--ui-slot", "conversation.input.above", "--ui-text", "插件已就绪"]
CLICK_ARGS = ["--ui-action", "conversation.input.above", "ui.click", "show"]
CHANGE_ARGS = ["--ui-action", "conversation.input.above", "ui.change", "toggle"]
PANEL_ARGS = ["--ui-slot", "conversation.panel.right", *CLICK_ARGS]


@pytest.fixture
def finalizer(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    for name in ("build_package", "run_tests"):
        monkeypatch.setitem(sys.modules, name, load_script(name))
    return load_script("finalize_package")


def _run(tmp_path: Path, script: str, *args: str | Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[3]) + os.pathsep + env.get("PYTHONPATH", "")
    env["JIUWENSWARM_DATA_DIR"] = str(tmp_path / "data")
    return subprocess.run(
        [sys.executable, "-B", str(SKILL_ROOT / "scripts" / script), *map(str, args)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def test_finalizer_checks_one_zip_and_custom_tests_in_one_run(tmp_path: Path) -> None:
    source = tmp_path / "我的插件"
    shutil.copytree(TEMPLATE, source)
    test = tmp_path / "test_business.py"
    test.write_text(
        """import hashlib
import os
from pathlib import Path
from zipfile import ZipFile

data_dir = Path(os.environ["JIUWENSWARM_DATA_DIR"])
assert data_dir != Path(__file__).parent / "data"


def test_delivery_candidate():
    source = Path(os.environ["JIUWEN_SYSTEM_PLUGIN_SOURCE"])
    skill = Path(os.environ["JIUWEN_SYSTEM_PLUGIN_SKILL_ROOT"])
    candidate = Path(os.environ["JIUWEN_SYSTEM_PLUGIN_ZIP"])
    assert (skill / "scripts/finalize_package.py").is_file()
    assert source.name == "我的插件"
    with ZipFile(candidate) as archive:
        assert archive.read("plugin/extension.py") == (source / "plugin/extension.py").read_bytes()
    with Path(__file__).with_suffix(".digest").open("x") as result:
        result.write(hashlib.sha256(candidate.read_bytes()).hexdigest())
""",
        encoding="utf-8",
    )
    output = tmp_path / "交付 package.zip"
    result = _run(tmp_path, "finalize_package.py", source, output, *UI_ARGS, test)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert Path(report["zip"]) == output
    assert set(report["validated"]) >= {"ui_ready", "plugin_tests"}
    assert [Path(path).name for path in report["tests"]] == ["test_ui_ready.py", "test_business.py"]
    assert hashlib.sha256(output.read_bytes()).hexdigest() == test.with_suffix(".digest").read_text()
    assert not list(tmp_path.glob(".extension-*.zip"))


def test_ui_ready_allows_other_agentserver_subscriptions(tmp_path: Path) -> None:
    source = tmp_path / "mixed"
    shutil.copytree(TEMPLATE, source)
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["extensions"].append({"id": "usage", "runtime": "backend", "module": "plugin/usage.py"})
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (source / "plugin/usage.py").write_text(
        """from openjiuwen.core.events import HandlerLevel


class UsageObserver:
    def register(self, registrar):
        registrar.register_event_handler("context.usage.updated", self.observe, {}, HandlerLevel.USER)

    async def observe(self, event, ops, next_handler):
        return await next_handler(event)


def create_extension():
    return UsageObserver()
""",
        encoding="utf-8",
    )
    output = tmp_path / "mixed.zip"
    result = _run(tmp_path, "finalize_package.py", source, output, *UI_ARGS)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ui_ready" in json.loads(result.stdout.strip().splitlines()[-1])["validated"]
    assert output.is_file()


@pytest.mark.parametrize(
    ("slot", "text"),
    [("conversation.input.above", "错误文案"), ("conversation.input.below", "插件已就绪")],
)
def test_ui_failure_preserves_previous_zip(tmp_path: Path, slot: str, text: str) -> None:
    output = tmp_path / "previous.zip"
    output.write_bytes(b"unchanged")
    result = _run(tmp_path, "finalize_package.py", TEMPLATE, output, "--force", "--ui-slot", slot, "--ui-text", text)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "test_ui_ready" in result.stdout
    assert "系统插件测试失败" in result.stderr
    assert output.read_bytes() == b"unchanged"
    assert not list(tmp_path.glob(".extension-*.zip"))


def _interactive_plugin(tmp_path: Path, mode: str) -> Path:
    """Build a two-slot plugin that returns an accepted receipt even if rendering fails."""
    source = tmp_path / "interactive"
    shutil.copytree(TEMPLATE, source)
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = manifest["ui"]["items"]
    items.append({**items[0], "id": "panel-view", "slot": "conversation.panel.right"})
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    module = '''from openjiuwen.core.events import HandlerLevel
from jiuwenswarm.extensions_v2.webui.models import RenderNode, RenderTarget, UiRenderInput

MODE = "iframe"


class Interactive:
    def register(self, registrar):
        for name in ("ui.ready", "ui.click", "ui.change"):
            registrar.register_event_handler(name, self.handle, {}, HandlerLevel.USER)

    async def handle(self, event, ops, next_handler):
        receipt = await next_handler(event)
        request = event.event_input
        target = request.target
        if request.event_type == "ui.ready" and target.slot_id == "conversation.input.above":
            label = RenderNode("Text", {"value": {"zh": "已就绪", "en": "Ready"}})
            view = RenderTarget(target.session_id, target.slot_id, target.package_id, "summary")
            await ops.ui.render(UiRenderInput(view, RenderNode("Box", children=(label,))))
            view = RenderTarget(target.session_id, target.slot_id, target.package_id, "actions")
            button = RenderNode(
                "Button", {"value": "Open", "openPanel": "detail"},
                events={"ui.click": {"id": "show", "args": {"page": 2}}},
            )
            switch = RenderNode(
                "Switch", {"checked": False},
                events={"ui.change": {"id": "toggle", "args": {"field": "enabled"}}},
            )
            root = RenderNode("Box", children=(label, button, switch))
            await ops.ui.render(UiRenderInput(view, root))
        elif request.event_type == "ui.change" and MODE != "missing":
            view = target
            data = request.payload["data"]
            field = request.payload["args"]["field"]
            root = RenderNode("Text", {"value": f"{field}={data['checked']}"})
        elif MODE == "mounted" and request.event_type == "ui.ready":
            other = RenderTarget(target.session_id, target.slot_id, target.package_id, "other")
            preview = RenderNode("Iframe", {"title": "Preview", "srcDoc": "<p>Preview</p>"})
            await ops.ui.render(UiRenderInput(other, preview))
            view = RenderTarget(target.session_id, target.slot_id, target.package_id, "detail")
            root = RenderNode("Panel", {"title": "View"}, children=(RenderNode("Text", {"value": "Data"}),))
        elif request.event_type == "ui.click" and MODE not in ("mounted", "missing"):
            key = "other" if MODE == "wrong-key" else "detail"
            view = RenderTarget(target.session_id, "conversation.panel.right", target.package_id, key)
            root = RenderNode("Iframe", {"title": "Report", "srcDoc": "<p>Report</p>"})
            if MODE == "nested":
                root = RenderNode("Panel", {"title": "View"}, children=(root,))
        else:
            return receipt
        await ops.ui.render(UiRenderInput(view, root))
        return receipt


def create_extension():
    return Interactive()
'''
    module = module.replace('MODE = "iframe"', f"MODE = {mode!r}")
    (source / "plugin/extension.py").write_text(module, encoding="utf-8")
    return source


@pytest.mark.parametrize(("mode", "component"), [("iframe", "Iframe"), ("mounted", "Panel")])
def test_ui_action_reaches_the_matching_view(tmp_path: Path, mode: str, component: str) -> None:
    source = _interactive_plugin(tmp_path, mode)
    output = tmp_path / "interactive.zip"
    result = _run(tmp_path, "finalize_package.py", source, output, *PANEL_ARGS, "--ui-root", component)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ui_action" in json.loads(result.stdout.splitlines()[-1])["validated"]
    assert output.is_file()


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("nested", "SCHEMA_ERROR Iframe is only allowed at the tree root"),
        ("missing", "No active render for conversation.panel.right"),
        ("wrong-key", "No active render for conversation.panel.right"),
    ],
)
def test_accepted_click_without_a_valid_panel_does_not_publish_zip(tmp_path: Path, mode: str, reason: str) -> None:
    source = _interactive_plugin(tmp_path, mode)
    output = tmp_path / "interactive.zip"
    result = _run(tmp_path, "finalize_package.py", source, output, *PANEL_ARGS, "--ui-root", "Iframe")
    assert result.returncode == 1, result.stdout + result.stderr
    assert reason in result.stdout
    assert not output.exists()


def test_change_uses_control_args_and_input_to_update_the_same_slot(tmp_path: Path) -> None:
    source = _interactive_plugin(tmp_path, "change")
    output = tmp_path / "change.zip"
    result = _run(
        tmp_path, "finalize_package.py", source, output, *UI_ARGS[:2],
        "--ui-text", "enabled=True", *CHANGE_ARGS, "--ui-data", '{"checked":true}',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ui_action" in json.loads(result.stdout.splitlines()[-1])["validated"]
    assert output.is_file()


def test_change_cannot_reuse_a_matching_render_from_before_the_action(tmp_path: Path) -> None:
    source = _interactive_plugin(tmp_path, "missing")
    output = tmp_path / "unchanged.zip"
    result = _run(
        tmp_path, "finalize_package.py", source, output, *UI_ARGS[:2],
        "--ui-root", "Box", *CHANGE_ARGS, "--ui-data", '{"checked":true}',
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "No active render for conversation.input.above" in result.stdout
    assert not output.exists()


@pytest.mark.parametrize("expected", ["Text", "Panel"])
def test_ui_root_checks_the_actual_component(tmp_path: Path, expected: str) -> None:
    output = tmp_path / "ready.zip"
    result = _run(tmp_path, "finalize_package.py", TEMPLATE, output, *UI_ARGS[:2], "--ui-root", expected)
    assert result.returncode == (0 if expected == "Text" else 1), result.stdout + result.stderr
    assert output.is_file() == (expected == "Text")


def test_ui_root_rejects_ambiguous_instances_in_the_same_slot(tmp_path: Path) -> None:
    source = _interactive_plugin(tmp_path, "iframe")
    output = tmp_path / "interactive.zip"
    result = _run(tmp_path, "finalize_package.py", source, output, *UI_ARGS[:2], "--ui-root", "Box")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Ambiguous render for conversation.input.above" in result.stdout
    assert "actions" in result.stdout and "summary" in result.stdout
    assert not output.exists()


@pytest.mark.parametrize(
    "extra",
    [
        [], UI_ARGS[:2], ["--ui-text", "a"], [*UI_ARGS[:-1], "  "],
        ["--ui-root", "Box"], [*UI_ARGS, "--ui-root", "Text"], CLICK_ARGS,
        [*UI_ARGS, *CLICK_ARGS[:-1], " "], [*UI_ARGS, "--ui-data", "{}"],
        [*UI_ARGS, *CHANGE_ARGS, "--ui-data", "null"], [*UI_ARGS, *CHANGE_ARGS, "--ui-data", "{"],
    ],
)
def test_no_implicit_check_or_half_specified_ui(
    tmp_path: Path,
    finalizer: ModuleType,
    extra: list[str],
) -> None:
    output = tmp_path / "output.zip"
    with pytest.raises(SystemExit) as error:
        finalizer.main([str(TEMPLATE), str(output), *extra])
    assert error.value.code == 2
    assert not output.exists()
    assert not list(tmp_path.glob(".extension-*.zip"))


@pytest.mark.parametrize("destination", ["not-a-zip.txt", "source/nested.zip"])
def test_bad_delivery_path_is_rejected_before_validation(
    tmp_path: Path,
    finalizer: ModuleType,
    destination: str,
) -> None:
    source = tmp_path / "source"
    shutil.copytree(TEMPLATE, source)
    output = tmp_path / destination
    with pytest.raises(SystemExit) as error:
        finalizer.main([str(source), str(output), *UI_ARGS])
    assert error.value.code == 2
    assert not output.exists()
    assert not list(tmp_path.rglob(".extension-*.zip"))


def test_custom_checks_alone_can_validate_and_replace_a_zip(tmp_path: Path) -> None:
    test = tmp_path / "test_payload.py"
    test.write_text(
        "import os\nfrom zipfile import ZipFile\n\n"
        "def test_entry():\n"
        "    with ZipFile(os.environ['JIUWEN_SYSTEM_PLUGIN_ZIP']) as candidate:\n"
        "        assert 'plugin/extension.py' in candidate.namelist()\n",
        encoding="utf-8",
    )
    output = tmp_path / "existing.zip"
    output.write_bytes(b"previous")
    result = _run(tmp_path, "finalize_package.py", TEMPLATE, output, test, "--force")
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["tests"] == [str(test)]
    assert "plugin_tests" in report["validated"] and "ui_ready" not in report["validated"]
    assert output.read_bytes().startswith(b"PK")


def test_empty_selection_cannot_hide_behind_a_passing_check(tmp_path: Path) -> None:
    passing = tmp_path / "test_passing.py"
    passing.write_text("def test_ok(): pass\n", encoding="utf-8")
    empty = tmp_path / "test_empty.py"
    empty.touch()
    output = tmp_path / "undelivered.zip"
    result = _run(tmp_path, "finalize_package.py", TEMPLATE, output, passing, empty)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "必验项跳过或没有运行" in result.stderr and empty.name in result.stderr
    assert not output.exists()


@pytest.mark.parametrize(
    ("action", "reason"),
    [
        ("pytest.skip('no service')", "必验项跳过"),
        ("Path(os.environ['JIUWEN_SYSTEM_PLUGIN_ZIP']).write_bytes(b'changed')", "ZIP 发生变化"),
    ],
)
def test_partial_or_changed_archive_is_never_published(tmp_path: Path, action: str, reason: str) -> None:
    test = tmp_path / "test_selected.py"
    test.write_text(
        "import os\nfrom pathlib import Path\nimport pytest\n\n"
        "def test_passing():\n    assert Path(os.environ['JIUWEN_SYSTEM_PLUGIN_ZIP']).is_file()\n\n"
        f"def test_required():\n    {action}\n",
        encoding="utf-8",
    )
    output = tmp_path / "output.zip"
    result = _run(tmp_path, "finalize_package.py", TEMPLATE, output, test)
    assert result.returncode != 0
    assert reason in result.stderr
    assert not output.exists()
    assert not list(tmp_path.glob(".extension-*.zip"))


def test_runner_closes_only_workspace_logs_on_error(tmp_path: Path) -> None:
    runner = load_script("run_tests")
    logger = logging.getLogger("plugin-check-test")
    outside = logging.FileHandler(tmp_path / "outside.log")
    logger.addHandler(outside)
    try:
        with pytest.raises(RuntimeError, match="test failure"), runner._test_workspace() as directory:
            workspace = Path(directory)
            inside = logging.FileHandler(workspace / "inside.log")
            logger.addHandler(inside)
            raise RuntimeError("test failure")
        assert not workspace.exists()
        assert inside not in logger.handlers and inside.stream is None
        assert outside in logger.handlers and not outside.stream.closed
    finally:
        logger.removeHandler(outside)
        outside.close()


def test_run_tests_executes_only_supplied_paths(tmp_path: Path) -> None:
    (tmp_path / "test_unrelated.py").write_text("raise RuntimeError('unrelated')\n", encoding="utf-8")
    target = tmp_path / "test_selected.py"
    target.write_text(
        "import os\nfrom pathlib import Path\n\n"
        "async def test_selected():\n    assert Path(os.environ['JIUWENSWARM_DATA_DIR']).is_dir()\n",
        encoding="utf-8",
    )
    result = _run(tmp_path, "run_tests.py", target)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
