"""Regression coverage for manifest decoding in the bundled skill creator."""

import json
import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile


SKILL_CREATOR = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin"
    / "references/capabilities/skill-creator-normal"
)
MANIFEST = "---\nname: greeting\ndescription: 中文示例。\n---\n你好！\n"


def _write_skill(tmp_path: Path, encoding: str = "utf-8") -> Path:
    skill = tmp_path / "greeting"
    skill.mkdir()
    (skill / "SKILL.md").write_bytes(MANIFEST.encode(encoding))
    return skill


def _run_creator(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-X", "utf8=0", *args],
        cwd=SKILL_CREATOR,
        env={**os.environ, "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0"},
        capture_output=True,
        check=False,
    )


def test_packages_utf8_manifest_with_utf8_mode_disabled(tmp_path: Path) -> None:
    """A UTF-8 skill must remain readable when the platform uses a legacy locale."""
    skill = _write_skill(tmp_path)
    result = _run_creator("-m", "scripts.package_skill", str(skill), str(tmp_path))
    assert result.returncode == 0, result.stderr
    with ZipFile(tmp_path / "greeting.skill") as archive:
        assert archive.read("greeting/SKILL.md") == MANIFEST.encode("utf-8")


def test_rejects_non_utf8_manifest_before_packaging(tmp_path: Path) -> None:
    skill = _write_skill(tmp_path, "gbk")
    for command in (
        ("scripts.quick_validate", str(skill)),
        ("scripts.package_skill", str(skill), str(tmp_path)),
    ):
        result = _run_creator("-m", *command)
        assert result.returncode == 1, result.stderr
        assert b"SKILL.md must be saved as UTF-8" in result.stderr, result.stderr
        assert b"Traceback" not in result.stderr
    assert not (tmp_path / "greeting.skill").exists()


def test_eval_parser_reads_utf8_manifest_with_utf8_mode_disabled(tmp_path: Path) -> None:
    skill = _write_skill(tmp_path)
    parse_manifest = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from scripts.utils import parse_skill_md\n"
        "print(json.dumps(parse_skill_md(Path(sys.argv[1]))))"
    )
    result = _run_creator("-c", parse_manifest, str(skill))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["greeting", "中文示例。", MANIFEST]
