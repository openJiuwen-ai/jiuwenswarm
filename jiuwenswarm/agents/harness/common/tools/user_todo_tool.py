# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""User todos tool for JiuWenSwarm - Managing todo items per channel."""

import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field
from enum import Enum
import contextvars as _contextvars
from openjiuwen.core.foundation.tool.tool import tool
from jiuwenswarm.common.utils import logger


_global_workspace_dir: str = "."
_ctx_channel_id: _contextvars.ContextVar[str] = _contextvars.ContextVar("user_todo_channel_id", default="default")
_ctx_created_by: _contextvars.ContextVar[str] = _contextvars.ContextVar("user_todo_created_by", default="")


class TodoStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class TodoPriority(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class UserTodosParams:
    action: str
    channel_id: Optional[str] = None
    todo_id: Optional[str] = None
    title: Optional[str] = None
    status: Optional[str] = None
    priority: Optional[str] = None
    due_at: Optional[str] = None
    remind_at: Optional[str] = None
    created_by: Optional[str] = None
    description: Optional[str] = None
    query: Optional[str] = None


@dataclass
class TodoItem:
    id: str
    title: str
    status: TodoStatus = TodoStatus.PENDING
    priority: TodoPriority = TodoPriority.MEDIUM
    due_at: Optional[str] = None
    remind_at: Optional[str] = None
    create_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    update_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    created_by: Optional[str] = None
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status.value,
            "priority": self.priority.value,
            "due_at": self.due_at,
            "remind_at": self.remind_at,
            "create_at": self.create_at,
            "update_at": self.update_at,
            "created_by": self.created_by,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TodoItem":
        return cls(
            id=data.get("id", str(uuid.uuid4())[:8]),
            title=data.get("title", ""),
            status=TodoStatus(data.get("status", "pending")),
            priority=TodoPriority(data.get("priority", "medium")),
            due_at=data.get("due_at"),
            remind_at=data.get("remind_at"),
            create_at=data.get("create_at", datetime.now(timezone.utc).isoformat()),
            update_at=data.get("update_at", datetime.now(timezone.utc).isoformat()),
            created_by=data.get("created_by"),
            description=data.get("description", ""),
        )


def set_global_workspace_dir(workspace_dir: str):
    """Set global workspace directory."""
    global _global_workspace_dir
    _global_workspace_dir = workspace_dir


def set_global_channel_id(channel_id: str):
    """Set channel ID for user_todos tool (per-coroutine via ContextVar)."""
    _ctx_channel_id.set(channel_id)


def set_global_created_by(created_by: str):
    """Set created_by for user_todos tool (per-coroutine via ContextVar)."""
    _ctx_created_by.set(created_by)


def _get_todos_dir() -> str:
    """Get the todos directory path."""
    return os.path.join(_global_workspace_dir, "memory", "user_todos")


def _sanitize_channel_id(raw_id: str) -> str:
    """Remove path separators and special characters to prevent path traversal."""
    return re.sub(r'[^a-zA-Z0-9_\-]', '_', raw_id)


def _get_todos_file_path(channel_id: Optional[str] = None) -> str:
    """Get the todos file path for a specific channel."""
    cid = channel_id or _ctx_channel_id.get()
    safe_cid = _sanitize_channel_id(cid)
    todos_dir = _get_todos_dir()
    return os.path.join(todos_dir, f"{safe_cid}.md")


# A frontmatter value containing a line break, or a description line the parser
# would take for an item boundary, cannot be stored as plain text. Such items carry
# this marker; their values escape backslash and line breaks, and their description
# lines that look like a separator (optionally behind backslashes) get one more
# leading backslash.
_ESCAPED_MARKER_KEY = "escaped"
_ESCAPED_MARKER_VALUE = "true"
_SEPARATOR_LINE = re.compile(r"---\s*")
_ESCAPED_SEPARATOR_LINE = re.compile(r"\\*---\s*")
_ESCAPE_SEQUENCE = re.compile(r"\\(.)", re.DOTALL)
_UNESCAPES = {"n": "\n", "r": "\r"}
_LINE_BREAK = re.compile(r"\r\n?")


def _parse_todos_file(file_path: str) -> List[TodoItem]:
    """Parse todos from markdown file with YAML frontmatter."""
    if not os.path.exists(file_path):
        return []
    
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()
    
    todos = []
    todo_pattern = re.compile(
        r'^---\s*\n(.*?)\n---\s*\n(.*?)(?=^---\s*\n|\Z)',
        re.MULTILINE | re.DOTALL
    )
    
    for match in todo_pattern.finditer(content):
        frontmatter = match.group(1)
        body = match.group(2).strip()
        
        todo_data = {}
        for line in frontmatter.split('\n'):
            if ':' in line:
                key, value = line.split(':', 1)
                todo_data[key.strip()] = value.strip()

        # Items written before the escape marker existed are read exactly as before.
        if todo_data.pop(_ESCAPED_MARKER_KEY, None) == _ESCAPED_MARKER_VALUE:
            todo_data = {key: _unescape_field(value) for key, value in todo_data.items()}
            body = _unescape_description(body)

        if body:
            todo_data['description'] = body
        
        if todo_data.get('id'):
            try:
                todos.append(TodoItem.from_dict(todo_data))
            except Exception as e:
                logger.warning(f"Failed to parse todo item: {e}")
    
    return todos


def _needs_escaping(fields: List[str], description: str) -> bool:
    """Whether the plain format would corrupt this item on the next read."""
    if any("\n" in value or "\r" in value for value in fields):
        return True
    return any(_SEPARATOR_LINE.fullmatch(line) for line in description.split("\n"))


def _escape_field(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")


def _unescape_field(value: str) -> str:
    return _ESCAPE_SEQUENCE.sub(lambda match: _UNESCAPES.get(match.group(1), match.group(1)), value)


def _escape_description(description: str) -> str:
    return "\n".join(
        "\\" + line if _ESCAPED_SEPARATOR_LINE.fullmatch(line) else line
        for line in description.split("\n")
    )


def _unescape_description(body: str) -> str:
    return "\n".join(
        line[1:] if line.startswith("\\") and _ESCAPED_SEPARATOR_LINE.fullmatch(line) else line
        for line in body.split("\n")
    )


def _serialize_todo_item(todo: TodoItem) -> str:
    """Serialize a todo item to markdown with YAML frontmatter."""
    fields = [
        ("id", todo.id),
        ("title", todo.title),
        ("status", todo.status.value),
        ("priority", todo.priority.value),
        ("due_at", todo.due_at or ''),
        ("remind_at", todo.remind_at or ''),
        ("create_at", todo.create_at),
        ("update_at", todo.update_at),
        ("created_by", todo.created_by or ''),
    ]
    # The file is read back with universal newlines, so a lone "\r" is a line
    # break too; normalise it here so separator detection sees the same lines.
    description = _LINE_BREAK.sub("\n", todo.description)
    # Only items the plain format cannot hold get the marker, so every other item
    # is written byte for byte as before.
    escaped = _needs_escaping([value for _, value in fields], description)
    lines = ["---"]
    for key, value in fields:
        lines.append(f"{key}: {_escape_field(value) if escaped else value}")
    if escaped:
        lines.append(f"{_ESCAPED_MARKER_KEY}: {_ESCAPED_MARKER_VALUE}")
        description = _escape_description(description)
    lines.append("---")
    if description:
        lines.append(description)
    lines.append("")
    return "\n".join(lines)


def _write_todos_file(file_path: str, todos: List[TodoItem]):
    """Write todos to markdown file."""
    directory = os.path.dirname(file_path)
    if directory:
        os.makedirs(directory, exist_ok=True)

    content = "# User Todos\n\n"
    for todo in todos:
        content += _serialize_todo_item(todo)

    # Opening the target with "w" truncated it first: a crash or a failed write
    # left half a todo list behind. Write beside it and replace in one step.
    temp_path = os.path.join(directory, f".{os.path.basename(file_path)}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temp_path, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.replace(temp_path, file_path)
    except BaseException:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise


@tool(
    name="user_todos",
    description=(
        "Manage the user's personal todo items and schedule (meetings, reminders, plans). "
        "Proactively invoke when the user mentions future arrangements or plans. "
        "NOTE: This is the user's personal todo tool — do NOT use it for internal agent "
        "task planning (use todo_write for internal task tracking)."
    ),
    # Module-level singleton driven by process-wide state (see
    # ``set_global_workspace_dir`` / ``set_global_channel_id``), so every agent
    # must share this one registration under its bare id rather than get an
    # agent-qualified copy.
    stateless=True,
)
async def user_todos(params: UserTodosParams) -> Dict[str, Any]:
    """Manage the user's per-channel todo list. Each channel has an isolated todo list.

    Args:
        params: Todo operation parameters:
            - action: Operation type, one of: list, get, create, update, delete, search
            - channel_id: Channel ID for per-channel isolation (defaults to global channel_id)
            - todo_id: Todo item ID (for get, update, delete)
            - title: Todo title (for create, update)
            - status: Status (pending, in_progress, completed, cancelled)
            - priority: Priority (high, medium, low)
            - due_at: Due time (ISO format)
            - remind_at: Reminder time (ISO format)
            - created_by: Creator
            - description: Detailed description
            - query: Search keyword (for search action)

    Returns:
        Operation result dict
    """
    if isinstance(params, dict):
        params = UserTodosParams(**{k: v for k, v in params.items() if k in UserTodosParams.__dataclass_fields__})
    return await _handle_user_todos(params)


async def _handle_user_todos(params: UserTodosParams) -> Dict[str, Any]:
    """处理用户待办事项的核心逻辑。

    Args:
        params: 用户待办事项参数封装

    Returns:
        操作结果字典
    """
    try:
        cid = params.channel_id or _ctx_channel_id.get()
        file_path = _get_todos_file_path(cid)
        
        if params.action == "list":
            todos = _parse_todos_file(file_path)
            return {
                "success": True,
                "channel_id": cid,
                "todos": [t.to_dict() for t in todos],
                "count": len(todos),
            }
        
        elif params.action == "get":
            if not params.todo_id:
                return {"success": False, "error": "todo_id is required for get action"}
            
            todos = _parse_todos_file(file_path)
            todo = next((t for t in todos if t.id == params.todo_id), None)
            
            if not todo:
                return {"success": False, "error": f"Todo not found: {params.todo_id}"}
            
            return {
                "success": True,
                "todo": todo.to_dict(),
            }
        
        elif params.action == "create":
            if not params.title:
                return {"success": False, "error": "title is required for create action"}
            
            todos = _parse_todos_file(file_path)
            
            final_remind_at = params.remind_at
            if params.due_at and not params.remind_at:
                try:
                    due_time = datetime.fromisoformat(params.due_at)
                    remind_time = due_time - timedelta(minutes=5)
                    final_remind_at = remind_time.isoformat()
                except Exception:
                    final_remind_at = ""
            
            new_todo = TodoItem(
                id=str(uuid.uuid4())[:8],
                title=params.title,
                status=TodoStatus(params.status) if params.status else TodoStatus.PENDING,
                priority=TodoPriority(params.priority) if params.priority else TodoPriority.MEDIUM,
                due_at=params.due_at,
                remind_at=final_remind_at,
                created_by=params.created_by or _ctx_created_by.get(),
                description=params.description or "",
            )
            
            todos.append(new_todo)
            _write_todos_file(file_path, todos)
            
            logger.info(f"Created todo: {new_todo.id} in channel {cid}")
            
            return {
                "success": True,
                "todo": new_todo.to_dict(),
                "message": f"Todo created: {params.title}",
            }
        
        elif params.action == "update":
            if not params.todo_id:
                return {"success": False, "error": "todo_id is required for update action"}
            
            todos = _parse_todos_file(file_path)
            todo = next((t for t in todos if t.id == params.todo_id), None)
            
            if not todo:
                return {"success": False, "error": f"Todo not found: {params.todo_id}"}
            
            if params.title is not None:
                todo.title = params.title
            if params.status is not None:
                todo.status = TodoStatus(params.status)
            if params.priority is not None:
                todo.priority = TodoPriority(params.priority)
            if params.due_at is not None:
                todo.due_at = params.due_at
            if params.remind_at is not None:
                todo.remind_at = params.remind_at
            if params.created_by is not None:
                todo.created_by = params.created_by
            if params.description is not None:
                todo.description = params.description
            
            todo.update_at = datetime.now(timezone.utc).isoformat()
            
            _write_todos_file(file_path, todos)
            
            logger.info(f"Updated todo: {params.todo_id} in channel {cid}")
            
            return {
                "success": True,
                "todo": todo.to_dict(),
                "message": f"Todo updated: {todo.title}",
            }
        
        elif params.action == "delete":
            if not params.todo_id:
                return {"success": False, "error": "todo_id is required for delete action"}
            
            todos = _parse_todos_file(file_path)
            todo = next((t for t in todos if t.id == params.todo_id), None)
            
            if not todo:
                return {"success": False, "error": f"Todo not found: {params.todo_id}"}
            
            todos = [t for t in todos if t.id != params.todo_id]
            _write_todos_file(file_path, todos)
            
            logger.info(f"Deleted todo: {params.todo_id} from channel {cid}")
            
            return {
                "success": True,
                "message": f"Todo deleted: {todo.title}",
            }
        
        elif params.action == "search":
            if not params.query:
                return {"success": False, "error": "query is required for search action"}
            
            todos = _parse_todos_file(file_path)
            query_lower = params.query.lower()
            
            matched = [
                t for t in todos
                if query_lower in t.title.lower() or query_lower in t.description.lower()
            ]
            
            return {
                "success": True,
                "channel_id": cid,
                "query": params.query,
                "todos": [t.to_dict() for t in matched],
                "count": len(matched),
            }
        
        else:
            return {
                "success": False,
                "error": f"Unknown action: {params.action}. Valid actions: list, get, create, update, delete, search",
            }
    
    except Exception as e:
        logger.error(f"user_todos failed: {e}")
        return {
            "success": False,
            "error": str(e),
        }


def get_decorated_tools() -> List:
    """获取使用 @tool 装饰器的工具列表"""
    return [user_todos]
