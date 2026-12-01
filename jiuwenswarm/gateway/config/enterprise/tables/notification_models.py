# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""用户通知表 ``user_notification``（完成通知铃铛，每用户可见自己的一行一条）。"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
)

USER_NOTIFICATION_TABLE_DEF = TableDefinition(
    table_name="user_notification",
    columns=[
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        # nid（uuid hex）为本表业务主键：读写与删除按它定位。
        ColumnDefinition("nid", "string", length=64, nullable=False),
        ColumnDefinition("user_id", "string", length=256, nullable=False),
        # cron_run / session_turn
        ColumnDefinition("source", "string", length=32, nullable=False),
        # completed / aborted / failed
        ColumnDefinition("result", "string", length=32, nullable=False),
        ColumnDefinition("title", "string", length=512, nullable=False),
        # 跳转目标会话（cron 为本趟 cron_* 会话）
        ColumnDefinition("session_id", "string", length=512, nullable=False),
        # 幂等键：cron 存 run_id；普通会话轮存 request_id
        ColumnDefinition("request_id", "string", length=128, nullable=True),
        ColumnDefinition("run_id", "string", length=128, nullable=True),
        ColumnDefinition("job_id", "string", length=64, nullable=True),
        ColumnDefinition("job_name", "string", length=256, nullable=True),
        # 引用运行历史的产物快照（会话轮为空数组）
        ColumnDefinition("artifacts", "json", nullable=True),
        ColumnDefinition("read_at", "datetime", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ],
    indexes=[
        IndexDefinition(["nid"], unique=True),
        IndexDefinition(["user_id", "id"]),
        # 同一来源同一轮次只发一条
        IndexDefinition(["source", "session_id", "request_id"], unique=True),
    ],
)

__all__ = ("USER_NOTIFICATION_TABLE_DEF",)
