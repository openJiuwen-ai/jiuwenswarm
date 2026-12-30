"""The Python and nginx entry points must supply the same safe timeout to User Web."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from jiuwenswarm.channels.web import app_web

_ROOT = Path(__file__).resolve().parents[4]
_SETTING = "WEB_REQUEST_TIMEOUT_SECONDS"
_PLACEHOLDER = "__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS_VALUE__"
_CASES = [
    (None, "60"), ("", "60"), ("  ", "60"), (" 15 ", "15"), ("90", "90"),
    ("0", "60"), ("-1", "60"), ("1.5", "60"), ("2147483", "2147483"),
    ("2147484", "60"), ("9" * 100, "60"), ("';alert(1)//", "60"),
]


@pytest.mark.parametrize(("value", "expected"), _CASES)
def test_user_web_injects_timeout(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv(_SETTING, raising=False)
    else:
        monkeypatch.setenv(_SETTING, value)
    index = _ROOT / "jiuwenswarm/channels/web/frontend/index.html"
    html = app_web._inject_user_web_runtime_config(index.read_text(encoding="utf-8"))
    assert _PLACEHOLDER not in html
    assert f"window.__JIUWEN_WEB_REQUEST_TIMEOUT_SECONDS__ = '{expected}';" in html


@pytest.mark.skipif(not shutil.which("sh"), reason="nginx image uses a POSIX shell")
@pytest.mark.parametrize(("value", "expected"), _CASES)
def test_nginx_injects_validated_timeout(tmp_path, value, expected):
    script = _ROOT / "docker/jiuwenswarm-ee/web-optional-upstreams.sh"
    # Run the entry point without writing to the system nginx directory.
    source = script.read_text(encoding="utf-8").replace("/etc/nginx/optional-upstreams", ".")
    env = {"PATH": os.environ["PATH"], "JIUWENSWARM_EDITION": "enterprise", "USER_WEB_RESOLVER": "127.0.0.1"}
    if value is not None:
        env[_SETTING] = value
    subprocess.run(["sh"], input=source, text=True, cwd=tmp_path, env=env, check=True, timeout=10)
    config = (tmp_path / "user-web-custom.conf").read_text(encoding="utf-8")
    assert f"sub_filter '{_PLACEHOLDER}' '{expected}';" in config
    assert "alert(1)" not in config
