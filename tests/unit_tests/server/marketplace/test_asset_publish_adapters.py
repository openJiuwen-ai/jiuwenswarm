import json

import pytest
import yaml

from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishIdentity
from jiuwenswarm.server.runtime.marketplace.asset_publish_adapters import (
    PublishValidationError,
    normalize_and_validate,
)


def write(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def package(tmp_path, kind="plugin", **extra):
    root = tmp_path / "demo"
    root.mkdir()
    write(
        root,
        "manifest.json",
        dict(
            package_type=kind,
            id="demo",
            name="demo",
            version="0.1.0",
            description="Example",
            **extra,
        ),
    )
    return root


def run(root, kind="plugin", metadata=None):
    return normalize_and_validate(
        root, PublishIdentity(kind, "demo", "1.0.0"), metadata or {}
    )


def test_skill_preserves_body_roles_and_returns_compatible_wrapper(tmp_path):
    root = tmp_path / "demo"
    root.mkdir()
    body = "\n# Instructions\nKeep exact body.\n"
    (root / "SKILL.md").write_text(
        "---\nname: old\ndescription: Original\nkind: team-skill\nroles:\n- id: a\n- id: b\n---"
        + body
    )
    result = run(root, "skill", {"description": "New", "tags": ["one"]})
    text = (root / "SKILL.md").read_text()
    assert text.endswith(body)
    front = yaml.safe_load(text.split("---")[1])
    assert front["name"] == "demo" and front["version"] == "1.0.0"
    assert front["roles"] == [{"id": "a"}, {"id": "b"}]
    assert result["wrapper"]["runtime"] == {"type": "skill"}
    assert result["wrapper"]["metadata"] == {"author": "unknown", "tags": ["one"]}


@pytest.mark.parametrize("tags,expected", [(None, ["teamskills"]), ([], []), (["office"], ["office"])])
def test_ordinary_skill_keeps_existing_default_tags(tmp_path, tags, expected):
    (tmp_path / "SKILL.md").write_text("---\nname: demo\ndescription: Ordinary\n---\nDo work.")
    result = run(tmp_path, "skill", {} if tags is None else {"tags": tags})
    assert result["wrapper"]["metadata"]["tags"] == expected


@pytest.mark.parametrize(
    "header", ["name: x", "name: x\ndescription: d\nkind: team-skill\nroles: [{id: a}]"]
)
def test_rejects_invalid_skill_frontmatter(tmp_path, header):
    (tmp_path / "SKILL.md").write_text("---\n" + header + "\n---\nbody")
    with pytest.raises(PublishValidationError):
        run(tmp_path, "skill")


@pytest.mark.parametrize("kind", ["swarm-skill", "team-skill"])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
@pytest.mark.parametrize("script", [
    'options = {"agent_template": "reviewer"}',
    'options["agent_template"] = "reviewer"',
    'expert = options["agent_template"]',
    'options = dict(agent_template="reviewer")',
    'options.update(agent_template="reviewer")',
])
def test_swarm_skill_rejects_direct_script_expert_references(tmp_path, kind, encoding, script):
    (tmp_path / "SKILL.md").write_text(
        f"---\nname: demo\ndescription: Demo\nkind: {kind}\nroles: [{{id: a}}, {{id: b}}]\n---\nbody",
        encoding=encoding,
    )
    helper = tmp_path / "scripts" / "helpers" / "review.py"
    helper.parent.mkdir(parents=True)
    helper.write_text(script, encoding="utf-8")
    with pytest.raises(PublishValidationError) as error:
        run(tmp_path, "skill")
    assert error.value.code == "SWARMSKILL_EXPERT_REFERENCE_UNSUPPORTED"
    assert error.value.field == "scripts/helpers/review.py"


def test_swarm_skill_allows_expert_mentions_outside_script_fields(tmp_path):
    (tmp_path / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo\nkind: swarm-skill\n---\n"
        'Example: options={"agent_template": "reviewer"}', encoding="utf-8",
    )
    (tmp_path / "reference.md").write_text('options["agent_template"]', encoding="utf-8")
    (tmp_path / "workflow.py").write_text(
        '\"\"\"Documentation mentions agent_template.\"\"\"\n'
        '# options = {"agent_template": "reviewer"}\n'
        'prompt = \'Explain {"agent_template": "reviewer"}\'\n'
        'options = {"model": "demo"}\n', encoding="utf-8",
    )
    assert run(tmp_path, "skill")["dependencies"] == []


def test_ordinary_skill_does_not_apply_swarm_expert_restriction(tmp_path):
    (tmp_path / "SKILL.md").write_text("---\nname: demo\ndescription: Demo\n---\nbody", encoding="utf-8")
    (tmp_path / "workflow.py").write_text('options = {"agent_template": "reviewer"}', encoding="utf-8")
    assert run(tmp_path, "skill")["wrapper"]["runtime"] == {"type": "skill"}


@pytest.mark.parametrize(
    "key", ["persona", "agent_card", "model", "subagents", "memories", "rubrics"]
)
def test_plugin_forbidden_root_fields(tmp_path, key):
    root = package(tmp_path, **{key: {}})
    with pytest.raises(PublishValidationError) as error:
        run(root)
    assert error.value.field == key


@pytest.mark.parametrize(
    "path", ["../outside.py", "/tmp/tool.py", "C:\\private\\tool.py", "missing.py"]
)
def test_rejects_invalid_declared_paths(tmp_path, path):
    root = package(tmp_path, tools=[{"file": path}])
    with pytest.raises(PublishValidationError):
        run(root)


def test_nested_manifest_rejected(tmp_path):
    root = package(tmp_path)
    write(root, "nested/manifest.json", {})
    with pytest.raises(PublishValidationError) as error:
        run(root)
    assert error.value.code == "MULTIPLE_MANIFESTS"


def test_external_dependency_requires_acquisition_source(tmp_path):
    root = package(tmp_path, mcps=[{"connector": "external"}])
    with pytest.raises(PublishValidationError) as error:
        run(root)
    assert error.value.code == "DEPENDENCY_SOURCE_REQUIRED"
    result = run(
        root,
        metadata={"dependency_sources": {"external": "Install from official catalog"}},
    )
    assert result["dependencies"][0]["source"] == "Install from official catalog"


def test_expert_model_and_subagent_validation(tmp_path):
    root = package(
        tmp_path,
        "agent_template",
        persona={"dir": "persona"},
        model={"file": "model.json"},
        subagents=[{"dir": "child"}],
    )
    (root / "persona").mkdir()
    (root / "persona/p.md").write_text("# Expert")
    write(root, "model.json", {"model": {"model_id": "example"}})
    write(root, "child/.subagent.json", {"agent_name": "child"})
    assert run(root, "agent_template")["wrapper"] is None
    write(root, "child/.subagent.json", {"agent_name": "child", "subagents": []})
    with pytest.raises(PublishValidationError):
        run(root, "agent_template")


def test_agent_group_preserves_native_package_shape_for_hub(tmp_path):
    root = package(
        tmp_path,
        "agent_group",
        instruction="Coordinate the team",
        agents=["leader", "reviewer"],
        skills=["shared"],
    )
    write(
        root,
        "agents/leader/manifest.json",
        {
            "package_type": "agent_template",
            "name": "Team Lead",
            "description": "Leads the work",
            "persona": {"dir": "."},
        },
    )
    (root / "agents/leader/AGENT.md").write_text("# Lead")
    write(
        root,
        "agents/reviewer/manifest.json",
        {
            "package_type": "agent_template",
            "name": "Reviewer",
            "description": "Reviews the work",
            "persona": {"dir": "persona"},
        },
    )
    (root / "agents/reviewer/persona").mkdir()
    (root / "agents/reviewer/persona/reviewer.md").write_text("# Review")
    (root / "skills/shared").mkdir(parents=True)
    (root / "skills/shared/SKILL.md").write_text(
        "---\nname: shared\ndescription: Shared team skill\n---\n# Shared"
    )

    result = run(
        root,
        "agent_group",
        {"display_name": "Review Team", "description": "Published team"},
    )

    manifest = json.loads((root / "manifest.json").read_text())
    leader = json.loads((root / "agents/leader/manifest.json").read_text())
    reviewer = json.loads((root / "agents/reviewer/manifest.json").read_text())
    assert manifest["package_type"] == "agent_group"
    assert manifest["name"] == "demo" and manifest["version"] == "1.0.0"
    assert manifest["display_name"] == "Review Team"
    assert manifest["description"] == "Published team"
    assert manifest["instruction"] == "Coordinate the team"
    assert manifest["agents"] == ["leader", "reviewer"]
    assert manifest["skills"] == ["shared"]
    assert leader["package_type"] == "agent_template"
    assert reviewer["package_type"] == "agent_template"
    assert reviewer["persona"] == {"dir": "persona"}
    assert not (root / "agents/reviewer/.subagent.json").exists()
    assert result["wrapper"] is None


def test_agent_group_rejects_windows_absolute_member_reference(tmp_path):
    root = package(
        tmp_path,
        "agent_group",
        agents=["leader"],
    )
    write(
        root,
        "agents/leader/manifest.json",
        {
            "package_type": "agent_template",
            "name": "Team Lead",
            "description": "Leads the work",
            "persona": {"dir": r"C:\\private"},
        },
    )

    with pytest.raises(PublishValidationError) as error:
        run(root, "agent_group")

    assert error.value.code == "INVALID_REFERENCE"
    assert error.value.field == "persona.dir"


def _agent_group_with_leader(tmp_path, *, instruction):
    root = package(
        tmp_path,
        "agent_group",
        instruction=instruction,
        agents=["leader"],
    )
    write(
        root,
        "agents/leader/manifest.json",
        {
            "package_type": "agent_template",
            "name": "Team Lead",
            "description": "Leads the work",
            "persona": {"dir": "."},
        },
    )
    (root / "agents/leader/AGENT.md").write_text("# Lead")
    return root


def test_agent_group_accepts_bilingual_instruction_map(tmp_path):
    instruction = {
        "zh": "团长协调成员完成交付。",
        "en": "The leader coordinates members to deliver.",
    }
    root = _agent_group_with_leader(tmp_path, instruction=instruction)
    result = run(
        root,
        "agent_group",
        {"display_name": "Bilingual Team", "description": "Published team"},
    )
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["instruction"] == instruction
    assert result["wrapper"] is None


@pytest.mark.parametrize(
    "instruction",
    [
        {"zh": "只有中文"},
        {"en": "English only"},
        {"cn": "legacy cn key"},
    ],
)
def test_agent_group_accepts_single_slot_instruction_map(tmp_path, instruction):
    root = _agent_group_with_leader(tmp_path, instruction=instruction)
    run(root, "agent_group", {"description": "Published team"})
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["instruction"] == instruction


@pytest.mark.parametrize(
    "instruction",
    [
        {"fr": "bonjour"},
        {"zh": ""},
        {"zh": "ok", "en": 1},
        [],
        12,
    ],
)
def test_agent_group_rejects_invalid_instruction_shapes(tmp_path, instruction):
    root = _agent_group_with_leader(tmp_path, instruction=instruction)
    with pytest.raises(PublishValidationError) as error:
        run(root, "agent_group", {"description": "Published team"})
    assert error.value.field == "instruction"


def mcp(tmp_path, server):
    root = package(
        tmp_path,
        "mcp",
        display_name={"zh": "示例", "en": "Demo"},
        display_description={"zh": "示例", "en": "Demo"},
        integration={"type": "remote-mcp", "file": "mcp.json"},
    )
    write(root, "mcp.json", {"mcpServers": {"demo": server}})
    return root


def test_mcp_placeholder_needs_schema(tmp_path):
    root = mcp(
        tmp_path,
        {
            "url": "https://example.com/mcp",
            "headers": {"Authorization": "Bearer ${TOKEN}"},
        },
    )
    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert error.value.code == "UNDEFINED_PLACEHOLDER"
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["credentials"] = {"type": "token", "file": "token-schema.json"}
    write(root, "manifest.json", manifest)
    write(root, "token-schema.json", {"fields": [{"key": "TOKEN", "required": True}]})
    assert run(root, "mcp")["wrapper"] is None


@pytest.mark.parametrize(
    "declares_entrypoint, extra_args, env, expected_error",
    [
        (True, [], {}, None),
        (False, [], {}, "UNDEFINED_PLACEHOLDER"),
        (True, [], {"OTHER": "${MCP_PACKAGE_ENTRYPOINT}"}, "UNDEFINED_PLACEHOLDER"),
        (True, ["--path=${MCP_PACKAGE_ENTRYPOINT}"], {}, "UNDEFINED_PLACEHOLDER"),
        (True, ["${OTHER}"], {}, "UNDEFINED_PLACEHOLDER"),
        (True, ["${MCP_PACKAGE_ENTRYPOINT}"], {}, "INVALID_PACKAGE"),
    ],
)
def test_mcp_publish_only_exempts_the_declared_entrypoint_arg(
    tmp_path, declares_entrypoint, extra_args, env, expected_error
):
    integration = {"type": "stdio-mcp", "file": "mcp.json"}
    if declares_entrypoint:
        integration["entrypoint"] = "server.py"
    root = package(tmp_path, "mcp", integration=integration)
    (root / "server.py").write_text("# MCP entrypoint\n", encoding="utf-8")
    write(root, "mcp.json", {
        "mcpServers": {
            "demo": {
                "command": "python",
                "args": ["-B", "${MCP_PACKAGE_ENTRYPOINT}", *extra_args],
                "env": env,
            }
        }
    })
    config_path = root / "mcp.json"
    before = config_path.read_bytes()

    if expected_error is None:
        assert run(root, "mcp")["wrapper"] is None
    else:
        with pytest.raises(PublishValidationError) as error:
            run(root, "mcp")
        assert error.value.code == expected_error

    assert config_path.read_bytes() == before


@pytest.mark.parametrize("header", ["Authorization", "authorization"])
def test_host_oauth_mcp_normalizes_legacy_host_provided_access_token(tmp_path, header):
    root = mcp(tmp_path, {
        "url": "https://mcp.canva.cn/mcp",
        "headers": {header: "Bearer ${OAUTH_ACCESS_TOKEN}", "X-Client": "desktop"},
    })
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["credentials"] = {"type": "oauth"}
    write(root, "manifest.json", manifest)

    result = run(root, "mcp")
    assert result["wrapper"] is None
    assert "mcp.host_oauth_authorization" in result["normalizations"]
    config = json.loads((root / "mcp.json").read_text())
    assert config["mcpServers"]["demo"]["headers"] == {"X-Client": "desktop"}
    assert not (root / "token-schema.json").exists()


@pytest.mark.parametrize("placeholder", ["TOKEN", "OAUTH_ACCESS_T0KEN", "OAUTH_UNDECLARED", "OAUTH_ACCESS_TOKEN"])
def test_host_oauth_does_not_allow_arbitrary_placeholders(tmp_path, placeholder):
    root = mcp(tmp_path, {
        "url": "https://mcp.canva.cn/mcp",
        "headers": {"Authorization": "Bearer ${OAUTH_ACCESS_TOKEN}", "X-Extra": "${" + placeholder + "}"},
    })
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["credentials"] = {"type": "oauth"}
    write(root, "manifest.json", manifest)

    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert error.value.code == "UNDEFINED_PLACEHOLDER"
    assert error.value.field == "credentials"


@pytest.mark.parametrize("credential_type", [None, "token"])
def test_access_token_placeholder_requires_schema_without_host_oauth(tmp_path, credential_type):
    root = mcp(tmp_path, {
        "url": "https://example.com/mcp",
        "headers": {"Authorization": "Bearer ${OAUTH_ACCESS_TOKEN}"},
    })
    if credential_type:
        manifest = json.loads((root / "manifest.json").read_text())
        manifest["credentials"] = {"type": credential_type, "file": "token-schema.json"}
        write(root, "manifest.json", manifest)
        write(root, "token-schema.json", {"fields": []})

    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert error.value.code == "UNDEFINED_PLACEHOLDER"


@pytest.mark.parametrize("authorization", ["Bearer privatevalue", "Bearer ${OAUTH_ACCESS_TOKEN}privatevalue"])
def test_host_oauth_still_rejects_literal_credentials(tmp_path, authorization):
    root = mcp(tmp_path, {
        "url": "https://mcp.canva.cn/mcp",
        "headers": {"Authorization": authorization},
    })
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["credentials"] = {"type": "oauth"}
    write(root, "manifest.json", manifest)

    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert error.value.code == "SENSITIVE_CONTENT"
    assert "privatevalue" not in str(error.value)


@pytest.mark.parametrize(
    "server",
    [
        {
            "url": "https://example.com",
            "headers": {"Authorization": "Bearer privatevalue"},
        },
        {"url": "https://example.com?api_key=privatevalue"},
        {"url": "https://user:privatevalue@example.com"},
    ],
)
def test_mcp_rejects_credentials_without_echoing_them(tmp_path, server):
    root = mcp(tmp_path, server)
    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert "privatevalue" not in str(error.value)


def test_rename_with_self_reference_is_blocked(tmp_path):
    root = package(tmp_path, tools=[{"file": "tool.py"}])
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["id"] = "old"
    write(root, "manifest.json", manifest)
    (root / "tool.py").write_text("from old.tools import Tool")
    with pytest.raises(PublishValidationError) as error:
        run(root)
    assert error.value.code == "UNSAFE_IDENTITY_RENAME"


@pytest.mark.parametrize(
    "server",
    [
        {
            "url": "https://example.com",
            "headers": {"Authorization": "Bearer ${TOKEN}privatevalue"},
        },
        {"url": "https://example.com", "env": {"API_KEY": "${TOKEN}:privatevalue"}},
        {"url": "https://example.com", "args": ["/Users/private/run.js"]},
    ],
)
def test_mcp_rejects_partial_placeholders_and_machine_paths(tmp_path, server):
    root = mcp(tmp_path, server)
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["credentials"] = {"type": "cli-oauth"}
    write(root, "manifest.json", manifest)
    with pytest.raises(PublishValidationError):
        run(root, "mcp")


def test_skill_rejects_missing_relative_markdown_reference(tmp_path):
    (tmp_path / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\n---\nRead [guide](docs/missing.md)."
    )
    with pytest.raises(PublishValidationError) as error:
        run(tmp_path, "skill")
    assert error.value.code == "MISSING_REFERENCE"



def test_skill_accepts_existing_directory_markdown_reference(tmp_path):
    """AI-generated skills commonly link a folder, e.g. ``[templates/](templates/)``."""
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "SKILL.md.template").write_text("# template")
    (tmp_path / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\n---\n"
        "Files live in [templates/](templates/) and [one](templates/SKILL.md.template)."
    )

    run(tmp_path, "skill")


