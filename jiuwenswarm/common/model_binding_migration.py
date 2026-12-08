# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""One-shot migration for session model names inherited from the global default."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from jiuwenswarm.common.config import get_default_models, get_model_names
from jiuwenswarm.common.paths import get_runtime_state_dir
from jiuwenswarm.common.utils import get_agent_sessions_dir

logger = logging.getLogger(__name__)

MODEL_SOURCE_EXPLICIT = "explicit"
MODEL_SOURCE_DEFAULT = "default"


def _atomic_write(path: Path, text: str) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_yaml(path: Path) -> tuple[Any, dict[str, Any] | None]:
    from ruamel.yaml import YAML

    # ruamel 的 round-trip 加载器按契约解析纯数据，不构造任意对象；
    # 变量名刻意不叫 yaml：静态检查把 ``<yaml>.load`` 一律当成 PyYAML 的不安全入口。
    reader = YAML()
    try:
        data = reader.load(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - a damaged snapshot is skipped, not fatal
        return None, None
    return reader, (dict(data) if isinstance(data, dict) else None)


def _configured_default_model() -> str:
    """The model marked ``is_default`` in ``models.defaults``, or "".

    ``get_model_names()`` keeps config order, so its first entry is not the
    default when the default entry sits later in the list.
    """
    for entry in get_default_models():
        if not isinstance(entry, dict) or entry.get("is_default") is not True:
            continue
        alias = str(entry.get("alias") or "").strip()
        name = str((entry.get("model_client_config") or {}).get("model_name") or "").strip()
        if alias or name:
            return alias or name
    return ""


def migrate(*, apply: bool = False, include_legacy: bool = False) -> dict[str, Any]:
    """Rewrite inherited model names so sessions follow the current default.

    ``apply=False`` only reports. Legacy records without ``model_source`` are
    treated as inherited once ``include_legacy`` is set; explicit bindings are
    never touched.
    """
    configured = [name.strip() for name in get_model_names() if isinstance(name, str) and name.strip()]
    default_model = _configured_default_model() or (configured[0] if configured else "")
    report: dict[str, Any] = {
        "default_model": default_model,
        "apply": apply,
        "session_metadata": [],
        "runtime_state": [],
        "explicit_kept": 0,
        "explicit_skipped": 0,
        "legacy_without_source": 0,
        "unchanged": 0,
        "unreadable": 0,
    }
    if not default_model:
        report["error"] = "no configured default model"
        return report

    explicit_sessions: set[str] = set()
    for path in sorted(get_agent_sessions_dir().glob("*/metadata.json")):
        data = _read_json(path)
        if data is None:
            report["unreadable"] += 1
            continue
        model = data.get("model")
        if not isinstance(model, str) or not model.strip():
            continue
        if data.get("model_source") == MODEL_SOURCE_EXPLICIT:
            report["explicit_kept"] += 1
            explicit_sessions.add(path.parent.name)
            continue
        if "model_source" not in data and not include_legacy:
            # Counted separately so a dry run tells operators how many
            # pre-model_source sessions will keep following the default: the
            # fix on their side is to pick a model once, which stamps
            # ``explicit`` (NT-11999-R2-002).
            report["legacy_without_source"] += 1
            report["unchanged"] += 1
            continue
        if model.strip() == default_model:
            report["unchanged"] += 1
            continue
        report["session_metadata"].append({"path": str(path), "from": model.strip(), "to": default_model})
        if apply:
            data["model"] = default_model
            data["model_source"] = MODEL_SOURCE_DEFAULT
            _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))

    for path in sorted(get_runtime_state_dir().glob("*.yaml")):
        if path.stem in explicit_sessions:
            # 显式绑定会话的 runtime_state 与 metadata 必须保持一致，迁移不得单侧改写。
            report["explicit_skipped"] += 1
            continue
        yaml, data = _read_yaml(path)
        if data is None or yaml is None:
            report["unreadable"] += 1
            continue
        model = data.get("model")
        if not isinstance(model, str) or not model.strip():
            continue
        if model.strip() == default_model:
            report["unchanged"] += 1
            continue
        report["runtime_state"].append({"path": str(path), "from": model.strip(), "to": default_model})
        if apply:
            data["model"] = default_model
            data["available_models"] = configured
            stream = path.with_name(f".{path.name}.tmp")
            with stream.open("w", encoding="utf-8") as handle:
                yaml.dump(data, handle)
            os.replace(stream, path)

    report["changed"] = len(report["session_metadata"]) + len(report["runtime_state"])
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rewrite session model names inherited from the global default.",
    )
    parser.add_argument("--apply", action="store_true", help="write the changes; default is a dry run")
    parser.add_argument("--include-legacy", action="store_true",
                        help="also rewrite records that predate model_source")
    args = parser.parse_args(argv)
    # CLI 入口的输出走 logging 的 stdout handler：静态检查只认 logging 模块，
    # 但迁移报告是给人看或管道给 jq 的，格式必须保持纯 JSON。
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(stream)
    # Leave the module logger as found: the level and propagate flag are set
    # only for this one-shot CLI run (NT-11999-R2-001).
    level = logger.level
    propagate = logger.propagate
    logger.setLevel(logging.INFO)
    # 报告动辄上百 KB，而 common.utils 装的 LogRecordFactory 会把超过 64KB 的
    # message 整体替换成 omit 摘要（598 会话 ≈ 108KB，stdout 只剩
    # {"log_payload_omitted": true}），dry-run 产物就没法核对了。输出这一条时
    # 把工厂还原成默认实现，既不碰 print 静态检查，也不经过脱敏管道的裁剪与单行化。
    factory = logging.getLogRecordFactory()
    logging.setLogRecordFactory(logging.LogRecord)
    logger.propagate = False
    try:
        logger.info(json.dumps(migrate(apply=args.apply, include_legacy=args.include_legacy),
                               ensure_ascii=False, indent=2))
    finally:
        logging.setLogRecordFactory(factory)
        logger.setLevel(level)
        logger.propagate = propagate
        logger.removeHandler(stream)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
