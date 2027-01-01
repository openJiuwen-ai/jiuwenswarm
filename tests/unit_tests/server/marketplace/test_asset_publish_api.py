import json
import zipfile
from email.parser import BytesParser
from email.policy import default
from io import BytesIO

import httpx
import pytest
import yaml

from jiuwenswarm.extensions.app_market.app_market.models import AppManifest
from jiuwenswarm.extensions.app_market.app_market.storage import MarketStorage
from jiuwenswarm.server.runtime.marketplace.asset_publish_api import (
    AssetPublishAPI,
    PublishAPIError,
    resolve_local_asset,
)
from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishResult
from jiuwenswarm.server.runtime.marketplace.hub_publish_client import HubPublishClient
from tests.unit_tests.agentserver.mcp.manifest_helpers import write_canva_oauth_package


class Publisher:
    calls = 0

    async def publish(self, request, *, auth):
        self.calls += 1
        return PublishResult(
            "remote-id",
            request.identity,
            "pending_moderation",
            request.visibility,
            False,
        )


@pytest.fixture
def api(tmp_path):
    root = tmp_path / "resources"
    root.mkdir()
    (root / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill\n---\nbody\n"
    )
    publisher = Publisher()

    def resolve(kind, local_id):
        if kind != "skill" or local_id != "demo":
            raise PublishAPIError("RESOURCE_NOT_FOUND")
        return root

    instance = AssetPublishAPI(
        tmp_path / "state",
        publisher=publisher,
        resolver=resolve,
        hub_url="https://example.com",
    )
    yield instance, publisher, tmp_path
    instance.store.close()


def params(**kwargs):
    return {
        "auth": {"access_token": "synthetic-user-token", "oauth_provider": "gitcode"},
        **kwargs,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [False, True])