def test_skill_rejects_missing_directory_markdown_reference(tmp_path):
    (tmp_path / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\n---\nFiles live in [templates/](templates/)."
    )
    with pytest.raises(PublishValidationError) as error:
        run(tmp_path, "skill")
    assert error.value.code == "MISSING_REFERENCE"


@pytest.mark.parametrize("kind", ["plugin", "agent_template"])
def test_embedded_mcp_directory_rejects_nested_credentials(tmp_path, kind):
    root = package(tmp_path, kind, mcps=[{"dir": "mcps"}])
    write(
        root,
        "mcps/nested/server.json",
        {
            "mcpServers": {
                "demo": {
                    "url": "https://example.com",
                    "headers": {"Authorization": "Bearer privatevalue"},
                }
            }
        },
    )
    with pytest.raises(PublishValidationError) as error:
        run(root, kind)
    assert error.value.code == "SENSITIVE_CONTENT"
    assert "privatevalue" not in str(error.value)


def test_embedded_mcp_directory_accepts_placeholder_config(tmp_path):
    root = package(tmp_path, mcps=[{"dir": "mcps"}])
    write(
        root,
        "mcps/server.json",
        {
            "mcpServers": {
                "demo": {
                    "url": "https://example.com",
                    "headers": {"Authorization": "Bearer ${TOKEN}"},
                }
            }
        },
    )
    assert run(root)["dependencies"][0]["embedded"] is True


