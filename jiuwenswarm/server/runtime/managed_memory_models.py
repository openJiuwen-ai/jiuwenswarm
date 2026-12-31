# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Model overrides owned by the personal HTTP Memory Portal."""

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def host_media_defaults(config):
    """Translate Swarm's two video operator slots into Portal model settings."""
    from urllib.parse import urlsplit

    from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
        _get_model_config, multimodal_model_enabled,
    )

    models = config.get("models", {})
    blocks = models if isinstance(models, list) else [models]

    result = {}
    for kind, slot in (("video", "vision"), ("audio", "asr")):
        if not any(isinstance(block, dict) and isinstance(block.get(kind), dict)
                   and block[kind] for block in blocks):
            continue
        settings = _get_model_config(config, kind)
        connection = {
            "api_base": str(settings.get("api_base") or settings.get("base_url") or "").strip(),
            "model_name": str(settings.get("model_name") or settings.get("model") or "").strip(),
            "api_key": str(settings.get("api_key") or "").strip(),
        }
        url = connection["api_base"].rstrip("/")
        model = connection["model_name"]
        if not model or not url or any("${" in value for value in (model, url, connection["api_key"])):
            result[slot] = {"enabled": False}
            continue
        provider = "openai"
        if slot == "asr":
            path = urlsplit(url).path.rstrip("/")
            native = path.endswith(("/api/v1", "/services/aigc/multimodal-generation/generation"))
            provider = "token_plan" if native else "openai_transcription"
            url = url.removesuffix("/audio/transcriptions")
        result[slot] = {
            "provider": provider, "base_url": url, "model": model,
            "api_key": connection["api_key"], "no_auth": not connection["api_key"],
            "enabled": multimodal_model_enabled(config, kind),
        }
    return result


class PortalModels:
    """Only the trusted host materializes saved credentials during assembly."""

    def __init__(self, root: Path, scope: dict[str, str]) -> None:
        from jiuwen_memory.config.overlay_store import SQLiteOverlayStore
        from jiuwen_memory_entry.portal.video_impl.video_models import VideoModels

        owner = json.dumps([scope["org"], scope["user"]])
        self.store = SQLiteOverlayStore(root / "portal-models.sqlite3", instance_id=owner)
        self.saved = VideoModels(self.store, lambda *_: False, embedding_defaults={}).startup()
        self.scope = scope
        # Keep uploaded files separate from documents, databases and credential files.
        identity = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()[:24]
        self.archive = root.parent / f"{root.name}-videos" / identity

    def media_globals(self) -> dict[str, str]:
        result = {}
        for name, prefix in (("vision", "video"), ("asr", "asr")):
            model = self.saved[name]
            if model.get("model"):
                for field in ("base_url", "model", "api_key"):
                    result[f"{prefix}_{field}"] = model[field]
        return result

    def prepare_archive(self, media: dict[str, Any]) -> None:
        # Keep existing deployment bindings and their auto-discovered archives intact.
        if media.get("local_media_roots") or os.getenv("JIUWEN_MEMORY_VIDEO_ROOTS", "").strip():
            return
        media.setdefault("video_archive", {
            "root": str(self.archive),
            "bindings": [{"scope": self.scope, "root": str(self.archive / "files")}],
        })
        if media.get("video_model") and media.get("asr_model"):
            # The SDK validates its source directory before adding managed archive bindings.
            # Never grant access to the user's sessions or workspace here.
            imports = self.archive / "imports"
            imports.mkdir(parents=True, exist_ok=True, mode=0o700)
            media["local_media_roots"] = [{"scope": self.scope, "root": str(imports)}]

    @staticmethod
    def prepare_deferred_video(sdk: dict[str, Any]) -> bool:
        """Enable first-save activation when Memory supports a dormant video route."""
        if not sdk["globals"].get("video_archive") or "video_vision" in sdk["llm"]:
            return False
        from jiuwen_memory_adapter.jiuwenswarm import pipeline_profiles

        configure = getattr(pipeline_profiles, "configure_deferred_video_pipeline", None)
        return configure is not None and configure(sdk, sdk["globals"].get("local_media_roots") or [])

    def apply(self, sdk: dict[str, Any]) -> dict[str, Any]:
        """Return non-secret Embedding defaults and apply saved overrides after host defaults."""
        if "video_vision" in sdk["llm"]:
            # An explicit no-auth choice must not inherit a deployment key.
            if self.saved["vision"].get("model"):
                sdk["llm"]["video_vision"]["params"]["llm_api_key"] = self.saved["vision"]["api_key"]
            asr = self.saved["asr"]
            if asr.get("model"):
                sdk["asr"]["video"]["target"] = asr.get("provider", "openai_transcription")
                sdk["asr"]["video"]["params"]["asr_api_key"] = asr["api_key"]

        spec = sdk["embedder"]["default"]
        params = spec.get("params", {}) if isinstance(spec, dict) else {}
        defaults = {
            "provider": "openai", "local_path": "", "model": "", "base_url": "",
            "dimension": params.get("embedder_dim", sdk["globals"]["embedder_dim"]),
        }
        if (spec if isinstance(spec, str) else spec.get("target")) == "hashing":
            defaults.update(provider="hashing", model="hashing", no_auth=True)
        embedding = self.saved.get("embedding")
        if embedding and embedding.get("provider"):
            if embedding.get("dimension") != defaults["dimension"]:
                logger.warning("Skipping Portal Embedding override: dimension differs from the memory index")
                return defaults
            values = {"embedder_dim": embedding["dimension"]}
            if embedding["provider"] == "bge_m3":
                values["embedder_bge_m3_model"] = embedding["local_path"]
            else:
                for field in ("model", "base_url", "api_key"):
                    values[f"embedder_{field}"] = embedding[field]
            sdk["embedder"]["default"] = {"target": embedding["provider"], "params": values}
        return defaults