async def test_swarm_expert_reference_blocks_prepare_before_upload(api, force):
    server, publisher, tmp_path = api
    source = tmp_path / "resources"
    (source / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo\nkind: swarm-skill\n---\nbody", encoding="utf-8",
    )
    (source / "workflow.py").write_text('options = {"agent_template": "reviewer"}', encoding="utf-8")
    original = (source / "SKILL.md").read_bytes()
    try:
        with pytest.raises(PublishAPIError) as error:
            await server.call("prepare", params(
                kind="skill", local_id="demo", force=force,
                metadata={"asset_name": "demo", "version": "1.0.0"},
            ), gateway_user="browser-user")
        assert error.value.code == "SWARMSKILL_EXPERT_REFERENCE_UNSUPPORTED"
        assert error.value.field == "workflow.py"
        assert publisher.calls == 0
        assert not list((tmp_path / "state").rglob("artifact.zip"))
        assert (source / "SKILL.md").read_bytes() == original
    finally:
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("declares_roles", [False, True])
@pytest.mark.parametrize("use_pack", [False, True])
async def test_local_app_publishes_wrapped_snapshot_with_owner_and_version_checks(
    tmp_path, monkeypatch, declares_roles, use_pack,
):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.marketplace.asset_publish_api.get_app_market_dir",
        lambda: tmp_path / "app_market",
    )
    app_dir = tmp_path / "demo"
    app_dir.mkdir()
    html = (
        '<head><meta name="application-version" content="1.2-beta.1">'
        '<meta name="description" content="Local app description"></head><body>Demo</body>'
    )
    (app_dir / "main.htm").write_text(html, encoding="utf-8")
    (app_dir / ".env").write_text("EXAMPLE_SECRET=demo", encoding="utf-8")
    for relative in ("data/state.json", "scripts/start.sh", "out/bundle.js", "app.log", "logs/runtime.log"):
        path = app_dir / relative
        path.parent.mkdir(exist_ok=True)
        path.write_text("demo", encoding="utf-8")
    storage = MarketStorage(str(tmp_path / "app_market"))
    storage.save_manifest("demo", AppManifest(
        app_id="demo", name="demo--app", version="1.2-beta.1", run_type="static",
        page_entry_path="main.htm", work_dir=str(app_dir), owner_id="browser-user",
        permissions=[] if declares_roles else ["ai"],
    ))
    declaration = {
        "schema_version": 1,
        "session_groups": [{
            "id": "guide",
            "mode": "agent",
            "session_description": "A new session for each game.",
            "roles": [{"id": "guide", "name": "Guide", "description": "Helps players"}],
        }],
    }
    role_file = app_dir / "app-ai-roles.json"
    uploaded = []

    async def upload(request):
        body = await request.aread()
        message = BytesParser(policy=default).parsebytes(
            f"Content-Type: {request.headers['content-type']}\r\n\r\n".encode() + body
        )
        fields = {
            part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
            for part in message.iter_parts()
        }
        uploaded.append(fields)
        return httpx.Response(200, json={"code": 200, "data": {
            "asset_id": "app-asset", "asset_type": "app", "plugin_type": "app",
            "name": "demo--app", "version": "1.2-beta.1", "visibility": "public",
            "publish_result": "pending_moderation",
        }})

    server = AssetPublishAPI(
        tmp_path / "state",
        publisher=HubPublishClient(base_url="https://example.invalid", transport=httpx.MockTransport(upload)),
        hub_url="https://example.invalid",
    )
    owner = "browser-user"
    ref = {"kind": "app", "local_id": "demo"}
    try:
        with pytest.raises(PublishAPIError, match="RESOURCE_NOT_FOUND"):
            await server.call("describe", ref, gateway_user="other-user")
        defaults = (await server.call("describe", ref, gateway_user=owner))["defaults"]
        assert defaults["asset_name"] == defaults["display_name"] == "demo--app"
        assert defaults["version"] == "1.2-beta.1"
        assert defaults["description"] == "Local app description"
        assert "requires_project" not in defaults
        metadata = defaults
        instructions = app_dir / "PACK.md"
        (app_dir / "INSTALL.md").write_text("Initialize", encoding="utf-8")
        instructions.write_text("Copy the entry", encoding="utf-8")
        preview = await server.call("prepare", params(**ref, metadata=metadata), gateway_user=owner)
        assert preview["pack_instructions"]["text"] == "Copy the entry"
        assert "draft_id" not in preview and not uploaded
        instructions.unlink()
        overridden = await server.call(
            "prepare", params(**ref, metadata={**metadata, "version": "2.0"}), gateway_user=owner,
        )
        assert overridden["version"] == "1.2-beta.1"
        if declares_roles:
            role_file.write_text('{"schema_version": 1, "session_groups": []}', encoding="utf-8")
            with pytest.raises(PublishAPIError, match="INVALID_PACKAGE") as exc:
                await server.call("prepare", params(**ref, metadata=metadata), gateway_user=owner)
            assert exc.value.field == "app-ai-roles.json"
            role_file.write_text(json.dumps(declaration), encoding="utf-8")
        if use_pack:
            from jiuwenswarm.extensions.app_market.manager import AppMarketError, AppMarketManager

            instructions.write_text("Copy the entry", encoding="utf-8")
            manager = AppMarketManager(str(tmp_path / "app_market"))

            async def request(method, payload):
                output = next((tmp_path / "app_market/pack_ops").glob("*/output"))
                if method.value == "project.create":
                    assert payload["project_dir"] == str(output)
                    return True, {"project_id": "temp", "project_dir": str(output)}
                if method.value == "project.remove":
                    return True, {}
                if method.value == "session.create":
                    assert payload["mode"] == "agent.work.normal"
                    assert payload["project_id"] == "temp" and payload["permissions_profile"] == "full_access"
                    return True, {
                        "session_id": "pack", "projectId": "temp", "projectDir": str(output),
                        "permission_selection": {"profile": "full_access"},
                    }
                assert method.value == "chat.send" and "Copy the entry" in payload["query"]
                (output / "main.htm").write_text(html, encoding="utf-8")
                (output / "proof.txt").write_text("packed", encoding="utf-8")
                if declares_roles:
                    (output / role_file.name).write_bytes(role_file.read_bytes())
                return True, {"content": "APP_OPERATION_OK"}

            job = manager.start_pack("demo", owner, preview["pack_instructions"]["digest"], request)
            with pytest.raises(AppMarketError) as conflict:
                manager.start_pack("demo", owner, preview["pack_instructions"]["digest"], request)
            assert conflict.value.code == "app_operation_conflict"
            await manager._jobs[job["job_id"]].task
            metadata = {**metadata, "pack_job_id": job["job_id"]}
        draft = await server.call("prepare", params(**ref, metadata=metadata), gateway_user=owner)
        if use_pack:
            assert not (tmp_path / "app_market/pack_ops" / job["job_id"]).exists()
            with pytest.raises(PublishAPIError):
                await server.call("prepare", params(**ref, metadata=metadata), gateway_user=owner)
        assert draft["can_submit"]
        assert set(draft["excluded"]) == (set() if use_pack else {
            ".env", "data/", "scripts/start.sh", "app.log", "logs/runtime.log",
        })
        assert uploaded == []
        operation = await server.call(
            "commit", params(draft_id=draft["draft_id"], request_id="app-publish"), gateway_user=owner,
        )
        await server.service.wait_idle()
        status = await server.call("status", params(operation_id=operation["operation_id"]), gateway_user=owner)
        assert status["execution_status"] == "completed"
        fields, = uploaded
        assert fields["asset_name"] == b"demo--app"
        assert fields["plugin_version"] == b"1.2-beta.1"
        assert not {"tags", "description", "display_name"} & fields.keys()
        with zipfile.ZipFile(BytesIO(fields["file"])) as archive:
            wrapper = yaml.safe_load(archive.read("demo--app/plugin.yaml"))
            assert wrapper["runtime"] == {"type": "app"}
            assert wrapper["description"] == defaults["description"]
            assert wrapper["metadata"]["app"] == {"permissions": ["ai"], "requires_project": True}
            expected_files = {
                "demo--app/plugin.yaml", "demo--app/demo--app/index.html",
                "demo--app/demo--app/main.htm", "demo--app/demo--app/out/bundle.js",
            }
            if use_pack:
                expected_files.remove("demo--app/demo--app/out/bundle.js")
                expected_files.add("demo--app/demo--app/proof.txt")
                assert archive.read("demo--app/demo--app/proof.txt") == b"packed"
            else:
                expected_files.add("demo--app/demo--app/INSTALL.md")
            if declares_roles:
                bundled_roles = "demo--app/demo--app/app-ai-roles.json"
                expected_files.add(bundled_roles)
                assert json.loads(archive.read(bundled_roles)) == declaration
                assert storage.load_manifest("demo").permissions == []
            assert set(archive.namelist()) == set(draft["files"]) == expected_files
            assert archive.read("demo--app/demo--app/index.html").decode() == html
        assert not (app_dir / "index.html").exists()
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_app_publish_uses_registered_version_and_aligns_entry_page(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.marketplace.asset_publish_api.get_app_market_dir",
        lambda: tmp_path / "app_market",
    )
    app_dir = tmp_path / "demo"
    app_dir.mkdir()
    html = '<html><head><meta name="application-version" content="1.0.0"></head><body>Demo</body></html>'
    entry = app_dir / "index.html"
    entry.write_text(html, encoding="utf-8")
    storage = MarketStorage(str(tmp_path / "app_market"))
    storage.save_manifest("demo", AppManifest(
        app_id="demo", name="demo-app", version="2.1.0", run_type="static",
        page_entry_path="index.html", work_dir=str(app_dir), owner_id="browser-user",
    ))
    server = AssetPublishAPI(tmp_path / "state", hub_url="https://example.invalid")
    try:
        defaults = (
            await server.call("describe", {"kind": "app", "local_id": "demo"}, gateway_user="browser-user")
        )["defaults"]
        assert defaults["version"] == "2.1.0"
        draft = await server.call(
            "prepare",
            params(kind="app", local_id="demo", metadata={**defaults, "version": "9.9.9"}),
            gateway_user="browser-user",
        )
        assert draft["version"] == "2.1.0"
        assert "index.html: application-version 1.0.0 -> 2.1.0" in draft["normalizations"]
        package_dir = tmp_path / "state" / "packages"
        archives = set(package_dir.rglob("artifact.zip"))
        first_archive, = archives
        with zipfile.ZipFile(first_archive) as archive:
            packaged = archive.read("demo-app/demo-app/index.html").decode("utf-8")
        assert 'content="2.1.0"' in packaged
        assert entry.read_text(encoding="utf-8") == html

        entry.write_text("<html><body>no declaration</body></html>", encoding="utf-8")
        undeclared = await server.call(
            "prepare",
            params(kind="app", local_id="demo", metadata={**defaults, "version": "9.9.9"}),
            gateway_user="browser-user",
        )
        assert undeclared["version"] == "2.1.0"
        assert not any("application-version" in item for item in undeclared["normalizations"])
        new_archive, = set(package_dir.rglob("artifact.zip")) - archives
        with zipfile.ZipFile(new_archive) as archive:
            assert archive.read("demo-app/demo-app/index.html").decode("utf-8") == (
                "<html><body>no declaration</body></html>"
            )

        prefix = b'<html><head><meta name="application-version" content="1"><!--'
        end_head = b"--></head>"
        near_limit = prefix + b"x" * (65536 - len(prefix) - len(end_head)) + end_head + b"<body>demo</body>"
        entry.write_bytes(near_limit)
        with pytest.raises(PublishAPIError, match="APP_ENTRY_HEAD_TOO_LARGE") as overflow:
            await server.call(
                "prepare", params(kind="app", local_id="demo", metadata=defaults),
                gateway_user="browser-user",
            )
        assert overflow.value.field == "index.html"
        assert entry.read_bytes() == near_limit
        assert set(package_dir.rglob("artifact.zip")) == archives | {new_archive}

        # Moving the close of the head forward by the version growth fits exactly.
        entry.write_bytes(near_limit.replace(b"xxxx", b"", 1))
        aligned = await server.call(
            "prepare", params(kind="app", local_id="demo", metadata=defaults),
            gateway_user="browser-user",
        )
        assert aligned["can_submit"] is True
    finally:
        await server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_header", [False, True])
