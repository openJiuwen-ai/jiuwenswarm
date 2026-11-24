# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""CC-aligned todo tool descriptions and schemas for code mode."""

from __future__ import annotations

from typing import Any

CODE_TODO_CREATE_DESCRIPTION_EN = (
    "Create/replace session milestones, following system planning rules. Each item needs "
    "id/content/activeForm/description. User-requested plan structure takes priority."
)

CODE_TODO_LIST_DESCRIPTION_EN = "List session todos only when unclear, after interruption, or requested; do not list routinely."

CODE_TODO_GET_DESCRIPTION_EN = "Get one todo by id only when needed fields are absent from recent results."

CODE_TODO_MODIFY_DESCRIPTION_EN = (
    "Batch milestone changes. update: todos with id + changed fields. append: todos with "
    "id/content/activeForm/description/status, only for scope expansion. cancel/delete: ids. "
    "insert_after: target in_progress/pending; insert_before: pending; send "
    "todo_data={target_id,items}, each new item with all append fields. Insert only for scope "
    "changes, not per-file progress. Replace an entire plan with todo_create; mark finished phases "
    "promptly."
)

_CODE_TODO_ITEM_PROPERTIES_EN: dict[str, Any] = {
    "id": {
        "type": "string",
        "description": "Session-unique short semantic task ID.",
    },
    "content": {
        "type": "string",
        "description": "Brief outcome/phase title, not a filename.",
    },
    "activeForm": {
        "type": "string",
        "description": "Short present-tense spinner label.",
    },
    "description": {
        "type": "string",
        "description": "One or two sentences defining the outcome; may span files.",
    },
    "status": {
        "type": "string",
        "description": "Task status.",
        "enum": ["pending", "in_progress", "completed", "cancelled"],
    },
}


def get_code_todo_create_input_params() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "description": (
                    "Outcome milestones with id/content/activeForm/description; follow system "
                    "planning rules."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "id": _CODE_TODO_ITEM_PROPERTIES_EN["id"],
                        "content": _CODE_TODO_ITEM_PROPERTIES_EN["content"],
                        "activeForm": _CODE_TODO_ITEM_PROPERTIES_EN["activeForm"],
                        "description": _CODE_TODO_ITEM_PROPERTIES_EN["description"],
                    },
                    "required": ["id", "content", "activeForm", "description"],
                },
            },
        },
        "required": ["todos"],
    }


def get_code_todo_modify_input_params() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "description": "One of: update, delete, cancel, append, insert_after, insert_before.",
            },
            "ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Task ids for delete or cancel.",
            },
            "todos": {
                "type": "array",
                "description": "Items to update/append; batch status changes.",
                "items": {
                    "type": "object",
                    "properties": _CODE_TODO_ITEM_PROPERTIES_EN,
                    "required": ["id"],
                },
            },
            "todo_data": {
                "type": "object",
                "description": "Insert payload: target_id and items.",
                "properties": {
                    "target_id": {
                        "type": "string",
                        "description": "Id of the existing milestone to insert beside.",
                    },
                    "items": {
                        "type": "array",
                        "description": "Milestones to insert.",
                        "items": {
                            "type": "object",
                            "properties": _CODE_TODO_ITEM_PROPERTIES_EN,
                            "required": ["id"],
                        },
                    },
                },
                "required": ["target_id", "items"],
            },
        },
        "required": ["action"],
    }


def get_code_todo_get_input_params() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "Session-unique semantic task ID."},
        },
        "required": ["id"],
    }


CODE_TODO_TOOL_PROMPTS: dict[str, tuple[str, dict[str, Any] | None]] = {
    "todo_create": (CODE_TODO_CREATE_DESCRIPTION_EN, get_code_todo_create_input_params()),
    "todo_list": (CODE_TODO_LIST_DESCRIPTION_EN, {"type": "object", "properties": {}, "required": []}),
    "todo_get": (CODE_TODO_GET_DESCRIPTION_EN, get_code_todo_get_input_params()),
    "todo_modify": (CODE_TODO_MODIFY_DESCRIPTION_EN, get_code_todo_modify_input_params()),
}
