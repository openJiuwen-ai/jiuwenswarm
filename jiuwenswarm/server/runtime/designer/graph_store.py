# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persistence for Designer execution graphs and run state.

Storage layout under ``get_agent_root_dir()/designer/``:

- ``graphs/{graph_id}.json`` — domain graph (schema_version designer-execution-graph.v1)
- ``runs/{run_id}.json`` — run state (schema_version designer-execution-run.v1)
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from filelock import FileLock

from jiuwenswarm.common.schema.designer_graph import (
    DesignerExecutionGraph,
    DesignerExecutionRun,
    DesignerGraphValidationError,
    normalize_execution_graph,
    normalize_execution_run,
    apply_incoming_layouts,
    preserve_nodes_added_since,
    preserve_node_output_refs,
    storage_component,
    utc_now_ms,
)
from jiuwenswarm.common.paths import get_agent_root_dir

logger = logging.getLogger(__name__)

_STORE_LOCK = threading.Lock()


def _designer_root() -> Path:
    from jiuwenswarm.common.paths import get_designer_dir

    root = get_designer_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _graphs_dir() -> Path:
    path = _designer_root() / "graphs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _runs_dir() -> Path:
    path = _designer_root() / "runs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _record_path(directory: Path, storage_id: str) -> Path | None:
    """``directory/{storage_id}.json`` when the id cannot leave ``directory``."""
    component = storage_component(storage_id)
    if component is None:
        return None
    root = directory.resolve()
    path = root / f"{component}.json"
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return None
    if resolved.parent != root:
        return None
    return path


def _replace_with_retry(src: Path, dst: Path, max_attempts: int = 10) -> None:
    """``os.replace`` retry: a virus scanner or indexer briefly holding the
    destination open raises Windows ``PermissionError`` ([WinError 5]) on an
    otherwise-healthy file; retrying rides out the window instead of failing
    the save outright. ``max_attempts`` is the total attempt count (including
    the first), not a retry count; always tries at least once. Mirrors
    ``common/config.py::_atomic_replace``.
    """
    for attempt in range(max(1, max_attempts)):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == max(1, max_attempts) - 1:
                raise
            time.sleep(0.002 * (attempt + 1))


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        handle.flush()
        os.fsync(handle.fileno())
    _replace_with_retry(tmp_path, path)
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _read_json(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"expected object JSON in {path}")
    return data


def reload_graph_inplace(graph: dict[str, Any] | None) -> bool:
    """Replace ``graph`` with the copy last saved from the canvas.

    Node agents keep the dict they were started with. Canvas edits land in the
    store file, so tools re-read that file into the same dict before they run.
    """
    if not isinstance(graph, dict):
        return False
    graph_id = str(graph.get("graph_id") or "").strip()
    if not graph_id:
        return False
    fresh = DesignerGraphStore().get_graph(graph_id)
    if not isinstance(fresh, dict):
        return False
    graph.clear()
    graph.update(fresh)
    return True


def preserve_expanded_shot_nodes(incoming, existing):
    """A stale bootstrap save must retain uploads attached to expanded shots."""
    from jiuwenswarm.common.schema.designer_graph import (
        is_concat_video_source, node_pipeline, preserve_expanded_shot_nodes as preserve_expansion,
    )
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import isolate_generated_clips

    restored = preserve_expansion(incoming, existing)
    if restored is incoming or not existing:
        return restored
    nodes = {node["id"]: node for node in restored["nodes"]}
    edges = restored["edges"]
    pairs = {(edge["source"], edge["target"]) for edge in edges}
    for edge in existing.get("edges") or []:
        source, target = edge["source"], edge["target"]
        if (source, target) in pairs or target not in nodes or not is_concat_video_source(nodes.get(source)):
            continue
        if node_pipeline(nodes[target]) != "clip" or node_pipeline(nodes[source]) in {"clip", "compose"}:
            continue
        edges.append(dict(edge))
        pairs.add((source, target))
        inputs = nodes[target].setdefault("config", {}).setdefault("inputs", [])
        if source not in inputs:
            inputs.append(source)
    isolate_generated_clips(restored)
    return restored


