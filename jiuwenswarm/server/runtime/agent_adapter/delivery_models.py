"""Server-owned per-project member model choices for explicit delivery requests."""
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat

logger = logging.getLogger(__name__)


def apply_delivery_models(spec, project, query, session_id, *, explicitly_selected=False):
    """Only change the model name on the selected account, never the endpoint or credentials."""
    root = os.environ.get("JIUWENSWARM_DATA_DIR")
    if not root or not project or not isinstance(query, str):
        return spec
    if query.strip().split(maxsplit=1)[:1] != ["/deliberative-delivery"]:
        if not explicitly_selected:
            return spec
        query = f"/deliberative-delivery {query}"
    project = str(Path(project).resolve())
    key = hashlib.sha256(project.encode()).hexdigest()
    registry = Path(root) / "delivery-models"
    path = registry / (key + ".json")
    if not path.is_file():
        return spec
    for entry in (registry, path):
        info = entry.lstat()
        if os.name != "posix" or stat.S_ISLNK(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Delivery model policy requires private server-owned files")
    policy = json.loads(path.read_text(encoding="utf-8"))
    if policy["project"] != project or policy["query_sha256"] != hashlib.sha256(query.strip().encode()).hexdigest():
        return spec
    agents = dict(spec.agents)
    leader = agents["leader"].model.model_request_config.model_name
    if policy["base"] != leader:
        raise ValueError("Delivery profile does not match selected model")
    for name, target in policy["members"].items():
        if name not in agents or name in ("leader", "teammate") or not re.fullmatch(r"[a-zA-Z0-9._-]+", target):
            raise ValueError("Invalid member or model in delivery policy")
        current = agents[name].model
        if current.model_request_config.model_name != leader:
            raise ValueError("Member already has a different model")
        model = current.model_copy(update={
            "model_client_config": current.model_client_config.model_copy(update={"model_name": target}),
            "model_request_config": current.model_request_config.model_copy(update={"model_name": target}),
        })
        agents[name] = agents[name].model_copy(update={"model": model})
    logger.info("Delivery model assignment session=%s members=%s", session_id, policy["members"])
    return spec.model_copy(update={"agents": agents})
