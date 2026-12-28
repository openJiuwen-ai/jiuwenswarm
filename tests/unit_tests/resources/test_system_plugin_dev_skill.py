"""Check the built-in plugin skill as a self-contained, navigable resource."""

import json
import re
from pathlib import Path

import yaml

from .system_plugin_skill import SKILL_ROOT, TEMPLATE

TASKS = {"create.md", "edit.md", "dsh-convert.md"}


def _read(relative: str) -> str:
    return (SKILL_ROOT / relative).read_text(encoding="utf-8")


def test_one_skill_routes_each_task_to_the_same_guides() -> None:
    entry = _read("SKILL.md")
    assert {path.name for path in (SKILL_ROOT / "tasks").glob("*.md")} == TASKS
    assert all(f"(tasks/{task})" in entry for task in TASKS)
    for guide in (SKILL_ROOT / "guides").glob("*.md"):
        assert f"(guides/{guide.name})" in entry
    assert not (SKILL_ROOT.parent / "deepseek-harness-plugin-converter/SKILL.md").exists()
    # A checkout can retain ignored bytecode from the old example.
    for legacy in ("references", "assets/package_example"):
        assert not any(
            path.is_file() and "__pycache__" not in path.parts
            for path in (SKILL_ROOT / legacy).rglob("*")
        )
    assert list((SKILL_ROOT / "templates").rglob("manifest.json")) == [TEMPLATE / "manifest.json"]
    display = yaml.safe_load(_read("skill_display.md").split("---")[1])
    for language in ("zh", "en"):
        assert display[f"display_name_{language}"]
        assert "DeepSeek Harness" in display[f"description_{language}"]


def test_every_instruction_link_resolves_inside_one_skill() -> None:
    for page in SKILL_ROOT.rglob("*.md"):
        for link in re.findall(r"\]\(([^)]+)\)", page.read_text(encoding="utf-8")):
            if link.startswith("https://"):
                continue
            relative, _, anchor = link.partition("#")
            target = (page.parent / relative).resolve() if relative else page
            assert target.is_relative_to(SKILL_ROOT) and target.is_file(), (page, link)
            if anchor:
                headings = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.MULTILINE)
                assert anchor in headings, (page, link)


def test_conversion_guide_places_the_checklist_before_host_references() -> None:
    convert = _read("tasks/dsh-convert.md")
    checklist = convert.index("CAPABILITY_CHOICES.md")
    for source in ("AGENTS.md", "README.md"):
        assert convert.index(source) < checklist
    for guide in ("source-reading.md", "frontend-development.md"):
        assert checklist < convert.index(f"../guides/{guide}")


def test_task_specific_inputs_and_shared_delivery_contracts() -> None:
    edit = _read("tasks/edit.md")
    assert edit.index("CAPABILITY_CHOICES.md") < edit.index("requires.host")
    assert "specifier_matches" in edit and "verification.md#只检查包结构" in edit
    entry = _read("SKILL.md")
    assert all(option in entry for option in ("立即安装", "不安装，只交付 ZIP", "满意", "不满意"))
    installation = _read("guides/installation.md")
    verification = _read("guides/verification.md")
    for guide in (installation, verification):
        assert "../SKILL.md#安装与效果确认" in guide
    assert "jiuwenswarm extension query --json" in installation
    delivery = installation.split("## 交付给用户")[1]
    installed, pending = delivery.split("**尚未安装**")
    assert "jiuwenswarm extension" not in delivery
    assert "/extension install" not in installed and "/extension install" in pending
    for action in ("query", "reload", "uninstall"):
        assert f"/extension {action} <插件 ID>" in installed
    assert "/extension query <成员 ID>" in installed
    assert "/extension query <根 ID>" not in installation
    for action in ("reload", "uninstall"):
        assert f"/extension {action} <根 ID>" in installed
    assert "extensions.v2.show" in installation and "package.overallStatus" in installation
    for option in ("--ui-slot", "--ui-root", "--ui-text", "--ui-action", "--ui-data"):
        assert option in verification
    sources = _read("guides/source-reading.md")
    for key in ("get_runtime_version()", "app_version", "Wheel", "JIUWENSWARM_EXECUTABLE", "HarmonyOS"):
        assert key in sources
    for repo in ("jiuwenswarm", "agent-core", "agent-gateway"):
        assert f"https://gitcode.com/openJiuwen/{repo}/tree/develop" in sources


def _fields(value: object, prefix: str = "") -> set[str]:
    if isinstance(value, dict) and set(value) != {"zh", "en"}:
        return {
            field
            for key, nested in value.items()
            for field in _fields(nested, f"{prefix}.{key}" if prefix else key)
        }
    if isinstance(value, list):
        return {field for nested in value for field in _fields(nested, f"{prefix}[]")}
    return {prefix}


def test_manifest_fields_and_zip_layout_match_the_guide() -> None:
    manifest = json.loads((TEMPLATE / "manifest.json").read_text(encoding="utf-8"))
    guide = _read("guides/package-development.md")
    for field in _fields(manifest):
        assert f"`{field}`" in guide, field
    display = manifest["display"]
    for text in (display["name"], display["description"], display["events"][0]["description"]):
        assert text["zh"] and text["en"]
    assert (TEMPLATE / Path(manifest["extensions"][0]["module"])).is_file()
    assert manifest["display"]["events"][0]["name"] == "ui.ready"
    assert "无需运行或安装模板" in _read("templates/system-plugin/README.md")
    for key in ("webui", "frontend.entry", "is_bundle", "members[].path", "requires.host"):
        assert key in guide