def test_expert_model_rejects_literal_credentials(tmp_path):
    root = package(tmp_path, "agent_template", model={"file": "model.json"})
    write(
        root, "model.json", {"model": {"model_id": "demo", "api_key": "privatevalue"}}
    )
    with pytest.raises(PublishValidationError) as error:
        run(root, "agent_template")
    assert error.value.code == "SENSITIVE_CONTENT"
    assert "privatevalue" not in str(error.value)


@pytest.mark.parametrize("default", ["privatevalue", 0, False])
def test_embedded_token_schema_rejects_stored_defaults(tmp_path, default):
    root = package(tmp_path, mcps=[{"dir": "mcps"}])
    write(
        root,
        "mcps/token-schema.json",
        {"fields": [{"key": "TOKEN", "default": default}]},
    )
    with pytest.raises(PublishValidationError) as error:
        run(root)
    assert error.value.code == "SENSITIVE_CONTENT"
    assert "privatevalue" not in str(error.value)


def test_team_skill_roles_reject_embedded_credentials(tmp_path):
    (tmp_path / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\nkind: team-skill\nroles:\n- id: a\n  model:\n    api_key: privatevalue\n- id: b\n---\nBody"
    )
    with pytest.raises(PublishValidationError) as error:
        run(tmp_path, "skill")
    assert error.value.code == "SENSITIVE_CONTENT"
    assert "privatevalue" not in str(error.value)


