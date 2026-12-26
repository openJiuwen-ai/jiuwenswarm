from pathlib import Path


def test_workswarm_app_builder_skill_is_local_and_contract_is_complete():
    text = (Path(__file__).parents[2] / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/SKILL.md").read_text(encoding="utf-8")
    for method in ('session.create','session.get_metadata','session.rewind','session.delete','chat.send','chat.interrupt'):
        assert method in text
    assert 'persist_session:false' in text and 'state_delta' in text
    assert '数据面直接访问 Gateway' in text
    assert 'WorkSwarmApp.request' not in text
    assert 'application-version' in text
    assert '--version' in text
    assert '需要工具的角色使用默认执行配置' not in text
    for field in ('"tools":["web_search"]', '"mcp":["weather"]', 'PACK.md', 'INSTALL.md'):
        assert field in text
    for contract in (
        'fetch_web', 'list_files', 'read_file', 'write_file', 'edit_file',
        'glob', 'grep', 'diff_files', 'read_spreadsheet', 'read_pptx', 'inspect_archive', 'extract_archive',
        'application-mcp', 'allow_app_list', 'allow_mcp_access', 'WORKSWARM_INSTANCE_TOKEN',
        'app_market.discover', 'app_market.mcp_tools', 'app_market.mcp_call', '"app_instance": identity',
    ):
        assert contract in text


def test_app_builder_previous_bundled_instructions_are_upgradable():
    import json

    catalog = Path(__file__).parents[2] / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin"
    versions = json.loads((catalog / "legacy_versions.json").read_text(encoding="utf-8"))
    assert {
        "digest": "e5e7640816f5a3c161e6731265640be54670a41ecb2cea848b94fb263f8f82cd",
        "revision": "853abb16a97ded0066330be6b47ecbc079f23fc6",
    } in versions["_catalog_files"]["references/capabilities/workswarm-app-builder/SKILL.md"]
    assert {
        "digest": "4956163e7a9a4497ea525f75d882873abb9e60b46e2e553fb9ab85c9f6a3d3ac",
        "revision": "648daaf8385af7af48208b38fa0be2c50e65540c",
    } in versions["_catalog_files"]["references/capabilities/workswarm-app-builder/SKILL.md"]
