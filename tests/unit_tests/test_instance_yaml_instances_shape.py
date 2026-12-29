# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""An instances.yaml whose `instances` is not a mapping reports InstancesYamlError (#7819)."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.instance_manager import yaml as instances_yaml
from jiuwenswarm.instance_manager.config import InstancesYamlError


@pytest.mark.parametrize(
    "content",
    [
        "instances: []\n",
        "instances: foo\n",
        "instances:\n  - name: x\n",
    ],
)
def test_non_mapping_instances_section_is_reported_as_instances_yaml_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: str,
) -> None:
    yaml_path = tmp_path / "instances.yaml"
    yaml_path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(instances_yaml, "get_instances_yaml_path", lambda: yaml_path)

    with pytest.raises(InstancesYamlError) as error:
        instances_yaml.load_instances_yaml()

    message = str(error.value)
    assert "expected a mapping" in message
    assert str(yaml_path) in message


def test_mapping_instances_section_still_loads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    yaml_path = tmp_path / "instances.yaml"
    yaml_path.write_text("instances: {}\n", encoding="utf-8")
    monkeypatch.setattr(instances_yaml, "get_instances_yaml_path", lambda: yaml_path)

    assert instances_yaml.load_instances_yaml() == {"instances": {}}