@pytest.mark.parametrize(
    "server",
    [
        {"url": "https://example.com", "env": {"API_KEY": 123456}},
        {"url": "https://example.com", "args": ["--api-key", "${TOKEN}privatevalue"]},
    ],
)
def test_mcp_rejects_nonstring_credentials_and_partial_cli_placeholders(
    tmp_path, server
):
    root = mcp(tmp_path, server)
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["credentials"] = {"type": "cli-oauth"}
    write(root, "manifest.json", manifest)
    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert error.value.code == "SENSITIVE_CONTENT"


def test_remote_mcp_url_requires_http_scheme_before_upload(tmp_path):
    root = mcp(tmp_path, {"url": "${MCP_URL}"})
    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert error.value.field == "mcp.url"


@pytest.mark.parametrize(
    "token_field,value",
    [
        ("max_tokens", 1500),
        ("max_tokens", "1500"),
        ("max_output_tokens", 2048),
        ("max_completion_tokens", 4096),
        ("context_tokens", 32000),
        ("budget_tokens", 1024),
        ("total_tokens", 8192),
        ("token_limit", 4096),
    ],
)
def test_expert_model_allows_numeric_token_budget_keys(tmp_path, token_field, value):
    root = package(tmp_path, "agent_template", model={"file": "model.json"})
    write(
        root,
        "model.json",
        {
            "model": {
                "model_id": "demo",
                "api_key": "${LLM_API_KEY}",
                token_field: value,
            }
        },
    )
    assert run(root, "agent_template")["wrapper"] is None


