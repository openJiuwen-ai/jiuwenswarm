# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Compose node handler: concatenate per-shot clip videos into one film."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

from jiuwenswarm.common.schema.designer_graph import (
    NODE_ROLE_BRIEF,
    NODE_ROLE_CLIP,
    NODE_STATUS_COMPLETED,
    NODE_TYPE_AUDIO,
    NODE_TYPE_VIDEO,
    AssetRef,
    DesignerGraphNode,
    compose_audio_source_ids,
    node_pipeline,
    node_clip_index,
    video_concat_source_ids,
)
from jiuwenswarm.server.runtime.designer.ffmpeg_runner import (
    ENCODE_TIMEOUT_S,
    PROBE_TIMEOUT_S,
    FfmpegCancelled,
    run_ffmpeg,
    run_off_loop,
)
from jiuwenswarm.server.runtime.designer.handlers import common as handler_io
from jiuwenswarm.server.runtime.designer.handlers.audio_nodes import (
    is_silent_music_placeholder,
)
from jiuwenswarm.server.runtime.designer.handlers.common import role_output_text
from jiuwenswarm.server.runtime.designer.handlers.types import (
    NodeExecutionContext,
    NodeResult,
    thread_snapshot,
)
from jiuwenswarm.server.runtime.designer.music_align import align_music
from jiuwenswarm.server.runtime.designer.music_cues import (
    CueSheet,
    bpm_range,
    build_cue_sheet,
    storyboard_emotions,
)

logger = logging.getLogger(__name__)

_VIDEO_SUFFIXES = {".mp4", ".webm", ".mov", ".m4v"}


def _stream(text: str, kind: str) -> list[str]:
    label = kind + ": "
    return next((line.partition(label)[2].replace(",", " ").split()
                 for line in text.splitlines() if label in line and "Stream #" in line), [])


def _dimensions(tokens: list[str]) -> str:
    for token in tokens:
        width, _, height = token.partition("x")
        if 2 <= len(width) <= 5 and 2 <= len(height) <= 5 and width.isdecimal() and height.isdecimal():
            return token
    return ""


def _find_ffmpeg() -> str:
    env = str(os.environ.get("FFMPEG_BINARY") or os.environ.get("FFMPEG_PATH") or "").strip()
    if env and Path(env).is_file():
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        exe = str(imageio_ffmpeg.get_ffmpeg_exe() or "").strip()
        if exe and Path(exe).is_file():
            return exe
    except Exception:
        logger.debug("imageio_ffmpeg is not available", exc_info=True)
    raise RuntimeError("未找到 ffmpeg，无法合并视频片段。请安装 ffmpeg 或 imageio-ffmpeg。")


