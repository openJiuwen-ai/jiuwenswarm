# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""企业级定时任务运行历史表 ``cron_run``（每趟执行一行，含产物清单快照）。"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
)

CRON_RUN_TABLE_DEF = TableDefinition(
    table_name="cron_run",
    columns=[
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("run_id", "string", length=128, nullable=False),
        ColumnDefinition("job_id", "string", length=64, nullable=False),
        ColumnDefinition("job_name", "string", length=256, nullable=False, default=""),
        ColumnDefinition(
            "service_id", "string", length=256, nullable=False, default="default"
        ),
        ColumnDefinition(
            "agent_id", "string", length=256, nullable=False, default="default"
        ),
        ColumnDefinition("group_id", "string", length=256, nullable=True),
        ColumnDefinition("bot_id", "string", length=256, nullable=True),
        ColumnDefinition("user_id", "string", length=256, nullable=True),
        ColumnDefinition("project_id", "string", length=256, nullable=True),
        ColumnDefinition("exec_session_id", "string", length=512, nullable=True),
        # 本趟工作空间目录（相对 agent 根目录，与产物 path 同坐标系）。
        ColumnDefinition("workspace_dir", "string", length=1024, nullable=True),
        # running|completed|aborted|timeout|failed|awaiting_approval|skipped
        ColumnDefinition("status", "string", length=32, nullable=False, default="running"),
        ColumnDefinition("mode", "string", length=32, nullable=True),
        ColumnDefinition("fire_at", "datetime", nullable=True),
        ColumnDefinition("started_at", "datetime", nullable=True),
        ColumnDefinition("finished_at", "datetime", nullable=True),
        ColumnDefinition("duration_ms", "integer", nullable=True),
        ColumnDefinition("result_summary", "string", length=4096, nullable=True),
        # 产物清单快照：[{name, path, download_token, download_url, size, mime_type, timestamp}]
        ColumnDefinition("artifacts", "json", nullable=True),
        ColumnDefinition("artifact_count", "integer", nullable=False, default=0),
        ColumnDefinition("error_text", "string", length=4096, nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ],
    indexes=[
        IndexDefinition(["run_id"], unique=True),
        IndexDefinition(["job_id", "id"]),
        IndexDefinition(["user_id"]),
    ],
)

__all__ = ("CRON_RUN_TABLE_DEF",)
