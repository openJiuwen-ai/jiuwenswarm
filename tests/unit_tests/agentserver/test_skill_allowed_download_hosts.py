from __future__ import annotations

import pytest

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


class SkillDownloadHarnessSkillManager(SkillManager):
    """公开受保护方法供单测（勿命名为 Test*，否则 pytest 会当成测试类收集）。"""

    def call_assert_skill_download_url_allowed(
        self,
        url: str,
        *,
        allowed_hosts: tuple[str, ...] | None = None,
    ) -> None:
        self._assert_skill_download_url_allowed(url, allowed_hosts=allowed_hosts)


def _manager(tmp_path) -> SkillDownloadHarnessSkillManager:
    return SkillDownloadHarnessSkillManager(workspace_dir=str(tmp_path))


def test_skill_url_download_uses_skill_allowed_hosts(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILL_ALLOWED_DOWNLOAD_HOSTS", "cdn.example.com")
    monkeypatch.delenv("IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    _manager(tmp_path).call_assert_skill_download_url_allowed("https://cdn.example.com/skills/weather.zip")


def test_skill_url_download_rejects_host_outside_skill_allowlist(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILL_ALLOWED_DOWNLOAD_HOSTS", "cdn.example.com")
    with pytest.raises(RuntimeError, match="SKILL_ALLOWED_DOWNLOAD_HOSTS"):
        _manager(tmp_path).call_assert_skill_download_url_allowed("https://evil.example.com/skills/weather.zip")


def test_skill_url_download_falls_back_to_legacy_hosts_when_skill_hosts_unset(monkeypatch, tmp_path):
    monkeypatch.delenv("SKILL_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    monkeypatch.setenv("IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS", "cdn.example.com")
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    _manager(tmp_path).call_assert_skill_download_url_allowed("https://cdn.example.com/skills/weather.zip")


def test_skill_url_download_falls_back_to_hub_hosts_when_skill_hosts_unset(monkeypatch, tmp_path):
    monkeypatch.delenv("SKILL_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    monkeypatch.delenv("IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    monkeypatch.setenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS", "cdn.example.com")
    _manager(tmp_path).call_assert_skill_download_url_allowed("https://cdn.example.com/skills/weather.zip")


def test_skill_url_download_ignores_legacy_hosts_when_skill_hosts_configured(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILL_ALLOWED_DOWNLOAD_HOSTS", "skills.example.com")
    monkeypatch.setenv("IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS", "cdn.example.com")
    monkeypatch.setenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS", "cdn.example.com")
    with pytest.raises(RuntimeError, match="SKILL_ALLOWED_DOWNLOAD_HOSTS"):
        _manager(tmp_path).call_assert_skill_download_url_allowed("https://cdn.example.com/skills/weather.zip")


def test_skill_url_download_default_hosts_include_official_obs(monkeypatch, tmp_path):
    monkeypatch.delenv("SKILL_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    monkeypatch.delenv("IMPORT_LOCAL_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    _manager(tmp_path).call_assert_skill_download_url_allowed(
        "https://openjiuwen-market.obs.ap-southeast-1.myhuaweicloud.com/skills/weather.zip"
    )


def test_skill_url_download_supports_suffix_and_wildcard(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "SKILL_ALLOWED_DOWNLOAD_HOSTS",
        ".example.com,openjiuwen-market.obs.*.myhuaweicloud.com",
    )
    manager = _manager(tmp_path)
    manager.call_assert_skill_download_url_allowed("https://files.example.com/skills/weather.zip")
    manager.call_assert_skill_download_url_allowed(
        "https://openjiuwen-market.obs.ap-east-1.myhuaweicloud.com/skills/weather.zip"
    )


def test_skill_url_download_requires_https(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILL_ALLOWED_DOWNLOAD_HOSTS", "cdn.example.com")
    with pytest.raises(RuntimeError, match="HTTPS"):
        _manager(tmp_path).call_assert_skill_download_url_allowed("http://cdn.example.com/skills/weather.zip")


def test_spi_download_still_uses_source_allowed_hosts(monkeypatch, tmp_path):
    monkeypatch.setenv("SKILL_ALLOWED_DOWNLOAD_HOSTS", "cdn.example.com")
    manager = _manager(tmp_path)
    manager.call_assert_skill_download_url_allowed(
        "https://hub.example.com/skills/weather.zip",
        allowed_hosts=("hub.example.com",),
    )
    with pytest.raises(RuntimeError, match="download_policy.allowed_hosts"):
        manager.call_assert_skill_download_url_allowed(
            "https://cdn.example.com/skills/weather.zip",
            allowed_hosts=("hub.example.com",),
        )