def _run_ffmpeg(
    ffmpeg: str, args: list[str], *, timeout: float = ENCODE_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
    return run_ffmpeg([ffmpeg, *args], timeout=timeout)


def _probe_text(ffmpeg: str, path: Path) -> str:
    """``ffmpeg -i`` stream report for ``path`` (ffmpeg prints it on stderr)."""
    probed = _run_ffmpeg(ffmpeg, ["-i", str(path.resolve())], timeout=PROBE_TIMEOUT_S)
    return f"{probed.stderr or ''}\n{probed.stdout or ''}"


def _concat_file_line(path: Path) -> str:
    posix = path.resolve().as_posix().replace("'", r"'\s'")
    return f"file '{posix}'"


def _video_size(ffmpeg: str, path: Path) -> tuple[int, int] | None:
    text = _probe_text(ffmpeg, path)
    size = _dimensions(_stream(text, "Video"))
    if not size:
        return None
    width, height = map(int, size.split("x"))
    return width - (width % 2), height - (height % 2)


def _output_ok(dest: Path) -> bool:
    return dest.is_file() and dest.stat().st_size > 0


_MIN_CLIP_BYTES = 512
_MIN_CLIP_DURATION_SEC = 0.4


def _clip_video_usable(path: Path, *, ffmpeg: str | None = None) -> bool:
    """True when path is a real playable clip (not an empty/0:00 stub)."""
    try:
        if not path.is_file() or path.suffix.lower() not in _VIDEO_SUFFIXES:
            return False
        if path.stat().st_size < _MIN_CLIP_BYTES:
            return False
        # Image→mp4 freezes are never acceptable film inputs on the quality path.
        if "designer_clip_image_" in path.name.lower():
            return False
    except OSError:
        return False
    probe_bin = ffmpeg
    if not probe_bin:
        try:
            probe_bin = _find_ffmpeg()
        except RuntimeError:
            # No ffmpeg: accept by size only (tests / broken env).
            return True
    duration = _media_duration_seconds(probe_bin, path)
    # Explicit 0:00 / near-empty → reject. Unreadable probe (None) kept if size ok
    # so tiny unit-test stubs and exotic containers still work.
    if duration is not None and duration < _MIN_CLIP_DURATION_SEC:
        return False
    return True


def _probe_has_audio(ffmpeg: str, path: Path) -> bool:
    return "Audio:" in _probe_text(ffmpeg, path)


def _try_concat_copy(ffmpeg: str, paths: list[Path], dest: Path) -> bool:
    handle, list_name = tempfile.mkstemp(prefix="designer_concat_", suffix=".txt")
    os.close(handle)
    list_path = Path(list_name)
    try:
        list_path.write_text(
            "\n".join(_concat_file_line(path) for path in paths) + "\n",
            encoding="utf-8",
        )
        # AAC priming packets at hard cuts overlap when copied. Preserve the video,
        # decode each audio track separately, and encode a single sample timeline.
        args = ["-y", "-f", "concat", "-safe", "0", "-i", str(list_path)]
        if _probe_has_audio(ffmpeg, paths[0]):
            filters = []
            for i, path in enumerate(paths, 1):
                duration = _media_duration_seconds(ffmpeg, path)
                if not duration or not _probe_has_audio(ffmpeg, path):
                    return False
                args.extend(["-i", str(path.resolve())])
                filters.append(f"[{i}:a:0]aresample=48000,apad,atrim=duration={duration:.6f},asetpts=N/SR/TB[a{i}]")
            inputs = "".join(f"[a{i}]" for i in range(1, len(paths) + 1))
            filters.append(f"{inputs}concat=n={len(paths)}:v=0:a=1[a]")
            args.extend(["-filter_complex", ";".join(filters), "-map", "0:v:0", "-map", "[a]",
                         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k"])
        else:
            args.extend(["-c", "copy"])
        copied = _run_ffmpeg(ffmpeg, [*args, str(dest)])
        if copied.returncode == 0 and _output_ok(dest):
            return True
        logger.warning("ffmpeg concat failed: %s", (copied.stderr or copied.stdout or "")[:800])
        dest.unlink(missing_ok=True)
        return False
    finally:
        list_path.unlink(missing_ok=True)


def _concat_filter(ffmpeg: str, paths: list[Path], dest: Path) -> None:
    width, height = _video_size(ffmpeg, paths[0]) or (1280, 720)
    inputs: list[str] = ["-y"]
    filters: list[str] = []
    has_audio = [_probe_has_audio(ffmpeg, path) for path in paths]
    any_audio = any(has_audio)
    for index, path in enumerate(paths):
        inputs.extend(["-i", str(path.resolve())])
        filters.append(
            f"[{index}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,fps=24[v{index}]"
        )
        if any_audio:
            if has_audio[index]:
                filters.append(
                    f"[{index}:a]aformat=sample_fmts=fltp:sample_rates=44100:"
                    f"channel_layouts=stereo,asetpts=N/SR/TB[a{index}]"
                )
            else:
                dur = _media_duration_seconds(ffmpeg, path) or 1.0
                filters.append(
                    f"anullsrc=channel_layout=stereo:sample_rate=44100:duration={dur:.3f},"
                    f"aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo"
                    f"[a{index}]"
                )
    joined_v = "".join(f"[v{index}]" for index in range(len(paths)))
    if any_audio:
        # concat wants each segment's streams together: [v0][a0][v1][a1]...
        joined_va = "".join(f"[v{index}][a{index}]" for index in range(len(paths)))
        filters.append(
            f"{joined_va}concat=n={len(paths)}:v=1:a=1[v][a]"
        )
        map_args = ["-map", "[v]", "-map", "[a]", "-c:a", "aac", "-b:a", "192k"]
    else:
        filters.append(f"{joined_v}concat=n={len(paths)}:v=1:a=0[v]")
        map_args = ["-map", "[v]", "-an"]
    encoded = _run_ffmpeg(
        ffmpeg,
        [
            *inputs,
            "-filter_complex",
            ";".join(filters),
            *map_args,
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(dest),
        ],
    )
    if encoded.returncode != 0 or not _output_ok(dest):
        detail = (encoded.stderr or encoded.stdout or "").strip()[:800]
        raise RuntimeError(f"合并视频片段失败：{detail or 'ffmpeg concat error'}")


def concatenate_clip_videos(paths: list[Path], dest: Path) -> Path:
    """Join shot clips in order (clip 1, clip 2, ...). Tests monkeypatch this function."""
    if not paths:
        raise RuntimeError("没有可合并的视频片段")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if len(paths) == 1:
        shutil.copyfile(paths[0], dest)
        return dest.resolve()

    ffmpeg = _find_ffmpeg()
    # Stream copy of mismatched inputs (e.g. a user upload after the shots) can exit 0 with a broken film.
    signatures = {_stream_signature(ffmpeg, path) for path in paths}
    copy_safe = len(signatures) == 1
    if copy_safe and _try_concat_copy(ffmpeg, paths, dest):
        return dest.resolve()
    _concat_filter(ffmpeg, paths, dest)
    return dest.resolve()


def _stream_signature(ffmpeg: str, path: Path) -> tuple[str, str, str, str] | None:
    """Video codec / size / fps and audio codec, as printed by ``ffmpeg -i``; None when unreadable."""
    return _parse_streams(_probe_text(ffmpeg, path))


def _parse_streams(text: str) -> tuple[str, str, str, str] | None:
    video = _stream(text, "Video")
    audio = _stream(text, "Audio")
    size = _dimensions(video)
    if not size or "fps" not in video:
        return None
    fps = video[video.index("fps") - 1]
    if not fps.replace(".", "", 1).isdecimal():
        return None
    return video[0], size, fps, audio[0] if audio else ""


def _video_path_from_ref(ref: object, *, ffmpeg: str | None = None) -> Path | None:
    if not isinstance(ref, dict):
        return None
    uri = str(ref.get("uri") or "")
    # Never treat markdown / text stubs as video inputs for compose.
    low = uri.lower()
    if any(low.endswith(suf) for suf in (".md", ".markdown", ".txt", ".json", ".html")):
        return None
    mime = str(ref.get("mime_type") or "").lower()
    if mime.startswith("text/") or "markdown" in mime:
        return None
    path = handler_io.path_from_uri(uri)
    if path is not None and _clip_video_usable(path, ffmpeg=ffmpeg):
        return path.resolve()
    return None


def _video_from_state(state: dict, *, require_completed: bool = True) -> Path | None:
    if require_completed:
        status = str(state.get("status") or "").strip().lower()
        if status not in {"completed", "complete", "done", "success"}:
            return None
    candidates: list[object] = []
    # Prefer committed outputs — never assemble film from in-flight candidates.
    for key in ("output_ref",):
        primary = state.get(key)
        if primary is not None:
            candidates.append(primary)
    for key in ("output_refs",):
        for ref in state.get(key) or []:
            if ref is not None:
                candidates.append(ref)
    for ref in candidates:
        path = _video_path_from_ref(ref)
        if path is not None:
            return path
    return None


def _workspace_clip_videos(run_id: str) -> list[Path]:
    """Fallback: clip mp4s already on disk for this run (state lag / early compose)."""
    root = handler_io.get_agent_workspace_dir()
    if not root.is_dir():
        return []
    rid = str(run_id or "").strip()
    found: list[Path] = []
    patterns = (
        f"designer_clip_{rid}*.mp4",
        f"*{rid}*clip*.mp4",
    )
    # Never treat image→mp4 freezes or unrelated generated_*.mp4 as film inputs.
    for pattern in patterns:
        for path in sorted(root.glob(pattern)):
            if (
                path.is_file()
                and _clip_video_usable(path)
                and "compose" not in path.name.lower()
            ):
                resolved = path.resolve()
                if resolved not in found:
                    found.append(resolved)
    return found


def _audio_path_from_ref(ref: dict | None) -> Path | None:
    if not isinstance(ref, dict):
        return None
    uri = str(ref.get("uri") or "").strip()
    if not uri:
        return None
    try:
        from urllib.parse import unquote, urlparse

        parsed = urlparse(uri)
        raw = unquote(parsed.path or "")
        if raw.startswith("/") and len(raw) > 2 and raw[2] == ":":
            raw = raw[1:]
        path = Path(raw) if uri.startswith("file:") else Path(uri)
    except Exception:  # noqa: BLE001
        return None
    audio_ext = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
    if path.is_file() and path.suffix.lower() in audio_ext and path.stat().st_size > 64:
        return path.resolve()
    return None


def compose_predecessor_media_ready(
    graph: dict,
    run: dict,
    member_id: str,
) -> bool:
    """True when a compose-required clip/audio node has a real on-disk media file."""
    nid = str(member_id or "").strip()
    if not nid:
        return False
    states = (run or {}).get("node_states") if isinstance(run, dict) else {}
    state = states.get(nid) if isinstance(states, dict) else None
    if not isinstance(state, dict):
        return False
    status = str(state.get("status") or "").strip().lower()
    if status not in {
        str(NODE_STATUS_COMPLETED).lower(),
        "completed",
        "complete",
        "done",
        "success",
    }:
        return False
    by_id = {
        str(n.get("id") or ""): n
        for n in ((graph or {}).get("nodes") or [])
        if isinstance(n, dict)
    }
    node = by_id.get(nid) or {}
    role = str(node_pipeline(node) or "").strip().lower()
    if (
        node.get("type") == NODE_TYPE_AUDIO
        or role in {"speech", "music", "tts", "audio", "audio_bed"}
        or nid.startswith(("n_speech", "n_music", "n_tts", "n_audio"))
    ):
        refs: list[object] = []
        primary = state.get("output_ref")
        if primary is not None:
            refs.append(primary)
        for ref in state.get("output_refs") or []:
            if ref is not None:
                refs.append(ref)
        return any(_audio_path_from_ref(ref if isinstance(ref, dict) else None) for ref in refs)
    # Clips (and unknown media feeding compose) need a playable video file.
    return _video_from_state(state, require_completed=True) is not None


def compose_predecessors_missing_media(
    graph: dict,
    run: dict,
    member_ids: list[str],
) -> list[str]:
    """The ``member_ids`` that still have no real media file on disk (blocking probes)."""
    return [nid for nid in member_ids if not compose_predecessor_media_ready(graph, run, nid)]


def composition_clips(ctx: NodeExecutionContext) -> list[dict]:
    """Resolve the composition's ordered shots; old graphs retain implicit inclusion."""
    clips = sorted(
        [node for node in (ctx.graph.get("nodes") or []) if node_pipeline(node) == NODE_ROLE_CLIP],
        key=node_clip_index,
    )
    # Prefer edged clips when present, but never drop other completed clips.
    pred_ids = {
        str(e.get("source") or "")
        for e in (ctx.graph.get("edges") or [])
        if str(e.get("target") or "") == str(ctx.node_id or "")
    }
    compose = next((n for n in ctx.graph.get("nodes", []) if n.get("id") == ctx.node_id), {})
    cfg = compose.get("config") or {}
    if "required_clip_ids" in cfg:
        indexed = {n["id"]: n for n in clips}
        requested = cfg["required_clip_ids"]
        if not isinstance(requested, list) or not requested or any(
            not isinstance(nid, str) or nid not in indexed or nid not in pred_ids for nid in requested
        ) or len(requested) != len(set(requested)):
            raise RuntimeError("Composition requires an ordered list of connected shot clips.")
        return [indexed[nid] for nid in requested] + [
            n for n in clips if n["id"] in pred_ids and n["id"] not in requested
        ]
    if pred_ids:
        edged = [n for n in clips if str(n.get("id") or "") in pred_ids]
        extras = [n for n in clips if str(n.get("id") or "") not in pred_ids]
        clips = [*edged, *extras] if edged else clips
    return clips


def collect_clip_video_paths(ctx: NodeExecutionContext) -> list[Path]:
    """Collect and verify every required shot before publishing a composition."""
    states = (ctx.run or {}).get("node_states") or {}
    clips = composition_clips(ctx)
    paths: list[Path] = []
    missing: list[str] = []

    for node in clips:
        node_id = str(node.get("id") or "")
        state = states.get(node_id) or {}
        if not isinstance(state, dict):
            state = {}
        path = _video_from_state(state, require_completed=True)
        if path is None:
            missing.append(node_id or f"shot {node_clip_index(node)}")
            continue
        paths.append(path)

    if missing:
        raise RuntimeError(
            "以下视频片段尚未生成，无法成片（全部镜头必须进入成片）："
            + "、".join(missing)
        )
    return [*paths, *_connected_extra_video_paths(ctx, paths)]


def _connected_extra_video_paths(ctx: NodeExecutionContext, taken: list[Path]) -> list[Path]:
    """Non-clip videos wired into this node (e.g. user uploads), appended after the shots in wiring order."""
    by_id = {
        str(node.get("id") or ""): node
        for node in (ctx.graph.get("nodes") or [])
        if isinstance(node, dict)
    }
    seen = {str(path.resolve()) for path in taken}
    extras: list[Path] = []
    for source_id in video_concat_source_ids(ctx.graph, str(ctx.node_id or "")):
        node = by_id.get(source_id) or {}
        if node_pipeline(node) == NODE_ROLE_CLIP or source_id.startswith("n_clip"):
            continue
        found = handler_io.node_output_video_paths(ctx, source_id)
        if not found:
            logger.warning("compose skipped wired video %s: no video file", source_id)
            continue
        for path in found:
            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            extras.append(path)
    return extras


def _collect_role_audio_paths(ctx: NodeExecutionContext, roles: set[str]) -> list[Path]:
    """Collect real audio files directly connected to this compose node."""
    by_id = {
        str(node.get("id") or ""): node
        for node in ctx.graph.get("nodes") or []
    }
    found: list[Path] = []
    for nid in compose_audio_source_ids(ctx.graph, str(ctx.node_id or "")):
        node = by_id[nid]
        role = node_pipeline(node) or str(node.get("type") or "")
        if role not in roles:
            continue
        for path in handler_io.node_output_audio_paths(ctx, nid):
            if path.stat().st_size > 64:
                found.append(path)
                break
    return found


def _film_has_supplied_music(ctx: NodeExecutionContext) -> bool:
    """Only a wired music/audio node may trigger clip-audio preparation."""
    return any(
        not is_silent_music_placeholder(path)
        for path in _collect_role_audio_paths(ctx, {"music", NODE_TYPE_AUDIO})
    )


def _clip_audio_requests(ctx: NodeExecutionContext) -> dict[Path, bool]:
    """Each clip file, and whether its shot asked the video model for dialogue audio."""
    from jiuwenswarm.server.runtime.designer.audio_locks import (
        resolve_video_audio_request,
    )

    graph = ctx.graph if isinstance(ctx.graph, dict) else {}
    meta = graph.get("metadata") if isinstance(graph.get("metadata"), dict) else {}
    states = (ctx.run or {}).get("node_states") or {}
    found: dict[Path, bool] = {}
    for node in graph.get("nodes") or []:
        if not isinstance(node, dict) or node_pipeline(node) != NODE_ROLE_CLIP:
            continue
        state = states.get(str(node.get("id") or ""))
        path = _video_from_state(state) if isinstance(state, dict) else None
        if path is None:
            continue
        cfg = node.get("config") if isinstance(node.get("config"), dict) else {}
        found[path] = resolve_video_audio_request(cfg, meta)[0]
    return found


_DROP_AUDIO_ARGS = ("-an",)
_SPEECH_BAND_ARGS = (
    "-map",
    "0:a:0",
    "-af",
    "highpass=f=150,lowpass=f=4000",
    "-c:a",
    "aac",
    "-b:a",
    "192k",
)


def _rewrite_clip_audio(
    ffmpeg: str, path: Path, dest: Path, audio_args: tuple[str, ...]
) -> Path:
    """Copy of ``path`` with the same video and rewritten audio; ``path`` itself when ffmpeg fails."""
    rewritten = _run_ffmpeg(
        ffmpeg,
        ["-y", "-i", str(path.resolve()), "-map", "0:v:0", "-c:v", "copy", *audio_args, str(dest)],
    )
    if rewritten.returncode != 0 or not _output_ok(dest):
        logger.warning(
            "compose could not rewrite clip audio: %s",
            (rewritten.stderr or rewritten.stdout or "")[:800],
        )
        dest.unlink(missing_ok=True)
        return path
    return dest.resolve()


def _clips_for_supplied_music(
    ctx: NodeExecutionContext, paths: list[Path], scratch: Path
) -> list[Path]:
    """Under a supplied score, a clip only keeps the dialogue it asked for.

    Video models add their own music to clips (MiniMax always returns audio), which
    would otherwise play on top of the user's track. A clip without dialogue loses
    its audio; a dialogue clip keeps only the speech band, because its dialogue and
    the model's music share one track. Other videos wired into compose are untouched.
    """
    if not _film_has_supplied_music(ctx):
        return paths
    requests = _clip_audio_requests(ctx)
    if not requests:
        return paths
    try:
        ffmpeg = _find_ffmpeg()
    except RuntimeError:
        return paths
    inputs: list[Path] = []
    for index, path in enumerate(paths):
        if path in requests and _probe_has_audio(ffmpeg, path):
            path = _rewrite_clip_audio(
                ffmpeg,
                path,
                scratch / f"clip_{index}{path.suffix}",
                _SPEECH_BAND_ARGS if requests[path] else _DROP_AUDIO_ARGS,
            )
        inputs.append(path)
    return inputs


def _mix_audio_tracks(
    ffmpeg: str, tracks: list[Path], dest: Path, duration: float
) -> Path | None:
    """Amix speech + music (+ optional bed) to a single AAC bed of film length."""
    if not tracks:
        return None
    seconds = max(1.0, float(duration))
    dest = Path(dest).with_suffix(".m4a")
    dest.parent.mkdir(parents=True, exist_ok=True)
    args: list[str] = ["-y"]
    for track in tracks:
        args.extend(["-i", str(track.resolve())])
    n = len(tracks)
    # Loud enough to hear; speech slightly above music.
    filters = []
    for i in range(n):
        vol = 0.85 if i == 0 and n > 1 else 0.55
        filters.append(
            f"[{i}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"volume={vol},atrim=0:{seconds},apad=whole_dur={seconds}[a{i}]"
        )
    mix_ins = "".join(f"[a{i}]" for i in range(n))
    filters.append(
        f"{mix_ins}amix=inputs={n}:duration=longest:dropout_transition=0,"
        f"loudnorm=I=-16:TP=-1.5:LRA=11,afade=t=in:st=0:d=0.4,"
        f"afade=t=out:st={max(0.0, seconds - 0.8)}:d=0.7[out]"
    )
    args.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[out]",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-t",
            f"{seconds:.2f}",
            str(dest),
        ]
    )
    mixed = _run_ffmpeg(ffmpeg, args)
    if mixed.returncode != 0 or not _output_ok(dest):
        logger.warning(
            "compose audio mix failed: %s",
            (mixed.stderr or mixed.stdout or "")[:800],
        )
        dest.unlink(missing_ok=True)
        return None
    return dest.resolve()


def _edit_cue_sheet(ffmpeg: str, ctx: NodeExecutionContext, clip_paths: list[Path]) -> CueSheet | None:
    """Cue sheet of the actual edit: rendered clip lengths with the storyboard's story curve."""
    from jiuwenswarm.server.runtime.designer.handlers.audio_nodes import film_bgm_lock

    durations = [_media_duration_seconds(ffmpeg, path) or 0.0 for path in clip_paths]
    emotions = storyboard_emotions(ctx.graph)
    states = (ctx.run or {}).get("node_states") or {}
    emotion_by_path: dict[Path, str] = {}
    for node in ctx.graph.get("nodes") or []:
        if not isinstance(node, dict) or node_pipeline(node) != NODE_ROLE_CLIP:
            continue
        state = states.get(str(node.get("id") or ""))
        path = _video_from_state(state, require_completed=True) if isinstance(state, dict) else None
        if path is not None:
            emotion_by_path[path] = emotions.get(node_clip_index(node), "")
    return build_cue_sheet(
        durations,
        [emotion_by_path.get(path, "") for path in clip_paths],
        tempo=bpm_range(film_bgm_lock(ctx.graph)),
    )


def _align_music_tracks(
    ffmpeg: str, ctx: NodeExecutionContext, tracks: list[Path], clip_paths: list[Path], work_dir: Path
) -> list[Path]:
    """Re-time generated BGM so its climax and ending land on the edit's cuts."""
    from jiuwenswarm.server.runtime.designer.handlers.audio_nodes import is_generated_music

    music = {path for path in _collect_role_audio_paths(ctx, {"music"}) if is_generated_music(path)}
    if not music or not clip_paths:
        return tracks
    sheet = _edit_cue_sheet(ffmpeg, ctx, clip_paths)
    if sheet is None:
        return tracks
    aligned_tracks: list[Path] = []
    for track in tracks:
        if track not in music:
            aligned_tracks.append(track)
            continue
        try:
            aligned, notes = align_music(ffmpeg, track, sheet, work_dir / f"{track.stem}_aligned")
        except FfmpegCancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("compose BGM alignment failed for %s: %s", track.name, exc)
            aligned, notes = None, []
        if aligned is not None:
            logger.info("compose aligned BGM %s: %s", track.name, "; ".join(notes))
        aligned_tracks.append(aligned or track)
    return aligned_tracks


def _silent_shot_plan(ctx: NodeExecutionContext) -> bool:
    meta = ctx.graph.get("metadata") or {}
    audio = (meta.get("script_analysis") or {}).get("audio") or meta.get("audio_intent") or {}
    return audio.get("policy") == "silent"


def mix_compose_soundtrack(
    video: Path,
    dest: Path,
    *,
    ctx: NodeExecutionContext | None = None,
    brief: str = "",
    clip_paths: list[Path] | None = None,
) -> Path:
    """Mux soundtrack without destroying in-clip audio.

    Policy:
    - Canvas runs mix only directly wired speech/music/audio nodes.
    - Without audio inputs, preserve the video, including intentional silence.
    - The legacy standalone wrapper may synthesize a bed for a silent film.
    """
    _ = brief
    video = Path(video)
    dest = Path(dest)
    try:
        ffmpeg = _find_ffmpeg()
    except RuntimeError:
        return video
    duration = _media_duration_seconds(ffmpeg, video)
    if duration is None or duration < 0.4:
        return video

    upstream: list[Path] = []
    if ctx is not None:
        music_only = _silent_shot_plan(ctx)
        upstream = _collect_role_audio_paths(
            ctx,
            {"music", NODE_TYPE_AUDIO} if music_only else {"speech", "music", NODE_TYPE_AUDIO},
        )
        if music_only:
            upstream = [path for path in upstream if not is_silent_music_placeholder(path)]
        if not upstream:
            return video

    has_embedded = _probe_has_audio(ffmpeg, video)
    if not upstream and has_embedded:
        return video

    score: Path | None = None
    if upstream and ctx is not None:
        from jiuwenswarm.server.runtime.designer.user_references import is_uploaded_media_node

        sources = compose_audio_source_ids(ctx.graph, ctx.node_id)
        if len(upstream) == len(sources) == 1 and not has_embedded and any(
            n["id"] in sources and is_uploaded_media_node(n) for n in ctx.graph["nodes"]
        ):
            score = upstream[0]
        else:
            upstream = _align_music_tracks(ffmpeg, ctx, upstream, clip_paths or [], dest.parent)
    if upstream and score is None:
        score = _mix_audio_tracks(
            ffmpeg, upstream, dest.parent / f"{dest.stem}_mix", duration
        )
    if score is None and not has_embedded and ctx is None:
        score = _render_cinematic_bgm(
            ffmpeg, dest.parent / f"{dest.stem}_score", duration
        )
    if score is None:
        return video
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.resolve() == video.resolve():
        dest = video.with_name(f"{video.stem}_bgm{video.suffix}")
    overlay = bool(has_embedded and upstream)
    mux = _mux_overlay_audio if overlay else _mux_bgm
    if not mux(ffmpeg, video, score, dest):
        return video
    _verify_scored_film(ffmpeg, video, score, dest, overlay=overlay)
    return dest.resolve()


def mix_compose_bgm(video: Path, dest: Path, brief: str = "") -> Path:
    """Backward-compatible wrapper — add bed only when film is silent."""
    return mix_compose_soundtrack(video, dest, ctx=None, brief=brief)


def _media_duration_seconds(ffmpeg: str, path: Path) -> float | None:
    text = _probe_text(ffmpeg, path).partition("Duration:")[2].strip()
    try:
        h, m, s = text.partition(",")[0].strip().split(":")
        hours, minutes, seconds = int(h), int(m), float(s)
    except ValueError:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _render_cinematic_bgm(ffmpeg: str, dest: Path, duration: float) -> Path | None:
    seconds = max(1.0, float(duration))
    fade_out = max(0.0, seconds - 1.8)
    dest = Path(dest).with_suffix(".m4a")
    rendered = _run_ffmpeg(
        ffmpeg,
        [
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=110:sample_rate=44100:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=164.81:sample_rate=44100:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=color=brown:sample_rate=44100:duration={seconds}",
            "-filter_complex",
            (
                # Audible cinematic bed (previous 0.07 levels were effectively silent).
                "[0]volume=0.28[a];[1]volume=0.18[b];[2]lowpass=f=280,volume=0.12[c];"
                "[a][b][c]amix=inputs=3:duration=longest:dropout_transition=0,"
                f"loudnorm=I=-16:TP=-1.5:LRA=11,"
                f"afade=t=in:st=0:d=1.0,afade=t=out:st={fade_out}:d=1.4"
            ),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(dest),
        ],
    )
    if rendered.returncode != 0 or not _output_ok(dest):
        logger.warning(
            "compose BGM render failed: %s",
            (rendered.stderr or rendered.stdout or "")[:800],
        )
        dest.unlink(missing_ok=True)
        return None
    return dest.resolve()


def _mux_bgm(ffmpeg: str, video: Path, audio: Path, dest: Path, *, transcode: bool = False) -> bool:
    muxed = _run_ffmpeg(
        ffmpeg,
        [
            "-y",
            "-i",
            str(video.resolve()),
            "-i",
            str(audio.resolve()),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264" if transcode else "copy",
            "-c:a",
            "aac",
            "-af",
            "apad",
            "-shortest",
            "-movflags",
            "+faststart",
            str(dest),
        ],
    )
    if muxed.returncode != 0 or not _output_ok(dest):
        logger.warning(
            "compose BGM mux failed: %s",
            (muxed.stderr or muxed.stdout or "")[:800],
        )
        dest.unlink(missing_ok=True)
        return False
    return True


def _mux_overlay_audio(ffmpeg: str, video: Path, audio: Path, dest: Path, *, transcode: bool = False) -> bool:
    """Keep in-clip audio and mix an extra speech/music bed on top."""
    muxed = _run_ffmpeg(
        ffmpeg,
        [
            "-y",
            "-i",
            str(video.resolve()),
            "-i",
            str(audio.resolve()),
            "-filter_complex",
            (
                "[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                "volume=1.0[va];"
                "[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                "volume=0.7[oa];"
                "[va][oa]amix=inputs=2:duration=first:dropout_transition=0[aout]"
            ),
            "-map",
            "0:v:0",
            "-map",
            "[aout]",
            "-c:v",
            "libx264" if transcode else "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
            "-movflags",
            "+faststart",
            str(dest),
        ],
    )
    if muxed.returncode != 0 or not _output_ok(dest):
        logger.warning(
            "compose overlay audio failed: %s",
            (muxed.stderr or muxed.stdout or "")[:800],
        )
        dest.unlink(missing_ok=True)
        return False
    return True


def _probe_clip_inputs(ctx: NodeExecutionContext, expected: int) -> tuple[list[Path], list[str]]:
    """Shot clip files in film order, plus the ones that are empty/0:00 stubs (blocking probes)."""
    paths = collect_clip_video_paths(ctx)
    if expected and len(paths) < expected:
        return paths, []
    return paths, [str(p) for p in paths if not _clip_video_usable(p)]


def _verify_film_decode(path: Path) -> None:
    """Decode the entire final mux, including any audio, before publishing its URI."""
    result = run_ffmpeg([_find_ffmpeg(), "-v", "error", "-xerror", "-err_detect", "explode",
                         "-i", str(path), "-map", "0:v:0", "-map", "0:a?", "-progress", "pipe:1",
                         "-nostats", "-f", "null", "-"], timeout=ENCODE_TIMEOUT_S)
    frames = [line.partition("=")[2].strip() for line in (result.stdout or "").splitlines()
              if line.startswith("frame=") and line.partition("=")[2].strip().isdecimal()]
    if result.returncode or not frames or int(frames[-1]) == 0:
        raise RuntimeError("Final composition failed full media decode; the source clips are available.")


def _verify_scored_film(ffmpeg: str, video: Path, score: Path, dest: Path, *, overlay: bool) -> None:
    try:
        _verify_film_decode(dest)
    except FfmpegCancelled:
        raise
    except RuntimeError:
        # Read both original streams. A malformed final mux can damage its audio offsets too.
        logger.warning("Scored film failed to decode; rebuilding from the master and original soundtrack")
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix="compose_repair_") as directory:
            repaired = Path(directory) / "verified.mp4"
            mux = _mux_overlay_audio if overlay else _mux_bgm
            if not mux(ffmpeg, video, score, repaired, transcode=True):
                raise RuntimeError("Final composition could not be rebuilt with its selected soundtrack.")
            _verify_film_decode(repaired)
            repaired.replace(dest)


