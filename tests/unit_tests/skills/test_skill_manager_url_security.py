# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security tests for skill_manager git clone URL validation and mirror_url token isolation."""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

_SKILL_MANAGER_PY = (
    Path(__file__).resolve().parents[3]
    / "jiuwenswarm"
    / "server"
    / "runtime"
    / "skill"
    / "skill_manager.py"
)


def _load_helpers():
    src = _SKILL_MANAGER_PY.read_text(encoding="utf-8")
    tree = ast.parse(src)
    wanted = {
        "_is_non_public_ip_or_local_host",
        "_is_valid_http_mirror_url",
        "_is_trusted_github_token_host",
        "_validate_git_clone_url",
    }
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    assert len(nodes) == len(wanted)
    ns = {"urlparse": urlparse, "os": os, "re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(_SKILL_MANAGER_PY), "exec"), ns)
    return ns, src


@pytest.mark.parametrize(
    "bad_url",
    [
        "--upload-pack=sh -c id",
        "-c core.sshCommand=id https://example.com/repo.git",
        "ext::sh -c touch% /tmp/pwned",
        "file:///etc/passwd",
        "ssh://git@example.com/repo.git",
        "http://127.0.0.1/repo.git",
        "http://localhost/repo.git",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal.git",
        "https://example.com/repo.git\n--upload-pack=id",
    ],
)
def test_validate_git_clone_url_blocks_injection_and_ssrf(bad_url: str) -> None:
    ns, _ = _load_helpers()
    with pytest.raises(ValueError):
        ns["_validate_git_clone_url"](bad_url)


def test_validate_git_clone_url_allows_public_https() -> None:
    ns, _ = _load_helpers()
    assert ns["_validate_git_clone_url"]("https://github.com/openJiuwen-ai/jiuwenswarm.git") == (
        "https://github.com/openJiuwen-ai/jiuwenswarm.git"
    )


def test_mirror_url_validation_and_github_token_isolation() -> None:
    ns, src = _load_helpers()
    assert ns["_is_valid_http_mirror_url"]("https://mirror.example.com") is True
    assert ns["_is_valid_http_mirror_url"]("http://127.0.0.1:8080") is False
    assert ns["_is_valid_http_mirror_url"]("http://169.254.169.254") is False
    assert ns["_is_valid_http_mirror_url"]("http://localhost:8000") is False

    assert ns["_is_trusted_github_token_host"]("https://github.com") is True
    assert ns["_is_trusted_github_token_host"]("https://api.github.com") is True
    assert ns["_is_trusted_github_token_host"]("https://attacker.example.com") is False
    assert ns["_is_trusted_github_token_host"]("http://github.com") is False

    assert '"http.followRedirects=false"' in src
    assert '"GIT_ALLOW_PROTOCOL": "http:https"' in src
    assert '"--",' in src


@pytest.mark.parametrize("host", ["134744072", "0x08080808", "010.010.010.010", "8.526344"])
def test_git_and_mirror_reject_noncanonical_numeric_hosts(host: str) -> None:
    ns, _ = _load_helpers()
    url = f"https://{host}/repo.git"
    with pytest.raises(ValueError, match="Blocked non-public git URL host"):
        ns["_validate_git_clone_url"](url)
    assert not ns["_is_valid_http_mirror_url"](url)


def test_git_and_mirror_accept_canonical_public_ip() -> None:
    ns, _ = _load_helpers()
    url = "https://8.8.8.8/repo.git"
    assert ns["_validate_git_clone_url"](url) == url
    assert ns["_is_valid_http_mirror_url"](url)
