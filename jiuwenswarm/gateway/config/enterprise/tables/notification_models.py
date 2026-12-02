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
        # 身份三元组后两维（与会话/任务同口径）：跨租户同名用户隔离，
        # 行身份为空时按通配语义可见（见 history_store.identity.scope_matches）
        ColumnDefinition("group_id", "string", length=128, nullable=True),
        ColumnDefinition("bot_id", "string", length=128, nullable=True),
        # cron_run / session_turn
        ColumnDefinition("source", "string", length=32, nullable=False),
        # completed / aborted / failed
        ColumnDefinition("result", "string", length=32, nullable=False),
        ColumnDefinition("title", "string", length=512, nullable=False),
        # 跳转目标会话（cron 为本趟 cron_* 会话）
        ColumnDefinition("session_id", "string", length=512, nullable=False),
        # 关联键：cron 存 run_id；普通会话轮存 request_id（排障与跳转定位用）
        ColumnDefinition("request_id", "string", length=128, nullable=True),
        ColumnDefinition("run_id", "string", length=128, nullable=True),
        ColumnDefinition("job_id", "string", length=64, nullable=True),
        ColumnDefinition("job_name", "string", length=256, nullable=True),
        # 产物条数：列表只展示数量，明细在运行历史（cron_run）侧查询
        ColumnDefinition("artifact_count", "integer", nullable=False, default=0),
        ColumnDefinition("read_at", "datetime", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ],
    indexes=[
        IndexDefinition(["nid"], unique=True),
        IndexDefinition(["user_id", "id"]),
        # 同一来源同一会话只保留一条：覆盖式写入（删旧建新）由唯一约束兜底
        IndexDefinition(["source", "session_id"], unique=True),
    ],
)

__all__ = ("USER_NOTIFICATION_TABLE_DEF",)
