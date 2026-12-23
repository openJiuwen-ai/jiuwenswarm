"""Expose the desktop host's version through the frozen Gateway API."""

from jiuwenswarm.common.version import (
    __version__,
    get_runtime_build_date,
    get_runtime_version,
    get_runtime_version_label,
)

__all__ = ["__version__", "get_runtime_build_date", "get_runtime_version", "get_runtime_version_label"]
