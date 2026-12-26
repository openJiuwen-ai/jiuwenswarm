# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Enterprise Skill publishing tables in the existing Gateway database."""

from __future__ import annotations

import asyncio
import logging
import re

from openjiuwen_runtime.foundation.db.mysql_handler import MySQLHandler
from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)
from openjiuwen_runtime.foundation.db.utils import is_mysql
from sqlalchemy.exc import SQLAlchemyError

from jiuwenswarm.infrastructure.db.settings import get_settings
from jiuwenswarm.infrastructure.db.team_store_actor import fetch_all, fetch_one

logger = logging.getLogger(__name__)


class PublishSchemaError(RuntimeError):
    """A structural mismatch safe to record without SQL or connection details."""


def _owner_columns() -> list[ColumnDefinition]:
    return [
        ColumnDefinition("tenant_key", "string", length=32, nullable=False),
        ColumnDefinition("workspace_id", "string", length=128, nullable=False),
        ColumnDefinition("iam_user_id", "string", length=64, nullable=False),
        ColumnDefinition("hub_url", "text", nullable=False),
        ColumnDefinition("auth_mode", "string", length=16, nullable=False),
        ColumnDefinition("owner_hash", "string", length=64, nullable=False),
    ]


def _resource_columns() -> list[ColumnDefinition]:
    return [
        ColumnDefinition("local_id", "string", length=256, nullable=False),
        ColumnDefinition("local_id_hash", "string", length=64, nullable=False),
        ColumnDefinition("package_name", "text", nullable=False),
        ColumnDefinition("version", "string", length=32, nullable=False),
        ColumnDefinition("target_asset_id", "text"),
    ]


SKILL_PUBLISH_TABLES = (
    TableDefinition(
        table_name="skill_publish_drafts",
        columns=with_reserve_columns([
            ColumnDefinition("draft_id", "string", length=32, primary_key=True, nullable=False),
            *_owner_columns(),
            *_resource_columns(),
            ColumnDefinition("artifact_path", "text", nullable=False),
            ColumnDefinition("size_bytes", "bigint", nullable=False),
            ColumnDefinition("artifact_sha256", "string", length=64, nullable=False),
            ColumnDefinition("request_json", "longtext", nullable=False),
            ColumnDefinition("expires_at", "double", nullable=False),
            ColumnDefinition("created_at", "double", nullable=False),
        ]),
        indexes=[
            IndexDefinition(["owner_hash", "local_id_hash", "created_at"], name="ix_spd_resource"),
            IndexDefinition(["expires_at", "draft_id"], name="ix_spd_expiry"),
        ],
    ),
    TableDefinition(
        table_name="skill_publish_operations",
        columns=with_reserve_columns([
            ColumnDefinition("seq", "bigint", primary_key=True, autoincrement=True, nullable=False),
            ColumnDefinition("operation_id", "string", length=32, nullable=False),
            ColumnDefinition("draft_id", "string", length=32, nullable=False),
            *_owner_columns(),
            *_resource_columns(),
            ColumnDefinition("execution_status", "string", length=16, nullable=False),
            ColumnDefinition("active_key", "string", length=64),
            ColumnDefinition("slot_no", "integer"),
            ColumnDefinition("owner_id", "string", length=128, nullable=False),
            ColumnDefinition("lease_epoch", "bigint", nullable=False),
            ColumnDefinition("lease_until", "double"),
            ColumnDefinition("result_json", "longtext"),
            ColumnDefinition("error_json", "longtext"),
            ColumnDefinition("created_at", "double", nullable=False),
            ColumnDefinition("updated_at", "double", nullable=False),
        ]),
        indexes=[
            IndexDefinition(["operation_id"], unique=True, name="uq_spo_op"),
            IndexDefinition(["draft_id"], unique=True, name="uq_spo_draft"),
            IndexDefinition(["active_key"], unique=True, name="uq_spo_active"),
            IndexDefinition(["owner_hash", "slot_no"], unique=True, name="uq_spo_slot"),
            IndexDefinition(["owner_hash", "local_id_hash", "created_at", "seq"], name="ix_spo_history"),
            IndexDefinition(["execution_status", "lease_until", "seq"], name="ix_spo_lease"),
        ],
    ),
    TableDefinition(
        table_name="skill_publish_requests",
        columns=with_reserve_columns([
            ColumnDefinition("seq", "bigint", primary_key=True, autoincrement=True, nullable=False),
            *_owner_columns(),
            ColumnDefinition("request_id", "text", nullable=False),
            ColumnDefinition("request_id_hash", "string", length=64, nullable=False),
            ColumnDefinition("operation_id", "string", length=32, nullable=False),
            ColumnDefinition("created_at", "double", nullable=False),
        ]),
        indexes=[
            IndexDefinition(["owner_hash", "request_id_hash"], unique=True, name="uq_spr_request"),
            IndexDefinition(["operation_id"], name="ix_spr_op"),
        ],
    ),
)


def publish_handler() -> MySQLHandler:
    """Use the deployment's existing credentials without creating a database."""
    cfg = get_settings()
    if not is_mysql(cfg.gateway_db_type) or not cfg.gateway_db_name:
        raise PublishSchemaError("invalid_skill_publish_database")
    return MySQLHandler(
        host=cfg.gateway_db_host,
        port=int(cfg.gateway_db_port),
        database=cfg.gateway_db_name,
        user=cfg.gateway_db_user,
        password=cfg.gateway_db_password,
    )


_TABLES = ", ".join(f"'{t.table_name}'" for t in SKILL_PUBLISH_TABLES)
_FILTER = f"TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ({_TABLES})"
_COLUMN_TYPES = {"integer": "int", "string": "varchar"}