def _production_graph(raw):
    from jiuwenswarm.server.runtime.designer.pipeline.storyboard_inputs import reconcile_storyboard_inputs

    graph = normalize_execution_graph(raw)
    from jiuwenswarm.server.runtime.designer.handlers.text_nodes import parse_storyboard_shots, sync_shot_nodes_from_storyboard_markdown

    approved = (graph.get("metadata") or {}).get("approved_storyboard")
    if approved and not graph["metadata"].get("structured_storyboard") and parse_storyboard_shots(approved):
        sync_shot_nodes_from_storyboard_markdown(graph, approved, refresh_drafts=False)
    else:
        reconcile_storyboard_inputs(graph)
    return graph


class DesignerGraphStore:
    """File-backed store for Designer graphs and execution runs."""

    @staticmethod
    def update_existing(graph_id, update):
        """Read, compare and patch the latest graph in a single store transaction."""
        path = _record_path(_graphs_dir(), graph_id)
        if path is None:
            return None
        with _STORE_LOCK, FileLock(str(path) + ".lock"):
            if not path.is_file():
                return None
            graph = _production_graph(_read_json(path))
            if not update(graph):
                return graph
            graph = _production_graph(graph)
            graph["updated_at"] = utc_now_ms()
            _atomic_write_json(path, dict(graph))
            return graph

    @staticmethod
    def save_graph(
        graph: DesignerExecutionGraph, *, layout_only: bool = False, reference_upload: bool = False
    ) -> DesignerExecutionGraph:
        normalized = normalize_execution_graph(graph)
        path = _record_path(_graphs_dir(), normalized["graph_id"])
        if path is None:
            raise DesignerGraphValidationError("graph_id must not contain path separators")
        with _STORE_LOCK, FileLock(str(path) + ".lock"):
            if path.is_file():
                try:
                    existing = normalize_execution_graph(_read_json(path))
                except (ValueError, OSError):
                    existing = None
                if existing is not None:
                    if layout_only:
                        normalized = apply_incoming_layouts(normalized, existing)
                    else:
                        normalized = preserve_expanded_shot_nodes(normalized, existing)
                        normalized = preserve_nodes_added_since(normalized, existing)
                        normalized = preserve_node_output_refs(normalized, existing)
                        # Only the guarded selection/publish transaction owns
                        # an active media attempt. Older whole-graph saves may
                        # still carry useful edits to other nodes.
                        before = {n["id"]: n for n in existing.get("nodes") or []}
                        for n in normalized.get("nodes") or []:
                            old = before.get(n["id"], {})
                            old_cfg = old.get("config") or {}
                            attempt = old_cfg.get("selected_media_attempt")
                            if not attempt:
                                continue
                            cfg = n.setdefault("config", {})
                            if cfg.get("selected_media_attempt") != attempt:
                                cfg["selected_media_attempt"] = attempt
                                for key in ("submitted_request", "render_observation", "last_wan_prompt",
                                            "reference_binding", "reference_manifest", "regenerate_packet"):
                                    if key in old_cfg:
                                        cfg[key] = old_cfg[key]
                                if old.get("output_ref"):
                                    n["output_ref"] = old["output_ref"]
                            if old_cfg.get("superseded_media"):
                                cfg["superseded_media"] = old_cfg["superseded_media"]
                        from jiuwenswarm.server.runtime.designer.user_references import (
                            reapply_user_reference_routes,
                            reconcile_user_reference_removals,
                        )

                        reconcile_user_reference_removals(normalized, existing, reference_upload=reference_upload)
                        normalized = reapply_user_reference_routes(normalized, existing) or normalized
            normalized["updated_at"] = utc_now_ms()
            normalized = _production_graph(normalized)
            _atomic_write_json(path, dict(normalized))
        return normalized

    @staticmethod
    def get_graph(graph_id: str) -> DesignerExecutionGraph | None:
        path = _record_path(_graphs_dir(), str(graph_id or ""))
        if path is None or not path.is_file():
            return None
        with _STORE_LOCK:
            try:
                raw = _read_json(path)
            except (OSError, ValueError) as exc:
                logger.warning("Failed to read designer graph %s: %s", graph_id, exc)
                return None
        try:
            return _production_graph(raw)
        except DesignerGraphValidationError as exc:
            logger.warning("Invalid designer graph %s: %s", graph_id, exc)
            return None

    @staticmethod
    def list_graphs(project_id: str | None = None) -> list[DesignerExecutionGraph]:
        wanted = str(project_id or "").strip()
        graphs: list[DesignerExecutionGraph] = []
        with _STORE_LOCK:
            for path in sorted(_graphs_dir().glob("*.json")):
                try:
                    raw = _read_json(path)
                    graph = _production_graph(raw)
                except ValueError:
                    continue
                if wanted and graph.get("project_id") != wanted:
                    continue
                graphs.append(graph)
        graphs.sort(key=lambda item: int(item.get("updated_at") or 0), reverse=True)
        return graphs

    def list_graphs_for_project(self, project_id: str) -> list[DesignerExecutionGraph]:
        project_id = str(project_id or "").strip()
        if not project_id:
            return []
        return self.list_graphs(project_id)

    def get_latest_graph_for_session(
        self, session_id: str
    ) -> DesignerExecutionGraph | None:
        """The session's freshest graph (one design session owns one graph).

        The chat path resolves the graph to bind from the session id alone —
        the context registry is in-process state that a server restart clears,
        the store is durable.
        """
        session_id = str(session_id or "").strip()
        if not session_id:
            return None
        for graph in self.list_graphs():
            if str((graph.get("metadata") or {}).get("session_id") or "") == session_id:
                return graph
        return None

    @staticmethod
    def delete_graph(graph_id: str) -> bool:
        """Delete a graph created by an uncommitted workspace transaction."""
        path = _record_path(_graphs_dir(), str(graph_id or ""))
        if path is None:
            return False
        with _STORE_LOCK:
            try:
                path.unlink()
            except FileNotFoundError:
                return False
        return True

    @staticmethod
    def save_run(run: DesignerExecutionRun) -> DesignerExecutionRun:
        normalized = normalize_execution_run(run)
        normalized["updated_at"] = utc_now_ms()
        path = _record_path(_runs_dir(), normalized["run_id"])
        if path is None:
            raise DesignerGraphValidationError("run_id must not contain path separators")
        with _STORE_LOCK:
            _atomic_write_json(path, dict(normalized))
        return normalized

    @staticmethod
    def get_run(run_id: str) -> DesignerExecutionRun | None:
        path = _record_path(_runs_dir(), str(run_id or ""))
        if path is None or not path.is_file():
            return None
        with _STORE_LOCK:
            try:
                raw = _read_json(path)
            except (OSError, ValueError) as exc:
                logger.warning("Failed to read designer run %s: %s", run_id, exc)
                return None
        try:
            return normalize_execution_run(raw)
        except DesignerGraphValidationError as exc:
            logger.warning("Invalid designer run %s: %s", run_id, exc)
            return None

    @staticmethod
    def get_latest_run_for_graph(graph_id: str) -> DesignerExecutionRun | None:
        graph_id = str(graph_id or "").strip()
        if not graph_id:
            return None
        latest: DesignerExecutionRun | None = None
        latest_ts = -1
        with _STORE_LOCK:
            for path in _runs_dir().glob("*.json"):
                try:
                    raw = _read_json(path)
                    run = normalize_execution_run(raw)
                except ValueError:
                    continue
                if run.get("graph_id") != graph_id:
                    continue
                ts = int(run.get("updated_at") or 0)
                if ts >= latest_ts:
                    latest = run
                    latest_ts = ts
        return latest

    @staticmethod
    def latest_runs_by_graph() -> dict[str, DesignerExecutionRun]:
        """Latest run per graph in one scan over the run files.

        List views need the latest run of every graph at once; calling
        ``get_latest_run_for_graph`` per graph re-parses every run file each
        time (O(graphs x runs)).
        """
        latest: dict[str, DesignerExecutionRun] = {}
        with _STORE_LOCK:
            for path in _runs_dir().glob("*.json"):
                try:
                    run = normalize_execution_run(_read_json(path))
                except ValueError:
                    continue
                graph_id = str(run.get("graph_id") or "")
                if not graph_id:
                    continue
                held = latest.get(graph_id)
                if held is None or int(run.get("updated_at") or 0) >= int(held.get("updated_at") or 0):
                    latest[graph_id] = run
        return latest