async def test_prepare_canva_oauth_package_without_upload_or_credential_lookup(tmp_path, monkeypatch, legacy_header):
    from jiuwenswarm.server.runtime.mcp.credential import CredentialStore

    installed = write_canva_oauth_package(tmp_path / "installed" / "canva", legacy_header=legacy_header)
    original_files = {p.relative_to(installed): p.read_bytes() for p in installed.rglob("*") if p.is_file()}
    publisher = Publisher()
    server = AssetPublishAPI(
        tmp_path / "state",
        publisher=publisher,
        resolver=lambda kind, local_id: installed,
        hub_url="https://example.invalid",
    )

    def reject_credential_lookup(*args, **kwargs):
        raise AssertionError("Publishing must not read runtime credentials")

    monkeypatch.setattr(CredentialStore, "get_all", reject_credential_lookup)
    monkeypatch.setattr(CredentialStore, "get_token", reject_credential_lookup)
    try:
        description = await server.call(
            "describe", params(kind="mcp", local_id="canva"), gateway_user="browser-user"
        )
        draft = await server.call(
            "prepare",
            params(kind="mcp", local_id="canva", metadata=description["defaults"]),
            gateway_user="browser-user",
        )

        assert draft["can_submit"] is True
        assert draft["errors"] == []
        assert publisher.calls == 0
        assert set(draft["files"]) == {"manifest.json", "mcp.json", "icon.png", "skills/canva-guide/SKILL.md"}
        archives = list((tmp_path / "state" / "packages").rglob("artifact.zip"))
        assert len(archives) == 1
        with zipfile.ZipFile(archives[0]) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            config = json.loads(archive.read("mcp.json"))
        assert manifest["credentials"] == {"type": "oauth"}
        assert "headers" not in config["mcpServers"]["canva"]
        assert "OAUTH_ACCESS_TOKEN" not in json.dumps(config)
        assert ("mcp.host_oauth_authorization" in draft["normalizations"]) is legacy_header
        assert original_files == {p.relative_to(installed): p.read_bytes() for p in installed.rglob("*") if p.is_file()}
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_five_calls_and_request_scope_cannot_be_forged(api):
    server, publisher, _ = api
    describe = await server.call(
        "describe", params(kind="skill", local_id="demo"), gateway_user="browser-user"
    )
    assert describe["defaults"]["asset_name"] == "demo"
    assert describe["identity_verified"] is False
    draft = await server.call(
        "prepare",
        params(
            kind="skill",
            local_id="demo",
            metadata={
                "asset_name": "demo",
                "version": "1.0.0",
                "description": "Edited",
                "tags": ["x"],
            },
        ),
        gateway_user="browser-user",
    )
    assert draft["can_submit"] and "path" not in draft
    operation = await server.call(
        "commit",
        params(draft_id=draft["draft_id"], request_id="r1"),
        gateway_user="browser-user",
    )
    await server.service.wait_idle()
    result = await server.call(
        "status",
        params(operation_id=operation["operation_id"]),
        gateway_user="browser-user",
    )
    assert result["result"]["publish_result"] == "pending_moderation"
    history = await server.call(
        "records", params(kind="skill", local_id="demo"), gateway_user="browser-user"
    )
    assert len(history["records"]) == 1 and publisher.calls == 1
    with pytest.raises(PublishAPIError):
        await server.call(
            "status",
            params(operation_id=operation["operation_id"]),
            gateway_user="other-user",
        )
    with pytest.raises(PublishAPIError):
        await server.call(
            "status",
            {
                **params(operation_id=operation["operation_id"]),
                "auth": {"access_token": "other-token", "oauth_provider": "gitcode"},
            },
            gateway_user="browser-user",
        )
    await server.close()


