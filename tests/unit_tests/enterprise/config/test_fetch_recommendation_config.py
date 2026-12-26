# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""recommendation 槽位接到 recommendation_template，和 A2UI 同一条模板读取路径。"""

from __future__ import annotations

from jiuwenswarm.enterprise.config.effective.db_queries import _resolve_slot_storage
from jiuwenswarm.enterprise.config.effective.schemas import (
    DEFAULT_AGENT_LOAD_SLOTS,
    RECOMMENDATION_ENTITY_TABLE,
    RECOMMENDATION_SLOT,
)


def test_recommendation_slot_resolves_to_template_table() -> None:
    table, id_field = _resolve_slot_storage(RECOMMENDATION_SLOT)
    assert table == RECOMMENDATION_ENTITY_TABLE == "recommendation_template"
    assert id_field == "template_id"
    assert RECOMMENDATION_SLOT in DEFAULT_AGENT_LOAD_SLOTS