"""WebUI 发布目录与启动注入兼容实现（首期仅支持 agentserver 域）。"""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path


def desktop_product_root():
    return None


def desktop_publication_session():
    return None


def webui_publication_dir(workspace):
    return Path(workspace) / "webui" / "releases"


def publication_lock(publication):
    del publication
    return nullcontext()


def read_current_publication(publication):
    del publication
    return {}


def read_publication_entries(publication, path):
    del publication, path
    return []
