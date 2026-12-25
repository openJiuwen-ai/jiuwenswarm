# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for utils module."""

# TEST ONLY: credential-shaped values are constructed synthetic fixtures and
# URL literals use RFC-reserved domains; no external request is performed.

import errno
import importlib
import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from jiuwenswarm.common import paths
from jiuwenswarm.common import utils


@pytest.fixture(autouse=True)
def _isolate_external_cli_state_sidecar(tmp_path, monkeypatch):
    """旁路文件重定向到临时目录：任何用例都不得读写开发机/CI 的真实用户状态
    （!10406 检视）。需要特定旁路内容的用例在用例内再次覆写即可。"""
    sidecar = tmp_path / "sidecar" / "external_cli_state.json"
    monkeypatch.setattr(
        utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar
    )


class TestPathResolution:
    """Test path resolution functions."""

    @staticmethod
    def test_get_root_dir():
        """Test get_root_dir returns a Path."""
        root = paths.get_root_dir()
        assert isinstance(root, Path)
        assert root.exists()

    @staticmethod
    def test_get_config_dir():
        """Test get_config_dir returns a Path."""
        config_dir = paths.get_config_dir()
        assert isinstance(config_dir, Path)

    @staticmethod
    def test_get_workspace_dir():
        """Test get_workspace_dir returns a Path."""
        workspace = paths.get_workspace_dir()
        assert isinstance(workspace, Path)

    @staticmethod
    def test_get_config_file():
        """Test get_config_file returns config.yaml path."""
        config_file = paths.get_config_file()
        assert isinstance(config_file, Path)
        assert config_file.name == "config.yaml"

    @staticmethod
    def test_get_agent_workspace_dir():
        """Test get_agent_workspace_dir returns agent workspace."""
        agent_workspace = paths.get_agent_workspace_dir()
        assert isinstance(agent_workspace, Path)
        assert "agent" in str(agent_workspace)

    @staticmethod
    def test_get_default_project_workspace_dir():
        """Test no-project task workspace lives under agent workspace/projects."""
        project_workspace = paths.get_default_project_workspace_dir()
        assert isinstance(project_workspace, Path)
        assert project_workspace == paths.get_agent_workspace_dir() / "projects"

    @staticmethod
    def test_get_default_project_session_workspace_dir():
        """Test no-project task workspace is scoped by session."""
        session_workspace = paths.get_default_project_session_workspace_dir("abc-123")
        assert isinstance(session_workspace, Path)
        assert session_workspace == (
            paths.get_default_project_workspace_dir()
            / "abc-123"
        )
        assert session_workspace.exists()

    @staticmethod
    def test_get_default_project_session_workspace_dir_without_session():
        """Test early initialization does not create a throwaway session folder."""
        session_workspace = paths.get_default_project_session_workspace_dir()
        assert isinstance(session_workspace, Path)
        assert session_workspace == paths.get_default_project_workspace_dir()
        assert session_workspace.exists()

    @staticmethod
    def test_path_caching():
        """Test that path results are cached."""
        # First call
        root1 = paths.get_root_dir()
        # Second call should return cached result
        root2 = paths.get_root_dir()
        assert root1 == root2


def test_session_paths_do_not_collide_after_sanitizing(tmp_path, monkeypatch):
    """Different session ids must not share runtime state or workspace paths."""
    monkeypatch.setattr(paths, "get_runtime_state_dir", lambda: tmp_path / "runtime")
    monkeypatch.setattr(
        paths, "get_default_project_workspace_dir", lambda: tmp_path / "projects"
    )

    assert paths.get_runtime_state_path("a/b") != paths.get_runtime_state_path("a:b")
    assert paths.get_runtime_state_path("my_project") != paths.get_runtime_state_path(
        "my/project"
    )
    assert paths.get_default_project_session_workspace_dir(
        "a/b"
    ) != paths.get_default_project_session_workspace_dir("a:b")
    assert paths.get_default_project_session_workspace_dir(
        "my_project"
    ) != paths.get_default_project_session_workspace_dir("my/project")

    # Ids that survive sanitizing unchanged keep their historical paths.
    assert paths.get_runtime_state_path("abc-123").name == "abc-123.yaml"
    assert paths.get_default_project_session_workspace_dir("abc-123").name == "abc-123"


class TestPackageDetection:
    """Test package installation detection."""

    @staticmethod
    def test_is_package_installation():
        """Test package installation detection."""
        # In normal testing, this should return False (development mode)
        result = utils.is_package_installation()
        assert isinstance(result, bool)


class TestLoggerSetup:
    """Test logger setup."""

    @staticmethod
    def test_setup_logger_default():
        """Test logger setup with default level from explicit override."""
        logger = utils.setup_logger("INFO")
        assert logger.name == "jiuwenswarm"
        assert logger.level == 20  # INFO level

    @staticmethod
    def test_setup_logger_debug():
        """Test logger setup with DEBUG level."""
        logger = utils.setup_logger("DEBUG")
        assert logger.level == 10  # DEBUG level

    @staticmethod
    def test_setup_logger_error():
        """Test logger setup with ERROR level."""
        logger = utils.setup_logger("ERROR")
        assert logger.level == 40  # ERROR level

    @staticmethod
    def test_logger_handlers():
        """The logger has a console handler and one handler per jiuwenswarm log, each with a file handler."""
        logger = utils.setup_logger("INFO")
        # The file handlers are created when the first log line is written.
        logging.getLogger("jiuwenswarm.app").info("first line of the test")
        handler_types = [type(h).__name__ for h in logger.handlers]
        assert "StreamHandler" in handler_types
        assert handler_types.count("_JiuwenLogFileHandler") == 4
        # Each of them writes to the file handler openjiuwen built for its log.
        file_handlers = list(utils._jiuwen_file_handlers.values())
        assert all(isinstance(handler, logging.FileHandler) for handler in file_handlers)
        log_files = sorted(os.path.basename(handler.baseFilename) for handler in file_handlers)
        assert log_files == ["agent_server.log", "channel.log", "gateway.log", "permissions.log"]

    @staticmethod
    @pytest.mark.parametrize("outcome", ["allow", "deny", "block", "cancel"])
    def test_log_sanitizer_preserves_only_safe_authorization_outcome(outcome: str):
        """Keep terminal enums observable without exposing authorization data."""
        raw = (
            '{"authorization":"Bearer live-token",'
            f'"authorization_outcome":"{outcome}",'
            '"other_authorization_outcome":"live-secret"}'
        )

        sanitized = utils._sanitize_log_text(raw)

        assert f'"authorization_outcome":"{outcome}"' in sanitized
        assert "live-token" not in sanitized
        assert "live-secret" not in sanitized
        assert sanitized.count("******(fp:") == 2

    @staticmethod
    def test_log_sanitizer_does_not_unmask_embedded_outcome_field():
        """An outcome-shaped substring inside a secret remains protected."""
        raw = (
            '{"authorization":"secretprefix '
            '\"authorization_outcome\":\"allow\" secretsuffix",'
            '"token":"tokenprefix '
            '\"authorization_outcome\":\"deny\" tokensuffix"}'
        )

        sanitized = utils._sanitize_log_text(raw)

        assert "secretprefix" not in sanitized
        assert "secretsuffix" not in sanitized
        assert "tokenprefix" not in sanitized
        assert "tokensuffix" not in sanitized
        assert '\"authorization_outcome\":\"allow\"' not in sanitized
        assert '\"authorization_outcome\":\"deny\"' not in sanitized
        assert sanitized.count("******(fp:") == 2

    @staticmethod
    def test_log_sanitizer_handles_oversized_identifiers_in_linear_time():
        """A 10KB session/run id must not trigger quadratic regex backtracking."""
        raw = (
            "session_id=" + "s" * 10_240
            + " run_id=" + "x" * 10_240
        )

        started = time.perf_counter()
        sanitized = utils._sanitize_log_text(raw)
        elapsed = time.perf_counter() - started

        assert sanitized == raw
        assert elapsed < 1.0, f"log sanitization took {elapsed:.3f}s"

    @staticmethod
    def test_log_sanitizer_unclosed_quote_does_not_leak_next_line_secret():
        """A truncated secret must not swallow a later line's masking.

        The closing-quote lookup must not cross the newline: otherwise the
        next line's value-opening quote is consumed as this value's closing
        quote and that secret stays in plaintext.
        """
        raw = "'my_auth_token': 'oops-truncated\npassword_v2: 'hunter2'"

        sanitized = utils._sanitize_log_text(raw)

        assert "oops-truncated" not in sanitized
        assert "hunter2" not in sanitized

    @staticmethod
    def test_log_sanitizer_unclosed_quote_masks_only_current_line():
        """An unclosed quote masks to end of line; later lines stay readable.

        Uses a quoted key so only the named-KV channel (not the earlier
        unquoted-key pass) can match, exercising the unclosed-quote branch.
        """
        raw = "'user_token': 'abc\ncritical error detail: disk full"

        sanitized = utils._sanitize_log_text(raw)

        assert "abc" not in sanitized
        assert "critical error detail: disk full" in sanitized

    @staticmethod
    def test_log_sanitizer_quoted_value_does_not_cross_newline():
        """Closing-quote lookup stays on the current line (old-regex semantics)."""
        raw = "'auth_token': \"a\nb\""

        sanitized = utils._sanitize_log_text(raw)

        assert '"a' not in sanitized
        assert '\nb"' in sanitized


