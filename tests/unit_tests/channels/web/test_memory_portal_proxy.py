"""Exercise the actual Web entry against a loopback service, without model calls."""

import http.client
import json
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from jiuwenswarm.channels.web import memory_portal_proxy as proxy
from jiuwenswarm.channels.web.app_web import _SpaStaticHandler
from jiuwenswarm.common import memory_portal_endpoint as endpoints


@pytest.fixture(autouse=True)
def instance_root(tmp_path, monkeypatch):
    monkeypatch.setattr(endpoints, "_endpoint_path", lambda: tmp_path / "run" / "memory-portal.json")
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)


@contextmanager
def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def upstream(seen, *, delay=0, status=200, get_body=b"<html>Portal</html>"):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            seen.append((self.path, dict(self.headers), b""))
            data = get_body
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, dict(self.headers), body))
            time.sleep(delay)
            data = b'{"message":"upstream result"}'
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass

        do_PUT = do_POST

    return Handler


def request(port, path, *, method="POST", headers=None, body=b"{}"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    supplied = {"Host": f"swarm.example:{port}", "Origin": f"http://swarm.example:{port}",
                "Content-Type": "application/json"}
    supplied.update(headers or {})
    try:
        conn.request(method, path, body=body if method in {"POST", "PUT"} else None, headers=supplied)
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def test_portal_page_and_browser_credentials_use_the_current_loopback_listener(tmp_path):
    seen = []
    with serve(upstream(seen)) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        status, headers, data = request(web, "/portal/", method="GET")
        assert status == 200 and data == b"<html>Portal</html>"
        policy = headers["Content-Security-Policy"]
        assert "allow-same-origin" in policy and "frame-ancestors 'self'" in policy
        assert "allow-downloads" in policy and "connect-src 'self'" in policy
        assert "img-src 'self' data: blob:" in policy
        status, _, _ = request(web, "/v1/list", headers={
            "Authorization": "Bearer host-secret", "X-API-Key": "service-secret",
            "X-Org-Id": "forged", "X-Memory-Portal-Session": "browser-session",
            "X-Memory-Portal-Browser": "0", "Cookie": "swarm_auth=private; memory_portal_test=page-session",
            "X-Forwarded-Host": "evil.example",
        })
        assert status == 200
        forwarded = seen[-1][1]
        assert forwarded["Host"] == f"127.0.0.1:{target}"
        assert forwarded["Origin"] == f"http://127.0.0.1:{target}"
        assert forwarded["X-Memory-Portal-Session"] == "browser-session"
        assert forwarded["X-Memory-Portal-Browser"] == "1"
        assert forwarded["Cookie"] == "memory_portal_test=page-session"
        assert not {"Authorization", "X-API-Key", "X-Org-Id", "X-Forwarded-Host"}.intersection(forwarded)


@pytest.mark.parametrize("path", [
    "/portal/assets/app.js", "/portal/task_memory.js", "/portal/task_memory.css",
    "/portal/video.js", "/portal/video.css", "/portal/video-preview.js",
])
def test_portal_runtime_assets_use_the_current_loopback_listener(tmp_path, path):
    seen = []
    with serve(upstream(seen)) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        status, _, _ = request(web, path, method="GET")
        assert status == 200
    assert [item[0] for item in seen] == [path]


def test_video_capability_discovery_reaches_memory_without_forwarding_swarm_credentials(tmp_path):
    seen = []
    capabilities = b'{"available":true,"upload_enabled":false}'
    with serve(upstream(seen, get_body=capabilities)) as target:
        with serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
            endpoints.publish_portal_endpoint(target)
            status, _, data = request(web, "/v1/portal-videos/capabilities", method="GET", headers={
                "X-Memory-Portal-Session": "browser-session",
                "Authorization": "Bearer swarm-secret", "X-Org-Id": "forged",
            })
    assert status == 200 and json.loads(data)["available"] is True
    assert len(seen) == 1
    assert seen[0][1]["X-Memory-Portal-Session"] == "browser-session"
    assert seen[0][1]["Origin"] == f"http://127.0.0.1:{target}"
    assert not {"Authorization", "X-Org-Id"}.intersection(seen[0][1])


@pytest.mark.parametrize("path,method", [
    ("/v1/portal-videos/settings", "GET"),
    ("/v1/portal-videos/settings", "POST"),
    ("/v1/portal-videos/resources?offset=0&limit=6&text=demo", "GET"),
    ("/v1/portal-videos/resources", "POST"),
    ("/v1/portal-videos/resources/video-1", "GET"),
    ("/v1/portal-videos/resources/video-1/category", "POST"),
    ("/v1/portal-videos/resources/video-1/ingest", "POST"),
    ("/v1/portal-videos/resources/video-1/forget", "POST"),
    ("/v1/portal-videos/resources/video-1/preview", "POST"),
    ("/v1/portal-videos/resources/video-1/sprite-preview", "POST"),
    ("/v1/portal-videos/resources/video-1/storyboard", "POST"),
    ("/v1/portal-videos/resources/video-1/content", "PUT"),
    ("/v1/portal-videos/resources/video-1/media/original", "GET"),
    ("/v1/portal-videos/resources/video-1/media/poster", "GET"),
    ("/v1/portal-videos/resources/video-1/media/sprite/generation-1", "GET"),
    ("/v1/portal-videos/resources/video-1/media/frame/version-0001", "GET"),
])
def test_video_routes_use_the_current_listener(tmp_path, path, method):
    seen = []
    with serve(upstream(seen)) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        assert request(web, path, method=method)[0] == 200
    assert [item[0] for item in seen] == [path]


@pytest.mark.parametrize("path,method,headers,status", [
    ("/v1/portal-videos/capabilities", "POST", {}, 405),
    ("/v1/portal-videos/resources/video-1", "DELETE", {}, 405),
    ("/v1/portal-videos/resources/video-1/content", "GET", {}, 405),
    ("/v1/portal-videos/resources/video-1/content", "PUT", {"Transfer-Encoding": "chunked"}, 400),
    ("/v1/portal-videos/resources/video-1/content", "PUT", {"Content-Length": "-1"}, 400),
    ("/v1/portal-videos/resources/video-1/ingest", "GET", {}, 405),
    ("/v1/portal-videos/resources/video-1/media/poster", "PUT", {}, 405),
    ("/v1/portal-videos/resources/video-1/unknown", "GET", {}, 404),
    ("/v1/portal-videos/resources/video-1/media/original/extra", "GET", {}, 404),
    ("/v1/portal-videos/resources/video-1/media/frame/../secret", "GET", {}, 404),
    ("/v1/portal-videos/resources/%2e%2e", "GET", {}, 404),
    ("/v1/portal-videos/capabilities", "GET", {"Origin": "http://other.example"}, 403),
    ("/v1/portal-videos/resources/video-1/content", "PUT", {"Origin": "null"}, 403),
])
def test_video_proxy_rejects_unknown_routes_methods_and_origins(tmp_path, path, method, headers, status):
    seen = []
    with serve(upstream(seen)) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        assert request(web, path, method=method, headers=headers)[0] == status
    assert seen == []


def test_video_upload_larger_than_json_limit_is_read_in_bounded_chunks(tmp_path):
    reads, seen = [], []
    payload = b"video-bytes" * (proxy.MAX_BODY_BYTES // 11 + 1)

    class RecordingReader:
        def __init__(self, wrapped):
            self.wrapped = wrapped

        def read(self, size=-1):
            reads.append(size)
            return self.wrapped.read(size)

        def __getattr__(self, name):
            return getattr(self.wrapped, name)

    class Web(_SpaStaticHandler):
        def do_PUT(self):
            self.rfile = RecordingReader(self.rfile)
            super().do_PUT()

    with serve(upstream(seen)) as target, serve(partial(Web, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        status, _, _ = request(web, "/v1/portal-videos/resources/video-1/content", method="PUT",
                               headers={"Content-Type": "application/octet-stream"}, body=payload)
    assert status == 200 and seen[0][2] == payload
    assert reads and all(0 < size <= proxy.STREAM_CHUNK_BYTES for size in reads)
    assert seen[0][1]["Content-Length"] == str(len(payload))


@pytest.mark.parametrize("upstream_status", [206, 416, 429])
def test_video_media_preserves_range_and_retry_headers(tmp_path, upstream_status):
    seen = []

    class Media(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            seen.append(dict(self.headers))
            body = b"media"
            self.send_response(upstream_status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", "bytes 0-4/100" if upstream_status == 206 else "bytes */100")
            self.send_header("Retry-After", "1")
            self.end_headers()
            self.wfile.write(body)

    with serve(Media) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        status, headers, body = request(web, "/v1/portal-videos/resources/video-1/media/original",
                                        method="GET", headers={"Range": "bytes=0-4"})
    assert status == upstream_status and body == b"media"
    assert headers["Accept-Ranges"] == "bytes"
    assert headers["Content-Range"] == ("bytes 0-4/100" if status == 206 else "bytes */100")
    assert headers["Retry-After"] == "1" and len(seen) == 1
    assert seen[0]["Range"] == "bytes=0-4"


def test_video_media_is_delivered_before_the_upstream_finishes(tmp_path):
    release = threading.Event()
    chunk = b"x" * proxy.STREAM_CHUNK_BYTES

    class Media(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(chunk) * 2))
            self.end_headers()
            self.wfile.write(chunk)
            self.wfile.flush()
            if release.wait(5):
                self.wfile.write(chunk)

    with serve(Media) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        conn = http.client.HTTPConnection("127.0.0.1", web, timeout=3)
        try:
            conn.request("GET", "/v1/portal-videos/resources/video-1/media/original")
            response = conn.getresponse()
            assert response.status == 200 and response.read(len(chunk)) == chunk
            release.set()
            assert response.read() == chunk
        finally:
            release.set()
            conn.close()


def test_truncated_video_response_is_not_followed_by_an_error_document(tmp_path):
    class Media(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"partial")

    with serve(Media) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        conn = http.client.HTTPConnection("127.0.0.1", web, timeout=3)
        try:
            conn.request("GET", "/v1/portal-videos/resources/video-1/media/poster")
            response = conn.getresponse()
            assert response.status == 200
            with pytest.raises(http.client.IncompleteRead) as error:
                response.read()
            assert error.value.partial == b"partial"
        finally:
            conn.close()


@pytest.mark.parametrize("path,method,headers,status", [
    ("/portal/api/launch", "POST", {}, 404),
    ("/portal/.", "GET", {}, 404),
    ("/portal/..", "GET", {}, 404),
    ("/portal/assets/.", "GET", {}, 404),
    ("/portal/assets/..", "GET", {}, 404),
    ("/portal/assets/../index.html", "GET", {}, 404),
    ("/portal/runtime/../index.html", "GET", {}, 404),
    ("/v1/add", "GET", {}, 405),
    ("/v1/add", "POST", {"Origin": "http://other.example"}, 403),
    ("/v1/add", "POST", {"Origin": "null"}, 403),
    ("/portal/", "GET", {"Sec-Fetch-Site": "cross-site"}, 403),
    ("/v1/add", "POST", {"Content-Length": "4194305"}, 400),
    ("/v1/add", "POST", {"Transfer-Encoding": "chunked"}, 400),
])
def test_browser_proxy_rejects_invalid_requests_before_forwarding(tmp_path, path, method, headers, status):
    seen = []
    with serve(upstream(seen)) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        assert request(web, path, method=method, headers=headers)[0] == status
    assert seen == []


@pytest.mark.parametrize("status", [400, 401, 403, 409, 500, 502])
def test_business_errors_are_preserved_without_retries(tmp_path, status):
    seen = []
    with serve(upstream(seen, status=status)) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        actual, _, data = request(web, "/v1/add")
        assert actual == status and json.loads(data) == {"message": "upstream result"}
    assert len(seen) == 1


def test_business_wait_is_longer_than_page_wait_and_timeout_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(proxy, "PAGE_TIMEOUT", .05)
    monkeypatch.setattr(proxy, "API_TIMEOUT", .3)
    seen = []
    with serve(upstream(seen, delay=.1)) as target, serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(target)
        assert request(web, "/v1/add")[0] == 200
        status, _, data = request(web, "/portal/api/bootstrap")
        assert status == 504 and json.loads(data)["error"] == "portal_timeout"
        monkeypatch.setattr(proxy, "API_TIMEOUT", .05)
        assert request(web, "/v1/add")[0] == 504
    assert len(seen) == 3


def test_stopped_and_replaced_listeners_have_no_cached_target(tmp_path):
    first_seen, second_seen = [], []
    with serve(upstream(first_seen)) as first, serve(upstream(second_seen)) as second:
        with serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
            assert request(web, "/v1/list")[0] == 503
            old = endpoints.publish_portal_endpoint(first)
            assert request(web, "/v1/list")[0] == 200
            new = endpoints.publish_portal_endpoint(second)
            old.remove()
            assert request(web, "/v1/list")[0] == 200
            assert len(first_seen) == len(second_seen) == 1
            new.remove()
            assert request(web, "/v1/list")[0] == 503
    with serve(partial(_SpaStaticHandler, directory=str(tmp_path))) as web:
        endpoints.publish_portal_endpoint(first)
        assert request(web, "/v1/list")[0] == 502


def test_discovery_is_private_scoped_and_rejects_pid_reuse(tmp_path, monkeypatch):
    original = endpoints.publish_portal_endpoint(8137)
    record = json.loads(original.path.read_text())
    assert set(record) == {"port", "pid", "started", "generation"}
    assert endpoints.read_portal_port() == 8137
    monkeypatch.setattr(endpoints, "_endpoint_path", lambda: tmp_path / "second" / "memory-portal.json")
    assert endpoints.read_portal_port() is None
    endpoints.publish_portal_endpoint(8237)
    original.remove()
    assert endpoints.read_portal_port() == 8237
    path = endpoints._endpoint_path()
    record = json.loads(path.read_text())
    record["started"] += "-previous-process"
    path.write_text(json.dumps(record))
    assert endpoints.read_portal_port() is None
    path.write_text('{"port":"http://evil.example"}')
    assert endpoints.read_portal_port() is None


@pytest.mark.parametrize("broken_member", ["create_time", "status", "oserror"])
def test_liveness_check_failure_contract(tmp_path, monkeypatch, caplog, broken_member):
    """psutil probe failures keep the identity contract and stay explainable.

    Regression context: a long-lived web process whose psutil probes kept
    failing made every proxy request report "Memory Portal is not running"
    while the listener was healthy, and the silent ``except`` left no trace.
    The OS probe now verifies the owner directly: a live owner is rescued, a
    gone owner's stale record is discarded, an unknown owner stays rejected.
    """
    import errno
    import logging

    import psutil

    def broken_process_factory(raising_member):
        class BrokenProcess:
            def __init__(self, pid):
                self.pid = pid

            def create_time(self):
                if raising_member == "create_time":
                    raise psutil.NoSuchProcess(pid=self.pid)
                return 1000.0

            def status(self):
                if raising_member == "status":
                    raise psutil.AccessDenied(pid=self.pid)
                return psutil.STATUS_RUNNING

        return BrokenProcess

    def fake_process_started(process, *, raising_member=broken_member):
        # Linux reads /proc/<pid>/stat instead of process.create_time(), so a
        # BrokenProcess member never raises there. Replace the helper itself
        # to keep both platforms on one controlled failure path.
        if raising_member == "create_time":
            raise psutil.NoSuchProcess(pid=process.pid)
        if raising_member == "oserror":
            raise OSError(errno.EMFILE, "Too many open files")
        return "1000.0"

    endpoints.publish_portal_endpoint(8137)
    path = endpoints._endpoint_path()
    original_record = path.read_text()
    if broken_member == "status":
        # 让时间戳比对通过，异常才发生在 status() 一侧
        record = json.loads(original_record)
        record["started"] = "1000.0"
        path.write_text(json.dumps(record))
    original_process = endpoints.psutil.Process
    original_started = getattr(endpoints, "_process_started")
    monkeypatch.setattr(endpoints.psutil, "Process", broken_process_factory(broken_member))
    monkeypatch.setattr(endpoints, "_process_started", fake_process_started)
    try:
        with caplog.at_level(logging.INFO, logger="jiuwenswarm.common.memory_portal_endpoint"):
            result = endpoints.read_portal_port()
        if broken_member == "create_time":
            # psutil 谎报 owner 已死（状态损坏场景）：OS 仲裁发现存活且 started 匹配 → 恢复服务
            assert result == 8137
            assert path.exists()
            assert "verified without psutil" in caplog.text
        elif broken_member == "status":
            # 异常发生在时间戳已匹配之后：OS 探测发现 started 不符，保守拒绝且保留记录
            assert result is None
            assert path.exists()
            assert "owner check failed" in caplog.text
            assert "8137" in caplog.text
            assert "AccessDenied" in caplog.text
        else:
            # psutil 不可用但 owner 经 OS 探测仍然存活：恢复服务而不是拒绝
            assert result == 8137
            assert "owner check failed" in caplog.text
            assert "8137" in caplog.text
            assert "OSError" in caplog.text
            assert f"errno={errno.EMFILE}" in caplog.text
    finally:
        monkeypatch.setattr(endpoints.psutil, "Process", original_process)
        monkeypatch.setattr(endpoints, "_process_started", original_started)
        path.write_text(original_record)
    assert endpoints.read_portal_port() == 8137


def test_stale_record_is_removed_when_owner_is_gone_and_republish_recovers(tmp_path):
    """A crashed publisher's record must not keep discovery broken forever."""
    import psutil

    sleeper = subprocess.Popen(["sleep", "30"])
    started = getattr(endpoints, "_process_started")(psutil.Process(sleeper.pid))
    sleeper.kill()
    sleeper.wait()
    path = endpoints._endpoint_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "port": 8137, "pid": sleeper.pid, "started": started, "generation": "stale-gen",
    }))
    assert endpoints.read_portal_port() is None
    assert not path.exists()
    endpoints.publish_portal_endpoint(8237)
    assert endpoints.read_portal_port() == 8237


def test_psutil_claims_dead_os_confirms_then_discards(tmp_path, monkeypatch, caplog):
    """psutil 报 NoSuchProcess 且 OS 确认死亡：残留记录被清理。"""
    import logging

    import psutil

    sleeper = subprocess.Popen(["sleep", "30"])
    started = getattr(endpoints, "_process_started")(psutil.Process(sleeper.pid))
    sleeper.kill()
    sleeper.wait()
    path = endpoints._endpoint_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "port": 8137, "pid": sleeper.pid, "started": started, "generation": "g",
    }))

    def gone(pid):
        raise psutil.NoSuchProcess(pid=pid)

    monkeypatch.setattr(endpoints.psutil, "Process", gone)
    with caplog.at_level(logging.INFO, logger="jiuwenswarm.common.memory_portal_endpoint"):
        assert endpoints.read_portal_port() is None
    assert not path.exists()
    assert "Removed stale" in caplog.text


