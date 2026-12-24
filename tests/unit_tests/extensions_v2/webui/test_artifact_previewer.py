# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for plugin artifact previewer manifest, matching, scoped refs and dispatch (#8559)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus, HandlerLevel
from openjiuwen.core.extension import ActivePackageRecord

from jiuwenswarm.common.file_download_token import WebFileDownloadManager
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.webui.artifact_preview import (
    ArtifactPreviewError,
    ArtifactPreviewRefService,
    match_artifact_previewers,
)
from jiuwenswarm.extensions_v2.webui.constants import (
    CODE_DELIVERY_FAILED,
    CODE_FILE_TOO_LARGE,
    CODE_FILE_UNAVAILABLE,
    CODE_FILE_VERSION_MISMATCH,
    CODE_NO_CONTRIBUTION,
    CODE_PERMISSION_DENIED,
    CODE_PLUGIN_INACTIVE,
    CODE_PREVIEW_TIMEOUT,
    CODE_REF_EXPIRED,
    CODE_REF_INVALID,
    CODE_REF_REVOKED,
    CODE_SCHEMA_ERROR,
    CODE_SESSION_MISMATCH,
    WebUIEvent,
)
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService, load_ui_catalog
from jiuwenswarm.extensions_v2.webui.models import RenderTarget, UiActionOutput
from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
from jiuwenswarm.extensions_v2.webui.transport import RenderTransport


class _StubTransport(RenderTransport):
    async def send_render(self, frame: Any) -> bool:
        return True

    async def send_clear(self, frame: Any) -> bool:
        return True

    async def send_error(self, frame: Any) -> bool:
        return True


def _write_package(
    tmp_path: Path,
    package_id: str,
    *,
    ui_items: list[dict[str, Any]] | None = None,
    display_name: str | dict[str, str] | None = None,
    publisher: str | None = None,
    version: str = '1.0.0',
    generation: int = 1,
) -> ActivePackageRecord:
    root = tmp_path / package_id.replace('.', '_')
    root.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "schemaVersion": 1,
        "package_type": "extension",
        "package": {"domain": "agentserver", "id": package_id, "version": version},
    }
    if display_name is not None:
        manifest["displayName"] = display_name
    if publisher is not None:
        manifest["publisher"] = publisher
    if ui_items is not None:
        manifest["ui"] = {"apiVersion": 1, "items": ui_items}
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return ActivePackageRecord(
        package_id=package_id,
        version=version,
        root=root,
        requires_packages=(),
        generation=generation,
    )


def _panel_slot_item(item_id: str = 'panel-main') -> dict[str, Any]:
    return {
        "type": "web.slot.contribution",
        "id": item_id,
        "slot": "conversation.panel.right",
        "renderer": {"kind": "webui-tree"},
    }


def test_manifest_validation_and_backwards_compatibility(tmp_path: Path) -> None:
    # Plugin without ui section and plugin without previewers remain valid.
    no_ui = _write_package(tmp_path, 'pkg.plain', ui_items=None)
    slot_only = _write_package(tmp_path, 'pkg.slot_only', ui_items=[_panel_slot_item()])
    sd_plugin = _write_package(
        tmp_path,
        'pkg.sd',
        display_name={"zh": "科学发现插件", "en": "Science Discovery"},
        publisher="OpenJiuwen Lab",
        ui_items=[
            _panel_slot_item('sd-viewer'),
            {
                "type": "web.artifact.previewer",
                "id": "sd-pdb",
                "displayName": {"zh": "用 SD 预览", "en": "Preview with SD"},
                "extensions": [".PDB", "cif"],
                "mimeTypes": ["chemical/x-pdb; charset=utf-8"],
                "targetSlot": "conversation.panel.right",
                "targetPanel": "sd-viewer",
                "order": 5,
            },
        ],
    )
    # Bad package is isolated and does not take down valid packages.
    bad_plugin = _write_package(
        tmp_path,
        'pkg.bad',
        ui_items=[
            _panel_slot_item('bad-panel'),
            {
                "type": "web.artifact.previewer",
                "id": "empty-types",
                "displayName": "Broken",
                "extensions": [],
                "mimeTypes": [],
            },
        ],
    )

    catalog = load_ui_catalog([no_ui, slot_only, sd_plugin, bad_plugin])
    assert 'pkg.bad' in catalog.errors
    assert 'pkg.sd' not in catalog.errors
    assert 'pkg.plain' not in catalog.errors
    assert 'pkg.slot_only' not in catalog.errors

    previewers = catalog.artifact_previewers()
    assert len(previewers) == 1
    decl = previewers[0]
    assert decl.package_id == 'pkg.sd'
    assert decl.handler_id == 'sd-pdb'
    assert decl.extensions == ('cif', 'pdb')
    assert decl.mime_types == ('chemical/x-pdb',)
    assert decl.target_slot == 'conversation.panel.right'
    assert decl.target_panel == 'sd-viewer'
    assert decl.plugin_source == 'OpenJiuwen Lab'

    payload = catalog.artifact_previewers_payload()
    assert payload['revision']
    serialized = json.dumps(payload)
    assert str(tmp_path) not in serialized


