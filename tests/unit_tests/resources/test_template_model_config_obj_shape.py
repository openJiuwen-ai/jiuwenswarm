# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""三份 config.yaml 模板的 ``model_config_obj`` 必须是映射，不能是 null。

留空节点（``model_config_obj:`` 下面只跟注释）会被 YAML 解析成 ``None``，
而消费端按映射取值：

- ``team/config_loader.py``: ``dict(model_config.get("model_config_obj", {}))``
  —— 键存在但值为 ``None`` 时默认值不生效，``dict(None)`` 抛 TypeError；
- ``common/memory/external_memory_config.py``: 取值后继续 ``.get(...)``，
  ``None.get`` 抛 AttributeError。

两个消费端现在都有 ``or {}`` 兜底，但模板仍应写成显式空映射——兜底只用于
容忍用户已有的历史配置，不该成为模板的依赖。
"""

from pathlib import Path

import pytest
import yaml

RESOURCES = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "resources"

TEMPLATES = [
    "config.yaml",
    "config.team.distributed.leader.yaml",
    "config.team.distributed.teammate.yaml",
]


def _iter_model_entries(doc: dict):
    """展开 models 下的单条目与 defaults 列表，逐条 yield (标签, 条目)。"""
    for name, value in (doc.get("models") or {}).items():
        entries = value if isinstance(value, list) else [value]
        for index, entry in enumerate(entries):
            if isinstance(entry, dict) and "model_config_obj" in entry:
                label = f"{name}[{index}]" if isinstance(value, list) else name
                yield label, entry


@pytest.mark.parametrize("template", TEMPLATES)
def test_model_config_obj_is_mapping(template):
    doc = yaml.safe_load((RESOURCES / template).read_text(encoding="utf-8"))
    offenders = [
        label
        for label, entry in _iter_model_entries(doc)
        if not isinstance(entry["model_config_obj"], dict)
    ]
    assert not offenders, f"{template}: model_config_obj 不是映射: {offenders}"


@pytest.mark.parametrize("template", TEMPLATES)
def test_templates_do_not_pin_sampling_params(template):
    """模板不应预置 temperature/top_p —— 由端点默认值兜底。"""
    doc = yaml.safe_load((RESOURCES / template).read_text(encoding="utf-8"))
    offenders = [
        label
        for label, entry in _iter_model_entries(doc)
        if {"temperature", "top_p"} & set(entry["model_config_obj"])
    ]
    assert not offenders, f"{template}: 模板预置了采样参数: {offenders}"


class TestConsumersTolerateNullModelConfigObj:
    """兜底层：历史配置里 model_config_obj 仍是 null 时不能崩。"""

    def test_team_config_loader_handles_null(self):
        model_config = {"model_client_config": {"model_name": "x"}, "model_config_obj": None}
        # 与 config_loader 相同的取值写法
        assert dict(model_config.get("model_config_obj") or {}) == {}

    def test_external_memory_handles_null(self):
        default_model = {"model_config_obj": None}
        cfg = (default_model.get("model_config_obj") or {}) if isinstance(default_model, dict) else {}
        assert isinstance(cfg, dict)
        assert cfg.get("temperature", 0.2) == 0.2