def _verified_concat(paths: list[Path], dest: Path) -> Path:
    merged = concatenate_clip_videos(paths, dest)
    try:
        _verify_film_decode(merged)
    except FfmpegCancelled:
        raise
    except RuntimeError:
        if len(paths) < 2:
            raise
        logger.warning("Concatenated master failed to decode; rebuilding from original shots")
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix="compose_repair_") as directory:
            repaired = Path(directory) / "verified.mp4"
            _concat_filter(_find_ffmpeg(), paths, repaired)
            _verify_film_decode(repaired)
            repaired.replace(merged)
    return merged


def silent_copy(path: Path) -> Path:
    """Publish a verified video-only copy while preserving the original provider file."""
    ffmpeg = _find_ffmpeg()
    probe = _probe_text(ffmpeg, path)
    if "Video:" not in probe:
        raise RuntimeError("Cannot verify the silent video stream.")
    if "Audio:" not in probe:
        return path
    dest = path.with_name(f"{path.stem}-silent-{secrets.token_hex(4)}.mp4")
    muted = _rewrite_clip_audio(ffmpeg, path, dest, ("-an",))
    report = _probe_text(ffmpeg, muted)
    if muted == path or "Audio:" in report or "Video:" not in report:
        raise RuntimeError("Cannot deliver a silent video with the embedded audio removed.")
    return muted


