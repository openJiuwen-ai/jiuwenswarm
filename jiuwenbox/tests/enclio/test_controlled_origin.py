# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the controlled-origin evidence contract over real HTTP sockets."""

import json
import socket
import threading
import time
import urllib.parse
import urllib.request
import uuid

import pytest

from functional_origin import Origin


@pytest.fixture
def origins():
    target = Origin(("127.0.0.1", 0))
    base = f"http://127.0.0.1:{target.server_port}"
    source = Origin(("127.0.0.1", 0), urllib.parse.urljoin(base, "/target"))
    servers = (source, target)
    threads = [threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}) for server in servers]
    for thread in threads:
        thread.start()
    try:
        yield source, target
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(2)
            assert not thread.is_alive()


def fetch(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=2) as response:
        return response.read()


def test_redirect_origin_logs_destination_requests_separately(origins):
    source, target = origins
    token = uuid.uuid4().hex
    assert fetch(f"http://127.0.0.1:{source.server_port}/redirect?run={token}") == f"target:{token}".encode()
    for server, expected in ((source, "redirect"), (target, "target")):
        log = json.loads(fetch(f"http://127.0.0.1:{server.server_port}/events?run={token}"))
        assert [row["event"] for row in log] == [expected]
        assert fetch(f"http://127.0.0.1:{server.server_port}/events?run={uuid.uuid4().hex}") == b"[]"


@pytest.mark.parametrize("complete", [False, True])
def test_upload_origin_stays_silent_until_body_and_records_disconnect(origins, complete):
    _, target = origins
    token = uuid.uuid4().hex
    with socket.create_connection(target.server_address, timeout=2) as client:
        client.sendall(f"POST /upload?run={token} HTTP/1.1\r\nHost: origin\r\nContent-Length: 2048\r\n\r\n".encode())
        client.sendall(b"x" * 1024)
        client.settimeout(0.05)
        with pytest.raises(TimeoutError):
            client.recv(1)
        if complete:
            client.sendall(b"x" * 1024)
        else:
            client.shutdown(socket.SHUT_WR)
        client.settimeout(2)
        response = bytearray()
        while True:
            data = client.recv(1024)
            if not data:
                break
            response.extend(data)
        assert (b"200 OK" in response) == complete
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        log = json.loads(fetch(f"http://127.0.0.1:{target.server_port}/events?run={token}"))
        if log and log[-1]["event"] in ("response", "upload-incomplete"):
            break
        time.sleep(0.01)
    assert log[-1]["event"] == ("response" if complete else "upload-incomplete")
    assert sum(row["size"] for row in log if row["event"] == "upload-chunk") == (2048 if complete else 1024)
