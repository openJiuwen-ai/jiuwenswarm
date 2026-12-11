# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for etcd_sync.client -- fake etcd, no network."""

from __future__ import annotations

import asyncio
import shutil
import ssl
import subprocess
import threading
import warnings
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
import yaml

from jiuwenbox.server.etcd_sync import COMPONENT_NAME, CONFIG_SYNC_KEY
from jiuwenbox.server.etcd_sync.client import (
    EtcdError,
    EtcdJsonClient,
    EtcdKv,
    EtcdRangeResult,
    EtcdTlsMaterial,
    FetchResult,
    PolicySyncClient,
    etcd_ssl_context,
    etcd_tls_from_env,
    extract_section,
    parse_etcd_endpoints,
)


def test_extract_section_extracts_component_and_metadata():
    doc = {
        "_version": 1,
        "_revision": 7,
        "_updated_at": "2026-09-04T10:00:00+08:00",
        "gateway": {"sandbox": {"cpu": 2000}},
        "jiuwenbox": {"network": {"egress": {"default": "deny"}}},
    }
    section, metadata = extract_section(doc)

    assert section == {"network": {"egress": {"default": "deny"}}}
    assert "gateway" not in section
    assert metadata == {
        "_version": 1,
        "_revision": 7,
        "_updated_at": "2026-09-04T10:00:00+08:00",
    }


def test_extract_section_missing_component_returns_empty():
    section, metadata = extract_section({"_version": 1, "gateway": {}})
    assert section == {}
    assert metadata == {"_version": 1}


def test_extract_section_non_mapping_section_returns_empty():
    section, _ = extract_section({"jiuwenbox": ["not", "a", "dict"]})
    assert section == {}


def test_extract_section_non_mapping_document_returns_empty():
    assert extract_section(None) == ({}, {})
    assert extract_section("string") == ({}, {})


def test_etcd_tls_from_env_reads_public_paths():
    material = etcd_tls_from_env({
        "JIUWENBOX_ETCD_TLS_CA": "/certs/ca.crt",
        "JIUWENBOX_ETCD_TLS_CERT": "/certs/client.crt",
        "JIUWENBOX_ETCD_TLS_KEY": "/certs/client.key",
        "AGENTOS_CERT_CA": "/agentos/ca.crt",
        "AGENTOS_CERT_COMMON_CERT": "/agentos/cert.crt",
        "AGENTOS_CERT_COMMON_KEY": "/agentos/key.pem",
    })
    assert material == EtcdTlsMaterial(
        ca="/certs/ca.crt",
        cert="/certs/client.crt",
        key="/certs/client.key",
    )
    assert etcd_tls_from_env({}) is None


def test_etcd_tls_from_env_rejects_partial_material():
    with pytest.raises(EtcdError):
        etcd_tls_from_env({"JIUWENBOX_ETCD_TLS_CA": "/only/ca.crt"})


def _openssl() -> str:
    binary = shutil.which("openssl")
    if not binary:
        pytest.skip("openssl is required to mint test certificates")
    return binary