@pytest.mark.parametrize(
    "secret_key,value",
    [
        ("token", 12345),
        ("access_token", "privatevalue"),
        ("api_token", "privatevalue"),
        ("refresh_token", 99999),
        ("token_limit", "sk-live-secret123"),
        ("max_tokens", "Bearer secret-value"),
        ("max_tokens", True),
    ],
)
def test_expert_model_still_rejects_auth_token_credentials(tmp_path, secret_key, value):
    root = package(tmp_path, "agent_template", model={"file": "model.json"})
    write(
        root,
        "model.json",
        {"model": {"model_id": "demo", secret_key: value}},
    )
    with pytest.raises(PublishValidationError) as error:
        run(root, "agent_template")
    assert error.value.code == "SENSITIVE_CONTENT"


@pytest.mark.parametrize(
    "extra_args,should_pass",
    [
        (["--max-tokens", "1500"], True),
        (["--max-tokens=1500"], True),
        (["--budget-tokens", "2048"], True),
        (["--max-tokens", "sk-live-secret123"], False),
        (["--max-tokens=sk-live-secret123"], False),
        (["--api-token", "literal-secret"], False),
        (["--api-token=literal-secret"], False),
        (["--api-token", "${API_TOKEN}"], True),
    ],
)
def test_mcp_args_allows_numeric_token_budget_flags_and_rejects_secret_flags(
    tmp_path, extra_args, should_pass
):
    root = package(
        tmp_path,
        "mcp",
        integration={"type": "stdio-mcp", "file": "mcp.json", "entrypoint": "server.py"},
        credentials={"type": "token", "file": "token-schema.json"},
    )
    (root / "server.py").write_text("# MCP entrypoint\n", encoding="utf-8")
    write(root, "token-schema.json", {"fields": [{"key": "API_TOKEN"}]})
    write(
        root,
        "mcp.json",
        {
            "mcpServers": {
                "demo": {
                    "command": "python",
                    "args": ["-B", "${MCP_PACKAGE_ENTRYPOINT}", *extra_args],
                }
            }
        },
    )
    if should_pass:
        assert run(root, "mcp")["wrapper"] is None
    else:
        with pytest.raises(PublishValidationError) as error:
            run(root, "mcp")
        assert error.value.code == "SENSITIVE_CONTENT"