@pytest.mark.parametrize(
    'bad_item,expected_err',
    [
        (
            {
                "type": "web.artifact.previewer",
                "id": "bad-slot",
                "displayName": "Bad Slot",
                "extensions": ["pdb"],
                "targetSlot": "application.menu",
            },
            "allowed session slot",
        ),
        (
            {
                "type": "web.artifact.previewer",
                "id": "bad-ext",
                "displayName": "Bad Ext",
                "extensions": ["../pdb"],
            },
            "invalid artifact previewer extension",
        ),
        (
            {
                "type": "web.artifact.previewer",
                "id": "undeclared-slot",
                "displayName": "Undeclared",
                "extensions": ["pdb"],
                "targetSlot": "conversation.input.above",
            },
            "undeclared slot",
        ),
    ],
)
def test_manifest_previewer_rejects_invalid_declarations(
    tmp_path: Path, bad_item: dict[str, Any], expected_err: str
) -> None:
    pkg = _write_package(tmp_path, 'pkg.invalid', ui_items=[_panel_slot_item(), bad_item])
    catalog = load_ui_catalog([pkg])
    assert 'pkg.invalid' in catalog.errors
    assert expected_err in catalog.errors['pkg.invalid']
    assert catalog.artifact_previewers() == ()


def test_matching_zero_one_multi_uppercase_missing_mime_pdf_and_install_order_independence(
    tmp_path: Path,
) -> None:
    pkg_b = _write_package(
        tmp_path,
        'pkg.z_molstar',
        display_name="MolStar Viewer",
        publisher="Community",
        ui_items=[
            _panel_slot_item('molstar'),
            {
                "type": "web.artifact.previewer",
                "id": "molstar-pdb",
                "displayName": "MolStar 3D",
                "extensions": ["pdb", "pdf"],
                "mimeTypes": ["chemical/x-pdb", "application/pdf"],
                "targetPanel": "molstar",
                "order": 10,
            },
        ],
    )
    pkg_a = _write_package(
        tmp_path,
        'pkg.a_sd',
        display_name="Science Discovery",
        publisher="OpenJiuwen",
        ui_items=[
            _panel_slot_item('sd'),
            {
                "type": "web.artifact.previewer",
                "id": "sd-pdb",
                "displayName": "SD Structure",
                "extensions": ["pdb"],
                "mimeTypes": ["chemical/x-pdb"],
                "targetPanel": "sd",
                "order": 10,
            },
        ],
    )

    # Two opposite installation orders must produce identical match order.
    cat_ab = load_ui_catalog([pkg_a, pkg_b]).artifact_previewers()
    cat_ba = load_ui_catalog([pkg_b, pkg_a]).artifact_previewers()

    # Zero match
    assert match_artifact_previewers(cat_ab, filename='archive.tar.gz', mime_type=None) == ()

    # Multi match with uppercase extension and missing/generic MIME
    m_ab = match_artifact_previewers(cat_ab, filename='1UBQ.PDB', mime_type=None)
    m_ba = match_artifact_previewers(cat_ba, filename='1UBQ.PDB', mime_type='application/octet-stream')
    assert [m.handler_id for m in m_ab] == ['molstar-pdb', 'sd-pdb']
    assert [m.handler_id for m in m_ba] == ['molstar-pdb', 'sd-pdb']

    # Native PDF can also match plugin previewer for 'Open with' switcher
    m_pdf = match_artifact_previewers(cat_ab, filename='paper.PDF', mime_type='application/pdf')
    assert [m.handler_id for m in m_pdf] == ['molstar-pdb']