def _assemble_film(
    ctx: NodeExecutionContext, paths: list[Path], dest: Path, stem: str, brief: str
) -> Path:
    """Concatenate ``paths`` into ``dest`` and lay the soundtrack on (blocking ffmpeg)."""
    silent = _silent_shot_plan(ctx)
    if silent:
        # A silent shot plan suppresses provider audio. A separately wired
        # soundtrack can still be supplied by the user with generation off.
        merged = silent_copy(_verified_concat(paths, dest))
        if not _film_has_supplied_music(ctx):
            return merged
        inputs = paths
    else:
        with tempfile.TemporaryDirectory(
            prefix="designer_compose_", ignore_cleanup_errors=True
        ) as scratch:
            inputs = _clips_for_supplied_music(ctx, paths, Path(scratch))
            merged = _verified_concat(inputs, dest)
    scored = Path(
        mix_compose_soundtrack(
            merged, dest.parent / f"{stem}_bgm.mp4", ctx=ctx, brief=brief, clip_paths=paths
        )
    )
    if silent and scored.resolve() == merged.resolve():
        raise RuntimeError("Compose could not add the connected soundtrack to the silent film.")
    # The prepared clips gave up their own audio for the supplied score; without the score, keep it.
    if inputs != paths and scored.resolve() == Path(merged).resolve():
        logger.warning("compose could not lay the supplied music on; keeping the clips' own audio")
        merged = _verified_concat(paths, dest)
        scored = Path(
            mix_compose_soundtrack(
                merged, dest.parent / f"{stem}_bgm.mp4", ctx=ctx, brief=brief, clip_paths=paths
            )
        )
    if (
        not scored.is_file()
        or scored.suffix.lower() != ".mp4"
        or scored.stat().st_size < 512
    ):
        raise RuntimeError(
            f"Compose failed to produce a real mp4 film (got {scored})"
        )
    try:
        ffmpeg = _find_ffmpeg()
        film_dur = _media_duration_seconds(ffmpeg, scored)
        if film_dur is not None and film_dur < _MIN_CLIP_DURATION_SEC:
            raise RuntimeError(
                f"Compose produced empty/0:00 film ({film_dur:.3f}s) — clips not ready"
            )
    except RuntimeError:
        raise
    except Exception:  # noqa: BLE001
        logger.debug("compose duration probe skipped", exc_info=True)
    return scored