@pytest.mark.asyncio
async def test_prepare_blocks_same_completed_version_until_force_is_enabled(api):
    server, _, _ = api
    metadata = {
        "asset_name": "demo",
        "version": "1.0.0",
        "description": "First release",
        "tags": [],
    }
    first = await server.call(
        "prepare",
        params(kind="skill", local_id="demo", metadata=metadata),
        gateway_user="browser-user",
    )
    await server.call(
        "commit",
        params(draft_id=first["draft_id"], request_id="first-release"),
        gateway_user="browser-user",
    )
    await server.service.wait_idle()

    duplicate = await server.call(
        "prepare",
        params(kind="skill", local_id="demo", metadata=metadata),
        gateway_user="browser-user",
    )
    assert duplicate["can_submit"] is False
    assert duplicate["errors"] == [{"code": "VERSION_CONFLICT", "field": "version"}]

    forced = await server.call(
        "prepare",
        params(kind="skill", local_id="demo", metadata=metadata, force=True),
        gateway_user="browser-user",
    )
    assert forced["can_submit"] is True
    assert forced["errors"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"path": "/etc"},
        {"scope": "forged"},
        {"hub_url": "http://evil"},
        {"publisher_id": "admin"},
    ],
)
async def test_rejects_client_source_scope_and_hub_overrides(api, extra):
    server, _, _ = api
    with pytest.raises(PublishAPIError):
        await server.call(
            "prepare",
            params(
                kind="skill",
                local_id="demo",
                metadata={"asset_name": "demo", "version": "1.0.0"},
                **extra,
            ),
            gateway_user="u",
        )