class TestSourceRecordMasking:
    """Test install_source_record_masking (source-level LogRecord factory masking).

    Covers the security-critical paths called out in review:
    - third-party (non-jiuwenswarm) logger message masking,
    - traceback-embedded secret masking,
    - double-masking safety (_is_already_masked keeps fingerprint stable),
    - idempotency.
    """

    PLAINTEXT_KEY = "sk-" + ("T" * 28)

    @staticmethod
    def _capture_logger(name):
        """Build a logger with its own handler (no SensitiveDataFilter), so any
        masking observed must come from the source record factory, not handler filter.
        """
        import io
        import logging

        lg = logging.getLogger(name)
        for h in lg.handlers[:]:
            lg.removeHandler(h)
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        # Formatter 默认在 message 后自动追加 traceback（若 record 有 exc_info/exc_text），
        # 无需显式 %(exc_text)s，否则会与生产行为不一致导致 traceback 重复。
        handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))
        lg.addHandler(handler)
        lg.setLevel(logging.DEBUG)
        lg.propagate = False
        return lg, buf

    @staticmethod
    def _save_state():
        """Snapshot the global LogRecord factory + install flag for later restore."""
        import logging

        return logging.getLogRecordFactory(), utils._source_record_masking_installed

    @staticmethod
    def _restore_state(state):
        """Restore the global factory + install flag (avoid cross-test pollution)."""
        import logging

        factory, flag = state
        logging.setLogRecordFactory(factory)
        utils._source_record_masking_installed = flag

    def test_third_party_logger_message_masked(self):
        """Source factory masks messages from non-jiuwenswarm loggers (openjiuwen/
        openai/httpx style) that bypass the jiuwenswarm handler-level filter."""
        import logging

        state = self._save_state()
        try:
            # Reset to plain factory, then install — proves masking comes from install.
            logging.setLogRecordFactory(logging.LogRecord)
            utils._source_record_masking_installed = False
            utils.install_source_record_masking()

            lg, buf = self._capture_logger("openjiuwen.harness.security")
            key = self.PLAINTEXT_KEY
            lg.info("config: api_key=%s, base=https://log.example.invalid", key)
            out = buf.getvalue()
            assert key not in out, "plaintext api_key leaked from third-party logger"
            assert "******" in out, "api_key not masked"
            assert "https://log.example.invalid" in out, (
                "non-sensitive api_base should be preserved"
            )
        finally:
            self._restore_state(state)

    def test_traceback_embedded_secret_masked(self):
        """logger.exception masks api_key embedded in the rendered traceback."""
        import logging

        state = self._save_state()
        try:
            logging.setLogRecordFactory(logging.LogRecord)
            utils._source_record_masking_installed = False
            utils.install_source_record_masking()

            lg, buf = self._capture_logger("openai._base_client")
            key = self.PLAINTEXT_KEY
            try:
                raise ValueError("build failed: api_key=" + key)
            except ValueError:
                lg.exception("init error")
            out = buf.getvalue()
            assert key not in out, "plaintext api_key leaked via traceback"
            assert "Traceback" in out, "traceback should still be rendered"
            assert "******" in out, "api_key in traceback not masked"
        finally:
            self._restore_state(state)

    def test_double_masking_preserves_fingerprint(self):
        """A record masked at source, then re-processed by _sanitize_log_text (handler
        layer), keeps the same fingerprint — _is_already_masked prevents 'fingerprint
        of fingerprint' corruption."""
        import logging
        import re

        state = self._save_state()
        try:
            logging.setLogRecordFactory(logging.LogRecord)
            utils._source_record_masking_installed = False
            utils.install_source_record_masking()

            lg, buf = self._capture_logger("httpx")
            key = self.PLAINTEXT_KEY
            lg.info("api_key=%s", key)
            source_out = buf.getvalue()

            # Re-run the handler-layer sanitizer on the already-masked text.
            double_masked = utils._sanitize_log_text(source_out)

            fp_source = re.search(r"fp:([0-9a-f]+)", source_out)
            fp_double = re.search(r"fp:([0-9a-f]+)", double_masked)
            assert fp_source, "source masking should produce a fingerprint"
            assert fp_double, "double-masked text should still carry a fingerprint"
            assert fp_source.group(1) == fp_double.group(1), (
                "fingerprint changed after double masking — _is_already_masked not effective"
            )
            # True fingerprint of the plaintext key (cross-check).
            assert fp_source.group(1) == utils._fingerprint(key)
        finally:
            self._restore_state(state)

    def test_cloud_credential_keys_masked(self):
        """access_key / secret_key / project_id (e.g. HUAWEI_ACCESS_KEY) are
        masked — the bare ``_KEY`` suffix form was a gap before access[_-]?key
        / secret[_-]?key / project[_-]?id were added to the keyword list."""
        raw = (
            "params={'env': {'HUAWEI_ACCESS_KEY': 'HPUASSNLEYPK55WDLS5X', "
            "'HUAWEI_PROJECT_ID': '4e273616d7724562be9c286f916cf417', "
            "'HUAWEI_SECRET_KEY': 'xXznbRtIRS2Zq1QctJ0YgRErGeXP613rPnukZPtb'}}"
        )
        masked = utils._sanitize_log_text(raw)
        assert "HPUASSNLEYPK55WDLS5X" not in masked, "HUAWEI_ACCESS_KEY leaked"
        assert "xXznbRtIRS2Zq1QctJ0YgRErGeXP613rPnukZPtb" not in masked, "HUAWEI_SECRET_KEY leaked"
        assert "4e273616d7724562be9c286f916cf417" not in masked, "HUAWEI_PROJECT_ID leaked"
        assert masked.count("******") == 3, "all three credential fields must be masked"

    def test_cli_flag_credentials_masked(self):
        """Command-line flags serialized as list elements (pydantic repr of
        args=['--token', 'xxx', '--api-key', 'yyy']) are masked — KV patterns
        only match ``key:value`` / ``key=value``, not ``'--flag', 'value'``."""
        raw = (
            "args=['--token', 'tok-secret', '--api-key', 'ak-secret', "
            "'--access-key', 'ak2-secret', '--secret-key', 'sk-secret']"
        )
        masked = utils._sanitize_log_text(raw)
        assert "tok-secret" not in masked, "--token value leaked"
        assert "ak-secret" not in masked, "--api-key value leaked"
        assert "ak2-secret" not in masked, "--access-key value leaked"
        assert "sk-secret" not in masked, "--secret-key value leaked"

    def test_install_is_idempotent(self):
        """Repeated install_source_record_masking calls are safe (no-op after first)."""
        import logging

        state = self._save_state()
        try:
            logging.setLogRecordFactory(logging.LogRecord)
            utils._source_record_masking_installed = False
            utils.install_source_record_masking()
            factory_after_first = logging.getLogRecordFactory()
            utils.install_source_record_masking()
            factory_after_second = logging.getLogRecordFactory()
            assert factory_after_first is factory_after_second, (
                "second install should not replace the factory (idempotent)"
            )
            assert utils._source_record_masking_installed is True
        finally:
            self._restore_state(state)


def test_sanitize_log_text_stays_linear_on_long_identifier_runs():
    """A long identifier-like run must not make masking quadratic.

    Tool results and model output routinely carry long unbroken runs (base64,
    hashes, minified code). The named-key pattern once rescanned the run from
    every offset, so 8k chars took seconds and 200k chars would take minutes.
    """
    run = "y" * 200_000
    raw = f"{run} {{'CAT_CAFE_CALLBACK_TOKEN': 'tok-secret'}} {run}"

    started = time.perf_counter()
    masked = utils._sanitize_log_text(raw)
    elapsed = time.perf_counter() - started

    assert "tok-secret" not in masked
    assert masked.startswith(run)
    assert elapsed < 2.0, f"masking 400k chars took {elapsed:.2f}s"


