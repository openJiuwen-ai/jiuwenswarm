# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Model overrides owned by the personal HTTP Memory Portal."""

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def swarm_media_settings(host: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Translate complete Swarm model connections, retaining disabled settings."""
    from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
        _get_model_config,
        complete_multimodal_model_configured,
        multimodal_model_enabled,
    )

    result = {}
    for source, name in (("video", "vision"), ("vision", "image"), ("audio", "asr")):
        if not complete_multimodal_model_configured(host, source):
            continue
        model = _get_model_config(host, source)
        url = str(model.get("api_base") or model.get("base_url")).strip().rstrip("/")
        provider = "openai"
        if name == "asr":
            token_plan = url.endswith(("/api/v1", "/multimodal-generation/generation"))
            provider = "token_plan" if token_plan else "openai_transcription"
        result[name] = {
            "provider": provider, "base_url": url,
            "model": str(model.get("model_name") or model.get("model")).strip(),
            "api_key": str(model.get("api_key")).strip(), "no_auth": False,
            "enabled": multimodal_model_enabled(host, source),
        }
        if name == "image":
            result[name].pop("enabled", None)
    return result


def sync_swarm_media_models(models: Any, host: dict[str, Any], security: Any) -> bool:
    """A changed Swarm connection supersedes its Portal override, once per change."""
    settings = swarm_media_settings(host)
    if not settings:
        return False
    with models.lock:
        snapshot = models.store.read()
        previous = snapshot.values.get("_swarm_media_sources", {})
        fingerprints = {
            name: hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
            for name, value in settings.items()
        }
        changed = {name: value for name, value in settings.items()
                   if fingerprints[name] != previous.get(name)}
        if not changed:
            return False
        updates = models.model_updates
        hot = updates is not None and updates.available
        body = {name: {key: value for key, value in item.items() if hot or key != "enabled"}
                for name, item in changed.items()}
        models.save({"version": snapshot.version, "models": body}, security)
        current = models.store.read()
        values = dict(current.values)
        if not hot:
            for name, value in changed.items():
                if name != "image":
                    values[name] = {**values[name], "enabled": value["enabled"]}
        values["_swarm_media_sources"] = {**previous, **fingerprints}
        models.store.commit(current.version, values)
        return True


class PortalModels:
    """Only the trusted host materializes saved credentials during assembly."""

    def __init__(self, root: Path, scope: dict[str, str]) -> None:
        from jiuwen_memory.config.overlay_store import SQLiteOverlayStore

        root.mkdir(parents=True, exist_ok=True)
        owner = json.dumps([scope["org"], scope["user"]])
        self.store = SQLiteOverlayStore(root / "portal-models.sqlite3", instance_id=owner)
        self.saved = {}
        self.scope = scope
        # Keep uploaded files separate from documents, databases and credential files.
        identity = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()[:24]
        self.archive = root.parent / f"{root.name}-videos" / identity

    def seed(self, sdk: dict[str, Any], host_config: dict[str, Any]) -> None:
        """Seed missing connections before applying the current host's changes."""
        from jiuwen_memory_entry.portal.video_impl.video_models import VideoModels

        globals_config = sdk.get("globals", {})
        embedding = sdk.get("embedder", {}).get("default", {})
        embedding = embedding if isinstance(embedding, dict) else {"target": embedding}
        params = embedding.get("params", {})
        dimension = params.get("embedder_dim", globals_config.get("embedder_dim", 64))
        defaults = {
            "provider": "bge_m3" if embedding.get("target") == "bge_m3" else "openai",
            "local_path": params.get("embedder_bge_m3_model", "/models-local/bge-m3"),
            "dimension": dimension, "model": "", "base_url": "", "no_auth": True,
        }
        models = VideoModels(self.store, lambda *_args: True, embedding_defaults=defaults)
        initial = {}
        for name, namespace, instance, prefix in (
            ("vision", "llm", "video_vision", "llm"),
            ("image", "llm", "image_vision", "llm"),
            ("asr", "asr", "video", "asr"),
            ("embedding", "embedder", "default", "embedder"),
        ):
            spec = sdk.get(namespace, {}).get(instance, {})
            spec = spec if isinstance(spec, dict) else {"target": spec}
            configured = spec.get("params", {})
            global_prefix = "video" if name == "vision" else "image" if name == "image" else prefix
            value = {
                field: (configured.get(f"{prefix}_{field}")
                        or globals_config.get(f"{global_prefix}_{field}", ""))
                for field in ("model", "base_url", "api_key")
            }
            if name == "embedding" and spec.get("target") not in {"openai", "bge_m3"}:
                continue
            value["no_auth"] = not bool(value["api_key"])
            if name == "embedding":
                value = {**defaults, **value}
                if defaults["provider"] == "bge_m3":
                    value["model"] = Path(defaults["local_path"]).name
            else:
                default_provider = "openai" if name in {"vision", "image"} else "openai_transcription"
                value["provider"] = spec.get("target", default_provider)
            if value["model"] and (value["base_url"] or value.get("provider") == "bge_m3"):
                initial[name] = value
        for name, value in initial.items():
            snapshot = self.store.read()
            if name not in snapshot.values:
                models.save({"version": snapshot.version, "models": {name: value}}, None)
        sync_swarm_media_models(models, host_config, None)
        self.saved = models.startup()
        # A form default is not a persisted override of the host embedder.
        if "embedding" not in self.store.read().values:
            self.saved.pop("embedding", None)

    def media_globals(self) -> dict[str, str]:
        result = {}
        for name, prefix in (("vision", "video"), ("asr", "asr"), ("image", "image")):
            model = self.saved.get(name, {})
            if model.get("model"):
                for field in ("base_url", "model", "api_key"):
                    result[f"{prefix}_{field}"] = model[field]
        if self.saved.get("asr", {}).get("provider"):
            result["asr_provider"] = self.saved["asr"]["provider"]
        return result

    def prepare_archive(self, media: dict[str, Any]) -> None:
        # Keep existing deployment bindings and their auto-discovered archives intact.
        if media.get("local_media_roots") or os.getenv("JIUWEN_MEMORY_VIDEO_ROOTS", "").strip():
            return
        media.setdefault("video_archive", {
            "root": str(self.archive),
            "bindings": [{"scope": self.scope, "root": str(self.archive / "files")}],
        })
        if media.get("image_model") or media.get("asr_model"):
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

        if "image_vision" in sdk["llm"] and self.saved.get("image", {}).get("model"):
            sdk["llm"]["image_vision"]["params"]["llm_api_key"] = self.saved["image"]["api_key"]
        if "audio" in sdk.get("asr", {}) and self.saved.get("asr", {}).get("model"):
            sdk["asr"]["audio"]["params"]["asr_api_key"] = self.saved["asr"]["api_key"]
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