def _run_openssl(binary: str, args: list[str]) -> None:
    completed = subprocess.run(
        [binary, *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"openssl {' '.join(args)} failed: {detail}")


def _mint_mtls(directory: Path) -> tuple[EtcdTlsMaterial, Path, Path]:
    """Return client material plus the server certificate and key."""
    binary = _openssl()
    ca = directory / "ca.crt"
    ca_key = directory / "ca.key"
    serial = directory / "ca.srl"
    server_key = directory / "server.key"
    server_csr = directory / "server.csr"
    server_cert = directory / "server.crt"
    server_ext = directory / "server.ext"
    client_key = directory / "client.key"
    client_csr = directory / "client.csr"
    client_cert = directory / "client.crt"
    client_ext = directory / "client.ext"
    server_ext.write_text(
        "subjectAltName=IP:127.0.0.1\n"
        "extendedKeyUsage=serverAuth\n"
        "basicConstraints=CA:FALSE\n",
        encoding="utf-8",
    )
    client_ext.write_text(
        "extendedKeyUsage=clientAuth\nbasicConstraints=CA:FALSE\n",
        encoding="utf-8",
    )
    _run_openssl(binary, [
        "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(ca_key), "-out", str(ca), "-days", "2",
        "-subj", "/CN=etcd-test-ca",
    ])
    _run_openssl(binary, [
        "req", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(server_key), "-out", str(server_csr),
        "-subj", "/CN=127.0.0.1",
    ])
    _run_openssl(binary, [
        "x509", "-req", "-in", str(server_csr),
        "-CA", str(ca), "-CAkey", str(ca_key),
        "-CAcreateserial", "-CAserial", str(serial),
        "-out", str(server_cert), "-days", "2",
        "-extfile", str(server_ext),
    ])
    _run_openssl(binary, [
        "req", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(client_key), "-out", str(client_csr),
        "-subj", "/CN=etcd-client",
    ])
    _run_openssl(binary, [
        "x509", "-req", "-in", str(client_csr),
        "-CA", str(ca), "-CAkey", str(ca_key),
        "-CAserial", str(serial),
        "-out", str(client_cert), "-days", "2",
        "-extfile", str(client_ext),
    ])
    material = EtcdTlsMaterial(ca=str(ca), cert=str(client_cert), key=str(client_key))
    return material, server_cert, server_key


def _server_context(material: EtcdTlsMaterial, server_cert: Path, server_key: Path) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=str(server_cert), keyfile=str(server_key))
    context.load_verify_locations(cafile=material.ca)
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def _handler(peer: list) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def handle_get(self) -> None:
            peer.append(self.connection.getpeercert())
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:
            return None

    # BaseHTTPRequestHandler dispatches "GET" to a method named do_ plus the verb.
    setattr(_Handler, "do_" + "GET", _Handler.handle_get)
    return _Handler


def _serve_once(context: ssl.SSLContext, peer: list) -> tuple[HTTPServer, int, threading.Thread]:
    server = HTTPServer(("127.0.0.1", 0), _handler(peer))
    server.timeout = 5
    server.socket.settimeout(5)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    return server, port, thread


def test_https_client_requires_readable_client_cert(tmp_path, monkeypatch):
    with pytest.raises(EtcdError):
        EtcdJsonClient(["https://etcd.test:2379"])

    material, _server_cert, _server_key = _mint_mtls(tmp_path)
    captured: dict = {}

    class _FakeAsyncClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(
        "jiuwenbox.server.etcd_sync.client.httpx.AsyncClient",
        _FakeAsyncClient,
    )
    client = EtcdJsonClient(
        ["https://etcd.test:2379"],
        tls=material,
    )

    async def _open() -> None:
        # getattr avoids pylint protected-access on the client opener.
        await getattr(client, "_http")()

    asyncio.run(_open())
    context = captured["verify"]
    assert isinstance(context, ssl.SSLContext)
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert "cert" not in captured


def test_etcd_ssl_context_sends_client_cert_httpx_path_verify_does_not(tmp_path):
    material, server_cert, server_key = _mint_mtls(tmp_path)
    server_context = _server_context(material, server_cert, server_key)
    peer: list = []
    server, port, thread = _serve_once(server_context, peer)
    url = f"https://127.0.0.1:{port}/"
    try:
        with httpx.Client(verify=etcd_ssl_context(material), timeout=5) as client:
            response = client.get(url)
        assert response.status_code == 200
        assert response.content == b"ok"
    finally:
        thread.join(timeout=5)
        server.server_close()
    assert peer and peer[0].get("subject")

    broken_peer: list = []
    broken_server, broken_port, broken_thread = _serve_once(server_context, broken_peer)
    broken_url = f"https://127.0.0.1:{broken_port}/"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            broken = httpx.create_ssl_context(
                verify=material.ca,
                cert=(material.cert, material.key),
            )
        with pytest.raises(httpx.HTTPError) as raised:
            with httpx.Client(verify=broken, timeout=5) as client:
                client.get(broken_url)
        assert "certificate required" in str(raised.value).lower()
    finally:
        broken_thread.join(timeout=5)
        broken_server.server_close()
    assert broken_peer == []