def test_psutil_claims_dead_but_os_unavailable_keeps_record(tmp_path, monkeypatch):
    """psutil 报 NoSuchProcess 但 OS 探测不可用：保守拒绝且保留记录，不误删。"""
    import psutil

    sleeper = subprocess.Popen(["sleep", "30"])
    sleeper.kill()
    sleeper.wait()
    path = endpoints._endpoint_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "port": 8137, "pid": sleeper.pid, "started": "x", "generation": "g",
    }))

    def gone(pid):
        raise psutil.NoSuchProcess(pid=pid)

    monkeypatch.setattr(endpoints.psutil, "Process", gone)
    monkeypatch.setattr(endpoints, "_os_owner_facts", lambda pid: None)
    assert endpoints.read_portal_port() is None
    assert path.exists()


def test_zombie_owner_record_is_removed_after_os_confirmation(tmp_path):
    """zombie owner（已死未收割）经 OS 确认后清理残留记录。"""
    import psutil

    sleeper = subprocess.Popen(["sleep", "30"])
    started = getattr(endpoints, "_process_started")(psutil.Process(sleeper.pid))
    sleeper.kill()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            if psutil.Process(sleeper.pid).status() == psutil.STATUS_ZOMBIE:
                break
        except psutil.Error:
            break
        time.sleep(0.05)
    path = endpoints._endpoint_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "port": 8137, "pid": sleeper.pid, "started": started, "generation": "g",
    }))
    try:
        assert endpoints.read_portal_port() is None
        assert not path.exists()
    finally:
        sleeper.wait()


