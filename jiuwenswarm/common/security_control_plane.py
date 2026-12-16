"""Swarm control-plane protection: installed skills are immutable, executable code."""

from pathlib import Path

from openjiuwen.harness.security.permission_engine.core import PermissionEngine
from openjiuwen.harness.security.permission_engine.fileguard.immutable_control_plane import (
    ImmutableControlPlaneGuard,
)


def _under(path: Path, root: Path) -> bool:
    return path.resolve(strict=False).is_relative_to(root.resolve(strict=False))


class _SkillControlPlaneGuard(ImmutableControlPlaneGuard):
    def __init__(self, roots, *, skill_roots, execution_roots, **kwargs):
        super().__init__(roots, **kwargs)
        self._skill_roots = skill_roots
        self._execution_roots = execution_roots

    def _evaluate_accesses(self, accesses):
        # Only waive the immutable EXEC veto. The ordinary tool/file policy and
        # runtime Guard still decide whether a particular program may execute.
        filtered = []
        for path, action in accesses:
            if (action == "exec" and any(_under(path, root) for root in self._skill_roots)
                    and not any(_under(path, root) for root in self._execution_roots)):
                continue
            filtered.append((path, action))
        return super()._evaluate_accesses(filtered)


class SwarmPermissionEngine(PermissionEngine):
    """Keep host-specific skill semantics out of the shared SDK."""

    def __init__(self, *args, **kwargs):
        from jiuwenswarm.common.utils import get_agent_skills_dir, get_config_dir

        # An isolated data directory may still share the OS user's filesystem
        # with the default instance. Keep the default installed skills immutable.
        self._skill_roots = (Path(get_agent_skills_dir()), Path.home() / ".jiuwenswarm/agent/workspace/skills")
        self._execution_roots = [Path(get_config_dir())]
        kwargs["immutable_control_roots"] = [*self._execution_roots, *self._skill_roots]
        super().__init__(*args, **kwargs)
        self._install_control_guard()

    def _install_control_guard(self):
        self._immutable_control_guard = _SkillControlPlaneGuard(
            self._immutable_control_roots,
            workspace_root=self._workspace_root,
            permission_config=self.config,
            skill_roots=self._skill_roots,
            execution_roots=self._execution_roots,
        )

    def _rebuild_file_guard(self):
        super()._rebuild_file_guard()
        self._install_control_guard()