@pytest.mark.asyncio
async def test_auth_required_safe_errors_and_missing_local_resource(api):
    server, _, _ = api
    with pytest.raises(PublishAPIError, match="AUTH_REQUIRED"):
        await server.call(
            "prepare", {"kind": "skill", "local_id": "demo"}, gateway_user="u"
        )
    with pytest.raises(PublishAPIError, match="RESOURCE_NOT_FOUND"):
        await server.call(
            "prepare",
            params(
                kind="skill",
                local_id="../secret",
                metadata={"asset_name": "demo", "version": "1.0.0"},
            ),
            gateway_user="u",
        )


@pytest.mark.asyncio
async def test_scope_is_persistently_bound_without_storing_tokens(api):
    server, _, root = api
    first = server.scope("u", params()["auth"])
    same = AssetPublishAPI(root / "state", hub_url="https://example.com")
    try:
        assert same.scope("u", params()["auth"]) == first
        assert "synthetic-user-token" not in first
        assert server.scope("other", params()["auth"]) != first
    finally:
        same.store.close()


@pytest.mark.parametrize(
    "kind,directory",
    [("plugin", "plugin_packages"), ("agent_template", "agent_templates"),
     ("agent_group", "agent_groups")],
)
def test_real_equipment_resolver_accepts_installed_package(
    tmp_path, monkeypatch, kind, directory
):
    from jiuwenswarm.server.runtime import extension_package_manager as packages

    monkeypatch.setattr(packages, "get_agent_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(packages, "get_workspace_root_dir", lambda: tmp_path)
    root = (
        tmp_path / ".agent_teams" / directory / "local" / "demo"
        if kind == "agent_group"
        else tmp_path / "plugins" / directory / "local" / "demo"
    )
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": kind,
                "id": "demo",
                "name": "demo",
                "version": "1.0.0",
                "description": "Demo",
            }
        )
    )
    assert resolve_local_asset(kind, "demo").samefile(root)