@pytest.mark.skipif(sys.platform != "linux", reason="procfs owner identity")
def test_linux_boot_id_absence_cannot_confirm_death(tmp_path, monkeypatch):
    """A missing boot_id degrades to cannot-verify instead of deleting a record.

    The stat entry alone proves death; boot_id is only half of the start
    token, so losing it must keep the conservative rejection (record intact).
    """
    endpoints.publish_portal_endpoint(8137)

    def missing_boot_id():
        raise FileNotFoundError('/proc/sys/kernel/random/boot_id')

    monkeypatch.setattr(endpoints, "_linux_boot_id", missing_boot_id)
    assert endpoints.read_portal_port() is None
    assert endpoints._endpoint_path().exists()


def test_psutil_broken_live_owner_is_rescued_by_os_probe(tmp_path, monkeypatch, caplog):
    """The Mode-2 outage: psutil unusable in-process while the listener lives.

    A healthy portal must stay discoverable, so the OS probe takes over.
    """
    import logging

    import psutil

    def denied_process_factory(pid):
        raise psutil.AccessDenied(pid=pid)

    endpoints.publish_portal_endpoint(8137)
    monkeypatch.setattr(endpoints.psutil, "Process", denied_process_factory)
    with caplog.at_level(logging.INFO, logger="jiuwenswarm.common.memory_portal_endpoint"):
        assert endpoints.read_portal_port() == 8137
    assert "verified without psutil" in caplog.text