class ComposeNodeHandler:
    async def execute(self, node: DesignerGraphNode, ctx: NodeExecutionContext) -> NodeResult:
        paths: list[Path] = []
        last_exc: Exception | None = None
        # Wait for every shot clip (scheduler should already gate this; poll in case
        # state lags after the last clip completes, or ffmpeg was spawned early).
        expected_clips = composition_clips(ctx)
        # Longer wait: video gen can finish after the compose agent already woke up.
        max_attempts = max(40, len(expected_clips) * 12)
        for attempt in range(max_attempts):
            try:
                # Refuse while any clip is still running / pending / failed.
                states = (ctx.run or {}).get("node_states") or {}
                not_ready: list[str] = []
                for n in expected_clips:
                    nid = str(n.get("id") or "")
                    st = states.get(nid) if isinstance(states.get(nid), dict) else {}
                    status = str((st or {}).get("status") or "").strip().lower()
                    if status in {"failed", "error", "cancelled", "canceled"}:
                        raise RuntimeError(
                            f"compose blocked: clip {nid} status={status} — refuse empty film"
                        )
                    if status not in {"completed", "complete", "done", "success"}:
                        not_ready.append(f"{nid}:{status or 'missing'}")
                if not_ready:
                    raise RuntimeError(
                        "compose waiting for all clips to complete: "
                        + ", ".join(not_ready[:8])
                    )
                paths, bad = await run_off_loop(
                    _probe_clip_inputs, thread_snapshot(ctx), len(expected_clips)
                )
                if expected_clips and len(paths) < len(expected_clips):
                    raise RuntimeError(
                        f"compose waiting for all clips: have {len(paths)}/{len(expected_clips)}"
                    )
                if bad:
                    raise RuntimeError(
                        "compose waiting for usable clip media (empty/0:00 rejected): "
                        + ", ".join(bad[:4])
                    )
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt >= max_attempts - 1:
                    break
                await asyncio.sleep(min(3.0, 0.4 * (attempt + 1)))
        if not paths:
            raise RuntimeError(str(last_exc or "没有可合并的视频片段"))
        if expected_clips and len(paths) < len(expected_clips):
            raise RuntimeError(
                f"Compose refused partial film: {len(paths)}/{len(expected_clips)} clips ready "
                f"({last_exc})"
            )
        logger.info(
            "Designer compose concatenating %s clip(s) in shot order for run=%s",
            len(paths),
            ctx.run_id,
        )
        # A fresh name per execution: reusing one path lets the canvas keep showing the cached old film.
        stem = f"designer_compose_{ctx.run_id}_{secrets.token_hex(4)}"
        dest = handler_io.canvas_output_dir(
            ctx.graph if isinstance(ctx.graph, dict) else None
        ) / f"{stem}.mp4"
        brief = role_output_text(ctx, NODE_ROLE_BRIEF) or ""
        from jiuwenswarm.server.runtime.designer.pipeline.shot_revision import begin_attempt, finish_attempt

        cfg = node.setdefault("config", {})
        begin_attempt(ctx.graph, node, cfg)
        scored = await run_off_loop(
            _assemble_film, thread_snapshot(ctx), paths, dest, stem, brief
        )
        from jiuwenswarm.server.runtime.designer.pipeline.render_observation import observe_composition

        cfg["render_observation"] = await run_off_loop(observe_composition, scored, paths)
        output_ref: AssetRef = {
            "kind": NODE_TYPE_VIDEO,
            "uri": scored.resolve().as_uri(),
            "mime_type": "video/mp4",
            "label": scored.name,
        }
        finish_attempt(ctx.graph, node, cfg, output_ref)
        measured = cfg["render_observation"]
        fields = ["Composed video"]
        if measured.get("resolution"):
            fields.append(measured["resolution"])
        if measured.get("fps"):
            fields.append(f"{measured['fps']:g} fps")
        if measured.get("duration"):
            fields.append(f"{measured['duration']:.3f} s")
        if "has_audio_stream" in measured:
            fields.append("audio stream present" if measured["has_audio_stream"] else "no audio stream")
        fields.append("visual continuity unverified")
        return NodeResult(output_ref=output_ref, message=" · ".join(fields))
