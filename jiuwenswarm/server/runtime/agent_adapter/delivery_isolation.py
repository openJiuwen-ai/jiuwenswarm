"""Read-only inputs and service state for protected project delivery."""

import logging
from pathlib import Path

from openjiuwen.core.sys_operation import OperationMode


def seal_delivery_mounts(spec, project):
    if not project:
        logging.getLogger(__name__).warning("Missing project directory, delivery mount protection skipped")
        return
    root = Path(project).resolve(strict=True)
    workspace = Path(spec.build_context.team_ws_root).resolve(strict=True)
    if root.is_relative_to(workspace) or workspace.is_relative_to(root):
        raise ValueError("Protected delivery needs separate project and team roots")
    state = workspace / "delivery"
    if state.is_symlink():
        raise ValueError("Invalid delivery state directory")
    state.mkdir(exist_ok=True)
    for member in spec.agents.values():
        op = member.sys_operation
        if op is None or op.mode != OperationMode.SANDBOX:
            raise ValueError("Protected project delivery requires sandboxed members")
        op = op.model_copy(deep=True)
        launcher = op.gateway_config.launcher_config
        if launcher.sandbox_type != "jiuwenbox" or launcher.launcher_type != "pre_deploy":
            raise ValueError("Protected project delivery requires read-only JiuwenBox mounts")
        fs = launcher.extra_params["policy"]["filesystem_policy"]
        mounts = fs["bind_mounts"]
        if not any(m["host_path"] == str(workspace) and m["sandbox_path"] == str(workspace)
                   for m in mounts):
            raise ValueError("Team workspace not mounted")
        for protected in (root, state):
            path = str(protected)
            if not any(m["sandbox_path"] == path for m in mounts):
                mounts.append({"host_path": path, "sandbox_path": path, "mode": "ro"})
            for mount in mounts:
                source = Path(mount["host_path"]).resolve()
                if source.is_relative_to(protected):
                    mount["mode"] = "ro"
                    target = mount["sandbox_path"]
                    if target not in fs.setdefault("read_only", []):
                        fs["read_only"].append(target)
                elif mount["sandbox_path"] == path:
                    raise ValueError("Mismatched protected mount")
                elif protected.is_relative_to(source):
                    # An alias of a writable parent also exposes its protected subtree.
                    target = str(Path(mount["sandbox_path"]) / protected.relative_to(source))
                    if target not in fs.setdefault("read_only", []):
                        fs["read_only"].append(target)
            if "read_write_promote" in fs:
                fs["read_write_promote"] = [p for p in fs["read_write_promote"] if p not in fs["read_only"]]
        # A cached ordinary operation must not be eligible for this request.
        op.id = "protected_" + op.id
        isolation = op.gateway_config.isolation
        isolation.prefix = "protected_" + (isolation.prefix or "")
        member.sys_operation = op