def test_psutil_broken_unverifiable_owner_keeps_conservative_rejection(tmp_path, monkeypatch, caplog):
    """No psutil and no OS probe: reject, keep the record, explain the probe."""
    import logging

    import psutil

    def denied_process_factory(pid):
        raise psutil.AccessDenied(pid=pid)

    endpoints.publish_portal_endpoint(8137)
    monkeypatch.setattr(endpoints.psutil, "Process", denied_process_factory)
    monkeypatch.setattr(endpoints, "_os_owner_facts", lambda pid: None)
    with caplog.at_level(logging.INFO, logger="jiuwenswarm.common.memory_portal_endpoint"):
        assert endpoints.read_portal_port() is None
    assert "owner check failed" in caplog.text
    assert endpoints._endpoint_path().exists()


def test_started_matches_tolerates_ps_second_rounding():
    """Numeric start times compare within tolerance; counter tokens must match."""
    started_matches = getattr(endpoints, "_started_matches")
    assert started_matches({"started": "1000.0"}, "1000.0")
    assert started_matches({"started": "1000.0"}, "1001.5")
    assert not started_matches({"started": "1000.0"}, "1002.5")
    assert not started_matches({"started": "boot:100"}, "boot:101")
    assert started_matches({"started": "boot:100"}, "boot:100")
    assert not started_matches({"started": None}, "1000.0")