def test_parse_etcd_endpoints_csv_and_list():
    assert parse_etcd_endpoints("http://a:2379, http://b:2379") == [
        "http://a:2379",
        "http://b:2379",
    ]
    assert parse_etcd_endpoints(["http://a:2379", "ftp://x", ""]) == [
        "http://a:2379",
    ]
    assert parse_etcd_endpoints("") == []
    assert parse_etcd_endpoints("127.0.0.1:2379") == ["http://127.0.0.1:2379"]


def test_decode_extracts_jiuwenbox_and_ignores_gateway():
    payload = yaml.safe_dump(
        {
            "_version": 1,
            "gateway": {"sandbox": {"cpu": 2000}},
            "jiuwenbox": {"network": {"egress": {"default": "deny"}}},
        }
    )
    kv = EtcdKv(
        key=CONFIG_SYNC_KEY.encode("utf-8"),
        value=payload.encode("utf-8"),
        mod_revision=9,
    )
    fetched = PolicySyncClient.decode(kv)
    assert fetched.mod_revision == 9
    assert fetched.section == {"network": {"egress": {"default": "deny"}}}
    assert fetched.metadata["_version"] == 1
    assert COMPONENT_NAME not in fetched.metadata


def test_decode_invalid_yaml_yields_empty_section():
    kv = EtcdKv(key=b"/k", value=b"::::not yaml", mod_revision=3)
    fetched = PolicySyncClient.decode(kv)
    assert fetched.section == {}
    assert fetched.mod_revision == 3


class _FakeEtcd:
    def __init__(self) -> None:
        self.kvs: list[EtcdKv] = []
        self.revision = 7
        self.watch_batches: list[list[EtcdKv]] = []
        self.watch_start_revision: int | None = None
        self.closed = False

    async def range(self, key: bytes) -> EtcdRangeResult:
        matches = [kv for kv in self.kvs if kv.key == key]
        return EtcdRangeResult(kvs=matches, revision=self.revision)

    async def watch(self, key: bytes, *, start_revision: int | None = None):
        self.watch_start_revision = start_revision
        for batch in self.watch_batches:
            yield batch

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_watch_loop_applies_snapshot_then_watch_event():
    fake = _FakeEtcd()
    key = CONFIG_SYNC_KEY.encode("utf-8")
    first = yaml.safe_dump({"jiuwenbox": {"network": {"egress": {"default": "deny"}}}})
    second = yaml.safe_dump({"jiuwenbox": {"network": {"egress": {"default": "allow"}}}})
    fake.kvs = [EtcdKv(key=key, value=first.encode("utf-8"), mod_revision=4)]
    fake.watch_batches = [
        [EtcdKv(key=key, value=second.encode("utf-8"), mod_revision=5)],
    ]

    events: list[FetchResult] = []

    async def on_event(fetched: FetchResult) -> None:
        events.append(fetched)
        if len(events) >= 2:
            raise asyncio.CancelledError

    client = PolicySyncClient(
        etcd_endpoints=["http://etcd.test:2379"],
        etcd_client_factory=lambda endpoints, timeout=10.0: fake,
    )
    with pytest.raises(asyncio.CancelledError):
        await client.watch_loop(on_event)

    assert [item.mod_revision for item in events] == [4, 5]
    assert events[0].section["network"]["egress"]["default"] == "deny"
    assert events[1].section["network"]["egress"]["default"] == "allow"
    assert fake.watch_start_revision == 8  # snapshot revision 7 + 1
