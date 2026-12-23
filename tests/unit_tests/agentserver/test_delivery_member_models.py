import hashlib
import json
import os
import pytest
from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
from jiuwenswarm.server.runtime.agent_adapter.delivery_models import apply_delivery_models


@pytest.mark.skipif(os.name != "posix", reason="Requires POSIX file permissions")
def test_delivery_models_are_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    agent = {"model": {"model_client_config": {"client_provider": "OpenAI", "api_base": "http://mock",
                                               "api_key": "mock", "model_name": "base"},
                       "model_request_config": {"model": "base"}}}
    spec = TeamAgentSpec.model_validate({"team_name": "test", "agents": dict.fromkeys(
        ["leader", "author", "reviewer"], agent)})
    q = "/deliberative-delivery review"
    project = str(tmp_path / "project")
    registry = tmp_path / "delivery-models"
    registry.mkdir(mode=0o700)
    path = registry / (hashlib.sha256(project.encode()).hexdigest() + ".json")
    policy = {"base": "base", "project": project, "query_sha256": hashlib.sha256(q.encode()).hexdigest(),
              "members": {"reviewer": "other"}}
    path.write_text(json.dumps(policy))
    path.chmod(0o600)
    assert apply_delivery_models(spec, project, "ordinary", "s") is spec
    assert apply_delivery_models(spec, project, q+"x", "s") is spec
    assert apply_delivery_models(spec, project+"x", q, "s") is spec
    new = apply_delivery_models(spec, project, q, "s")
    assert new.agents["reviewer"].model.model_request_config.model_name == "other"
    assert new.agents["reviewer"].model.model_client_config.model_name == "other"
    assert spec.agents["reviewer"].model.model_request_config.model_name == "base"
    assert new.agents["author"] is spec.agents["author"]
    assert new.agents["leader"] is spec.agents["leader"]
    selected = apply_delivery_models(spec, project, "review", "s", explicitly_selected=True)
    assert selected == new
    registry.chmod(0o755)
    with pytest.raises(ValueError):
        apply_delivery_models(spec, project, q, "s")
    registry.chmod(0o700)
    path.chmod(0o644)
    with pytest.raises(ValueError):
        apply_delivery_models(spec, project, q, "s")
