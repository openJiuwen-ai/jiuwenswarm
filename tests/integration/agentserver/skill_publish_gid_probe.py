# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Run prepare, verify and clean as three real users on an isolated shared volume."""

import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from jiuwenswarm.server.runtime.marketplace import asset_publish_artifacts as artifacts
from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishIdentity
from jiuwenswarm.server.runtime.marketplace.asset_publish_service import (
    AssetPublishService,
)


def _check(path, mode, gid):
    info = path.lstat()
    assert stat.S_IMODE(info.st_mode) == mode and info.st_gid == gid, (path.name, info)


def prepare(work, gid):
    work.mkdir(mode=0o700)
    os.chown(work, -1, gid)
    work.chmod(0o770)
    _check(work, 0o770, gid)
    root = work / "uploads" / "publishing"
    builder = artifacts.build_asset_package

    def observe_stage(*args):
        package = builder(*args)
        assert stat.S_IMODE(package.artifact_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(package.artifact_path.parent.parent.stat().st_mode) == 0o700
        return package

    with (
        tempfile.TemporaryDirectory() as source,
        patch.object(artifacts, "build_asset_package", observe_stage),
    ):
        (Path(source) / "SKILL.md").write_text(
            "---\nname: demo\ndescription: Demo\n---\nbody\n", encoding="utf-8"
        )
        package = artifacts.build_skill_artifact(
            Path(source),
            PublishIdentity("skill", "demo", "1.0.0"),
            {"description": "Demo"},
            root,
        )
    path = package.artifact_path
    for directory in (root.parent, root, path.parent):
        _check(directory, 0o2770, gid)
    _check(path, 0o640, gid)
    return {
        "draft": path.parent.name,
        "sha256": package.artifact_sha256,
        "owner": path.stat().st_uid,
        "staging": "0700",
        "publishing": "2770",
        "directory": "2770",
        "archive": "0640",
    }


def run(phase, base, group, *args):
    gid = int(group)
    assert gid in (os.getegid(), *os.getgroups())
    work = Path(base).resolve(strict=True) / "skill-publish-probe"
    uid = os.geteuid()
    result = {"phase": phase, "uid": uid, "gid": gid}
    if phase == "prepare":
        result.update(prepare(work, gid))
    else:
        draft, sha256, producer = args
        assert re.fullmatch("[0-9a-f]{32}", draft) and uid != int(producer)
        path = work / "uploads" / "publishing" / draft / "artifact.zip"
        _check(path.parent, 0o2770, gid)
        _check(path, 0o640, gid)
        if phase == "verify":
            AssetPublishService._verify_artifact(
                SimpleNamespace(artifact_path=path, artifact_sha256=sha256)
            )
            # Test opening for write without truncating or modifying the object.
            try:
                fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
            except PermissionError:
                result["writable"] = False
            else:
                os.close(fd)
                result["writable"] = True
            result["digest_ok"] = True
            if path.stat().st_uid == int(producer):
                assert not result["writable"]
        elif phase == "clean":
            artifacts.remove_skill_artifact(path)
            assert not path.exists() and not path.parent.exists()
            result["removed"] = True
            for directory in (path.parents[1], path.parents[2], work):
                directory.rmdir()
        else:
            raise ValueError(phase)
    print(json.dumps(result))


if __name__ == "__main__":
    run(*sys.argv[1:])