def test_agent_group_publish_resolves_installed_hub_asset_id(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime import extension_package_manager as packages
    from jiuwenswarm.server.runtime.marketplace.hub_install_state import (
        HubInstallRecord,
        HubInstallStateStore,
    )

    monkeypatch.setattr(packages, "get_workspace_root_dir", lambda: tmp_path)
    root = tmp_path / ".agent_teams" / "agent_groups" / "local" / "business-planning"
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(
        json.dumps({"package_type": "agent_group", "name": "business-planning"})
    )
    HubInstallStateStore(root.parent.parent).upsert(
        HubInstallRecord(
            asset_id="b80afb7afff147bd801ed5f788fa767c",
            kind="agent_group",
            package_id="business-planning",
            version="1.2.0",
            checksum_sha256="checksum",
            installed_at="2026-09-18T00:00:00Z",
        )
    )

    assert resolve_local_asset("agent_group", "b80afb7afff147bd801ed5f788fa767c").samefile(root)


def test_real_equipment_resolver_rejects_invalid_local_id():
    with pytest.raises(PublishAPIError, match="RESOURCE_NOT_FOUND"):
        resolve_local_asset("agent_group", "../agent-group")


def test_skill_resolver_rejects_symlink(tmp_path, monkeypatch):
    skills = tmp_path / "skills"
    skills.mkdir()
    package = tmp_path / "package"
    package.mkdir()
    (package / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_agent_skills_dir", lambda: skills)
    try:
        (skills / "demo").symlink_to(package, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows requires permission to create symbolic links")
        raise

    with pytest.raises(PublishAPIError, match="RESOURCE_NOT_FOUND"):
        resolve_local_asset("skill", "demo")


@pytest.mark.asyncio
async def test_agent_group_describe_uses_local_group_manifest(tmp_path):
    root = tmp_path / "demo"
    root.mkdir()
    (root / "manifest.json").write_text(json.dumps({
        "package_type": "agent_group",
        "name": "demo",
        "version": "0.2.0",
        "display_name": "Demo Team",
        "description": "A team of experts",
        "agents": ["leader"],
    }))
    instance = AssetPublishAPI(
        tmp_path / "state",
        publisher=Publisher(),
        resolver=lambda kind, local_id: root,
        hub_url="https://example.com",
    )
    try:
        result = await instance.call(
            "describe",
            params(kind="agent_group", local_id="demo"),
            gateway_user="browser-user",
        )
        assert result["defaults"] == {
            "asset_name": "demo",
            "version": "0.2.0",
            "display_name": "Demo Team",
            "description": "A team of experts",
            "tags": [],
            "visibility": "public",
        }
    finally:
        instance.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("logged_in", [False, True])
@pytest.mark.parametrize(
    "kind,package_name,manifest_name,display_name",
    [
        ("agent_template", "agent-mudhsgoh", "手动专家", "手动专家"),
        ("agent_group", "agent-group-mudhsgoh", "agent-group-mudhsgoh", "手动专家团"),
    ],
)
async def test_agent_describe_uses_resolved_package_name_for_publish_identity(
    tmp_path, kind, package_name, manifest_name, display_name, logged_in
):
    root = tmp_path / package_name
    root.mkdir()
    (root / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": kind,
                "name": manifest_name,
                "display_name": {"zh": display_name, "en": display_name},
                "description": "Issue 4799 regression",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    instance = AssetPublishAPI(
        tmp_path / "state",
        publisher=Publisher(),
        # A Hub-installed asset may be addressed by its remote UUID. The
        # resolved package directory remains the canonical publish identity.
        resolver=lambda requested_kind, local_id: root,
        hub_url="https://example.com",
    )
    try:
        result = await instance.call(
            "describe",
            {**(params() if logged_in else {}), "kind": kind, "local_id": "b80afb7afff147bd801ed5f788fa767c"},
            gateway_user="browser-user",
        )
        assert result["defaults"]["asset_name"] == package_name
        assert result["defaults"]["display_name"] == display_name
    finally:
        instance.store.close()


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@example.com",
        "https://example.com?token=secret",
        "https://example.com#secret",
    ],
)
def test_destination_must_not_expose_credentials(tmp_path, url):
    with pytest.raises(PublishAPIError, match="INVALID_HUB_CONFIGURATION"):
        AssetPublishAPI(tmp_path, publisher=Publisher(), hub_url=url)


@pytest.mark.asyncio
async def test_local_status_needs_no_hub_login_and_does_not_expose_records(api):
    server, publisher, _ = api
    ref = {"kind": "skill", "local_id": "demo"}
    assert await server.call("local_status", ref, gateway_user="browser-user") == {
        "state": "unknown"
    }
    draft = await server.call(
        "prepare",
        params(
            **ref,
            metadata={"asset_name": "demo", "version": "1.0.0", "description": "Demo"},
        ),
        gateway_user="browser-user",
    )
    await server.call(
        "commit",
        params(draft_id=draft["draft_id"], request_id="local-status-test"),
        gateway_user="browser-user",
    )
    await server.service.wait_idle()
    assert await server.call("local_status", ref, gateway_user="browser-user") == {
        "state": "pending"
    }
    assert publisher.calls == 1
    # Only a minimal workspace asset status is available without Hub authentication.
    with pytest.raises(PublishAPIError):
        await server.call("records", ref, gateway_user="browser-user")
    with pytest.raises(PublishAPIError):
        await server.call(
            "commit",
            {"draft_id": draft["draft_id"], "request_id": "no-auth"},
            gateway_user="browser-user",
        )


@pytest.mark.asyncio
async def test_local_status_checks_asset_reference(api):
    server, _, _ = api
    with pytest.raises(PublishAPIError):
        await server.call(
            "local_status",
            {"kind": "skill", "local_id": "missing"},
            gateway_user="browser-user",
        )


@pytest.mark.asyncio
async def test_logged_out_describe_reads_local_defaults_without_account_records(api):
    server, _, _ = api
    server.service.records = lambda *args: pytest.fail("Unauthenticated describe accessed account records")
    for auth in (None, {"access_token": None, "oauth_provider": "gitcode"}):
        result = await server.call("describe", {"kind": "skill", "local_id": "demo", "auth": auth}, gateway_user="u")
        assert result["defaults"]["asset_name"] == "demo"
        assert result["defaults"]["description"] == "Demo skill"
        assert result["records"] == []
    for method in ("prepare", "commit", "status", "records"):
        with pytest.raises(PublishAPIError, match="AUTH_REQUIRED"):
            await server.call(method, {"kind": "skill", "local_id": "demo"}, gateway_user="u")
    with pytest.raises(PublishAPIError, match="RESOURCE_NOT_FOUND"):
        await server.call("describe", {"kind": "skill", "local_id": "../secret"}, gateway_user="u")


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [None, 401, 403, 500])
async def test_pack_describe_retains_local_defaults_when_identity_check_fails(tmp_path, monkeypatch, status_code):
    from jiuwenswarm.server.runtime.marketplace.hub_client import HubProtocolError

    failure = HubProtocolError("Identity lookup failed")
    failure.status_code = status_code

    class UnavailableHub:
        async def publisher_id(self, auth):
            raise failure

    root = tmp_path / "demo-pack"
    root.mkdir()
    (root / "SKILL.md").write_text(
        "---\nname: demo-pack\nkind: skillpack\nskills: [member-a, member-b]\n"
        "description: Local description\n---\nbody\n"
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"symphony": {"orchestration": {"experience": {"enabled": True}}}},
    )
    server = AssetPublishAPI(
        tmp_path / "state", resolver=lambda kind, local_id: root,
        hub_url="https://example.invalid", skillpack_hub=UnavailableHub(),
    )
    monkeypatch.setattr(
        server.skillpacks, "records",
        lambda *args: pytest.fail("Unverified account must not read Pack history"),
    )
    code = "AUTH_REQUIRED" if status_code in {401, 403} else "SKILLPACK_HUB_CHECK_FAILED"
    request = params(kind="skillpack", local_id="demo-pack")
    try:
        result = await server.call("describe", request, gateway_user="u")
        assert result["defaults"]["description"] == "Local description"
        assert result["defaults"]["asset_name"] == "demo-pack"
        assert result["records"] == []
        assert result["can_publish"] is False
        assert result["identity_verified"] is False
        assert {"code": code} in result["errors"]
        for method in ("records", "prepare", "commit", "status"):
            with pytest.raises(PublishAPIError, match=code):
                await server.call(method, request, gateway_user="u")
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_keycloak_draft_and_records_belong_to_the_authenticated_owner(api):
    legacy, publisher, root = api
    server = AssetPublishAPI(
        root / "state", publisher=publisher, resolver=legacy._resolver,
        hub_url="https://hub.example.com", auth_mode="keycloak",
    )
    owner = "d3284f84-95c3-4388-a29e-d74ec86163b8"
    other = "527838d9-ca2c-4744-9ae4-7966dcab8d09"
    ref = {"kind": "skill", "local_id": "demo"}
    try:
        with pytest.raises(PublishAPIError, match="AUTH_REQUIRED"):
            await server.call("describe", ref, gateway_user=owner)
        draft = await server.call(
            "prepare",
            {**ref, "metadata": {"asset_name": "demo", "version": "1.0.0", "description": "Demo"}},
            gateway_user="route", iam_owner=owner,
        )
        assert draft["can_submit"]
        commit = {
            "draft_id": draft["draft_id"], "request_id": "keycloak-request",
            "auth": {"oauth_provider": "keycloak", "access_token": "synthetic-keycloak-token"},
        }
        with pytest.raises(PublishAPIError):
            await server.call("commit", commit, gateway_user="route", iam_owner=other)
        operation = await server.call("commit", commit, gateway_user="route", iam_owner=owner)
        await server.service.wait_idle()
        assert (await server.call(
            "status", {"operation_id": operation["operation_id"]}, gateway_user="route", iam_owner=owner,
        ))["execution_status"] == "completed"
        assert (await server.call("records", ref, gateway_user="route", iam_owner=other))["records"] == []
        assert (await server.call("records", ref, gateway_user="route", iam_owner=owner))["records"]
        assert await server.call("local_status", ref, gateway_user="route", iam_owner=owner) == {
            "state": "pending",
        }
        assert await server.call("local_status", ref, gateway_user="route", iam_owner=other) == {
            "state": "unknown",
        }
        assert publisher.calls == 1
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_expired_pack_cannot_be_claimed_after_restart(tmp_path):
    import os
    import time

    from jiuwenswarm.extensions.app_market.instructions import PACK_TTL, claim_pack, pack_directory
    from jiuwenswarm.extensions.app_market.manager import AppMarketManager

    old = time.time() - PACK_TTL - 5
    for key in ("a", "b", "c"):
        directory = pack_directory(tmp_path, key * 32)
        (directory / "output").mkdir(parents=True)
        ready = directory / "ready"
        ready.write_text("binding", encoding="utf-8")
        if key != "c":
            os.utime(ready, (old, old))
    with pytest.raises(ValueError, match="expired"):
        claim_pack(tmp_path, "a" * 32, "binding")
    assert not pack_directory(tmp_path, "a" * 32).exists()
    AppMarketManager(str(tmp_path))
    assert not pack_directory(tmp_path, "b" * 32).exists()
    assert claim_pack(tmp_path, "c" * 32, "binding").is_dir()


def test_scope_key_migration_preserves_history_and_rejects_foreign_reference(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.marketplace.asset_publish_api import WorkspaceSecret, _load_scope_key

    path = tmp_path / "scope.key"
    original = bytes(range(32))
    path.write_bytes(original)
    with monkeypatch.context() as context:
        context.setattr(WorkspaceSecret, "write", _fail_write)
        with pytest.raises(PublishAPIError):
            _load_scope_key(path)
        assert path.read_bytes() == original
    assert _load_scope_key(path) == original
    reference = path.read_bytes()
    assert reference == WorkspaceSecret(path, "marketplace_scope_key").reference.encode()
    assert _load_scope_key(path) == original
    path.unlink()
    assert _load_scope_key(path) == original
    foreign = tmp_path / "other.key"
    foreign.write_bytes(reference)
    with pytest.raises(PublishAPIError):
        _load_scope_key(foreign)
    assert foreign.read_bytes() == reference
    WorkspaceSecret(path, "marketplace_scope_key").delete()
    with pytest.raises(PublishAPIError):
        _load_scope_key(path)
    assert path.read_bytes() == reference


def _fail_write(self, value):
    raise OSError("storage unavailable")
