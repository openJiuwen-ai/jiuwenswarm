"""One long-horizon controller, pluggable coding-agent execution."""

from .checkpoint_guard import install_checkpoint_guard
from .controller import BenchmarkArguments, BenchmarkOutcome, LongHorizonBenchmark
from .dependency_environment import DependencyIntegrityError
from .ports import Capabilities, ExecutionBinding, Plugin, PluginSpec

install_checkpoint_guard()

__all__ = [
    "BenchmarkArguments",
    "BenchmarkOutcome",
    "Capabilities",
    "DependencyIntegrityError",
    "ExecutionBinding",
    "LongHorizonBenchmark",
    "Plugin",
    "PluginSpec",
]