def test_enterprise_routes_are_not_claimed(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    assert proxy.dispatch_portal_proxy(SimpleNamespace(path="/v1/auth/login"), same_origin=True) is False


@pytest.mark.skipif(sys.platform != "linux", reason="Linux kernel process identity")
def test_linux_discovery_survives_boot_time_conversion_changes(monkeypatch):
    endpoints.publish_portal_endpoint(8137)
    monkeypatch.setattr(endpoints.psutil.Process, "create_time", lambda self: 1.0)
    assert endpoints.read_portal_port() == 8137


@pytest.fixture
def managed_listener(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from jiuwenswarm.server.runtime import managed_memory_http as managed

    server = SimpleNamespace(start=Mock(), close=Mock(), api=None)
    manager = managed.ManagedMemoryHttp()
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "memory")
    monkeypatch.setattr(managed, "_build_server", lambda *args: server)
    monkeypatch.setattr(managed, "_initial_model_defaults", lambda *args: {})
    monkeypatch.setattr(managed, "_listener_handler", lambda *args: upstream([]))
    monkeypatch.setattr(manager, "_replay_membership_changes", lambda *args: None)
    try:
        yield managed, manager, server
    finally:
        manager.stop()


def test_ensure_republishes_when_published_record_disappears(managed_listener):
    """A removed publication must not leave a healthy listener undiscoverable.

    The web-side stale cleanup (or any manual removal) can delete the record
    while the publishing worker stays alive; the next Portal open has to
    republish instead of trusting the stale in-memory handle.
    """
    managed, manager, server = managed_listener
    started = manager.start({}, {})
    port = int(started["base_url"].rsplit(":", 1)[1])
    endpoints._endpoint_path().unlink()
    assert endpoints.read_portal_port() is None
    manager.ensure_portal_endpoint(started["base_url"], started["api_key"])
    assert endpoints.read_portal_port() == port


@pytest.mark.parametrize("failure", ["none", "permission", "lock"])
def test_listener_discovery_failure_does_not_stop_memory(managed_listener, monkeypatch, caplog, failure):
    from filelock import Timeout
    from unittest.mock import Mock

    managed, manager, server = managed_listener
    if failure != "none":
        error = PermissionError("private-path") if failure == "permission" else Timeout("private-path")
        monkeypatch.setattr(managed, "publish_portal_endpoint", Mock(side_effect=error))
    started = manager.start({}, {})
    port = int(started["base_url"].rsplit(":", 1)[1])
    assert manager.status()["running"] is True
    assert request(port, "/v1/list")[0] == 200
    server.close.assert_not_called()
    if failure != "none":
        assert endpoints.read_portal_port() is None
        with pytest.raises(ValueError, match="Portal endpoint is unavailable"):
            manager.ensure_portal_endpoint(started["base_url"], started["api_key"])
        assert request(port, "/v1/list")[0] == 200
        assert "registration failed" in caplog.text
        assert "private-path" not in caplog.text
    else:
        assert endpoints.read_portal_port() == port
    manager.stop()
    assert endpoints.read_portal_port() is None
    server.close.assert_called_once()


@pytest.mark.parametrize("failures", [0, 2, 5])
def test_endpoint_replacement_retries_are_bounded_and_preserve_previous_record(monkeypatch, failures):
    from unittest.mock import Mock

    previous = endpoints.publish_portal_endpoint(8137)
    old_record = previous.path.read_text()
    original_replace = endpoints.os.replace
    attempts = []
    delays = Mock()

    def replace(source, target):
        attempts.append(target)
        if len(attempts) <= failures:
            raise PermissionError("file is in use")
        original_replace(source, target)

    monkeypatch.setattr(endpoints.os, "replace", replace)
    monkeypatch.setattr(endpoints.time, "sleep", delays)
    if failures == 5:
        with pytest.raises(PermissionError):
            endpoints.publish_portal_endpoint(8237)
        assert previous.path.read_text() == old_record
    else:
        current = endpoints.publish_portal_endpoint(8237)
        assert not previous.is_current()
        assert current.is_current()
        assert endpoints.read_portal_port() == 8237
        previous.remove()
        assert endpoints.read_portal_port() == 8237
    assert len(attempts) == min(failures + 1, 5)
    expected_delays = [0.02 * n for n in range(1, min(failures, 4) + 1)]
    assert [call.args[0] for call in delays.call_args_list] == expected_delays
    # Lock backends may remove their lock file on release; publication temp files must be gone.
    remaining = set(previous.path.parent.iterdir())
    assert previous.path in remaining
    assert remaining <= {previous.path, previous.path.with_suffix(".json.lock")}


@pytest.mark.asyncio
async def test_portal_open_recovers_registration_without_restarting_memory(managed_listener, monkeypatch):
    from unittest.mock import Mock
    import httpx
    from jiuwenswarm.agents.harness.common.memory import plugin

    managed, manager, server = managed_listener
    monkeypatch.setattr(managed, "publish_portal_endpoint", Mock(side_effect=PermissionError()))
    started = manager.start({}, {})
    monkeypatch.setattr(managed, "managed_memory_http", manager)
    monkeypatch.setattr(managed, "supports_managed_memory_portal", lambda: True)
    monkeypatch.setattr(managed, "_bundled_memory_plugin_settings", lambda host: ({}, {}))
    monkeypatch.setattr(plugin, "resolve_memory_plugin_options", lambda *args: started)
    requests = []

    def launch(req):
        requests.append(req.url.path)
        return httpx.Response(200, json={"portal_url": started["base_url"] + "/portal/#access=test"})

    async_client = httpx.AsyncClient
    monkeypatch.setattr(managed.httpx, "AsyncClient", lambda **kwargs: async_client(
        transport=httpx.MockTransport(launch), **kwargs,
    ))
    with pytest.raises(ValueError, match="Portal endpoint is unavailable"):
        await managed.open_bundled_memory_portal({})
    assert requests == []
    threads = []

    def publish(port):
        threads.append(threading.get_ident())
        return endpoints.publish_portal_endpoint(port)

    monkeypatch.setattr(managed, "publish_portal_endpoint", publish)
    agent, url = await managed.open_bundled_memory_portal({})
    assert agent == "main_agent" and url.startswith(started["base_url"] + "/portal/")
    assert requests == ["/portal/api/launch"]
    assert threads and threads[0] != threading.get_ident()
    assert endpoints.read_portal_port() == int(started["base_url"].rsplit(":", 1)[1])
    assert manager.connection_options()["api_key"] == started["api_key"]
    server.start.assert_called_once()
    server.close.assert_not_called()
    await managed.open_bundled_memory_portal({})
    assert len(threads) == 1


def test_stop_waits_for_registration_and_removes_it(managed_listener, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import Mock

    managed, manager, server = managed_listener
    monkeypatch.setattr(managed, "publish_portal_endpoint", Mock(side_effect=PermissionError()))
    started = manager.start({}, {})
    entered, release, stopping = threading.Event(), threading.Event(), threading.Event()

    def publish(port):
        entered.set()
        assert release.wait(5)
        return endpoints.publish_portal_endpoint(port)

    def stop():
        stopping.set()
        return manager.stop()

    monkeypatch.setattr(managed, "publish_portal_endpoint", publish)
    with ThreadPoolExecutor(max_workers=2) as pool:
        registration = pool.submit(manager.ensure_portal_endpoint, started["base_url"], started["api_key"])
        try:
            assert entered.wait(5)
            shutdown = pool.submit(stop)
            assert stopping.wait(5)
            assert not shutdown.done()
        finally:
            release.set()
        registration.result(timeout=5)
        assert shutdown.result(timeout=5) == {"running": False}
    assert endpoints.read_portal_port() is None
    server.close.assert_called_once()


def test_delayed_registration_cannot_republish_a_stopped_or_replaced_listener(managed_listener):
    _, manager, _ = managed_listener
    old = manager.start({}, {})
    manager.stop()
    with pytest.raises(ValueError, match="not running"):
        manager.ensure_portal_endpoint(old["base_url"], old["api_key"])
    assert endpoints.read_portal_port() is None
    new = manager.start({}, {})
    record_path = endpoints._endpoint_path()
    record = record_path.read_text()
    with pytest.raises(ValueError, match="has changed"):
        manager.ensure_portal_endpoint(old["base_url"], old["api_key"])
    # Even reuse of the same TCP port must not admit the old instance's request.
    with pytest.raises(ValueError, match="has changed"):
        manager.ensure_portal_endpoint(new["base_url"], old["api_key"])
    assert record_path.read_text() == record