async def _tables(handler: MySQLHandler) -> set[str]:
    rows = await fetch_all(handler, f"""
        SELECT TABLE_NAME AS tbl, ENGINE AS engine_name, TABLE_COLLATION AS collation_name
        FROM information_schema.TABLES WHERE {_FILTER}
    """, {})
    for row in rows:
        if row["engine_name"] != "InnoDB" or not row["collation_name"].startswith("utf8mb4_"):
            raise PublishSchemaError(f"invalid publish engine or charset: {row['tbl']}")
    return {row["tbl"] for row in rows}


def _column_matches(col: ColumnDefinition, row: dict, *, has_json_check: bool) -> bool:
    expected = _COLUMN_TYPES.get(col.data_type, col.data_type)
    collation = row["collation_name"]
    if expected == "json" and row["dtype"] == "longtext":
        # MariaDB represents JSON as binary-collated LONGTEXT with a JSON_VALID check.
        if not has_json_check or collation != "utf8mb4_bin":
            return False
    elif row["dtype"] != expected:
        return False
    if "unsigned" in row["full_type"] or (collation and not collation.startswith("utf8mb4_")):
        return False
    if col.length and row["max_len"] != col.length:
        return False
    return (
        (row["nullable_flag"] == "YES") == col.nullable
        and ("auto_increment" in row["extras"]) == col.autoincrement
    )


async def _verify(handler: MySQLHandler) -> None:
    """Do not trust a successful concurrent CREATE, or a same-name index alone."""
    present = await _tables(handler)
    columns = await fetch_all(handler, f"""
        SELECT TABLE_NAME AS tbl, COLUMN_NAME AS col, DATA_TYPE AS dtype, COLUMN_TYPE AS full_type,
               CHARACTER_MAXIMUM_LENGTH AS max_len, IS_NULLABLE AS nullable_flag,
               EXTRA AS extras, COLLATION_NAME AS collation_name
        FROM information_schema.COLUMNS WHERE {_FILTER}
    """, {})
    indexes = await fetch_all(handler, f"""
        SELECT TABLE_NAME AS tbl, INDEX_NAME AS idx, NON_UNIQUE AS non_unique_flag,
               GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) AS cols
        FROM information_schema.STATISTICS WHERE {_FILTER}
        GROUP BY TABLE_NAME, INDEX_NAME, NON_UNIQUE
        HAVING COUNT(SUB_PART) = 0 AND MIN(INDEX_TYPE) = 'BTREE'
    """, {})
    # MariaDB maps JSON to binary-collated LONGTEXT with a JSON_VALID check.
    json_columns = set()
    if any(r["col"] == "reserve5" and r["dtype"] == "longtext" for r in columns):
        checks = await fetch_all(handler, f"""
            SELECT TABLE_NAME AS tbl, CHECK_CLAUSE AS clause_text
            FROM information_schema.CHECK_CONSTRAINTS
            WHERE CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME IN ({_TABLES})
        """, {})
        for check in checks:
            clause = re.sub(r'[\s`"]', '', check["clause_text"]).lower()
            if clause == "json_valid(reserve5)":
                json_columns.add(check["tbl"])
    actual = {(row["tbl"], row["col"]): row for row in columns}
    for table in SKILL_PUBLISH_TABLES:
        name = table.table_name
        if name not in present:
            raise PublishSchemaError(f"missing publish table: {name}")
        if any(tbl == name and col not in {c.name for c in table.columns} for tbl, col in actual):
            raise PublishSchemaError(f"unexpected publish column: {name}")
        for col in table.columns:
            row = actual.get((name, col.name))
            if not row or not _column_matches(col, row, has_json_check=name in json_columns):
                raise PublishSchemaError(f"invalid publish column: {name}.{col.name}")
        signatures = {r["idx"]: (r["cols"], not r["non_unique_flag"])
                      for r in indexes if r["tbl"] == name}
        pk = table.get_primary_key()
        if signatures.get("PRIMARY") != (pk, True):
            raise PublishSchemaError(f"invalid publish primary key: {name}")
        for idx in table.indexes:
            signature = (",".join(idx.columns), idx.unique)
            if signatures.get(idx.name, signature) != signature or signature not in signatures.values():
                raise PublishSchemaError(f"invalid publish index: {name}.{idx.name}")


async def ensure_publish_tables(handler: MySQLHandler, *, create: bool) -> None:
    """Only the AgentServer startup hook can issue DDL. Workers verify read-only."""
    if create:
        present = await _tables(handler)
        if len(present) < len(SKILL_PUBLISH_TABLES):
            defaults = await fetch_one(handler, """
                SELECT @@SESSION.default_storage_engine AS eng, @@character_set_database AS charset_name
            """, {})
            if defaults["eng"] != "InnoDB" or defaults["charset_name"] != "utf8mb4":
                raise PublishSchemaError("Skill publish requires InnoDB and utf8mb4")
            for table in SKILL_PUBLISH_TABLES:
                if table.table_name not in present:
                    try:
                        await handler.init_table(table)
                    except SQLAlchemyError:
                        logger.error(
                            "Skill publish DDL failed database=%r table=%s", handler.database, table.table_name,
                        )
                        raise
    for delay in (0, 0.1, 0.3, 0.6):
        if delay:
            await asyncio.sleep(delay)
        try:
            await _verify(handler)
            return
        except PublishSchemaError as exc:
            if not create or delay == 0.6:
                logger.error("Skill publish verification failed database=%r: %s", handler.database, exc)
                raise


async def initialize_publish_tables() -> None:
    handler = publish_handler()
    try:
        await handler.connect()
        await ensure_publish_tables(handler, create=True)
        logger.info("Skill publish tables verified database=%r", handler.database)
    finally:
        await handler.disconnect()