def test_oversized_log_records_bound_sanitizer_work(monkeypatch):
    import logging

    def unexpected(_text):
        raise AssertionError("oversized messages must not enter regex/JSON masking")

    monkeypatch.setattr(utils, "_sanitize_log_text", unexpected)
    record = logging.LogRecord(
        "third-party", logging.INFO, __file__, 0,
        "payload=%s api_key=secret", ("x" * 1_000_000,), None,
    )
    assert utils.SensitiveDataFilter().filter(record)
    assert len(record.getMessage()) < 100
    assert "log payload omitted" in record.getMessage()
    assert "secret" not in record.getMessage()


def test_email_sanitizer_stays_linear_on_punctuation_runs():
    raw = "a+" * 200_000 + " user+tag@example.com api_key=test-only-secret"
    began = time.perf_counter()
    masked = utils._sanitize_log_text(raw)
    assert time.perf_counter() - began < 2
    assert masked.startswith("a+" * 200_000)
    assert "user+tag@example.com" not in masked
    assert "test-only-secret" not in masked


def test_oversized_structured_log_keeps_valid_json():
    import json

    raw = json.dumps({"payload": "x" * 100_000, "api_key": "test-only-secret"})
    masked = utils._sanitize_record_text(raw)
    parsed = json.loads(masked)
    assert parsed["log_payload_omitted"] is True
    assert parsed["original_characters"] == len(raw)
    assert "test-only-secret" not in masked


class TestUserWorkspace:
    """Test user workspace functions."""

    @patch("jiuwenswarm.common.paths.get_user_workspace_dir")
    @patch("jiuwenswarm.common.paths.find_package_root")
    @patch("pathlib.Path.exists")
    @patch("builtins.input")
    def test_init_user_workspace_cancelled(
        self, mock_input, mock_exists, mock_find_root, mock_get_workspace_dir, temp_workspace
    ):
        """Test user workspace initialization when user cancels."""
        # This test requires more complex mocking due to file operations
        # Simplified version
        pass


def test_prepare_workspace_does_not_copy_legacy_heartbeat_template(
    tmp_path: Path,
) -> None:
    workspace_dir = tmp_path / ".jiuwenswarm"

    utils.prepare_workspace(
        overwrite=False,
        preferred_language="en",
        workspace_dir=workspace_dir,
    )

    assert not (workspace_dir / "agent" / "workspace" / "HEARTBEAT.md").exists()


def test_prepare_workspace_copies_rsi_program_dataset_creator(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Initial workspace preparation includes the new built-in skill."""
    workspace_dir = tmp_path / ".jiuwenswarm"
    if os.name == "nt":
        source = paths.get_builtin_skills_dir()
        if not str(source).startswith("\\\\?\\"):
            source = Path("\\\\?\\" + str(source.resolve()))
        workspace_dir = Path("\\\\?\\" + str(workspace_dir.resolve()))
        monkeypatch.setattr(paths, "get_builtin_skills_dir", lambda: source)

    utils.prepare_workspace(
        overwrite=False,
        preferred_language="en",
        workspace_dir=workspace_dir,
    )

    assert (
        workspace_dir
        / "agent"
        / "workspace"
        / "skills"
        / "workswarm-builtin"
        / "references"
        / "capabilities"
        / "rsi-program-dataset-creator"
        / "SKILL.md"
    ).is_file()


def test_merge_tree_never_touches_metadata_of_preexisting_dirs(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """增量合并不得 chmod/utime 已存在的目标目录（共享卷属主不同会 EPERM）。

    场景回放：PVC 上的 workspace/memory 由另一 uid 的历史部署创建，
    本次启动只应补缺失文件，不得对已存在目录做 copystat。已存在的目标
    根目录同样不得触碰——issue 现网报错里 EPERM 正是落在工作区根目录上。
    """
    src = tmp_path / "src"
    (src / "memory").mkdir(parents=True)
    (src / "memory" / "MEMORY.md").write_text("template-memory", encoding="utf-8")
    (src / "AGENT.md").write_text("template-agent", encoding="utf-8")

    dst = tmp_path / "dst"
    preexisting_dir = dst / "memory"
    preexisting_dir.mkdir(parents=True)
    (preexisting_dir / "user-notes.md").write_text("keep-me", encoding="utf-8")

    real_copystat = shutil.copystat
    copystat_targets: list[Path] = []

    def spying_copystat(src_, dst_):
        target = Path(dst_)
        copystat_targets.append(target)
        if target in (dst, preexisting_dir):
            raise PermissionError(errno.EPERM, "Operation not permitted")
        real_copystat(src_, dst_)

    monkeypatch.setattr(shutil, "copystat", spying_copystat)

    utils._merge_tree_keep_dir_metadata(src, dst)

    assert dst not in copystat_targets
    assert preexisting_dir not in copystat_targets
    assert (preexisting_dir / "user-notes.md").read_text(encoding="utf-8") == "keep-me"
    assert (preexisting_dir / "MEMORY.md").read_text(encoding="utf-8") == "template-memory"
    assert (dst / "AGENT.md").read_text(encoding="utf-8") == "template-agent"


def test_merge_tree_survives_metadata_eperm_on_shared_volume(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """卷对 chmod/utime 一律拒绝（如 NFS root_squash）时内容拷贝仍须完成。"""
    src = tmp_path / "src"
    (src / "memory").mkdir(parents=True)
    (src / "memory" / "MEMORY.md").write_text("m", encoding="utf-8")
    (src / "AGENT.md").write_text("a", encoding="utf-8")

    dst = tmp_path / "dst"

    def denying_copystat(src_, dst_):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(shutil, "copystat", denying_copystat)

    utils._merge_tree_keep_dir_metadata(src, dst)

    assert (dst / "AGENT.md").read_text(encoding="utf-8") == "a"
    assert (dst / "memory" / "MEMORY.md").read_text(encoding="utf-8") == "m"


def test_merge_tree_still_raises_on_real_copy_failures(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """真实内容拷贝失败仍须聚合报错，不得被元数据容错掩盖。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "AGENT.md").write_text("a", encoding="utf-8")

    dst = tmp_path / "dst"
    dst.mkdir()

    real_copyfile = shutil.copyfile

    def failing_copyfile(src_, dst_):
        if Path(dst_).name == "AGENT.md":
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real_copyfile(src_, dst_)

    monkeypatch.setattr(shutil, "copyfile", failing_copyfile)

    with pytest.raises(shutil.Error):
        utils._merge_tree_keep_dir_metadata(src, dst)


def test_merge_tree_aggregates_traversal_failures(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """模板目录不可遍历（EACCES/IO 错误）须聚合报错。

    os.walk 默认吞掉 scandir 失败并静默跳过该目录；若不收集，模板不可读
    时会产出缺文件却报"工作区已就绪"的不完整工作区，问题延迟到运行期
    才以间接现象暴露。
    """
    src = tmp_path / "src"
    (src / "memory").mkdir(parents=True)
    (src / "memory" / "MEMORY.md").write_text("m", encoding="utf-8")

    dst = tmp_path / "dst"

    real_scandir = os.scandir

    def failing_scandir(path):
        if Path(path).name == "memory":
            raise PermissionError(errno.EPERM, "Operation not permitted")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", failing_scandir)

    with pytest.raises(shutil.Error):
        utils._merge_tree_keep_dir_metadata(src, dst)


def test_merge_tree_applies_ignore_patterns(tmp_path: Path) -> None:
    """ignore 语义与 copytree 对齐：命中模式的文件/目录不落盘。"""
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "sub" / "inner.md").write_text("i", encoding="utf-8")
    (src / "AGENT_ZH.md").write_text("zh", encoding="utf-8")
    (src / "AGENT.md").write_text("a", encoding="utf-8")

    dst = tmp_path / "dst"
    utils._merge_tree_keep_dir_metadata(
        src, dst, ignore=shutil.ignore_patterns("*_ZH.md", "sub")
    )

    assert (dst / "AGENT.md").is_file()
    assert not (dst / "AGENT_ZH.md").exists()
    assert not (dst / "sub").exists()