def test_same_file_hash_consistency_and_same_name_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    pdb_file = workspace / '1UBQ.pdb'
    v1_bytes = b'HEADER    UBIQUITIN\nATOM      1  N   MET A   1\n'
    pdb_file.write_bytes(v1_bytes)

    pkg = _write_package(
        tmp_path,
        'pkg.sd',
        ui_items=[
            _panel_slot_item('sd'),
            {
                "type": "web.artifact.previewer",
                "id": "sd-pdb",
                "displayName": "SD",
                "extensions": ["pdb"],
                "targetPanel": "sd",
            },
        ],
    )
    catalog = WebUICatalogService(lambda: (pkg,))
    service = ArtifactPreviewRefService(catalog, secret='test-secret-key-0123456789abcdef')

    # Set up WebFileDownloadManager to simulate message card download token
    dl_mgr = WebFileDownloadManager(secret='test-download-secret-0123456789abcdef')
    monkeypatch.setattr(WebFileDownloadManager, '_instance', dl_mgr)
    dl_token = dl_mgr.generate_token(
        file_path=str(pdb_file),
        session_id='sess-1',
    )

    # Entry 1: opened from message card (via download_token)
    ref_msg = service.issue_reference(
        user_id='user-1',
        session_id='sess-1',
        package_id='pkg.sd',
        handler_id='sd-pdb',
        display_name='1UBQ.pdb',
        mime_type='chemical/x-pdb',
        download_token=dl_token,
    )
    # Entry 2: opened from artifacts panel (via workspace-relative path)
    ref_panel = service.issue_reference(
        user_id='user-1',
        session_id='sess-1',
        package_id='pkg.sd',
        handler_id='sd-pdb',
        display_name='1UBQ.pdb',
        mime_type='chemical/x-pdb',
        relative_path='1UBQ.pdb',
        workspace_root=workspace,
    )

    expected_sha = hashlib.sha256(v1_bytes).hexdigest()
    assert ref_msg.file_hash == expected_sha
    assert ref_panel.file_hash == expected_sha
    assert ref_msg.file_version == ref_panel.file_version

    # Public payload must never leak absolute host paths or download tokens
    pub = ref_msg.to_public_payload()
    pub_str = json.dumps(pub)
    assert str(workspace) not in pub_str
    assert dl_token not in pub_str
    assert pub['read_only'] is True

    # Reading succeeds while file is unchanged
    read_ok = service.read_reference(
        ref_msg.token,
        user_id='user-1',
        session_id='sess-1',
        package_id='pkg.sd',
        expected_version=ref_msg.file_version,
    )
    assert read_ok.data == v1_bytes

    # Replace same-named file with new content -> old ref must be rejected!
    v2_bytes = b'HEADER    UBIQUITIN_V2\nATOM      1  N   ALA A   1\nATOM      2  CA  ALA A   1\n'
    pdb_file.write_bytes(v2_bytes)
    with pytest.raises(ArtifactPreviewError) as exc_info:
        service.read_reference(
            ref_msg.token,
            user_id='user-1',
            session_id='sess-1',
            package_id='pkg.sd',
        )
    assert exc_info.value.code == CODE_FILE_VERSION_MISMATCH

    # Issuing a new reference reflects the new hash & version
    ref_v2 = service.issue_reference(
        user_id='user-1',
        session_id='sess-1',
        package_id='pkg.sd',
        handler_id='sd-pdb',
        relative_path='1UBQ.pdb',
        workspace_root=workspace,
    )
    assert ref_v2.file_hash == hashlib.sha256(v2_bytes).hexdigest()
    assert ref_v2.file_version != ref_msg.file_version


