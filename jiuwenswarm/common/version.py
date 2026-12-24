from __future__ import annotations

__version__ = "0.2.3"


def get_runtime_version() -> str:
    """Return installed distribution version when available, else source version."""
    from importlib import metadata

    try:
        installed = metadata.version("jiuwenswarm").strip()
    except (metadata.PackageNotFoundError, ValueError):
        return __version__
    return installed or __version__
