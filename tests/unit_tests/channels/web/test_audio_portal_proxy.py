"""Standalone audio proxy route and CSP coverage."""
import pytest
from jiuwenswarm.channels.web import memory_portal_proxy as proxy

@pytest.mark.parametrize("path,method", [
    ("/v1/portal-audios/capabilities", "GET"),
    ("/v1/portal-audios/memories", "GET"),
    ("/v1/portal-audios/uploads/12345678-1234-4234-8234-123456789abc", "PUT"),
    ("/v1/portal-audios/original/12345678-1234-4234-8234-123456789abc", "GET"),
])
def test_audio_routes_and_blob_playback_are_explicit(path, method):
    assert method in proxy._video_methods(path)
    assert "media-src 'self' blob:" in proxy.PORTAL_DOCUMENT_CSP
    assert proxy._video_methods("/v1/portal-audios/original/../../private") is None


def test_audio_original_stream_preserves_ranges_and_filters_host_credentials():
    import http.client
    import threading
    from contextlib import contextmanager
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []
    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            seen.append(dict(self.headers))
            self.send_response(206)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", "4")
            self.send_header("Content-Range", "bytes 0-3/100")
            self.end_headers()
            self.wfile.write(b"RIFF")

    @contextmanager
    def serve(handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            assert not thread.is_alive()

    with serve(Upstream) as upstream_port:
        class Forward(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                proxy._forward(self, upstream_port, self.path, 10, stream_response=True)
            def write_portal_error(self, *args):
                raise AssertionError("unexpected proxy failure")
        with serve(Forward) as port:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                connection.request("GET", "/v1/portal-audios/original/12345678-1234-4234-8234-123456789abc",
                    headers={"Range": "bytes=0-3", "Authorization": "Bearer host-secret",
                             "Cookie": "memory_portal_test=allowed; swarm_auth=private"})
                response = connection.getresponse()
                assert response.status == 206
                assert response.getheader("Content-Range") == "bytes 0-3/100"
                assert response.getheader("Content-Type") == "audio/wav"
                assert response.read() == b"RIFF"
            finally:
                connection.close()
    assert seen[0]["Range"] == "bytes=0-3"
    assert "Authorization" not in seen[0]
    assert seen[0]["Cookie"] == "memory_portal_test=allowed"