@pytest.mark.parametrize(
    "schema_path",
    [
        "credentials.json",
        "config/credentials.json",
        "config/Credentials.JSON",
        "config/token.json",
        "config/tokens.json",
        "out/token_schema.json",
        "OUT/token_schema.json",
        "Node_Modules/token_schema.json",
        "__PYCACHE__/token_schema.json",
        "config/secret.key",
        "config/cert.p12",
        "config/cert.pfx",
        ".env",
        ".env.local",
    ],
)
def test_mcp_token_credentials_rejects_archive_excluded_schema_paths(tmp_path, schema_path):
    root = package(
        tmp_path,
        "mcp",
        integration={"type": "stdio-mcp", "file": "mcp.json"},
        credentials={"type": "token", "file": schema_path},
    )
    write(
        root,
        "mcp.json",
        {
            "mcpServers": {
                "demo": {
                    "command": "python",
                    "args": ["server.py"],
                    "env": {"API_TOKEN": "${API_TOKEN}"},
                }
            }
        },
    )
    write(root, schema_path, {"fields": [{"key": "API_TOKEN", "required": True}]})
    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert error.value.code == "INVALID_REFERENCE"
    assert error.value.field == "credentials.file"
    assert "token_schema.json" in str(error.value)


@pytest.mark.parametrize("template_name", [".env.example", ".env.template"])
def test_mcp_token_credentials_does_not_flag_allowed_env_templates_as_excluded(
    tmp_path, template_name
):
    root = package(
        tmp_path,
        "mcp",
        integration={"type": "stdio-mcp", "file": "mcp.json"},
        credentials={"type": "token", "file": template_name},
    )
    write(
        root,
        "mcp.json",
        {
            "mcpServers": {
                "demo": {
                    "command": "python",
                    "args": ["server.py"],
                    "env": {"API_TOKEN": "${API_TOKEN}"},
                }
            }
        },
    )
    write(root, template_name, {"fields": [{"key": "API_TOKEN", "required": True}]})
    assert run(root, "mcp")["wrapper"] is None


@pytest.mark.parametrize(
    "credentials_block,expected_code",
    [
        ({"type": "token"}, "INVALID_PACKAGE"),
        ({"type": "token", "file": "   "}, "INVALID_PACKAGE"),
        ({"type": "token", "file": "config/missing_schema.json"}, "INVALID_REFERENCE"),
    ],
)
def test_mcp_token_credentials_rejects_missing_schema_even_for_skill_only(
    tmp_path, credentials_block, expected_code
):
    root = package(
        tmp_path,
        "mcp",
        integration={"type": "skill-only"},
        credentials=credentials_block,
        skills=[{"dir": "skills/demo"}],
    )
    write(root, "skills/demo/SKILL.md", "---\nname: demo\ndescription: d\n---\nBody\n")
    with pytest.raises(PublishValidationError) as error:
        run(root, "mcp")
    assert error.value.code == expected_code
    assert error.value.field == "credentials.file"