def test_security_path_traversal_session_user_permission_disable_uninstall_expiry(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    outside = tmp_path / 'secret.pdb'
    outside.write_bytes(b'SECRET')
    pdb_file = workspace / '1UBQ.pdb'
    pdb_file.write_bytes(b'ATOM 1')

    now = [1000.0]
    active_records: list[ActivePackageRecord] = [
        _write_package(
            tmp_path,
            'pkg.sd',
            generation=1,
            ui_items=[
                _panel_slot_item('sd'),
                {
                    "type": "web.artifact.previewer",
                    "id": "sd-pdb",
                    "displayName": "SD",
                    "extensions": ["pdb"],
                    "targetPanel": "sd",
                },
            ],
        )
    ]
    catalog = WebUICatalogService(lambda: tuple(active_records))
    service = ArtifactPreviewRefService(
        catalog,
        secret='sec-test-key',
        default_ttl_seconds=60.0,
        clock=lambda: now[0],
    )

    # Path traversal & absolute paths are rejected
    for bad_path in ('../secret.pdb', str(outside)):
        with pytest.raises(ArtifactPreviewError) as exc:
            service.issue_reference(
                user_id='u1',
                session_id='s1',
                package_id='pkg.sd',
                handler_id='sd-pdb',
                relative_path=bad_path,
                workspace_root=workspace,
            )
        assert exc.value.code == CODE_PERMISSION_DENIED

    ref = service.issue_reference(
        user_id='u1',
        session_id='s1',
        package_id='pkg.sd',
        handler_id='sd-pdb',
        relative_path='1UBQ.pdb',
        workspace_root=workspace,
    )

    # Wrong user / wrong session / wrong plugin / tampered token all rejected
    with pytest.raises(ArtifactPreviewError) as e_user:
        service.read_reference(ref.token, user_id='u2', session_id='s1', package_id='pkg.sd')
    assert e_user.value.code == CODE_PERMISSION_DENIED

    with pytest.raises(ArtifactPreviewError) as e_sess:
        service.read_reference(ref.token, user_id='u1', session_id='s2', package_id='pkg.sd')
    assert e_sess.value.code == CODE_SESSION_MISMATCH

    with pytest.raises(ArtifactPreviewError) as e_pkg:
        service.read_reference(ref.token, user_id='u1', session_id='s1', package_id='pkg.other')
    assert e_pkg.value.code == CODE_PERMISSION_DENIED

    with pytest.raises(ArtifactPreviewError) as e_sig:
        service.read_reference(ref.token + 'x', user_id='u1', session_id='s1', package_id='pkg.sd')
    assert e_sig.value.code == CODE_REF_INVALID

    # Permission revocation invalidates ref
    assert service.revoke_user_permission('u1', package_id='pkg.sd') == 1
    with pytest.raises(ArtifactPreviewError) as e_rev:
        service.read_reference(ref.token, user_id='u1', session_id='s1', package_id='pkg.sd')
    assert e_rev.value.code == CODE_REF_INVALID

    # Session close invalidates existing refs and blocks new ones
    ref2 = service.issue_reference(
        user_id='u1', session_id='s1', package_id='pkg.sd', handler_id='sd-pdb',
        relative_path='1UBQ.pdb', workspace_root=workspace,
    )
    assert service.revoke_session('s1') == 1
    with pytest.raises(ArtifactPreviewError) as e_closed_read:
        service.read_reference(ref2.token, user_id='u1', session_id='s1', package_id='pkg.sd')
    assert e_closed_read.value.code == CODE_REF_INVALID
    with pytest.raises(ArtifactPreviewError) as e_closed_issue:
        service.issue_reference(
            user_id='u1', session_id='s1', package_id='pkg.sd', handler_id='sd-pdb',
            relative_path='1UBQ.pdb', workspace_root=workspace,
        )
    assert e_closed_issue.value.code == CODE_REF_REVOKED

    # Plugin disable/uninstall invalidates old refs even without explicit revoke_package
    ref3 = service.issue_reference(
        user_id='u1', session_id='s2', package_id='pkg.sd', handler_id='sd-pdb',
        relative_path='1UBQ.pdb', workspace_root=workspace,
    )
    active_records.clear()
    with pytest.raises(ArtifactPreviewError) as e_disabled:
        service.read_reference(ref3.token, user_id='u1', session_id='s2', package_id='pkg.sd')
    assert e_disabled.value.code == CODE_PLUGIN_INACTIVE

    # Re-enable with new generation still rejects old ref from generation 1
    active_records.append(
        _write_package(
            tmp_path,
            'pkg.sd',
            generation=2,
            ui_items=[
                _panel_slot_item('sd'),
                {
                    "type": "web.artifact.previewer",
                    "id": "sd-pdb",
                    "displayName": "SD",
                    "extensions": ["pdb"],
                    "targetPanel": "sd",
                },
            ],
        )
    )
    with pytest.raises(ArtifactPreviewError) as e_gen:
        service.read_reference(ref3.token, user_id='u1', session_id='s2', package_id='pkg.sd')
    assert e_gen.value.code == CODE_PLUGIN_INACTIVE

    # Expiry rejects ref
    ref4 = service.issue_reference(
        user_id='u1', session_id='s2', package_id='pkg.sd', handler_id='sd-pdb',
        relative_path='1UBQ.pdb', workspace_root=workspace, ttl_seconds=10.0,
    )
    now[0] += 11.0
    with pytest.raises(ArtifactPreviewError) as e_exp:
        service.read_reference(ref4.token, user_id='u1', session_id='s2', package_id='pkg.sd')
    assert e_exp.value.code == CODE_REF_EXPIRED


@pytest.mark.asyncio
async def test_oversize_missing_timeout_handler_error_and_repeated_open_close_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.extensions_v2 import assembly
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    small = workspace / '1UBQ.pdb'
    small.write_bytes(b'ATOM 1 N MET A 1\n')
    oversize = workspace / 'huge.pdb'
    oversize.write_bytes(b'X' * 2048)

    pkg = _write_package(
        tmp_path,
        'pkg.sd',
        ui_items=[
            _panel_slot_item('sd'),
            {
                "type": "web.artifact.previewer",
                "id": "sd-pdb",
                "displayName": "SD",
                "extensions": ["pdb"],
                "targetPanel": "sd",
            },
        ],
    )
    bus = ExtensionEventBus()
    catalog = WebUICatalogService(lambda: (pkg,))

    async def _locate(session_id: str, channel_id: str) -> object:
        del session_id, channel_id
        return SimpleNamespace(status='ready', cwd=str(workspace), project_root=str(workspace))

    runtime = WebUIRuntime(
        bus=bus,
        transport=_StubTransport(),
        catalog=catalog,
        workspace_locator=_locate,
    )
    runtime.artifact_previews = ArtifactPreviewRefService(catalog, default_max_bytes=1024)
    runtime.register_events()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    monkeypatch.setattr(assembly, 'get_webui_runtime', lambda: runtime)
    adapter = WebUIDispatchAdapter()

    # 1. List previewers via webui.dispatch
    list_resp = await adapter.handle(
        AgentRequest(
            request_id='r-list',
            channel_id='web',
            session_id='s1',
            user_id='u1',
            req_method=ReqMethod.WEBUI_DISPATCH,
            params={"event": WebUIEvent.ARTIFACT_PREVIEWERS_LIST.value},
            metadata={"ws_id": "ws-1"},
        )
    )
    assert list_resp.ok
    assert len(list_resp.payload['previewers']) == 1
    assert list_resp.payload['previewers'][0]['handler_id'] == 'sd-pdb'

    # 2. Oversize file returns FILE_TOO_LARGE without leaking refs
    over_resp = await adapter.handle(
        AgentRequest(
            request_id='r-over',
            channel_id='web',
            session_id='s1',
            user_id='u1',
            req_method=ReqMethod.WEBUI_DISPATCH,
            params={
                "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
                "session_id": "s1",
                "target": {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
                "payload": {"handler_id": "sd-pdb", "artifact": {"name": "huge.pdb", "path": "huge.pdb"}},
            },
            metadata={"ws_id": "ws-1"},
        )
    )
    assert over_resp.ok
    assert over_resp.payload['accepted'] is False
    assert over_resp.payload['code'] == CODE_FILE_TOO_LARGE
    assert runtime.artifact_previews.active_ref_count() == 0

    # 3. Missing file returns FILE_UNAVAILABLE
    miss_resp = await adapter.handle(
        AgentRequest(
            request_id='r-miss',
            channel_id='web',
            session_id='s1',
            user_id='u1',
            req_method=ReqMethod.WEBUI_DISPATCH,
            params={
                "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
                "session_id": "s1",
                "target": {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
                "payload": {"handler_id": "sd-pdb", "artifact": {"name": "missing.pdb", "path": "missing.pdb"}},
            },
            metadata={"ws_id": "ws-1"},
        )
    )
    assert miss_resp.payload['accepted'] is False
    assert miss_resp.payload['code'] == CODE_FILE_UNAVAILABLE

    # 4. Timeout handler returns PREVIEW_TIMEOUT and cleans up ref
    mode = {'state': 'timeout'}
    received_bytes: list[bytes] = []

    async def _plugin_handler(event: Event, ops: Any, next_handler: Any) -> UiActionOutput:
        if mode['state'] == 'timeout':
            await asyncio.sleep(0.3)
            return await next_handler(event)
        if mode['state'] == 'error':
            raise RuntimeError('corrupted pdb structure')
        file_info = event.event_input.payload['file']
        assert 'path' not in file_info
        res = runtime.artifact_previews.read_reference(
            file_info['token'],
            user_id='u1',
            session_id='s1',
            package_id='pkg.sd',
            expected_version=file_info['file_version'],
        )
        received_bytes.append(res.data)
        return UiActionOutput(accepted=True, status='handled')

    bus.register_event_handler(
        WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
        _plugin_handler,
        {},
        HandlerLevel.USER,
    )

    timeout_resp = await adapter.handle(
        AgentRequest(
            request_id='r-timeout',
            channel_id='web',
            session_id='s1',
            user_id='u1',
            req_method=ReqMethod.WEBUI_DISPATCH,
            params={
                "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
                "session_id": "s1",
                "target": {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
                "payload": {
                    "handler_id": "sd-pdb",
                    "artifact": {"name": "1UBQ.pdb", "path": "1UBQ.pdb"},
                    "timeout_seconds": 0.05,
                },
            },
            metadata={"ws_id": "ws-1"},
        )
    )
    assert timeout_resp.payload['accepted'] is False
    assert timeout_resp.payload['code'] == CODE_PREVIEW_TIMEOUT
    assert runtime.artifact_previews.active_ref_count() == 0

    # 5. Handler exception returns DELIVERY_FAILED and cleans up ref
    mode['state'] = 'error'
    err_resp = await adapter.handle(
        AgentRequest(
            request_id='r-err',
            channel_id='web',
            session_id='s1',
            user_id='u1',
            req_method=ReqMethod.WEBUI_DISPATCH,
            params={
                "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
                "session_id": "s1",
                "target": {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
                "payload": {"handler_id": "sd-pdb", "artifact": {"name": "1UBQ.pdb", "path": "1UBQ.pdb"}},
            },
            metadata={"ws_id": "ws-1"},
        )
    )
    assert err_resp.payload['accepted'] is False
    assert err_resp.payload['code'] == CODE_DELIVERY_FAILED
    assert runtime.artifact_previews.active_ref_count() == 0

    # 6. Repeated open and close releases all refs cleanly
    mode['state'] = 'ok'
    for idx in range(5):
        open_resp = await adapter.handle(
            AgentRequest(
                request_id=f'r-open-{idx}',
                channel_id='web',
                session_id='s1',
                user_id='u1',
                req_method=ReqMethod.WEBUI_DISPATCH,
                params={
                    "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
                    "session_id": "s1",
                    "target": {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
                    "payload": {"handler_id": "sd-pdb", "artifact": {"name": "1UBQ.pdb", "path": "1UBQ.pdb"}},
                },
                metadata={"ws_id": "ws-1"},
            )
        )
        assert open_resp.payload['accepted'] is True
        ref_id = open_resp.payload['file_ref']['ref_id']
        assert runtime.artifact_previews.active_ref_count() == 1

        close_resp = await adapter.handle(
            AgentRequest(
                request_id=f'r-close-{idx}',
                channel_id='web',
                session_id='s1',
                user_id='u1',
                req_method=ReqMethod.WEBUI_DISPATCH,
                params={
                    "event": WebUIEvent.ARTIFACT_PREVIEW_CLOSE.value,
                    "session_id": "s1",
                    "payload": {"ref_id": ref_id},
                },
                metadata={"ws_id": "ws-1"},
            )
        )
        assert close_resp.payload['revoked'] is True
        assert runtime.artifact_previews.active_ref_count() == 0

    assert len(received_bytes) == 5
    assert all(b == b'ATOM 1 N MET A 1\n' for b in received_bytes)

    # 7. Runtime drop_session and drop_package revoke active refs
    open_resp = await adapter.handle(
        AgentRequest(
            request_id='r-drop',
            channel_id='web',
            session_id='s1',
            user_id='u1',
            req_method=ReqMethod.WEBUI_DISPATCH,
            params={
                "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
                "session_id": "s1",
                "target": {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
                "payload": {"handler_id": "sd-pdb", "artifact": {"name": "1UBQ.pdb", "path": "1UBQ.pdb"}},
            },
            metadata={"ws_id": "ws-1"},
        )
    )
    assert open_resp.payload['accepted'] is True
    assert runtime.artifact_previews.active_ref_count() == 1
    await runtime.drop_session('s1')
    assert runtime.artifact_previews.active_ref_count() == 0


async def _build_preview_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    records_ref: list[ActivePackageRecord],
) -> tuple[WebUIDispatchAdapter, WebUIRuntime, list[str]]:
    from jiuwenswarm.extensions_v2 import assembly

    workspace = tmp_path / 'ws'
    workspace.mkdir(exist_ok=True)
    (workspace / '1UBQ.pdb').write_bytes(b'ATOM 1 N MET A 1\n')

    bus = ExtensionEventBus()
    catalog = WebUICatalogService(lambda: tuple(records_ref))

    async def _locate(session_id: str, channel_id: str) -> object:
        del session_id, channel_id
        return SimpleNamespace(status='ready', cwd=str(workspace), project_root=str(workspace))

    runtime = WebUIRuntime(
        bus=bus,
        transport=_StubTransport(),
        catalog=catalog,
        workspace_locator=_locate,
    )
    runtime.artifact_previews = ArtifactPreviewRefService(catalog)
    runtime.register_events()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))

    delivered: list[str] = []

    async def _plugin_handler(event: Event, ops: Any, next_handler: Any) -> UiActionOutput:
        del ops
        del next_handler
        delivered.append(str(event.event_input.payload.get('handler_id')))
        return UiActionOutput(accepted=True, status='handled')

    bus.register_event_handler(
        WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
        _plugin_handler,
        {},
        HandlerLevel.USER,
    )
    monkeypatch.setattr(assembly, 'get_webui_runtime', lambda: runtime)
    return WebUIDispatchAdapter(), runtime, delivered


def _preview_open_request(
    request_id: str,
    target: Any,
    *,
    handler_id: str = 'sd-pdb',
) -> AgentRequest:
    return AgentRequest(
        request_id=request_id,
        channel_id='web',
        session_id='s1',
        user_id='u1',
        req_method=ReqMethod.WEBUI_DISPATCH,
        params={
            "event": WebUIEvent.ARTIFACT_PREVIEW_OPEN.value,
            "session_id": "s1",
            "target": target,
            "payload": {"handler_id": handler_id, "artifact": {"name": "1UBQ.pdb", "path": "1UBQ.pdb"}},
        },
        metadata={"ws_id": "ws-1"},
    )


@pytest.mark.asyncio
async def test_preview_open_validates_target_contribution_and_previewer_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review fix 3: preview open applies the generic target/contribution gate before issuing refs."""
    sd_pkg = _write_package(
        tmp_path,
        'pkg.sd',
        ui_items=[
            _panel_slot_item('sd'),
            {
                "type": "web.slot.contribution",
                "id": "sd-below",
                "slot": "conversation.input.below",
                "renderer": {"kind": "webui-tree"},
            },
            {
                "type": "web.artifact.previewer",
                "id": "sd-pdb",
                "displayName": "SD",
                "extensions": ["pdb"],
                "targetPanel": "sd",
            },
        ],
    )
    other_pkg = _write_package(
        tmp_path,
        'pkg.other',
        ui_items=[_panel_slot_item('other')],
    )
    records: list[ActivePackageRecord] = [sd_pkg, other_pkg]
    adapter, runtime, delivered = await _build_preview_adapter(tmp_path, monkeypatch, records)

    def assert_schema_error(resp: AgentResponse) -> None:
        assert resp.ok is False
        assert resp.payload['code'] == CODE_SCHEMA_ERROR

    def assert_no_contribution(resp: AgentResponse) -> None:
        assert resp.ok is True
        assert resp.payload['accepted'] is False
        assert resp.payload['status'] == 'no_contribution'
        assert resp.payload['code'] == CODE_NO_CONTRIBUTION
        assert 'file_ref' not in resp.payload

    # 1. Invalid raw_target: non-string field, unknown field, non-object target, target session mismatch.
    assert_schema_error(await adapter.handle(_preview_open_request(
        'r-nonstr', {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": 7},
    )))
    assert_schema_error(await adapter.handle(_preview_open_request(
        'r-unknown', {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "connection_id": "x"},
    )))
    assert_schema_error(await adapter.handle(_preview_open_request('r-notdict', "conversation.panel.right")))
    mismatch = await adapter.handle(_preview_open_request(
        'r-sess', {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "session_id": "s2"},
    ))
    assert mismatch.ok is False
    assert mismatch.payload['code'] == CODE_SESSION_MISMATCH

    # 2. Disallowed target: package has no contribution in the requested slot / package unknown.
    assert_no_contribution(await adapter.handle(_preview_open_request(
        'r-noslot', {"slot_id": "conversation.panel.right", "package_id": "pkg.other", "instance_key": "other"},
        handler_id='other-pdb',
    )))
    assert_no_contribution(await adapter.handle(_preview_open_request(
        'r-nopkg', {"slot_id": "conversation.panel.right", "package_id": "pkg.missing"},
    )))

    # 3. Mismatched target_slot: the previewer targets conversation.panel.right, not input.below.
    assert_no_contribution(await adapter.handle(_preview_open_request(
        'r-slot', {"slot_id": "conversation.input.below", "package_id": "pkg.sd", "instance_key": "sd-below"},
    )))
    # Mismatched target panel.
    assert_no_contribution(await adapter.handle(_preview_open_request(
        'r-panel', {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "elsewhere"},
    )))
    # Handler that is not a declared previewer of this package.
    assert_no_contribution(await adapter.handle(_preview_open_request(
        'r-handler', {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
        handler_id='not-declared',
    )))

    assert runtime.artifact_previews.active_ref_count() == 0
    assert delivered == []

    # 4. Valid request still opens and issues exactly one ref.
    ok_resp = await adapter.handle(_preview_open_request(
        'r-ok', {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
    ))
    assert ok_resp.ok is True
    assert ok_resp.payload['accepted'] is True, ok_resp.payload
    assert ok_resp.payload['file_ref']['handler_id'] == 'sd-pdb'
    assert runtime.artifact_previews.active_ref_count() == 1
    ref_id = ok_resp.payload['file_ref']['ref_id']
    runtime.artifact_previews.revoke_reference(ref_id)

    # 5. Inactive previewer: once the plugin is disabled/uninstalled it is no longer active.
    records.remove(sd_pkg)
    assert_no_contribution(await adapter.handle(_preview_open_request(
        'r-inactive', {"slot_id": "conversation.panel.right", "package_id": "pkg.sd", "instance_key": "sd"},
    )))
    assert runtime.artifact_previews.active_ref_count() == 0
    assert delivered == ['sd-pdb']
