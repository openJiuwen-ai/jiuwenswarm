# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A2UI 槽位接到 a2ui_template，和高级配置同一条模板读取路径。"""

from __future__ import annotations

from jiuwenswarm.enterprise.config.effective.db_queries import _resolve_slot_storage
from jiuwenswarm.enterprise.config.effective.schemas import (
    A2UI_ENTITY_TABLE,
    A2UI_SLOT,
    DEFAULT_AGENT_LOAD_SLOTS,
)


def test_a2ui_slot_resolves_to_template_table() -> None:
    table, id_field = _resolve_slot_storage(A2UI_SLOT)
    assert table == A2UI_ENTITY_TABLE == "a2ui_template"
    assert id_field == "template_id"
    assert A2UI_SLOT in DEFAULT_AGENT_LOAD_SLOTS