def test_prepare_workspace_rerun_tolerates_foreign_owned_dirs(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """二次启动（共享卷上已有工作区）不得因目录元数据 EPERM 而失败。

    场景回放 issue 现网：PVC 复用、Pod uid 变化后 copytree 对已存在
    目录 copystat 报 Operation not permitted，readinessProbe 失败。
    """
    workspace_dir = tmp_path / ".jiuwenswarm"
    utils.prepare_workspace(
        overwrite=False,
        preferred_language="en",
        workspace_dir=workspace_dir,
    )
    # 用户数据已在位：增量合并不得动它。
    user_notes = workspace_dir / "agent" / "workspace" / "memory" / "user-notes.md"
    user_notes.write_text("keep-me", encoding="utf-8")

    foreign_dirs = {
        path
        for path in workspace_dir.rglob("*")
        if path.is_dir()
    }
    real_copystat = shutil.copystat

    def denying_copystat(src_, dst_, **kwargs):
        if Path(dst_) in foreign_dirs:
            raise PermissionError(errno.EPERM, "Operation not permitted")
        real_copystat(src_, dst_, **kwargs)

    monkeypatch.setattr(shutil, "copystat", denying_copystat)

    # 证明播种路径确实执行：模板增量合并必须被调用到，否则本用例对
    # 已存在目录的 EPERM 模拟全部空转（幂等重跑本就不产生任何 copystat）。
    merge_targets: list[Path] = []
    real_merge = utils._merge_tree_keep_dir_metadata

    def spying_merge(src_dir, dst_dir, ignore=None):
        merge_targets.append(Path(dst_dir))
        return real_merge(src_dir, dst_dir, ignore=ignore)

    monkeypatch.setattr(utils, "_merge_tree_keep_dir_metadata", spying_merge)

    # 回放现网条件：infra 为 emptyDir，新 Pod 上 config/config.yaml 不存在，
    # 二次调用仍完整走首装播种路径。
    (workspace_dir / "config" / "config.yaml").unlink()

    # 修复前：copytree 对已存在目录 copystat → EPERM → 启动失败。
    utils.prepare_workspace(
        overwrite=False,
        preferred_language="en",
        workspace_dir=workspace_dir,
    )

    assert (workspace_dir / "agent" / "workspace") in merge_targets
    assert user_notes.read_text(encoding="utf-8") == "keep-me"
    assert (
        workspace_dir / "agent" / "workspace" / "AGENT.md"
    ).is_file()


def test_prepare_workspace_restores_external_cli_agents_from_sidecar(tmp_path, monkeypatch):
    """数据目录被整体删除（无旧 config 可保留）时，从状态旁路恢复三方 agent 配置。"""
    import json as json_lib
    import yaml

    valid_cli = tmp_path / "tools" / "claude.exe"
    valid_cli.parent.mkdir(parents=True)
    valid_cli.write_text("stub", encoding="utf-8")

    sidecar = tmp_path / "outside" / "external_cli_state.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(
        json_lib.dumps({
            "agents": [{"cli_agent": "claude", "cli_path": str(valid_cli)}],
            "histories": {"claude": ["D:/tools/claude-old.exe"]},
            "transport": {"type": "hybrid", "params": {"external_publish_url": "http://hub"}},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar)

    workspace_dir = tmp_path / ".jiuwenswarm"

    utils.prepare_workspace(
        overwrite=False,
        preferred_language="en",
        workspace_dir=workspace_dir,
    )

    restored = yaml.safe_load((workspace_dir / "config" / "config.yaml").read_text(encoding="utf-8"))
    team = restored["modes"]["team"]["jiuwen_team"]
    assert team["external_cli_agents"] == [
        {"cli_agent": "claude", "cli_path": str(valid_cli)}
    ]
    assert team["external_cli_path_histories"]["claude"] == ["D:/tools/claude-old.exe"]
    assert team["external_transport"] == {
        "type": "hybrid",
        "params": {"external_publish_url": "http://hub"},
    }


def test_prepare_workspace_keeps_deliberately_empty_external_cli(tmp_path, monkeypatch):
    """旧 config 存在但用户已全部禁用（空列表）时，不得从旁路把禁用状态翻回启用。"""
    import json as json_lib
    import yaml

    sidecar = tmp_path / "outside" / "external_cli_state.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(
        json_lib.dumps({
            "agents": [{"cli_agent": "claude", "cli_path": "D:/tools/claude.exe"}],
            "histories": {},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar)

    workspace_dir = tmp_path / ".jiuwenswarm"
    config_dir = workspace_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text(
        "\n".join([
            "modes:",
            "  team:",
            "    jiuwen_team:",
            "      external_cli_agents: []",
        ]),
        encoding="utf-8",
    )

    utils.prepare_workspace(
        overwrite=False,
        preferred_language="en",
        workspace_dir=workspace_dir,
    )

    restored = yaml.safe_load((config_dir / "config.yaml").read_text(encoding="utf-8"))
    team = restored["modes"]["team"]["jiuwen_team"]
    assert not team.get("external_cli_agents")


def test_refresh_external_cli_state_sidecar_mirrors_config(tmp_path, monkeypatch):
    """旁路文件镜像 config.yaml 里的三方 agent 配置与路径历史。"""
    import yaml

    sidecar = tmp_path / "outside" / "external_cli_state.json"
    monkeypatch.setattr(utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar)

    workspace_dir = tmp_path / ".jiuwenswarm"
    utils.prepare_workspace(overwrite=True, preferred_language="en", workspace_dir=workspace_dir)
    config_path = workspace_dir / "config" / "config.yaml"

    # 保存管线落盘启用 agent 后刷新旁路（等价于 config.py 更新函数的挂接点）
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["modes"]["team"]["jiuwen_team"]["external_cli_agents"] = [
        {"cli_agent": "claude", "cli_path": "D:/tools/claude.exe"}
    ]
    config_path.write_text(yaml.dump(data), encoding="utf-8")
    utils.refresh_external_cli_state_sidecar(config_path, workspace_dir)

    mirrored = yaml.safe_load(sidecar.read_text(encoding="utf-8"))
    assert mirrored["agents"] == [{"cli_agent": "claude", "cli_path": "D:/tools/claude.exe"}]


def test_prepare_workspace_force_reset_restores_sidecar_agents(tmp_path, monkeypatch):
    """init -f 强制重置同样从旁路恢复三方 agent 状态且保留旁路文件
    （2026-11-19 语义调整：init 一律保留已安装/已开启状态，不再清旁路）。
    指向已删除安装的条目（路径根可达且文件不存在）被剔除（AI 检视 !10636）。"""
    import json as json_lib
    import yaml

    valid_cli = tmp_path / "tools" / "claude.exe"
    valid_cli.parent.mkdir(parents=True)
    valid_cli.write_text("stub", encoding="utf-8")
    missing_cli = tmp_path / "tools" / "missing.exe"

    sidecar = tmp_path / "outside" / "external_cli_state.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(
        json_lib.dumps({
            "agents": [
                {"cli_agent": "claude", "cli_path": str(valid_cli)},
                {"cli_agent": "codex", "cli_path": str(missing_cli)},
            ],
            "histories": {"claude": ["D:/tools/claude-old.exe"]},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar)

    workspace_dir = tmp_path / ".jiuwenswarm"
    config_dir = workspace_dir / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text(
        "\n".join([
            "modes:",
            "  team:",
            "    jiuwen_team:",
            "      external_cli_agents:",
            "        - cli_agent: claude",
            "          cli_path: D:/tools/claude-old.exe",
        ]),
        encoding="utf-8",
    )

    utils.prepare_workspace(
        overwrite=True,
        preferred_language="en",
        workspace_dir=workspace_dir,
    )

    assert sidecar.exists()
    restored = yaml.safe_load((config_dir / "config.yaml").read_text(encoding="utf-8"))
    team = restored["modes"]["team"]["jiuwen_team"]
    assert team["external_cli_agents"] == [
        {"cli_agent": "claude", "cli_path": str(valid_cli)}
    ]
    assert team["external_cli_path_histories"]["claude"] == ["D:/tools/claude-old.exe"]


@pytest.mark.skipif(os.name != "nt", reason="盘符/共享不可达语义仅 Windows（AI 检视 !10636）")
def test_prepare_workspace_force_reset_keeps_offline_drive_entries(tmp_path, monkeypatch):
    """盘符/共享暂不可达（路径根不可达）的条目视为暂时不可用，保留不剔除。
    盘符语义仅 Windows，非 Windows 平台跳过（AI 检视 !10636）。"""
    import json as json_lib
    import os
    import yaml

    offline_cli = "Q:/tools/claude.exe"

    sidecar = tmp_path / "outside" / "external_cli_state.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(
        json_lib.dumps({
            "agents": [{"cli_agent": "claude", "cli_path": offline_cli}],
            "histories": {},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar)

    workspace_dir = tmp_path / ".jiuwenswarm"

    utils.prepare_workspace(
        overwrite=True,
        preferred_language="en",
        workspace_dir=workspace_dir,
    )

    restored = yaml.safe_load((workspace_dir / "config" / "config.yaml").read_text(encoding="utf-8"))
    team = restored["modes"]["team"]["jiuwen_team"]
    assert team["external_cli_agents"] == [
        {"cli_agent": "claude", "cli_path": offline_cli}
    ]


def test_sidecar_refreshes_through_the_config_write_exit(tmp_path, monkeypatch):
    """agents/histories 更新走 config.py 的真实写出口（dump_yaml_round_trip
    的挂接点）后，旁路必须同步——防住"写路径未刷新旁路"的回归（!10406 检视）。"""
    import yaml
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.common.config import update_external_cli_path_histories_in_config

    sidecar = tmp_path / "outside" / "external_cli_state.json"
    monkeypatch.setattr(utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar)

    workspace_dir = tmp_path / ".jiuwenswarm"
    utils.prepare_workspace(overwrite=True, preferred_language="en", workspace_dir=workspace_dir)
    config_path = workspace_dir / "config" / "config.yaml"
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: workspace_dir)

    update_external_cli_agents_in_config = config_module.update_external_cli_agents_in_config
    update_external_cli_agents_in_config([{"cli_agent": "claude", "cli_path": "D:/tools/claude.exe"}])
    mirrored = yaml.safe_load(sidecar.read_text(encoding="utf-8"))
    assert mirrored["agents"] == [{"cli_agent": "claude", "cli_path": "D:/tools/claude.exe"}]

    update_external_cli_path_histories_in_config({"claude": ["D:/tools/claude-old.exe"]})
    mirrored = yaml.safe_load(sidecar.read_text(encoding="utf-8"))
    assert mirrored["histories"]["claude"] == ["D:/tools/claude-old.exe"]


def test_refresh_external_cli_state_sidecar_keeps_sidecar_on_read_failure(tmp_path, monkeypatch):
    """config.yaml 读取失败时跳过旁路刷新：瞬时读失败不得把恢复备份覆盖成空态。"""
    config_dir = tmp_path / ".jiuwenswarm" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").mkdir()

    existing = {"agents": [{"cli_agent": "claude", "cli_path": "D:/tools/claude.exe"}], "histories": {}}
    sidecar = tmp_path / "outside" / "external_cli_state.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(json.dumps(existing), encoding="utf-8")
    monkeypatch.setattr(utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar)

    utils.refresh_external_cli_state_sidecar(config_dir / "config.yaml", tmp_path / ".jiuwenswarm")

    assert json.loads(sidecar.read_text(encoding="utf-8")) == existing


def test_ensure_default_builtin_skills_installs_program_evolution_design(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """The catalog is installed on startup and user edits survive restart."""
    skill_name = "workswarm-builtin"
    builtin_dir = tmp_path / "builtin-skills"
    user_skills_dir = tmp_path / "user-skills"
    source_skill = builtin_dir / skill_name
    source_skill.mkdir(parents=True)
    (source_skill / "SKILL.md").write_text(
        f"---\nname: {skill_name}\ndescription: test\n---\n",
        encoding="utf-8",
    )
    (source_skill / "legacy_hashes.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(paths, "get_builtin_skills_dir", lambda: builtin_dir)
    monkeypatch.setattr(paths, "get_agent_skills_dir", lambda: user_skills_dir)

    utils.ensure_default_builtin_skills()

    installed_skill = user_skills_dir / skill_name
    assert (installed_skill / "SKILL.md").read_text(encoding="utf-8") == (
        source_skill / "SKILL.md"
    ).read_text(encoding="utf-8")
    state = json.loads(
        (user_skills_dir / "skills_state.json").read_text(encoding="utf-8")
    )
    assert any(
        item.get("name") == skill_name
        and item.get("source") == "builtin"
        for item in state["installed_plugins"]
    )

    installed_skill.joinpath("SKILL.md").write_text("user edit\n", encoding="utf-8")
    utils.ensure_default_builtin_skills()
    assert installed_skill.joinpath("SKILL.md").read_text(encoding="utf-8") == "user edit\n"


class TestConstants:
    """Test module constants."""

    @staticmethod
    def test_get_user_home_defined():
        """Test get_user_home is defined and returns a Path."""
        assert hasattr(paths, "get_user_home")
        assert isinstance(paths.get_user_home(), Path)

    @staticmethod
    def test_get_user_workspace_dir_defined(monkeypatch):
        """Test get_user_workspace_dir is defined."""
        monkeypatch.delenv("JIUWENSWARM_DATA_DIR", raising=False)
        monkeypatch.setattr(paths, "_workspace_base_dir", None)
        monkeypatch.setattr(paths, "_user_home", None)
        assert hasattr(paths, "get_user_workspace_dir")
        assert isinstance(paths.get_user_workspace_dir(), Path)
        assert ".jiuwenswarm" in str(paths.get_user_workspace_dir())


class TestMultiInstanceEnvVars:
    """Test environment variable support for multi-instance isolation (Phase 1)."""

    @staticmethod
    def test_workspace_env_var():
        """Test JIUWENSWARM_DATA_DIR environment variable overrides default workspace."""
        # Reset cache before test - must reset _workspace_base_dir for workspace tests
        setattr(paths, '_workspace_base_dir', None)
        setattr(paths, '_user_home', None)
        original_env = os.environ.pop("JIUWENSWARM_DATA_DIR", None)
        original_home_env = os.environ.pop("JIUWENSWARM_HOME", None)

        try:
            # Test default behavior
            default_workspace = paths.get_user_workspace_dir()
            assert ".jiuwenswarm" in str(default_workspace)

            # Reset cache and set env var
            setattr(paths, '_workspace_base_dir', None)
            setattr(paths, '_user_home', None)
            os.environ["JIUWENSWARM_DATA_DIR"] = "/custom/workspace/path"
            custom_workspace = paths.get_user_workspace_dir()
            # Use Path comparison for cross-platform compatibility
            assert custom_workspace == Path("/custom/workspace/path")
        finally:
            # Cleanup
            setattr(paths, '_workspace_base_dir', None)
            setattr(paths, '_user_home', None)
            os.environ.pop("JIUWENSWARM_DATA_DIR", None)
            if original_env:
                os.environ["JIUWENSWARM_DATA_DIR"] = original_env
            if original_home_env:
                os.environ["JIUWENSWARM_HOME"] = original_home_env

    @staticmethod
    def test_jiuwenswarm_home_env_var():
        """Test JIUWENSWARM_HOME environment variable overrides default home."""
        # Reset cache before test
        setattr(paths, '_user_home', None)
        original_home_env = os.environ.pop("JIUWENSWARM_HOME", None)
        original_workspace_env = os.environ.pop("JIUWENSWARM_DATA_DIR", None)

        try:
            # Set JIUWENSWARM_HOME
            os.environ["JIUWENSWARM_HOME"] = "/custom/home"
            custom_home = paths.get_user_home()
            assert custom_home == Path("/custom/home")

            # Workspace should derive from custom home
            setattr(paths, '_user_home', None)
            os.environ.pop("JIUWENSWARM_HOME", None)  # Clear for fresh test
            workspace = paths.get_user_workspace_dir()
            # Without env vars, should use Path.home()
            assert isinstance(workspace, Path)
        finally:
            # Cleanup
            setattr(paths, '_user_home', None)
            os.environ.pop("JIUWENSWARM_HOME", None)
            os.environ.pop("JIUWENSWARM_DATA_DIR", None)
            if original_home_env:
                os.environ["JIUWENSWARM_HOME"] = original_home_env
            if original_workspace_env:
                os.environ["JIUWENSWARM_DATA_DIR"] = original_workspace_env

    @staticmethod
    def test_workspace_priority_over_home():
        """Test JIUWENSWARM_DATA_DIR takes priority over JIUWENSWARM_HOME for workspace."""
        # Reset both caches - _workspace_base_dir is used by get_user_workspace_dir
        setattr(paths, '_workspace_base_dir', None)
        setattr(paths, '_user_home', None)
        original_home_env = os.environ.pop("JIUWENSWARM_HOME", None)
        original_workspace_env = os.environ.pop("JIUWENSWARM_DATA_DIR", None)

        try:
            # Set both env vars
            os.environ["JIUWENSWARM_HOME"] = "/home/a"
            os.environ["JIUWENSWARM_DATA_DIR"] = "/workspace/b"

            # Workspace should use JIUWENSWARM_DATA_DIR directly, not derive from HOME
            workspace = paths.get_user_workspace_dir()
            assert workspace == Path("/workspace/b")
        finally:
            setattr(paths, '_workspace_base_dir', None)
            setattr(paths, '_user_home', None)
            os.environ.pop("JIUWENSWARM_HOME", None)
            os.environ.pop("JIUWENSWARM_DATA_DIR", None)
            if original_home_env:
                os.environ["JIUWENSWARM_HOME"] = original_home_env
            if original_workspace_env:
                os.environ["JIUWENSWARM_DATA_DIR"] = original_workspace_env


class TestFreeSearchRuntimeDefaults:
    """Test apply_free_search_runtime_defaults (free-search opt-in survives process start).

    Every entrypoint calls this immediately after loading `.env`. Its predecessor
    assigned both flags unconditionally, so a value read from `.env` — including one
    the config UI had just persisted — was discarded one line later, and enabling free
    search was silently lost on the next restart.
    """

    DDG_FLAG = "FREE_SEARCH_DDG_ENABLED"
    BING_FLAG = "FREE_SEARCH_BING_ENABLED"

    @staticmethod
    def _unset(monkeypatch, *names):
        """Unset flags so monkeypatch still restores them after the test.

        `delenv` alone records nothing when the variable is already absent, so the
        `setdefault` under test would leak its value into later tests.
        """
        for name in names:
            monkeypatch.setenv(name, "")
            monkeypatch.delenv(name)

    def test_explicit_opt_in_survives(self, monkeypatch):
        """An explicit opt-in from .env, the config UI, or the shell is preserved."""
        monkeypatch.setenv(self.DDG_FLAG, "true")
        monkeypatch.setenv(self.BING_FLAG, "true")

        utils.apply_free_search_runtime_defaults()

        assert os.environ[self.DDG_FLAG] == "true", "explicit DDG opt-in was discarded"
        assert os.environ[self.BING_FLAG] == "true", "explicit Bing opt-in was discarded"

    def test_explicit_opt_out_is_left_alone(self, monkeypatch):
        """An explicit "false" stays disabled — the default never re-enables anything."""
        monkeypatch.setenv(self.DDG_FLAG, "false")
        monkeypatch.setenv(self.BING_FLAG, "false")

        utils.apply_free_search_runtime_defaults()

        assert os.environ[self.DDG_FLAG] == "false"
        assert os.environ[self.BING_FLAG] == "false"

    def test_unset_flags_get_the_disabled_default(self, monkeypatch):
        """A fresh install that configures nothing still starts with both engines off."""
        self._unset(monkeypatch, self.DDG_FLAG, self.BING_FLAG)

        utils.apply_free_search_runtime_defaults()

        assert os.environ[self.DDG_FLAG] == "false"
        assert os.environ[self.BING_FLAG] == "false"

    def test_empty_value_is_kept_and_still_reads_as_disabled(self, monkeypatch):
        """An empty value counts as set, and both consumers still treat it as off."""
        from jiuwenswarm.agents.harness.common.tools.mcp_toolkits import _is_free_search_enabled
        from jiuwenswarm.agents.harness.common.tools.search_tools import _env_flag

        monkeypatch.setenv(self.DDG_FLAG, "")
        monkeypatch.setenv(self.BING_FLAG, "")

        utils.apply_free_search_runtime_defaults()

        assert (
            os.environ[self.DDG_FLAG] == ""
        ), "an empty value is set, so it is not a default to fill"
        assert os.environ[self.BING_FLAG] == ""
        # Blank reads as disabled on both sides, so keeping it changes no behaviour.
        assert _env_flag(self.DDG_FLAG, default=False) is False
        assert _env_flag(self.BING_FLAG, default=False) is False
        assert _is_free_search_enabled() is False

    def test_flags_are_handled_independently(self, monkeypatch):
        """Opting one engine in leaves the other at the disabled default."""
        self._unset(monkeypatch, self.BING_FLAG)
        monkeypatch.setenv(self.DDG_FLAG, "true")

        utils.apply_free_search_runtime_defaults()

        assert os.environ[self.DDG_FLAG] == "true", "DDG opt-in was discarded"
        assert os.environ[self.BING_FLAG] == "false", "unset Bing flag should take the default"

        self._unset(monkeypatch, self.DDG_FLAG)
        monkeypatch.setenv(self.BING_FLAG, "true")

        utils.apply_free_search_runtime_defaults()

        assert os.environ[self.BING_FLAG] == "true", "Bing opt-in was discarded"
        assert os.environ[self.DDG_FLAG] == "false", "unset DDG flag should take the default"


class TestHardcodedPathsPhase2:
    """Test that hardcoded paths are fixed to use getter functions (Phase 2).

    All assertions use absolute path strings for easy observation.
    """

    @staticmethod
    def test_cron_tools_path_equivalence():
        """Test cron_tools.py path matches expected structure (cross-platform)."""
        from jiuwenswarm.common.paths import (
            get_agent_home_dir,
            get_user_workspace_dir,
        )

        # Original hardcoded: get_user_workspace_dir() / "agent" / "home" / "cron_jobs.json"
        # New: get_agent_home_dir() / "cron_jobs.json"
        # get_agent_home_dir() = get_user_workspace_dir() / "agent" / "home"

        workspace = get_user_workspace_dir()
        expected_path = workspace / "profile" / "agent" / "home" / "cron_jobs.json"
        actual_path = get_agent_home_dir() / "cron_jobs.json"

        assert str(actual_path.resolve()) == str(expected_path.resolve()), \
            f"Expected: {expected_path.resolve()}, Got: {actual_path.resolve()}"

    @staticmethod
    def test_task_tools_path_structure():
        """Test task_tools.py path uses workspace (migrated from legacy jiuwenswarm_workspace)."""
        # Reset caches to ensure clean state after previous tests
        setattr(paths, '_user_home', None)
        setattr(paths, '_initialized', False)
        setattr(paths, '_config_dir', None)
        setattr(paths, '_workspace_dir', None)
        setattr(paths, '_root_dir', None)

        from jiuwenswarm.agents.harness.common.tools.task_tools import _get_task_data_path
        from jiuwenswarm.common.paths import get_user_workspace_dir

        workspace = get_user_workspace_dir()
        expected_path = workspace / "profile" / "agent" / "workspace" / "task-data.json"
        actual_path = Path(_get_task_data_path())

        assert str(actual_path.resolve()) == str(expected_path.resolve()), \
            f"Expected: {expected_path.resolve()}, Got: {actual_path.resolve()}"

    @staticmethod
    def test_im_inbound_path_structure():
        """Test im_inbound.py uses DeepAgent standard USER.md path."""
        # Reset caches to ensure clean state after previous tests
        setattr(paths, '_user_home', None)
        setattr(paths, '_initialized', False)
        setattr(paths, '_config_dir', None)
        setattr(paths, '_workspace_dir', None)
        setattr(paths, '_root_dir', None)

        from jiuwenswarm.common.paths import (
            get_deepagent_user_md_path,
            get_user_workspace_dir,
        )

        workspace = get_user_workspace_dir()
        expected_path = workspace / "profile" / "agent" / "workspace" / "USER.md"
        actual_path = get_deepagent_user_md_path()

        assert str(actual_path.resolve()) == str(expected_path.resolve()), \
            f"Expected: {expected_path.resolve()}, Got: {actual_path.resolve()}"


class TestAdditionalHardcodedPaths:
    """Test additional hardcoded paths fixed in config.py and rail_manager.py.

    All assertions use absolute path strings for easy observation.
    """

    @staticmethod
    def test_rail_manager_path_structure(monkeypatch):
        """Test rail_manager.py uses get_agent_workspace_dir() for extensions path."""
        from jiuwenswarm.agents.harness.common.plugins.rail_manager import RailManager
        from jiuwenswarm.common.paths import get_user_workspace_dir

        # RailManager is a singleton; drop any instance built under another test's workspace.
        monkeypatch.setattr(RailManager, "_instance", None)

        workspace = get_user_workspace_dir()
        expected_path = workspace / "profile" / "agent" / "workspace" / "extensions"
        rail_manager = RailManager()

        extensions_dir = getattr(rail_manager, '_extensions_dir')
        assert str(extensions_dir.resolve()) == str(expected_path.resolve()), \
            f"Expected: {expected_path.resolve()}, Got: {extensions_dir.resolve()}"

    @staticmethod
    def test_config_module_dir_structure(tmp_path):
        """Test config.py _CONFIG_MODULE_DIR honors explicit config dir."""
        config_dir = tmp_path / "config"
        config_dir.mkdir()

        import jiuwenswarm.common.config as config_module

        with patch.dict(os.environ, {"JIUWENSWARM_CONFIG_DIR": str(config_dir)}):
            config_module = importlib.reload(config_module)
            module_config_dir = config_module.__dict__["_CONFIG_MODULE_DIR"]
            assert str(module_config_dir.resolve()) == str(config_dir.resolve()), \
                f"Expected: {config_dir.resolve()}, Got: {module_config_dir.resolve()}"

        importlib.reload(config_module)

    @staticmethod
    def test_interactions_dir_structure():
        """Test get_interactions_dir() returns correct path structure."""
        # Reset caches to ensure clean state
        setattr(paths, '_user_home', None)
        setattr(paths, '_workspace_base_dir', None)

        from jiuwenswarm.common.paths import get_user_workspace_dir
        from jiuwenswarm.common.utils import get_interactions_dir

        workspace = get_user_workspace_dir()
        expected_path = workspace / "profile" / "agent" / "workspace" / "interactions"
        actual_path = get_interactions_dir()

        assert str(actual_path.resolve()) == str(expected_path.resolve()), \
            f"Expected: {expected_path.resolve()}, Got: {actual_path.resolve()}"


class TestCleanupStaleOpenjiuwenDescs:
    @staticmethod
    def _fake_package(tmp_path):
        import types

        package_dir = tmp_path / "openjiuwen"
        package_dir.mkdir()
        fake = types.ModuleType("openjiuwen")
        fake.__file__ = str(package_dir / "__init__.py")
        return fake, package_dir / "agent_teams" / "tools" / "locales" / "descs"

    @staticmethod
    def test_removes_only_flat_files_with_nested_replacements(tmp_path):
        fake, descs = TestCleanupStaleOpenjiuwenDescs._fake_package(tmp_path)

        for lang in ("cn", "en"):
            domain_dir = descs / lang / "async_task"
            domain_dir.mkdir(parents=True)
            (domain_dir / "async_task_cancel.md").write_text("new", encoding="utf-8")
            (descs / lang / "async_task_cancel.md").write_text("old", encoding="utf-8")
            (descs / lang / "flat_only.md").write_text("canonical", encoding="utf-8")

            fragments = descs / lang / "fragments"
            fragments.mkdir()
            (fragments / "fragment_name.md").write_text("fragment", encoding="utf-8")
            (descs / lang / "fragment_name.md").write_text("canonical", encoding="utf-8")

        with patch.dict(sys.modules, {"openjiuwen": fake}):
            utils.cleanup_stale_openjiuwen_descs()

        for lang in ("cn", "en"):
            assert not (descs / lang / "async_task_cancel.md").exists()
            assert (descs / lang / "async_task" / "async_task_cancel.md").exists()
            assert (descs / lang / "flat_only.md").exists()
            assert (descs / lang / "fragment_name.md").exists()

    @staticmethod
    def test_raises_actionable_error_when_stale_file_is_not_writable(tmp_path):
        fake, descs = TestCleanupStaleOpenjiuwenDescs._fake_package(tmp_path)
        domain_dir = descs / "cn" / "async_task"
        domain_dir.mkdir(parents=True)
        (domain_dir / "async_task_cancel.md").write_text("new", encoding="utf-8")
        flat = descs / "cn" / "async_task_cancel.md"
        flat.write_text("old", encoding="utf-8")

        with (
            patch.dict(sys.modules, {"openjiuwen": fake}),
            patch.object(Path, "unlink", side_effect=PermissionError("read-only")),
            pytest.raises(RuntimeError, match="reinstall OpenJiuwen"),
        ):
            utils.cleanup_stale_openjiuwen_descs()

        assert flat.exists()

    @staticmethod
    def test_tolerates_concurrent_removal(tmp_path):
        fake, descs = TestCleanupStaleOpenjiuwenDescs._fake_package(tmp_path)
        domain_dir = descs / "cn" / "async_task"
        domain_dir.mkdir(parents=True)
        (domain_dir / "async_task_cancel.md").write_text("new", encoding="utf-8")
        (descs / "cn" / "async_task_cancel.md").write_text("old", encoding="utf-8")

        with (
            patch.dict(sys.modules, {"openjiuwen": fake}),
            patch.object(Path, "unlink", side_effect=FileNotFoundError),
        ):
            utils.cleanup_stale_openjiuwen_descs()

    @staticmethod
    def test_skips_cleanup_for_frozen_windows_bundle(tmp_path, monkeypatch):
        fake, descs = TestCleanupStaleOpenjiuwenDescs._fake_package(tmp_path)
        domain_dir = descs / "cn" / "async_task"
        domain_dir.mkdir(parents=True)
        (domain_dir / "async_task_cancel.md").write_text("new", encoding="utf-8")
        flat = descs / "cn" / "async_task_cancel.md"
        flat.write_text("old", encoding="utf-8")

        monkeypatch.setattr(utils.sys, "platform", "win32")
        monkeypatch.setattr(utils.sys, "frozen", True, raising=False)
        with (
            patch.dict(sys.modules, {"openjiuwen": fake}),
            patch.object(Path, "unlink", side_effect=PermissionError("read-only")),
        ):
            utils.cleanup_stale_openjiuwen_descs()

        assert flat.exists()

    @staticmethod
    def test_noop_when_openjiuwen_missing():
        with patch.dict(sys.modules, {"openjiuwen": None}):
            utils.cleanup_stale_openjiuwen_descs()

    @staticmethod
    @pytest.mark.parametrize(
        "relative_path",
        (
            "jiuwenswarm/app.py",
            "agent_gateway/app_gateway.py",
        ),
    )
    def test_startup_entrypoints_clean_before_openjiuwen_import(relative_path, monkeypatch):
        root = Path(__file__).resolve().parents[2]
        if relative_path.startswith("agent_gateway/"):
            import agent_gateway

            source_path = (
                Path(agent_gateway.__file__).resolve().parent / "app_gateway.py"
            )
        else:
            source_path = root / relative_path
        source = source_path.read_text(encoding="utf-8")
        if relative_path.startswith("agent_gateway/"):
            from agent_gateway.common import paths
            from agent_gateway.startup import bootstrap

            stages = []
            monkeypatch.setenv("JIUWENSWARM_RUNTIME_WORKSPACE_READY", "0")
            monkeypatch.setattr(paths, "cleanup_stale_openjiuwen_descs", lambda: stages.append("cleanup"))
            monkeypatch.setattr(paths, "prepare_runtime_workspace",
                                lambda *, cleanup_stale_descs: stages.append(("prepare", cleanup_stale_descs)))
            bootstrap.prepare_group_workspace(stages.append)
            assert stages == ["cleanup", ("prepare", False), "runtime_workspace_ready"]
            cleanup_call = source.index("prepare_group_workspace(_mark_startup_import_phase)")
            # 单进程装配重构后 BaseWebChannel 等重导入移入 assembly；app_gateway
            # 以显式 phase 标记 SDK/channel-base 导入边界，清理必须在其之前
            assert cleanup_call < source.index(
                '_mark_startup_import_phase("openjiuwen_and_channel_base_imported")'
            )
        else:
            cleanup_call = source.index("cleanup_stale_openjiuwen_descs()")

        # 只约束 openjiuwen SDK 本体：清理针对的是 SDK 会读取的过期描述文件。
        # ``openjiuwen_protocol`` 是独立的纯协议包，不读取 workspace 描述文件，
        # 按导入分组规则可以排在清理调用之前。
        sdk_import_markers = (
            "from openjiuwen.",
            "from openjiuwen import",
            "import openjiuwen.",
            "import openjiuwen\n",
        )
        openjiuwen_imports = [
            source.find(marker)
            for marker in sdk_import_markers
            if source.find(marker) >= 0
        ]
        if openjiuwen_imports:
            assert cleanup_call < min(openjiuwen_imports)

    @staticmethod
    @pytest.mark.parametrize("workspace_ready", [False, True])
    def test_agentserver_runtime_backend_cleans_before_openjiuwen_import(monkeypatch, workspace_ready):
        """Cleanup precedes SDK readers; a prepared workspace avoids duplicate repair."""
        from jiuwenswarm.server.worker import runtime_backend

        stages = []
        monkeypatch.setenv("JIUWENSWARM_RUNTIME_WORKSPACE_READY", "1" if workspace_ready else "0")
        monkeypatch.setattr(utils, "cleanup_stale_openjiuwen_descs", lambda: stages.append("cleanup"))

        def prepare(stage):
            assert ("cleanup" in stages) is not workspace_ready
            stages.append(stage)

        def configure_logging():
            assert {"config", "sdk"}.issubset(stages)
            stages.append("logging")

        def apply_patches():
            assert stages[-1] == "logging"
            stages.append("patches")

        monkeypatch.setattr(runtime_backend, "_prepare_worker_configuration", lambda: prepare("config"))
        monkeypatch.setattr(runtime_backend, "_preload_sdk_execution_modules", lambda: prepare("sdk"))
        monkeypatch.setattr(runtime_backend, "_configure_openjiuwen_logging", configure_logging)
        monkeypatch.setattr(runtime_backend, "_apply_runtime_entry_patches", apply_patches)

        runtime_backend.preload_runtime_backend()

        assert stages.count("cleanup") == (0 if workspace_ready else 1)
        assert stages[-2:] == ["logging", "patches"]

    @staticmethod
    def test_openjiuwen_logs_follow_the_isolated_data_dir(monkeypatch):
        """Packaged workers keep OpenJiuwen logs inside the isolated data root."""
        from jiuwenswarm.common import paths
        from jiuwenswarm.common.paths import get_worker_logs_dir

        monkeypatch.delenv("JIUWENSWARM_HOME", raising=False)
        monkeypatch.delenv("HOME", raising=False)
        monkeypatch.setenv("JIUWENSWARM_DATA_DIR", "D:/ptc-instance/data")
        monkeypatch.setattr(paths, "_workspace_base_dir", None)

        assert get_worker_logs_dir() == Path("D:/ptc-instance/data") / "logs" / "worker"


def test_gateway_logger_propagates_into_jiuwenswarm_handlers(tmp_path, monkeypatch):
    """M0-c 回归守护：顶层 gateway 包的日志必须仍能到达 jiuuwenswarm 的 handler。

    gateway 升为顶层包后 ``logging.getLogger("gateway.x")`` 不再是
    ``jiuwenswarm`` 的子 logger——setup_logger 显式 reparent，此测试
    断言 gateway 日志仍被 jiuwenswarm 树的 handler 捕获（否则
    gateway.log / 控制台全部丢日志）。
    """
    import logging

    from jiuwenswarm.common.utils import setup_logger

    root = setup_logger("INFO")
    captured: list[str] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record.name)

    capture = _Capture()
    logging.getLogger("jiuwenswarm").addHandler(capture)
    try:
        logging.getLogger("agent_gateway.app_gateway").warning("gateway log routed?")
        logging.getLogger("agent_gateway.channel_manager.web.app_web_handlers").warning("nested routed?")
    finally:
        logging.getLogger("jiuwenswarm").removeHandler(capture)
        capture.close()

    assert "agent_gateway.app_gateway" in captured
    assert "agent_gateway.channel_manager.web.app_web_handlers" in captured
    del root


def test_copy_gateway_owned_config_carries_over_disabled_modes(tmp_path):
    """Gateway-owned keys round-trip to the rebuilt gateway config, including
    the builtin-mode intent written by config.set when an agent was disabled
    (#6753): dropping it makes the next re-enable fall back to the local CLI."""
    from jiuwenswarm.common.utils import _copy_gateway_owned_config

    legacy = {
        "modes": {"team": {"jiuwen_team": {
            "external_cli_agents": [{"cli_agent": "codex", "cli_path": "/local/codex"}],
            "external_cli_path_histories": {"codex": ["/local/codex"]},
            "external_cli_disabled_modes": {"codex": True},
        }}},
    }
    generated = {"modes": {"team": {"jiuwen_team": {"team_name": "jiuwen_team"}}}}

    _copy_gateway_owned_config(generated, legacy)

    team = generated["modes"]["team"]["jiuwen_team"]
    assert team["external_cli_path_histories"]["codex"] == ["/local/codex"]
    assert team["external_cli_disabled_modes"] == {"codex": True}


def test_restore_previous_external_cli_state_carries_over_disabled_modes(tmp_path, monkeypatch):
    """覆盖式重部署的旁路恢复链必须把 disabled_modes 与 agents/path_histories
    一并回写：内置模式的禁用者本就不在 agents 列表里，恢复链丢失该节点会让
    重开回退本地 CLI（#6753 检视）。key 按允许清单过滤，不被支持的条目剔除。"""
    import yaml

    config_path = tmp_path / "config" / "config.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("modes:\n  team: {}\n", encoding="utf-8")
    state = {
        "agents": [{"cli_agent": "codex", "cli_path": "/local/codex"}],
        "histories": {"codex": ["/local/codex"]},
        "transport": None,
        "disabled_modes": {"codex": True, "legacy_agent": True},
    }

    utils._restore_previous_external_cli_state(config_path, state)

    saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    team = saved["modes"]["team"]["jiuwen_team"]
    assert team["external_cli_agents"] == [{"cli_agent": "codex", "cli_path": "/local/codex"}]
    assert team["external_cli_disabled_modes"] == {"codex": True}


def test_restore_previous_external_cli_state_keeps_disabled_modes_without_agents(tmp_path):
    """全部条目被过滤（agents 为空）时，disabled_modes 仍要回写：全禁状态下
    它是唯一的内置意图载体，直接短路返回会静默丢配（#6753 检视）。"""
    import yaml

    config_path = tmp_path / "config" / "config.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("modes:\n  team: {}\n", encoding="utf-8")
    state = {
        "agents": [{"cli_agent": "legacy_agent", "cli_path": "/gone"}],
        "disabled_modes": {"codex": True},
    }

    utils._restore_previous_external_cli_state(config_path, state)

    saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    team = saved["modes"]["team"]["jiuwen_team"]
    assert "external_cli_agents" not in team
    assert team["external_cli_disabled_modes"] == {"codex": True}


def test_read_previous_external_cli_state_keeps_disabled_modes_without_agents(tmp_path):
    """agents 为空不代表空态：全禁时 disabled_modes 仍要进旁路镜像，
    否则覆盖前唯一的恢复备份会被空态覆盖（#6753 检视）。"""
    import yaml

    config_path = tmp_path / "config" / "config.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        yaml.safe_dump({
            "modes": {"team": {"jiuwen_team": {
                "external_cli_disabled_modes": {"codex": True},
            }}},
        }),
        encoding="utf-8",
    )

    state = utils._read_previous_external_cli_state(config_path)

    assert state["agents"] == []
    assert state["disabled_modes"] == {"codex": True}


def test_sidecar_read_filter_restore_chain_carries_disabled_modes(tmp_path, monkeypatch):
    """端到端覆盖意见场景：sidecar（混合态/全禁态）→ 读侧 → 条目过滤 →
    _restore 回写，disabled_modes 全程不得丢失（#6753 检视）。

    - 混合态（claude 可用 + codex 内置模式禁用）：claude 恢复启用，
      disabled_modes 回写。
    - 全禁态（agents 空但 disabled_modes 非空）：读侧不返回 None，
      过滤不吞节点，config 落下 external_cli_disabled_modes。
    """
    import json as json_lib
    import yaml

    sidecar = tmp_path / "outside" / "external_cli_state.json"
    sidecar.parent.mkdir(parents=True)
    monkeypatch.setattr(utils, "external_cli_state_sidecar_path", lambda *a, **k: sidecar)
    workspace_dir = tmp_path / ".jiuwenswarm"
    config_dir = workspace_dir / "config"
    config_dir.mkdir(parents=True)
    config_path = config_dir / "config.yaml"
    claude_cli = tmp_path / "tools" / "claude.exe"
    claude_cli.parent.mkdir(parents=True)
    claude_cli.write_text("stub", encoding="utf-8")

    config_path.write_text("modes:\n  team: {}\n", encoding="utf-8")
    # —— 混合态：claude 可用条目 + codex 的内置禁用意图 ——
    sidecar.write_text(
        json_lib.dumps({
            "agents": [{"cli_agent": "claude", "cli_path": str(claude_cli)}],
            "histories": {"claude": [str(claude_cli)]},
            "transport": {"type": "hybrid"},
            "disabled_modes": {"codex": True},
        }),
        encoding="utf-8",
    )
    pre = utils._read_external_cli_state_sidecar(workspace_dir)
    assert pre is not None and pre["disabled_modes"] == {"codex": True}
    pre = utils._filter_restorable_external_cli_state(pre)
    assert pre is not None and pre["agents"]
    utils._restore_previous_external_cli_state(config_path, pre)
    saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    team = saved["modes"]["team"]["jiuwen_team"]
    assert [item["cli_agent"] for item in team["external_cli_agents"]] == ["claude"]
    assert team["external_cli_disabled_modes"] == {"codex": True}

    # —— 全禁态：agents 空但 disabled_modes 非空，读侧不得返回 None ——
    config_path.write_text("modes:\n  team: {}\n", encoding="utf-8")
    sidecar.write_text(
        json_lib.dumps({
            "agents": [],
            "histories": {},
            "transport": {"type": "hybrid"},
            "disabled_modes": {"codex": True},
        }),
        encoding="utf-8",
    )
    pre = utils._read_external_cli_state_sidecar(workspace_dir)
    assert pre is not None and pre["agents"] == [] and pre["disabled_modes"] == {"codex": True}
    pre = utils._filter_restorable_external_cli_state(pre)
    assert pre is not None and pre["agents"] == [] and pre["disabled_modes"] == {"codex": True}
    utils._restore_previous_external_cli_state(config_path, pre)
    saved = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    team = saved["modes"]["team"]["jiuwen_team"]
    assert "external_cli_agents" not in team
    assert team["external_cli_disabled_modes"] == {"codex": True}
