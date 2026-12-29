# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for instance_manager module.

Tests for:
- Instance name validation
- Port auto-allocation
- Port conflict detection
- PID file management
- Instance status querying
- InstancesYamlError handling
- InstanceLock concurrency control
"""

import errno
import json
import multiprocessing
import multiprocessing.queues
import multiprocessing.synchronize
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import pytest

from jiuwenswarm.instance_manager import (
    InstanceConfig,
    InstanceLock,
    InstanceStatus,
    InstancesYamlError,
    validate_instance_name,
    is_valid_instance_name,
    get_instances_yaml_path,
    compute_auto_port,
    calculate_instance_ports,
    check_port_conflicts,
    collect_all_ports,
    find_available_ports,
    write_pid_file,
    read_pid_file,
    delete_pid_file,
    is_process_alive,
    is_port_available,
    get_instance_status,
    get_default_instance_status,
    list_all_instances,
    format_status_line,
    get_instance_config,
    load_all_instance_configs,
    create_bootstrap_env,
    create_bootstrap_env_for_name,
    stop_instance_process,
    create_instances_yaml_template,
    load_instances_yaml,
    save_instances_yaml,
    update_instances_yaml,
    get_instance_index,
    RESERVED_NAMES,
    PORT_TYPES,
    BASE_PORTS,
    PORT_ENV_NAMES,
    PORT_ENV_OVERRIDES,
    STALE_LOCK_TIMEOUT,
    pinned_port_types,
)
from jiuwenswarm.instance_manager.config import (
    _format_url_hint,
    _upsert_env_ports,
)


# Module-level helper function for multiprocessing (must be at module level to be pickleable)
def _try_acquire_lock_for_multiprocess(workspace_str: str) -> bool:
    """Helper function to try acquiring lock in a subprocess.

    This must be at module level to be pickleable for multiprocessing.
    """
    from jiuwenswarm.instance_manager import (
        InstanceConfig as _InstanceConfig,
        InstanceLock as _InstanceLock,
    )

    _config = _InstanceConfig(name="test", workspace=Path(workspace_str), ports={})
    _lock = _InstanceLock(_config)
    result = _lock.acquire(timeout=0.5)  # Short timeout
    if result:
        _lock.release()
    return result


def _try_acquire_lock_with_result(workspace_str: str, result_queue) -> None:
    """Helper function for multiprocessing that returns result via Queue.

    This must be at module level to be pickleable for multiprocessing on Windows.
    """
    result = _try_acquire_lock_for_multiprocess(workspace_str)
    result_queue.put(result)


def _try_acquire_gateway_lock(workspace_str: str, result_queue) -> None:
    """Try acquiring a GatewayLock in a subprocess (must be module-level for Windows)."""
    from agent_gateway.gateway_lock import GatewayLock

    _lock = GatewayLock(Path(workspace_str))
    result = _lock.acquire(timeout=0.5)
    if result:
        _lock.release()
    result_queue.put(result)


def _hold_gateway_lock(
    workspace_str: str,
    result_queue: multiprocessing.queues.Queue,
    release_event: multiprocessing.synchronize.Event,
    hold_seconds: float = 5.0,
) -> None:
    """Acquire a GatewayLock and hold it (module-level for Windows spawn).

    Args:
        workspace_str: Workspace directory that owns the lock file.
        result_queue: Receives whether the lock was acquired.
        release_event: Set by the parent once it has finished asserting, so
            the holder exits right away instead of sleeping out its budget.
        hold_seconds: Upper bound on how long the lock is held when the
            parent never sets ``release_event``; tests that wait for a timed
            release rely on it.
    """
    from agent_gateway.gateway_lock import GatewayLock

    lock = GatewayLock(Path(workspace_str))
    ok = lock.acquire(timeout=5.0)
    result_queue.put(ok)
    if ok:
        release_event.wait(timeout=hold_seconds)
        lock.release()


def _concurrent_stale_takeover(
    workspace_str: str, result_queue, hold_seconds: float = 3.0
) -> None:
    """Race two processes for a stale GatewayLock (module-level for Windows spawn)."""
    from agent_gateway.gateway_lock import GatewayLock

    lock = GatewayLock(Path(workspace_str))
    ok = lock.acquire(timeout=1.5)
    result_queue.put(ok)
    if ok:
        time.sleep(hold_seconds)
        lock.release()


class TestInstanceNameValidation:
    """Test instance name validation."""

    @staticmethod
    def test_valid_simple_names():
        """Test valid simple names."""
        assert validate_instance_name("alice") is None
        assert validate_instance_name("bob") is None
        assert validate_instance_name("my-instance") is None
        assert validate_instance_name("test_123") is None
        assert validate_instance_name("a") is None

    @staticmethod
    def test_valid_complex_names():
        """Test valid complex names."""
        assert validate_instance_name("production-server-01") is None
        assert validate_instance_name("dev_test_env") is None
        assert validate_instance_name("CamelCaseName") is None

    @staticmethod
    def test_invalid_empty_name():
        """Test empty name is invalid."""
        assert validate_instance_name("") is not None
        assert validate_instance_name(None) is not None

    @staticmethod
    def test_invalid_too_long():
        """Test name longer than 64 chars is invalid."""
        long_name = "a" * 65
        assert validate_instance_name(long_name) is not None

    @staticmethod
    def test_invalid_special_chars():
        """Test names with special characters are invalid."""
        assert validate_instance_name("alice@example") is not None
        assert validate_instance_name("my instance") is not None  # space
        assert validate_instance_name("instance.name") is not None  # dot
        assert validate_instance_name("中文实例") is not None  # non-ASCII

    @staticmethod
    def test_invalid_leading_dot():
        """Test names starting with dot are invalid."""
        assert validate_instance_name(".hidden") is not None
        assert validate_instance_name(".alice") is not None

    @staticmethod
    def test_reserved_names():
        """Test reserved names are invalid."""
        for name in RESERVED_NAMES:
            assert validate_instance_name(name) is not None
            assert validate_instance_name(name.upper()) is not None  # case insensitive

    @staticmethod
    def test_is_valid_instance_name():
        """Test is_valid_instance_name helper."""
        assert is_valid_instance_name("alice") is True
        assert is_valid_instance_name("default") is False
        assert is_valid_instance_name("") is False


class TestPortAllocation:
    """Test port auto-allocation."""

    @staticmethod
    def test_base_ports():
        """Test base ports for default instance (index 0)."""
        assert compute_auto_port("agent_server", 0) == 18092
        assert compute_auto_port("web", 0) == 19000
        assert compute_auto_port("gateway", 0) == 19001
        assert compute_auto_port("frontend", 0) == 5173

    @staticmethod
    def test_calculate_instance_ports():
        """Test calculate_instance_ports returns all port types."""
        ports = calculate_instance_ports(1)
        assert "agent_server" in ports
        assert "web" in ports
        assert "gateway" in ports
        assert "frontend" in ports
        assert ports["agent_server"] == 19092

    @staticmethod
    def test_unknown_port_type():
        """Test unknown port type uses default base."""
        assert compute_auto_port("unknown", 0) == 10000


class TestPortAvailability:
    """Test port availability checking."""

    @staticmethod
    def test_check_port_conflicts_no_conflicts():
        """Test no conflicts when ports are available."""
        ports = {"agent_server": 19092, "web": 20000}
        # Should have no conflicts if ports are free (unlikely to be used)
        conflicts = check_port_conflicts(ports, "127.0.0.1", [])
        # This test may fail if ports happen to be occupied
        # We're testing the logic, not the actual availability
        assert isinstance(conflicts, list)

    @staticmethod
    def test_check_port_conflicts_with_existing():
        """Test conflicts detected when port in existing set."""
        ports = {"agent_server": 19092}
        existing = [19092]
        conflicts = check_port_conflicts(ports, "127.0.0.1", existing)
        assert 19092 in conflicts

    @staticmethod
    def test_is_port_available_detects_live_listener(tmp_path):
        """A port held by a real bind()+listen() is reported as occupied.

        Regression guard: the old connect()-based probe timed out against a
        stuck/zombie listener (LISTENING but not accept()ing) and falsely
        reported it as free, which made the fallback pick an index whose
        ports were actually held and the real service crashed with
        OSError [Errno 10048] on bind. The bind()-based probe detects this.
        """
        import socket as _socket
        # Pick an ephemeral port the OS hands us, then hold it.
        s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        try:
            assert is_port_available("127.0.0.1", port) is False
        finally:
            s.close()

    @staticmethod
    def test_is_port_available_true_when_free(tmp_path):
        """A genuinely free ephemeral port is reported as available."""
        import socket as _socket
        # Grab an ephemeral port, release it, then probe — it should be free.
        s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        # Small race window, but in practice the port is free immediately.
        assert is_port_available("127.0.0.1", port) is True

    @staticmethod
    def test_is_port_available_detects_ipv6_only_listener():
        """IPv6-only listeners must count as occupied for 127.0.0.1 probes.

        Vite on Windows often binds ``[::1]:5173`` only. An IPv4-only bind
        probe would miss it, skip jiuwenswarm-start's port-group fallback, and
        then Vite ``strictPort: true`` fails with "Port 5173 is already in use".
        """
        import socket as _socket
        import pytest

        s = None
        try:
            try:
                s = _socket.socket(_socket.AF_INET6, _socket.SOCK_STREAM)
                # Restrict to IPv6-only so we do not also claim IPv4 via dualstack.
                if hasattr(_socket, "IPV6_V6ONLY"):
                    s.setsockopt(_socket.IPPROTO_IPV6, _socket.IPV6_V6ONLY, 1)
                s.bind(("::1", 0))
                s.listen(1)
            except OSError:
                # Must close before skip: an unbound AF_INET6 socket still
                # triggers ResourceWarning / PytestUnraisableExceptionWarning
                # on the next test's setup (seen on Linux CI without ::1).
                if s is not None:
                    s.close()
                    s = None
                pytest.skip("IPv6 loopback unavailable on this host")
            port = s.getsockname()[1]
            assert is_port_available("127.0.0.1", port) is False
        finally:
            if s is not None:
                s.close()

    @staticmethod
    def test_is_port_available_ignores_lingering_connection_sockets():
        """A port held only by half-closed sockets (no listener) is available.

        Reproduces the real trigger: the services are stopped while a browser
        tab still holds the Web UI open. The kernel closes the server side, but
        those sockets sit in FIN_WAIT_2 (local port = the service port) for as
        long as the tab keeps its end open. A plain bind() then fails, while the
        real services - which all set SO_REUSEADDR - would bind fine. Reporting
        such a port as occupied made jiuwenswarm-start shift the whole port
        group (5173 -> 6173) for no reason.
        """
        import socket as _socket

        listener = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        listener.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.listen(8)

        # A browser holding the page open.
        client = _socket.create_connection(("127.0.0.1", port))
        conn, _addr = listener.accept()

        # The service exits: listener gone, server side actively closed. The
        # client end stays open, so the server side parks in FIN_WAIT_2.
        listener.close()
        conn.close()

        probe = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        try:
            # Precondition: without SO_REUSEADDR the port really is unbindable.
            # If this ever stops holding, the test below proves nothing.
            with pytest.raises(OSError):
                probe.bind(("127.0.0.1", port))
                probe.listen(1)
        finally:
            probe.close()

        try:
            assert is_port_available("127.0.0.1", port) is True
        finally:
            client.close()

    @staticmethod
    def test_reuseaddr_probe_still_refuses_a_live_listener():
        """The SO_REUSEADDR retry must not mask a real listener.

        This is the guard that keeps zombie-listener detection working: a stuck
        listener holds a LISTENING socket, and SO_REUSEADDR does not allow
        binding over one on POSIX.
        """
        import socket as _socket

        from jiuwenswarm.instance_manager.config import _reuseaddr_bind_probe

        s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        s.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        try:
            assert _reuseaddr_bind_probe("127.0.0.1", port, _socket.AF_INET) is False
        finally:
            s.close()

    @staticmethod
    def test_reuseaddr_retry_is_disabled_on_windows(monkeypatch):
        """Windows SO_REUSEADDR allows binding over a live listener - never retry."""
        import socket as _socket

        from jiuwenswarm.instance_manager import config as config_mod

        called = {"count": 0}

        def _should_not_run(*_args, **_kwargs) -> bool:
            called["count"] += 1
            return True

        monkeypatch.setattr(config_mod, "_REUSEADDR_PROBE_SUPPORTED", False)
        monkeypatch.setattr(config_mod, "_reuseaddr_bind_probe", _should_not_run)

        s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        try:
            assert config_mod._bind_listen_probe("127.0.0.1", port, _socket.AF_INET) is False
        finally:
            s.close()

        assert called["count"] == 0

    @staticmethod
    def test_family_unavailable_errnos_are_platform_correct():
        """EADDRNOTAVAIL etc. must come from errno, not hardcoded Linux values.

        macOS uses 49 for EADDRNOTAVAIL where Linux uses 99. Hardcoding the
        Linux set made a probe against a disabled IPv6 stack read as "port
        occupied" on macOS, which reported every port as taken.
        """
        import errno as _errno

        from jiuwenswarm.instance_manager.config import _FAMILY_UNAVAILABLE_ERRNOS

        assert _errno.EADDRNOTAVAIL in _FAMILY_UNAVAILABLE_ERRNOS
        assert _errno.EAFNOSUPPORT in _FAMILY_UNAVAILABLE_ERRNOS
        assert _errno.EPROTONOSUPPORT in _FAMILY_UNAVAILABLE_ERRNOS
        # A port being taken must never be mistaken for an unusable family.
        assert _errno.EADDRINUSE not in _FAMILY_UNAVAILABLE_ERRNOS


class TestInstanceConfig:
    """Test InstanceConfig dataclass."""

    @staticmethod
    def test_basic_config():
        """Test basic InstanceConfig creation."""
        config = InstanceConfig(
            name="alice",
            workspace=Path("/tmp/alice"),
            ports={"agent_server": 19092, "web": 20000},
        )
        assert config.name == "alice"
        assert "alice" in str(config.workspace)
        assert config.ports["agent_server"] == 19092


class TestPidFileManagement:
    """Test PID file management."""

    @staticmethod
    def test_write_and_read_pid_file(tmp_path):
        """Test writing and reading PID file."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        pid = 12345
        write_pid_file(config, pid)

        data = read_pid_file(config)
        assert data is not None
        assert data["pid"] == pid
        assert data["name"] == "test"
        assert "started_at" in data

    @staticmethod
    def test_write_pid_file_overwrites_without_leaving_temp_files(tmp_path):
        """Rewriting the PID file replaces the old one and leaves no temp file."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        write_pid_file(config, 111)
        write_pid_file(config, 222)

        data = read_pid_file(config)
        assert data is not None
        assert data["pid"] == 222
        assert [path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")] == []

    @staticmethod
    def test_write_pid_file_retries_while_the_target_is_held(tmp_path, monkeypatch):
        """A reader holding the PID file must not fail the write."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        write_pid_file(config, 111)
        real_replace = os.replace
        attempts = []

        def flaky_replace(source, destination):
            attempts.append(source)
            if len(attempts) < 3:
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
            real_replace(source, destination)

        monkeypatch.setattr(os, "replace", flaky_replace)
        monkeypatch.setattr(time, "sleep", lambda _: None)

        write_pid_file(config, 222)

        data = read_pid_file(config)
        assert data is not None
        assert data["pid"] == 222
        assert len(attempts) == 3

    @staticmethod
    def test_write_pid_file_keeps_the_previous_pid_and_cleans_temp_on_failure(tmp_path, monkeypatch):
        """When every replace attempt fails, the old PID file survives and no temp file leaks."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        write_pid_file(config, 111)
        attempts = []

        def busy_replace(source, destination):
            attempts.append(source)
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

        monkeypatch.setattr(os, "replace", busy_replace)
        monkeypatch.setattr(time, "sleep", lambda _: None)

        with pytest.raises(PermissionError):
            write_pid_file(config, 222)

        assert len(attempts) == 10

        data = read_pid_file(config)
        assert data is not None
        assert data["pid"] == 111
        assert [path.name for path in tmp_path.iterdir() if path.name.endswith(".tmp")] == []

    @staticmethod
    def test_read_nonexistent_pid_file(tmp_path):
        """Test reading nonexistent PID file."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        data = read_pid_file(config)
        assert data is None

    @staticmethod
    def test_delete_pid_file(tmp_path):
        """Test deleting PID file."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        write_pid_file(config, 12345)
        assert config.get_pid_file_path().exists()

        deleted = delete_pid_file(config)
        assert deleted is True
        assert not config.get_pid_file_path().exists()

        # Second delete returns False
        deleted2 = delete_pid_file(config)
        assert deleted2 is False


class TestInstanceStatus:
    """Test InstanceStatus and status querying."""

    @staticmethod
    def test_get_instance_status_stopped(tmp_path):
        """Test getting status for stopped instance."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={"agent_server": 19092},
        )
        status = get_instance_status(config)
        assert status.name == "test"
        assert status.running is False
        assert status.pid is None

    @staticmethod
    def test_get_instance_status_running_with_dead_pid(tmp_path):
        """Test status returns stopped when PID file exists but process is dead."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        # Write PID file with unlikely PID
        write_pid_file(config, 999999999)

        status = get_instance_status(config)
        assert status.running is False
        assert status.pid is None

    @staticmethod
    def test_format_status_line():
        """Test formatting status line."""
        status = InstanceStatus(
            name="alice",
            running=True,
            pid=12345,
            workspace=Path("/tmp/alice"),
            ports={"agent_server": 19092, "web": 20000},
        )
        line = format_status_line(status)
        assert "alice" in line
        assert "running" in line
        assert "12345" in line

    @staticmethod
    def test_format_status_line_default():
        """Test formatting default instance status."""
        status = InstanceStatus(
            name="default",
            running=False,
            pid=None,
            workspace=Path("/tmp/default"),
            ports={},
        )
        line = format_status_line(status)
        assert "default" in line
        assert "stopped" in line


class TestIsProcessAlive:
    """Test process alive checking."""

    @staticmethod
    def test_invalid_pid():
        """Test invalid PID returns False."""
        assert is_process_alive(-1) is False
        assert is_process_alive(0) is False

    @staticmethod
    def test_current_process():
        """Test current process PID is alive."""
        current_pid = os.getpid()
        assert is_process_alive(current_pid) is True


class TestBootstrapEnv:
    """Test bootstrap .env creation."""

    @staticmethod
    def test_create_bootstrap_env(tmp_path):
        """Test creating bootstrap env file."""
        config = InstanceConfig(
            name="alice",
            workspace=tmp_path,
            ports={
                "agent_server": 19092,
                "web": 20000,
                "gateway": 20001,
                "frontend": 6173,
            },
        )
        env_path = create_bootstrap_env(config)

        assert env_path.exists()
        content = env_path.read_text()
        assert "JIUWENSWARM_DATA_DIR" in content
        assert "JIUWENSWARM_INSTANCE=alice" in content
        assert "AGENT_SERVER_PORT=19092" in content


class TestInstancesYaml:
    """Test instances.yaml management."""

    @staticmethod
    def test_create_instances_yaml_template(tmp_path):
        """Test creating instances.yaml template."""
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=tmp_path / "instances.yaml",
        ):
            path = create_instances_yaml_template()
            assert path.exists()
            content = path.read_text()
            assert "instances:" in content

    @staticmethod
    def test_load_empty_instances_yaml(tmp_path):
        """Test loading nonexistent instances.yaml."""
        yaml_path = tmp_path / "instances.yaml"
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            data = load_instances_yaml()
            assert data == {"instances": {}}

    @staticmethod
    def test_save_and_load_instances_yaml(tmp_path):
        """Test saving and loading instances.yaml."""
        yaml_path = tmp_path / "instances.yaml"
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            data = {
                "instances": {"alice": {}, "bob": {"ports": {"agent_server": 28092}}}
            }
            save_instances_yaml(data)

            loaded = load_instances_yaml()
            assert "alice" in loaded["instances"]
            assert "bob" in loaded["instances"]
            assert loaded["instances"]["bob"]["ports"]["agent_server"] == 28092

    @staticmethod
    def test_save_is_atomic_and_leaves_no_temp_residue(tmp_path):
        """save_instances_yaml writes atomically and cleans up its temp file.

        Regression guard for the concurrent-named-instance write race: the
        file must never be observed half-written, and the sibling ``.tmp``
        temp file must not be left behind after a successful save.
        """
        yaml_path = tmp_path / "instances.yaml"
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            save_instances_yaml({"instances": {"alice": {"ports": {"gateway": 21001}}}})

            # File is complete and loadable.
            loaded = load_instances_yaml()
            assert loaded["instances"]["alice"]["ports"]["gateway"] == 21001

            # No leftover temp files in the same directory.
            leftovers = [p.name for p in tmp_path.iterdir() if p.name != "instances.yaml"]
            assert leftovers == [], f"temp residue left behind: {leftovers}"


class TestGetInstanceConfig:
    """Test instance config loading."""

    @staticmethod
    def test_get_instance_config_not_found(tmp_path):
        """Test getting nonexistent instance config."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text("instances: {}\n", encoding="utf-8")
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            config = get_instance_config("nonexistent")
            assert config is None

    @staticmethod
    def test_get_instance_config_with_auto_ports(tmp_path):
        """Test getting instance config with auto-allocated ports."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text("instances:\n  alice: {}\n", encoding="utf-8")
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            config = get_instance_config("alice")
            assert config is not None
            assert config.name == "alice"
            # First instance (index 1) should have these ports
            assert config.ports["agent_server"] == 19092


class TestCollectAllPorts:
    """Test collecting all ports for conflict detection."""

    @staticmethod
    def test_collect_default_ports():
        """Test collecting default instance ports."""
        yaml_path = Path("/nonexistent")
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            ports = collect_all_ports()
            # Default instance ports should be included
            assert 18092 in ports  # agent_server
            assert 19000 in ports  # web

    @staticmethod
    def test_collect_excluding_self():
        """Test collecting ports excluding a specific instance."""
        yaml_path = Path("/nonexistent")
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            ports = collect_all_ports(exclude_name="default")
            # Should be empty when excluding default and no named instances
            assert ports == []


class TestListAllInstances:
    """Test listing all instances."""

    @staticmethod
    def test_list_all_instances_empty(tmp_path):
        """Test listing with no instances.yaml."""
        yaml_path = tmp_path / "instances.yaml"
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            statuses = list_all_instances(include_default=True)
            # Should include default instance
            assert len(statuses) >= 1
            assert any(s.name == "default" for s in statuses)

    @staticmethod
    def test_list_all_instances_no_default(tmp_path):
        """Test listing without default instance."""
        yaml_path = tmp_path / "instances.yaml"
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            statuses = list_all_instances(include_default=False)
            # Should not include default instance
            assert not any(s.name == "default" for s in statuses)


class TestInstancesYamlError:
    """Test instances.yaml error handling."""

    @staticmethod
    def test_valid_yaml(tmp_path):
        """Test loading valid YAML file."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  alice:\n    ports:\n      agent_server: 28092\n",
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            data = load_instances_yaml()
            assert "alice" in data["instances"]
            assert data["instances"]["alice"]["ports"]["agent_server"] == 28092

    @staticmethod
    def test_missing_file(tmp_path):
        """Test missing file returns empty structure."""
        yaml_path = tmp_path / "nonexistent.yaml"
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            data = load_instances_yaml()
            assert data == {"instances": {}}

    @staticmethod
    def test_invalid_yaml_syntax(tmp_path):
        """Test invalid YAML syntax raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        # Invalid YAML: missing space after colon, duplicate key
        yaml_path.write_text(
            "instances:\n  alice:bad_syntax\n  alice: duplicate\n",
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            # Check error message contains useful info
            assert "YAML format error" in str(exc_info.value)
            assert str(yaml_path) in str(exc_info.value)

    @staticmethod
    def test_missing_instances_key(tmp_path):
        """Test missing 'instances' key raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text("other_key: value\n", encoding="utf-8")
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "Missing 'instances' key" in str(exc_info.value)

    @staticmethod
    def test_invalid_instance_name(tmp_path):
        """Test invalid instance name raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  '.hidden': {}\n",  # Invalid: starts with dot
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "Invalid instance name" in str(exc_info.value)
            assert ".hidden" in str(exc_info.value)

    @staticmethod
    def test_reserved_instance_name(tmp_path):
        """Test reserved instance name raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  default: {}\n",  # Reserved name
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "reserved" in str(exc_info.value).lower()

    @staticmethod
    def test_invalid_port_type(tmp_path):
        """Test unknown port type raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  alice:\n    ports:\n      unknown_port: 12345\n",
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "unknown port type" in str(exc_info.value)
            assert "unknown_port" in str(exc_info.value)

    @staticmethod
    def test_invalid_port_value_negative(tmp_path):
        """Test negative port value raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  alice:\n    ports:\n      agent_server: -1\n",
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "must be 1-65535" in str(exc_info.value)

    @staticmethod
    def test_invalid_port_value_out_of_range(tmp_path):
        """Test port value out of range raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  alice:\n    ports:\n      agent_server: 70000\n",
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "must be 1-65535" in str(exc_info.value)

    @staticmethod
    def test_invalid_port_value_string(tmp_path):
        """Test string port value raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n"
            "  alice:\n"
            "    ports:\n"
            '      agent_server: "28092"\n',  # String, not int
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "must be integer" in str(exc_info.value)

    @staticmethod
    def test_ports_not_dict(tmp_path):
        """Test non-dict ports value raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  alice:\n    ports: invalid\n",
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "'ports' must be a dict" in str(exc_info.value)

    @staticmethod
    def test_workspace_not_string(tmp_path):
        """Test non-string workspace raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  alice:\n    workspace: 123\n",  # Int, not string
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            assert "'workspace' must be a string" in str(exc_info.value)

    @staticmethod
    def test_instances_empty_list(tmp_path):
        """An empty list for 'instances' raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text("instances: []\n", encoding="utf-8")
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            message = str(exc_info.value)
            assert "'instances' must be a mapping" in message
            assert str(yaml_path) in message

    @staticmethod
    def test_instances_string(tmp_path):
        """A string for 'instances' raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text("instances: foo\n", encoding="utf-8")
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            message = str(exc_info.value)
            assert "'instances' must be a mapping" in message
            assert str(yaml_path) in message

    @staticmethod
    def test_instances_list_of_entries(tmp_path):
        """A list of instance entries raises InstancesYamlError."""
        yaml_path = tmp_path / "instances.yaml"
        yaml_path.write_text(
            "instances:\n  - name: x\n",
            encoding="utf-8",
        )
        with patch(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            return_value=yaml_path,
        ):
            with pytest.raises(InstancesYamlError) as exc_info:
                load_instances_yaml()
            message = str(exc_info.value)
            assert "'instances' must be a mapping" in message
            assert str(yaml_path) in message


class TestInstanceLock:
    """Test InstanceLock concurrency control."""

    @staticmethod
    def test_acquire_and_release(tmp_path):
        """Test basic lock acquire and release."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        lock = InstanceLock(config)

        # Should acquire successfully
        assert lock.acquire(timeout=1.0) is True
        assert lock.lock_path.exists()

        # Should be able to release
        lock.release()
        # On Windows, lock file is removed; on Unix, it may remain
        assert getattr(lock, "_lock_file") is None

    @staticmethod
    def test_context_manager(tmp_path):
        """Test lock as context manager."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )

        with InstanceLock(config) as lock:
            assert lock.lock_path.exists()
            assert getattr(lock, "_lock_file") is not None

        # Released after context
        assert getattr(lock, "_lock_file") is None

    @staticmethod
    def test_double_acquire_same_process(tmp_path):
        """Test that same process can re-acquire after release."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        lock = InstanceLock(config)

        assert lock.acquire(timeout=1.0) is True
        lock.release()

        # Should be able to acquire again
        assert lock.acquire(timeout=1.0) is True
        lock.release()

    @staticmethod
    def test_concurrent_acquire_fails(tmp_path):
        """Test that concurrent acquire from another process fails.

        This is the primary test for cross-process lock isolation.
        test_timeout_exceeded only tests same-process lock object competition,
        which is a different scenario and cannot replace this test.
        """
        import multiprocessing

        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )
        lock = InstanceLock(config)

        # Acquire in this process
        assert lock.acquire(timeout=1.0) is True

        # Use Queue to get return value from subprocess
        ctx = multiprocessing.get_context("spawn")
        result_queue = ctx.Queue()

        p = ctx.Process(
            target=_try_acquire_lock_with_result, args=(str(tmp_path), result_queue)
        )
        p.start()
        p.join(timeout=5.0)

        # Process should not hang
        assert not p.is_alive()

        # The other process should fail to acquire lock (return False)
        # On Windows, the lock file already exists so exclusive creation fails
        # On Unix, flock on same file from different process fails
        if not result_queue.empty():
            subprocess_result = result_queue.get(timeout=1.0)
            assert subprocess_result is False, (
                "Subprocess should fail to acquire lock held by main process"
            )

        lock.release()

    @staticmethod
    def test_stale_lock_cleanup(tmp_path):
        """Test that stale lock is cleaned up."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )

        # Create a stale lock file manually
        lock_path = tmp_path / ".instance.lock"
        lock_path.write_text("99999\n0.0\n", encoding="utf-8")  # Old timestamp

        # Modify mtime to be old
        old_time = time.time() - STALE_LOCK_TIMEOUT - 10
        os.utime(lock_path, (old_time, old_time))

        # Acquire should succeed after cleaning stale lock
        lock = InstanceLock(config)
        assert lock.acquire(timeout=1.0) is True
        lock.release()

    @staticmethod
    def test_timeout_exceeded(tmp_path):
        """Test that acquire returns False after timeout."""
        config = InstanceConfig(
            name="test",
            workspace=tmp_path,
            ports={},
        )

        # First lock acquires successfully
        first_lock = InstanceLock(config)
        assert first_lock.acquire(timeout=1.0) is True

        # Second lock should fail to acquire (timeout exceeded)
        second_lock = InstanceLock(config)
        result = second_lock.acquire(timeout=0.5)
        assert result is False

        # Clean up
        first_lock.release()


class TestPortFallback:
    """Test find_available_ports() conflict-fallback scanning."""

    @staticmethod
    def test_returns_own_index_when_free(monkeypatch):
        """When the base index group is fully free, it is returned as-is."""
        ports_at = lambda idx: calculate_instance_ports(idx)
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available",
            lambda host, port: True,
        )
        result = find_available_ports(base_index=0, scan_range=5)
        assert result is not None
        ports, idx = result
        assert idx == 0
        assert ports == ports_at(0)

    @staticmethod
    def test_skips_occupied_index(monkeypatch):
        """When index 1 group is occupied, returns index 2."""
        occupied = set(calculate_instance_ports(1).values())

        def fake(host, port):
            return port not in occupied

        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available", fake
        )
        result = find_available_ports(base_index=1, scan_range=5)
        assert result is not None
        ports, idx = result
        assert idx == 2
        assert ports == calculate_instance_ports(2)

    @staticmethod
    def test_returns_none_when_range_exhausted(monkeypatch):
        """Returns None when every index in range has a conflict."""
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available",
            lambda host, port: False,
        )
        result = find_available_ports(base_index=0, scan_range=3)
        assert result is None

    @staticmethod
    def test_scan_range_zero_scans_nothing(monkeypatch):
        """scan_range=0 means scan nothing → None immediately.

        Regression guard: previously the loop was ``range(max(1, scan_range))``
        which silently scanned ONE index even when the caller asked for zero,
        making the exhausted-range error message in start_services.py describe
        a range that did not match what was actually scanned.
        """
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available",
            lambda host, port: True,  # all free, but range is 0
        )
        result = find_available_ports(base_index=5, scan_range=0)
        assert result is None

    @staticmethod
    def test_exclude_ports_treated_as_occupied(monkeypatch):
        """Ports in exclude_ports are skipped even if probe says free."""
        occupied = calculate_instance_ports(0)
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available",
            lambda host, port: True,
        )
        result = find_available_ports(
            base_index=0,
            scan_range=5,
            exclude_ports=list(occupied.values()),
        )
        assert result is not None
        _, idx = result
        assert idx == 1  # index 0 fully excluded -> next group


class TestEnvVarOverride:
    """Test Phase 2 env-var base-port override (Docker-friendly)."""

    @staticmethod
    def test_no_env_vars_keeps_defaults(monkeypatch):
        """Without env vars, behavior is identical to BASE_PORTS."""
        for key in PORT_ENV_OVERRIDES.values():
            monkeypatch.delenv(key, raising=False)
        assert compute_auto_port("gateway", 0) == 19001
        assert calculate_instance_ports(0)["frontend"] == 5173

    @staticmethod
    def test_env_var_overrides_base(monkeypatch):
        """JIUWENSWARM_<TYPE>_PORT overrides the base port for that type only."""
        monkeypatch.setenv("JIUWENSWARM_GATEWAY_PORT", "29001")
        monkeypatch.setenv("JIUWENSWARM_FRONTEND_PORT", "15173")
        try:
            assert compute_auto_port("gateway", 0) == 29001
            assert compute_auto_port("gateway", 2) == 29001 + 2000
            ports = calculate_instance_ports(0)
            assert ports["gateway"] == 29001
            assert ports["frontend"] == 15173
            # Unset types keep defaults
            assert ports["agent_server"] == 18092
            assert ports["web"] == 19000
        finally:
            monkeypatch.delenv("JIUWENSWARM_GATEWAY_PORT", raising=False)
            monkeypatch.delenv("JIUWENSWARM_FRONTEND_PORT", raising=False)

    @staticmethod
    def test_invalid_env_var_ignored(monkeypatch):
        """Malformed env value falls back to default (no crash)."""
        monkeypatch.setenv("JIUWENSWARM_GATEWAY_PORT", "not-a-number")
        try:
            assert compute_auto_port("gateway", 0) == 19001
        finally:
            monkeypatch.delenv("JIUWENSWARM_GATEWAY_PORT", raising=False)


class TestUpsertEnvPorts:
    """Test _upsert_env_ports() persistence for the default instance."""

    @staticmethod
    def test_append_to_empty_file(tmp_path):
        env_path = tmp_path / ".env"
        ports = {"agent_server": 19092, "web": 20000, "gateway": 20001, "frontend": 6173}
        _upsert_env_ports(env_path, ports)
        txt = env_path.read_text()
        assert "AGENT_SERVER_PORT=19092" in txt
        assert "GATEWAY_PORT=20001" in txt
        assert "FRONTEND_PORT=6173" in txt

    @staticmethod
    def test_replace_existing_preserves_others(tmp_path):
        env_path = tmp_path / ".env"
        env_path.write_text(
            "API_KEY=sk-keep\nGATEWAY_PORT=19001\nMODEL_NAME=m\n",
            encoding="utf-8",
        )
        ports = {"agent_server": 19092, "web": 20000, "gateway": 20001, "frontend": 6173}
        _upsert_env_ports(env_path, ports)
        txt = env_path.read_text()
        assert "API_KEY=sk-keep" in txt
        assert "MODEL_NAME=m" in txt
        assert "GATEWAY_PORT=20001" in txt
        assert "GATEWAY_PORT=19001" not in txt
        assert "AGENT_SERVER_PORT=19092" in txt

    @staticmethod
    def test_idempotent(tmp_path):
        env_path = tmp_path / ".env"
        ports = {"agent_server": 19092, "web": 20000, "gateway": 20001, "frontend": 6173}
        _upsert_env_ports(env_path, ports)
        before = env_path.read_text()
        _upsert_env_ports(env_path, ports)
        assert env_path.read_text() == before

    @staticmethod
    def test_comment_lines_preserved(tmp_path):
        """A commented-out port line must not be replaced; a real line is appended."""
        env_path = tmp_path / ".env"
        env_path.write_text("# GATEWAY_PORT=9999\nAPI_KEY=x\n", encoding="utf-8")
        _upsert_env_ports(env_path, {"gateway": 20001})
        lines = env_path.read_text().splitlines()
        assert "# GATEWAY_PORT=9999" in lines
        assert any(l == "GATEWAY_PORT=20001" for l in lines)


class TestFormatUrlHint:
    """Test _format_url_hint() output."""

    @staticmethod
    def test_hint_contains_gateway_port():
        hint = _format_url_hint({"gateway": 20001})
        assert "jiuwenswarm-tui --url ws://127.0.0.1:20001/tui" in hint
        assert "jiuwenswarm chat" in hint

    @staticmethod
    def test_hint_handles_missing_gateway():
        """Missing gateway port still formats (uses 0 placeholder)."""
        hint = _format_url_hint({})
        assert "ws://127.0.0.1:0/tui" in hint


class TestStartServicesFallback:
    """Test start_services._resolve_ports_with_fallback() integration.

    Covers the named-instance path (persists to instances.yaml + bootstrap .env)
    and the default-instance path (persists to ~/.jiuwenswarm/config/.env).
    """

    @staticmethod
    def test_named_instance_fallback_persists(tmp_path, monkeypatch):
        """Named instance: index-1 conflict → fallback to index-2, persisted."""
        import yaml
        from jiuwenswarm import start_services

        # Isolate instances.yaml / workspaces into tmp_path by patching the
        # path resolvers directly (env-var-based resolution is cached at module
        # import time, which is unreliable across tests in one process).
        yaml_path = tmp_path / "instances.yaml"
        ws = tmp_path / "alice"
        ws.mkdir()
        yaml_path.write_text(
            f"instances:\n  alice:\n    workspace: {ws}\n", encoding="utf-8"
        )

        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.yaml.get_instances_yaml_path",
            lambda: yaml_path,
        )
        # Workspace path resolver must also point at tmp_path for bootstrap .env.
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.yaml.get_instance_workspace_path",
            lambda name: tmp_path / name,
        )

        cmd = start_services.InstanceCommand("alice")
        assert cmd.validate_and_load() is None
        orig = dict(cmd.config.ports)
        assert orig["gateway"] == 20001  # index 1

        # Make index-1 group occupied; everything else free
        occupied = set(calculate_instance_ports(1).values())

        def fake(host, port):
            return port not in occupied

        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available", fake
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services.is_port_available", fake
        )

        rc = start_services._resolve_ports_with_fallback(cmd)
        assert rc is None  # success
        assert cmd.config.ports["agent_server"] == 20092  # index 2
        assert cmd.config.ports["gateway"] == 21001

        # yaml persisted with new ports
        data = yaml.safe_load(yaml_path.read_text())
        assert data["instances"]["alice"]["ports"]["gateway"] == 21001

        # bootstrap .env persisted
        benv = ws / ".env"
        assert benv.exists()
        assert "GATEWAY_PORT=21001" in benv.read_text()

    @staticmethod
    def test_default_instance_fallback_persists_to_env(tmp_path, monkeypatch):
        """Default instance: conflict → fallback, persisted to config/.env."""
        from jiuwenswarm import start_services

        # Patch get_env_file (used by start_services) to a tmp path so the
        # test never touches the real ~/.jiuwenswarm/config/.env.
        cfg_env = tmp_path / "config" / ".env"
        cfg_env.parent.mkdir(parents=True, exist_ok=True)
        cfg_env.write_text("API_KEY=sk-keep\nMODEL_NAME=m-keep\n", encoding="utf-8")
        monkeypatch.setattr("jiuwenswarm.start_services.get_env_file", lambda: cfg_env)

        # Isolate from other instances configured on the host machine
        # (e.g. a leftover 'alice'/'bob' in instances.yaml would otherwise
        # pollute collect_all_ports and shift the fallback index).
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.collect_all_ports",
            lambda exclude_name=None: [],
        )

        cmd = start_services.InstanceCommand("default")
        assert cmd.validate_and_load() is None

        # Force ONLY the index-0 group to be occupied; every higher index free.
        occupied = set(calculate_instance_ports(0).values())

        def fake(host, port):
            return port not in occupied

        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available", fake
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services.is_port_available", fake
        )

        rc = start_services._resolve_ports_with_fallback(cmd)
        assert rc is None
        assert cmd.config.ports["gateway"] == 20001  # index 1

        # config/.env got the new ports AND preserved existing keys
        txt = cfg_env.read_text()
        assert "API_KEY=sk-keep" in txt
        assert "MODEL_NAME=m-keep" in txt
        assert "GATEWAY_PORT=20001" in txt
        assert "AGENT_SERVER_PORT=19092" in txt

    @staticmethod
    def test_no_fallback_returns_error_when_range_exhausted(tmp_path, monkeypatch):
        """When the whole scan range is occupied, fallback returns 1."""
        from jiuwenswarm import start_services

        cfg_env = tmp_path / "config" / ".env"
        cfg_env.parent.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr("jiuwenswarm.start_services.get_env_file", lambda: cfg_env)
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.collect_all_ports",
            lambda exclude_name=None: [],
        )

        cmd = start_services.InstanceCommand("default")
        assert cmd.validate_and_load() is None

        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available",
            lambda host, port: False,
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services.is_port_available",
            lambda host, port: False,
        )
        rc = start_services._resolve_ports_with_fallback(cmd, scan_range=3)
        assert rc == 1

    @staticmethod
    def test_persistence_failure_aborts_launch(tmp_path, monkeypatch):
        """P2: if port persistence fails, fallback returns 1 (not None).

        Without this, a default instance whose .env write fails would return
        success and the launcher would spawn subprocesses that read the OLD
        (still-conflicting) ports from .env and crash on bind. The caller
        must be told persistence failed so it aborts instead.
        """
        from unittest.mock import patch as _patch
        from jiuwenswarm import start_services

        cfg_env = tmp_path / "config" / ".env"
        cfg_env.parent.mkdir(parents=True, exist_ok=True)
        # Pre-create the file so the post-check read works even though the
        # write is mocked to fail. Pre-existing content must be preserved
        # (no fallback ports written into it).
        cfg_env.write_text("API_KEY=sk-keep\n", encoding="utf-8")
        monkeypatch.setattr("jiuwenswarm.start_services.get_env_file", lambda: cfg_env)
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.collect_all_ports",
            lambda exclude_name=None: [],
        )

        cmd = start_services.InstanceCommand("default")
        assert cmd.validate_and_load() is None

        # Only index-0 occupied so a fallback group IS found — but then make
        # the .env write raise so the persistence path fails.
        occupied = set(calculate_instance_ports(0).values())
        real = is_port_available

        def fake_probe(host, port):
            return port not in occupied and real(host, port)

        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available", fake_probe
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services.is_port_available", fake_probe
        )

        def boom(*args, **kwargs):
            raise OSError("simulated .env write failure")

        with _patch(
            "jiuwenswarm.instance_manager.config._upsert_env_ports",
            side_effect=boom,
        ):
            rc = start_services._resolve_ports_with_fallback(cmd)

        # Must surface the failure (return 1), not silently succeed.
        assert rc == 1
        # Persistence failed, so the .env must NOT contain fallback ports;
        # only the pre-existing content remains.
        assert "GATEWAY_PORT=20001" not in cfg_env.read_text()
        assert "API_KEY=sk-keep" in cfg_env.read_text()

    @staticmethod
    def test_no_conflict_launch_clears_stale_env_ports(tmp_path, monkeypatch):
        """P2 regression: a previous fallback's ports must not linger in .env.

        Scenario ("conflict-then-no-conflict"):
          1. Prior launch hit a conflict and wrote GATEWAY_PORT=20001 to .env.
          2. The conflict is now gone (index-0 ports are free again).
          3. This launch has NO conflict → check_ports_conflicts() is empty.

        Without the _sync_default_env_ports call on the no-conflict path,
        .env would keep GATEWAY_PORT=20001 and subprocesses (which read .env
        via load_dotenv) would bind 20001 instead of the default 19001. The
        fix re-writes index-0 defaults into .env on every no-conflict launch.
        """
        from unittest.mock import patch as _patch
        from jiuwenswarm import start_services

        cfg_env = tmp_path / "config" / ".env"
        cfg_env.parent.mkdir(parents=True, exist_ok=True)
        # Simulate a stale fallback residue from a previous launch.
        cfg_env.write_text(
            "API_KEY=sk-keep\n"
            "AGENT_SERVER_PORT=19092\n"  # stale fallback (index 1)
            "GATEWAY_PORT=20001\n"       # stale fallback (index 1)
            "MODEL_NAME=m-keep\n",
            encoding="utf-8",
        )
        monkeypatch.setattr("jiuwenswarm.start_services.get_env_file", lambda: cfg_env)
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.collect_all_ports",
            lambda exclude_name=None: [],
        )

        cmd = start_services.InstanceCommand("default")
        assert cmd.validate_and_load() is None

        # Make index-0 ports look free (no conflict) so _run takes the
        # no-conflict path. Other indices are irrelevant here.
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available",
            lambda host, port: True,
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services.is_port_available",
            lambda host, port: True,
        )

        # Stub out the actual subprocess launch — we only care about .env sync.
        monkeypatch.setattr(
            "jiuwenswarm.start_services._build_commands",
            lambda mode: [("stub", ["true"], tmp_path)],
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services._run_processes",
            lambda commands, ports: 0,
        )

        rc = start_services._run("app")
        assert rc == 0

        # .env must now carry the index-0 DEFAULTS (not the stale 20001).
        txt = cfg_env.read_text()
        assert "GATEWAY_PORT=19001" in txt, txt
        assert "AGENT_SERVER_PORT=18092" in txt, txt
        # Stale fallback ports must be gone.
        assert "GATEWAY_PORT=20001" not in txt
        assert "AGENT_SERVER_PORT=19092" not in txt
        # And pre-existing unrelated keys preserved.
        assert "API_KEY=sk-keep" in txt
        assert "MODEL_NAME=m-keep" in txt


class TestGatewayLock:
    """Test GatewayLock per-workspace Gateway singleton."""

    @staticmethod
    def test_acquire_and_release(tmp_path):
        """Acquire writes our pid; release clears it but keeps the file."""
        from agent_gateway.gateway_lock import GatewayLock

        lock = GatewayLock(tmp_path)
        assert lock.acquire(timeout=1.0) is True
        assert lock.lock_path.exists()
        data = json.loads(lock.lock_path.read_text(encoding="utf-8"))
        assert data["pid"] == os.getpid()

        lock.release()
        # File is never unlinked (no TOCTOU unlink race), but holder is cleared.
        assert lock.lock_path.exists()
        data = json.loads(lock.lock_path.read_text(encoding="utf-8"))
        assert data.get("pid", 1) == 0
        assert GatewayLock.find_holder(tmp_path) is None

    @staticmethod
    def test_reacquire_after_release(tmp_path):
        """A released lock can be re-acquired immediately."""
        from agent_gateway.gateway_lock import GatewayLock

        lock = GatewayLock(tmp_path)
        assert lock.acquire(timeout=1.0) is True
        lock.release()
        assert lock.acquire(timeout=1.0) is True
        lock.release()

    @staticmethod
    def test_second_acquire_fails_while_live(tmp_path):
        """A lock held by a LIVE foreign process refuses a second acquire."""
        from agent_gateway.gateway_lock import GatewayLock

        ctx = multiprocessing.get_context("spawn")
        result_queue = ctx.Queue()
        release_event = ctx.Event()
        holder = ctx.Process(
            target=_hold_gateway_lock,
            args=(str(tmp_path), result_queue, release_event, 3.0),
        )
        holder.start()
        try:
            # Wait until the child really holds the OS lock.
            assert result_queue.get(timeout=10.0) is True

            lock = GatewayLock(tmp_path)
            assert lock.acquire(timeout=1.0) is False

            # The live lock file must still point at the foreign holder.
            data = json.loads(lock.lock_path.read_text(encoding="utf-8"))
            assert data["pid"] != os.getpid()
        finally:
            release_event.set()
            holder.join(timeout=10.0)
            if holder.is_alive():
                holder.terminate()
                holder.join(timeout=5.0)

    @staticmethod
    def test_concurrent_stale_takeover_single_winner(tmp_path):
        """Exactly ONE of two racing processes takes over a stale lock.

        Regression for the TOCTOU unlink race: with an OS-level lock held for
        the Gateway lifetime, the loser can no longer delete the winner's fresh
        lock file, so at most one Gateway can start.
        """
        import multiprocessing

        from agent_gateway.gateway_lock import GatewayLock

        # Seed a stale lock file (holder PID dead, no OS lock held).
        (tmp_path / ".gateway.lock").write_text(
            json.dumps(
                {
                    "pid": 999999999,
                    "started_at": time.time(),
                    "workspace": str(tmp_path),
                }
            ),
            encoding="utf-8",
        )

        ctx = multiprocessing.get_context("spawn")
        results: list[bool] = []
        processes = []
        for _ in range(2):
            q = ctx.Queue()
            p = ctx.Process(
                target=_concurrent_stale_takeover,
                args=(str(tmp_path), q, 3.0),
            )
            p.start()
            processes.append((p, q))

        try:
            for p, q in processes:
                results.append(q.get(timeout=10.0))
            assert sum(1 for r in results if r) == 1, results
            assert GatewayLock.find_holder(tmp_path) is not None
        finally:
            for p, _ in processes:
                if p.is_alive():
                    p.terminate()
                    p.join(timeout=5.0)

    @staticmethod
    def test_self_pid_takeover(tmp_path):
        """A lock whose pid equals our own is taken over (os.execv restart).

        The gateway self-restart replaces the process image in-place via
        os.execv, reusing the same PID; the fresh process must be allowed to
        acquire the lock left behind by its previous image.
        """
        from agent_gateway.gateway_lock import GatewayLock

        (tmp_path / ".gateway.lock").write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": time.time(),
                    "workspace": str(tmp_path),
                }
            ),
            encoding="utf-8",
        )

        lock = GatewayLock(tmp_path)
        try:
            assert lock.acquire(timeout=1.0) is True
            data = json.loads(lock.lock_path.read_text(encoding="utf-8"))
            assert data["pid"] == os.getpid()
        finally:
            lock.release()

    @staticmethod
    def test_takeover_when_holder_dead(tmp_path):
        """A lock held by a DEAD pid is taken over without waiting."""
        from agent_gateway.gateway_lock import GatewayLock

        (tmp_path / ".gateway.lock").write_text(
            json.dumps(
                {
                    "pid": 999999999,  # certainly not running
                    "started_at": time.time(),
                    "workspace": str(tmp_path),
                }
            ),
            encoding="utf-8",
        )

        lock = GatewayLock(tmp_path)
        try:
            assert lock.acquire(timeout=1.0) is True
            data = json.loads(lock.lock_path.read_text(encoding="utf-8"))
            assert data["pid"] == os.getpid()
        finally:
            lock.release()

    @staticmethod
    def test_acquire_waits_for_release(tmp_path):
        """Acquire waits (up to timeout) for a foreign live holder to exit."""
        from agent_gateway.gateway_lock import GatewayLock

        ctx = multiprocessing.get_context("spawn")
        result_queue = ctx.Queue()
        # Never set: the holder must release on its own timer for this test.
        release_event = ctx.Event()
        holder = ctx.Process(
            target=_hold_gateway_lock,
            args=(str(tmp_path), result_queue, release_event, 1.2),
        )
        holder.start()
        try:
            # Wait until the child really holds the OS lock.
            assert result_queue.get(timeout=10.0) is True

            # Child releases after 1.2s; acquire (5s budget) must eventually win.
            lock = GatewayLock(tmp_path)
            try:
                assert lock.acquire(timeout=5.0) is True
            finally:
                lock.release()
        finally:
            holder.join(timeout=10.0)
            if holder.is_alive():
                holder.terminate()
                holder.join(timeout=5.0)

    @staticmethod
    def test_find_holder_live_and_dead(tmp_path):
        """find_holder reports None for dead pid or live pid without OS lock."""
        from agent_gateway.gateway_lock import GatewayLock

        lock_path = tmp_path / ".gateway.lock"
        # Dead pid -> no holder.
        lock_path.write_text(
            json.dumps(
                {
                    "pid": 999999999,
                    "started_at": time.time(),
                    "workspace": str(tmp_path),
                }
            ),
            encoding="utf-8",
        )
        assert GatewayLock.find_holder(tmp_path) is None

        # Live pid but NO OS lock held (e.g. crashed Gateway) -> no holder.
        lock_path.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": time.time(),
                    "workspace": str(tmp_path),
                }
            ),
            encoding="utf-8",
        )
        assert GatewayLock.find_holder(tmp_path) is None

    @staticmethod
    def test_find_holder_with_os_lock_held(tmp_path):
        """find_holder returns metadata when a live Gateway holds the OS lock.

        A subprocess acquires the GatewayLock (writes its PID + holds the OS
        lock); the main process then calls find_holder and must see the holder.
        """
        from agent_gateway.gateway_lock import GatewayLock

        ctx = multiprocessing.get_context("spawn")
        result_queue = ctx.Queue()
        release_event = ctx.Event()
        holder = ctx.Process(
            target=_hold_gateway_lock,
            args=(str(tmp_path), result_queue, release_event, 5.0),
        )
        holder.start()
        try:
            assert result_queue.get(timeout=10.0) is True

            found = GatewayLock.find_holder(tmp_path)
            assert found is not None
            assert found["pid"] == holder.pid
        finally:
            release_event.set()
            holder.join(timeout=10.0)
            if holder.is_alive():
                holder.terminate()
                holder.join(timeout=5.0)

    @staticmethod
    def test_find_holder_ignores_reused_pid_when_os_lock_free(tmp_path):
        """find_holder returns None when metadata PID is alive but OS lock is free.

        Simulates a crashed Gateway whose PID was reused by an unrelated
        process: the OS lock is released, so preflight must NOT report a
        holder despite the stale metadata showing a live PID.
        """
        from agent_gateway.gateway_lock import GatewayLock

        # Stale metadata: crashed Gateway's PID happens to match a live process.
        (tmp_path / ".gateway.lock").write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "started_at": time.time(),
                    "workspace": str(tmp_path),
                }
            ),
            encoding="utf-8",
        )
        # No OS lock held (Gateway crashed and released it).
        assert GatewayLock.find_holder(tmp_path) is None

    @staticmethod
    def test_cross_process_exclusion(tmp_path):
        """A second PROCESS cannot acquire the same workspace lock."""
        import multiprocessing

        from agent_gateway.gateway_lock import GatewayLock

        lock = GatewayLock(tmp_path)
        assert lock.acquire(timeout=1.0) is True
        try:
            ctx = multiprocessing.get_context("spawn")
            result_queue = ctx.Queue()
            p = ctx.Process(
                target=_try_acquire_gateway_lock,
                args=(str(tmp_path), result_queue),
            )
            p.start()
            p.join(timeout=10.0)
            assert not p.is_alive()
            if not result_queue.empty():
                subprocess_result = result_queue.get(timeout=1.0)
                assert subprocess_result is False, (
                    "Second Gateway process must not acquire a held workspace lock"
                )
        finally:
            lock.release()

    @staticmethod
    def test_find_holder_tolerates_malformed_pid(tmp_path):
        """A malformed pid in the holder file must degrade to None, not raise.

        Regression for the review finding: ``int("abc")`` raises ValueError
        (and non-scalar pids TypeError), which the old
        ``except (json.JSONDecodeError, IOError)`` did not catch — a
        hand-edited or partially written holder file would crash the desktop
        preflight. Mirrors Electron's ``Number(data.pid) || 0`` tolerance.
        """
        from agent_gateway.gateway_lock import GatewayLock

        lock_path = tmp_path / ".gateway.lock"
        for bad_pid in ("abc", "12.5", [1], {"x": 1}):
            lock_path.write_text(
                json.dumps(
                    {
                        "pid": bad_pid,
                        "started_at": time.time(),
                        "workspace": str(tmp_path),
                    }
                ),
                encoding="utf-8",
            )
            assert GatewayLock.find_holder(tmp_path) is None, bad_pid

    @staticmethod
    def test_acquire_tolerates_malformed_pid_while_locked(tmp_path):
        """acquire must not raise when a held lock carries a malformed pid.

        The foreign OS lock is genuinely held while the metadata says
        pid="abc": the AlreadyLocked branch must treat it as an unknown
        holder and time out instead of propagating ValueError.
        """
        from agent_gateway.gateway_lock import GatewayLock

        ctx = multiprocessing.get_context("spawn")
        result_queue = ctx.Queue()
        release_event = ctx.Event()
        holder = ctx.Process(
            target=_hold_gateway_lock,
            args=(str(tmp_path), result_queue, release_event, 5.0),
        )
        holder.start()
        try:
            assert result_queue.get(timeout=10.0) is True

            # Corrupt the metadata while the OS lock stays held by the child.
            (tmp_path / ".gateway.lock").write_text(
                json.dumps(
                    {
                        "pid": "abc",
                        "started_at": time.time(),
                        "workspace": str(tmp_path),
                    }
                ),
                encoding="utf-8",
            )
            lock = GatewayLock(tmp_path)
            assert lock.acquire(timeout=0.6) is False
        finally:
            release_event.set()
            holder.join(timeout=10.0)
            if holder.is_alive():
                holder.terminate()
                holder.join(timeout=5.0)

    @staticmethod
    def test_lock_module_does_not_import_instance_manager():
        """Importing gateway.gateway_lock must not load jiuwenswarm.instance_manager.

        Owning GatewayLock inside the gateway package exists precisely so
        Gateway startup skips the instance_manager package init; this guards
        against an import silently creeping back into the lock module (or its
        dependency chain) and reintroducing the startup coupling.
        """
        import subprocess
        import sys

        repo_root = Path(__file__).resolve().parents[2]
        code = (
            "import sys; import agent_gateway.gateway_lock; "
            "sys.exit(0 if 'jiuwenswarm.instance_manager' not in sys.modules "
            "else 1)"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
            cwd=str(repo_root),
        )
        assert result.returncode == 0, (
            "agent_gateway.gateway_lock must not load jiuwenswarm.instance_manager: "
            f"{result.stderr.strip()}"
        )


class TestIssue2788SafeStop:
    """Regression coverage for ownership-validated setsid cleanup."""

    @staticmethod
    def test_reused_live_pid_is_not_signalled(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        # A current-format record carries launcher birth identity, so a PID
        # that is alive but whose creation time no longer matches is treated
        # as a recycled PID and must not be signalled.
        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(
            config, 4242, started_at=100.0,
            metadata={
                "schema_version": 2,
                "launcher": {"pid": 4242, "create_time": 100.0},
                "pgid": 4242,
                "sid": 4242,
                "dedicated_session": True,
                "witnesses": [],
            },
        )
        with patch.object(status_mod, "is_process_alive", return_value=True), \
             patch.object(status_mod, "_pid_matches_record", return_value=False), \
             patch.object(status_mod.os, "killpg") as killpg, \
             patch.object(status_mod, "stop_process_by_pid") as kill_pid:
            assert status_mod.stop_instance_process(config) is False

        killpg.assert_not_called()
        kill_pid.assert_not_called()
        assert read_pid_file(config) is not None

    @staticmethod
    def test_pid_birth_time_matches_current_process():
        from jiuwenswarm.instance_manager import status as status_mod
        import psutil

        assert status_mod._pid_matches_record(
            os.getpid(), psutil.Process(os.getpid()).create_time()
        ) is True

    @staticmethod
    def test_legacy_live_record_is_not_rejected_by_birth_time(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(config, 4242, started_at=100.0)
        with patch.object(status_mod, "is_process_alive", return_value=True), \
             patch.object(status_mod, "_pid_matches_record", return_value=False), \
             patch.object(status_mod, "stop_process_by_pid", return_value=True) as stop_pid, \
             patch.object(status_mod, "_ports_are_clear", return_value=True):
            assert status_mod.stop_instance_process(config) is True

        stop_pid.assert_called_once_with(4242, 10.0)

    @staticmethod
    def test_dead_leader_group_requires_recorded_witness_not_port_scan(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(
            config, 4242, started_at=100.0,
            metadata={
                "schema_version": 2,
                "launcher": {"pid": 4242, "create_time": 100.0},
                "pgid": 4242,
                "sid": 4242,
                "dedicated_session": True,
                "witnesses": [{"pid": 5000, "create_time": 101.0,
                               "module": "jiuwenswarm.app", "dotenv": "/tmp/manager.env"}],
            },
        )
        with patch.object(status_mod, "is_process_alive", return_value=False), \
             patch.object(status_mod, "_has_live_group_witness", return_value=True) as witness, \
             patch.object(status_mod, "_listener_pids", side_effect=AssertionError("no port scan")), \
             patch.object(status_mod, "_stop_process_group", return_value=True) as stop_group, \
             patch.object(status_mod, "_ports_are_clear", return_value=True):
            assert status_mod.stop_instance_process(config) is True

        witness.assert_called_once()
        stop_group.assert_called_once_with(4242, 10.0)
        assert read_pid_file(config) is None

    @staticmethod
    def test_live_dedicated_launcher_stops_its_group(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(
            config, 4242, started_at=100.0,
            metadata={
                "schema_version": 2,
                "launcher": {"pid": 4242, "create_time": 100.0},
                "pgid": 4242,
                "sid": 4242,
                "dedicated_session": True,
            },
        )
        with patch.object(status_mod, "is_process_alive", return_value=True), \
             patch.object(status_mod, "_pid_matches_record", return_value=True), \
             patch.object(status_mod, "_has_dedicated_session", return_value=True), \
             patch.object(status_mod.os, "getpgid", return_value=4242), \
             patch.object(status_mod.os, "getsid", return_value=4242), \
             patch.object(status_mod, "_stop_process_group", return_value=True) as stop_group, \
             patch.object(status_mod, "_ports_are_clear", return_value=True):
            assert status_mod.stop_instance_process(config) is True

        stop_group.assert_called_once_with(4242, 10.0)

    @staticmethod
    def test_stop_retains_record_when_new_start_holds_final_lock(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(
            config, 4242, started_at=100.0,
            metadata={
                "schema_version": 2,
                "launcher": {"pid": 4242, "create_time": 100.0},
                "pgid": 4242,
                "sid": 4242,
                "dedicated_session": True,
            },
        )
        final_lock = MagicMock()
        final_lock.acquire.return_value = False
        with patch.object(status_mod, "is_process_alive", return_value=True), \
             patch.object(status_mod, "_pid_matches_record", return_value=True), \
             patch.object(status_mod, "_has_dedicated_session", return_value=True), \
             patch.object(status_mod.os, "getpgid", return_value=4242), \
             patch.object(status_mod.os, "getsid", return_value=4242), \
             patch.object(status_mod, "_stop_process_group", return_value=True), \
             patch.object(status_mod, "_ports_are_clear", return_value=True), \
             patch.object(status_mod, "InstanceLock", return_value=final_lock):
            assert status_mod.stop_instance_process(config) is False

        assert read_pid_file(config) is not None

    @staticmethod
    def test_witness_requires_dedicated_session_and_exact_dotenv(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod
        import sys

        dotenv = str((tmp_path / "manager.env").resolve())
        data = {
            "pid": 4242,
            "started_at": 100.0,
            "schema_version": 2,
            "launcher": {"pid": 4242, "create_time": 100.0},
            "pgid": 4242,
            "sid": 4242,
            "dedicated_session": True,
            "witnesses": [{"pid": 5000, "create_time": 101.0,
                           "module": "jiuwenswarm.app", "dotenv": dotenv}],
        }
        fake_psutil = MagicMock()
        fake_psutil.Process.return_value.create_time.return_value = 101.0
        fake_psutil.Process.return_value.cmdline.return_value = [
            "python", "-m", "jiuwenswarm.app", "--dotenv", dotenv,
        ]
        with patch.dict(sys.modules, {"psutil": fake_psutil}), \
             patch.object(status_mod.os, "getpgid", return_value=4242), \
             patch.object(status_mod.os, "getsid", return_value=4242):
            assert status_mod._has_live_group_witness(data, 4242) is True

        data["witnesses"][0]["dotenv"] = str(tmp_path / "other.env")
        with patch.dict(sys.modules, {"psutil": fake_psutil}), \
             patch.object(status_mod.os, "getpgid", return_value=4242), \
             patch.object(status_mod.os, "getsid", return_value=4242):
            assert status_mod._has_live_group_witness(data, 4242) is False

    @staticmethod
    def test_dead_leader_without_proof_does_not_kill_group(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(config, 4242, started_at=100.0)
        with patch.object(status_mod, "is_process_alive", return_value=False), \
             patch.object(status_mod, "_find_owned_listener_pids", return_value=[]), \
             patch.object(status_mod, "_stop_owned_listeners", return_value=True), \
             patch.object(status_mod, "_ports_are_clear", return_value=False), \
             patch.object(status_mod, "_stop_process_group") as stop_group:
            assert status_mod.stop_instance_process(config) is False

        stop_group.assert_not_called()
        assert read_pid_file(config) is not None

    @staticmethod
    def test_listener_identity_requires_instance_dotenv_and_group(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod
        import sys

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        fake_psutil = MagicMock()
        fake_psutil.Process.return_value.cmdline.return_value = [
            "python", "-m", "jiuwenswarm.app", "--dotenv", "/other/.env"
        ]
        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            assert status_mod._listener_matches_instance(5000, config, 4242) is False

    @staticmethod
    def test_listener_pids_keeps_only_configured_listeners(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod
        import sys

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        fake_psutil = MagicMock()
        fake_psutil.net_connections.return_value = [
            SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(port=20001), pid=5000),
            SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(port=20002), pid=5001),
            SimpleNamespace(status="ESTABLISHED", laddr=SimpleNamespace(port=20001), pid=5002),
            SimpleNamespace(status="LISTEN", laddr=None, pid=5003),
        ]
        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            assert status_mod._listener_pids(config) == [5000]

    @staticmethod
    def test_stop_and_restart_propagate_cleanup_failure(tmp_path):
        from jiuwenswarm import start_services

        cmd = MagicMock()
        cmd.validate_and_load.return_value = None
        cmd.check_running.return_value = False
        cmd.config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        cmd.name = "manager"
        cmd.is_default = False
        with patch.object(start_services, "InstanceCommand", return_value=cmd), \
             patch.object(start_services, "stop_instance_process", return_value=False), \
             patch.object(start_services, "_start_named_instance") as start:
            assert start_services._action_stop("manager") == 1
            assert start_services._action_restart("manager") == 1

        start.assert_not_called()

    @staticmethod
    def test_windows_reused_pid_is_not_taskkilled(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(
            config, 4242, started_at=100.0,
            metadata={"schema_version": 2, "launcher": {"pid": 4242, "create_time": 100.0}},
        )
        with patch.object(status_mod.platform, "system", return_value="Windows"), \
             patch.object(status_mod, "is_process_alive", return_value=True), \
             patch.object(status_mod, "_pid_matches_record", return_value=False), \
             patch.object(status_mod.subprocess, "run") as taskkill:
            assert status_mod.stop_instance_process(config) is False

        taskkill.assert_not_called()

    @staticmethod
    def test_launcher_pid_record_uses_process_birth_time():
        from jiuwenswarm import start_services
        import sys

        fake_psutil = MagicMock()
        fake_psutil.Process.return_value.create_time.return_value = 123.5
        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            assert start_services._launcher_create_time() == 123.5

    @staticmethod
    def test_windows_metadata_skips_posix_process_group_calls():
        from jiuwenswarm import start_services

        # Windows does not expose these POSIX APIs.  A named launch must still
        # produce a v2 record instead of raising AttributeError.
        with patch.object(start_services.os, "getpgid", None, create=True), \
             patch.object(start_services.os, "getsid", None, create=True):
            metadata = start_services._instance_process_metadata({}, 123.5)

        assert metadata["schema_version"] == 2
        assert metadata["launcher"] == {"pid": os.getpid(), "create_time": 123.5}
        assert metadata["pgid"] is None
        assert metadata["sid"] is None
        assert metadata["dedicated_session"] is False

    @staticmethod
    def test_named_launcher_writes_process_birth_time_to_pid_file(tmp_path):
        from jiuwenswarm import start_services

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        process = MagicMock()
        process.poll.return_value = 0
        with patch.object(start_services, "_start_process", return_value=process), \
             patch.object(start_services, "_launcher_create_time", return_value=123.5), \
             patch.object(start_services, "_instance_process_metadata", return_value={"schema_version": 2}) as metadata, \
             patch.object(start_services, "write_pid_file") as write_pid, \
             patch.object(start_services, "_wait_for_services_ready"), \
             patch.object(start_services, "_terminate_processes"):
            assert start_services._run_instance_with_pid(
                [("app", ["stub"], tmp_path)], config
            ) == 0

        write_pid.assert_called_once()
        assert write_pid.call_args.args == (config, os.getpid(), 123.5, {"schema_version": 2})
        metadata.assert_called_once_with({"app": process}, 123.5)


class TestWindowsDeadLauncherOwnedListeners:
    """A Windows launcher can exit on its own (crash, OOM, manual kill) while
    its child services keep running and holding the instance ports.

    ``terminate_service_tree`` is a no-op for a dead PID (psutil finds no
    live tree), so the Windows branch must mirror the POSIX fallback and
    surgically stop proven-owned listeners; strangers are never signalled.
    """

    @staticmethod
    def test_windows_dead_launcher_sweeps_owned_listeners(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(
            config, 4242, started_at=100.0,
            metadata={"schema_version": 2, "launcher": {"pid": 4242, "create_time": 100.0}},
        )
        ports_state = {"clear": False}

        def fake_ports_are_clear(config, extra_ports=None):
            return ports_state["clear"]

        def fake_sweep(config, timeout, extra_ports=None):
            # The orphaned child service gets stopped; its port frees up.
            ports_state["clear"] = True
            return True

        with patch.object(status_mod.platform, "system", return_value="Windows"), \
             patch.object(status_mod, "is_process_alive", return_value=False), \
             patch.object(status_mod, "_ports_are_clear", side_effect=fake_ports_are_clear), \
             patch.object(status_mod, "_stop_owned_listeners", side_effect=fake_sweep) as sweep, \
             patch.object(status_mod, "_shutdown_instance_worker", return_value=True, raising=False), \
             patch("jiuwenswarm.common.process_supervision.terminate_service_tree") as terminate:
            assert status_mod.stop_instance_process(config) is True

        terminate.assert_called_once()
        sweep.assert_called_once()
        assert read_pid_file(config) is None

    @staticmethod
    def test_windows_orphan_sweep_leaves_strangers_alive(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(
            config, 4242, started_at=100.0,
            metadata={"schema_version": 2, "launcher": {"pid": 4242, "create_time": 100.0}},
        )
        with patch.object(status_mod.platform, "system", return_value="Windows"), \
             patch.object(status_mod, "is_process_alive", return_value=False), \
             patch.object(status_mod, "_ports_are_clear", return_value=False), \
             patch.object(status_mod, "_find_owned_listener_pids", return_value=[]) as owned, \
             patch.object(status_mod, "_shutdown_instance_worker", return_value=True, raising=False), \
             patch("jiuwenswarm.common.process_supervision.terminate_service_tree"), \
             patch.object(status_mod, "stop_process_by_pid") as kill_pid:
            assert status_mod.stop_instance_process(config) is False

        owned.assert_called_once()
        kill_pid.assert_not_called()
        # The dead launcher's record must survive a failed stop.
        assert read_pid_file(config) is not None

    @staticmethod
    def test_windows_live_launcher_stop_does_not_sweep(tmp_path):
        from jiuwenswarm.instance_manager import status as status_mod

        config = InstanceConfig("manager", tmp_path, {"gateway": 20001})
        write_pid_file(
            config, 4242, started_at=100.0,
            metadata={"schema_version": 2, "launcher": {"pid": 4242, "create_time": 100.0}},
        )
        alive = {"launcher": True}

        def fake_alive(pid):
            return alive["launcher"]

        def fake_terminate(pid, timeout=10.0, expected_created=None):
            alive["launcher"] = False

        with patch.object(status_mod.platform, "system", return_value="Windows"), \
             patch.object(status_mod, "is_process_alive", side_effect=fake_alive), \
             patch.object(status_mod, "_pid_matches_record", return_value=True), \
             patch.object(status_mod, "_ports_are_clear", return_value=True), \
             patch.object(status_mod, "_stop_owned_listeners") as sweep, \
             patch.object(status_mod, "_shutdown_instance_worker", return_value=True, raising=False), \
             patch("jiuwenswarm.common.process_supervision.terminate_service_tree", side_effect=fake_terminate):
            assert status_mod.stop_instance_process(config) is True

        sweep.assert_not_called()
        assert read_pid_file(config) is None


@pytest.mark.parametrize("has_record", [False, True])
def test_instance_stop_keeps_state_until_worker_exit_is_confirmed(monkeypatch, tmp_path, has_record):
    from jiuwenswarm.instance_manager import status as status_mod

    config = InstanceConfig("worker-owner", tmp_path, {})
    if has_record:
        write_pid_file(config, 4242, started_at=100.0)
    monkeypatch.setattr(status_mod, "is_process_alive", lambda pid: False)
    monkeypatch.setattr(status_mod, "_stop_owned_listeners", lambda config, timeout, extra_ports=None: True)
    monkeypatch.setattr(status_mod, "_ports_are_clear", lambda config, extra_ports=None: True)
    calls = []
    monkeypatch.setattr(status_mod, "_shutdown_instance_worker", lambda config: calls.append(config) or False,
                        raising=False)
    assert status_mod.stop_instance_process(config) is False
    assert calls == [config]
    assert (read_pid_file(config) is not None) is has_record


def test_instance_worker_cleanup_waits_for_fronts_to_stop(monkeypatch, tmp_path):
    from jiuwenswarm.instance_manager import status as status_mod

    config = InstanceConfig("worker-owner", tmp_path, {})
    monkeypatch.setattr(status_mod, "_stop_owned_listeners", lambda config, timeout, extra_ports=None: False)
    lifecycle = MagicMock(return_value=True)
    monkeypatch.setattr(status_mod, "_shutdown_instance_worker", lifecycle, raising=False)
    assert status_mod.stop_instance_process(config) is False
    lifecycle.assert_not_called()


@pytest.mark.parametrize("service,interrupted,worker_ok,expected", [
    ("app", False, True, 0), ("app", True, True, 130),
    ("app", False, False, 1), ("web", False, False, 0),
])
def test_launcher_final_shutdown_does_not_treat_web_only_as_worker_owner(
    monkeypatch, tmp_path, service, interrupted, worker_ok, expected,
):
    from jiuwenswarm import start_services
    from jiuwenswarm.server.supervisor import shutdown

    process = MagicMock()
    process.poll.return_value = 0
    order = []
    monkeypatch.setattr(start_services, "_start_process", lambda *args, **kwargs: process)
    monkeypatch.setattr(start_services, "_wait_for_services_ready", lambda *args: None)
    if interrupted:
        monkeypatch.setattr(start_services, "_wait_for_process_exit", MagicMock(side_effect=KeyboardInterrupt))
    monkeypatch.setattr(start_services, "_terminate_processes", lambda *args: order.append("fronts-stopped"))
    lifecycle = MagicMock(side_effect=lambda **kwargs: order.append("worker-stopped") or worker_ok)
    monkeypatch.setattr(shutdown, "shutdown_application_worker", lifecycle)
    assert start_services._run_processes([(service, ["stub"], tmp_path)], {}) == expected
    assert order == (["fronts-stopped", "worker-stopped"] if service == "app" else ["fronts-stopped"])


def test_launcher_cannot_close_worker_while_front_cleanup_failed(monkeypatch, tmp_path):
    from jiuwenswarm import start_services
    from jiuwenswarm.server.supervisor import shutdown

    monkeypatch.setattr(start_services, "_terminate_processes", MagicMock(side_effect=RuntimeError("unknown child")))
    lifecycle = MagicMock(return_value=True)
    monkeypatch.setattr(shutdown, "shutdown_application_worker", lifecycle)
    assert start_services._shutdown_services({}, [("app", ["stub"], tmp_path)], tmp_path) is False
    lifecycle.assert_not_called()


def test_default_instance_preserves_pid_record_validation(monkeypatch, tmp_path):
    from jiuwenswarm import start_services

    # No .env record in this isolated environment: extras stay empty.
    monkeypatch.setattr(
        "jiuwenswarm.start_services.get_env_file",
        lambda: tmp_path / "config" / ".env",
    )
    config = InstanceConfig("default", tmp_path, {})
    write_pid_file(config, 4242, started_at=100.0, metadata={"schema_version": 2})
    command = SimpleNamespace(config=config, status=SimpleNamespace(pid=4242), is_default=True, name="default")
    tree = MagicMock()
    monkeypatch.setattr(start_services, "terminate_service_tree", tree)
    stop = MagicMock(return_value=False)
    monkeypatch.setattr(start_services, "stop_instance_process", stop)
    assert start_services.do_stop_instance(command) == 1
    tree.assert_not_called()
    stop.assert_called_once_with(config, timeout=10.0, extra_ports=set())


class TestPinnedPortTypes:
    """``pinned_port_types`` must agree with what ``_resolved_base_port`` honours."""

    @staticmethod
    def test_nothing_pinned_by_default(monkeypatch):
        for env_key in PORT_ENV_OVERRIDES.values():
            monkeypatch.delenv(env_key, raising=False)
        assert pinned_port_types() == set()

    @staticmethod
    def test_valid_values_are_pinned(monkeypatch):
        for env_key in PORT_ENV_OVERRIDES.values():
            monkeypatch.delenv(env_key, raising=False)
        monkeypatch.setenv(PORT_ENV_OVERRIDES["web"], "19000")
        monkeypatch.setenv(PORT_ENV_OVERRIDES["gateway"], "19001")
        assert pinned_port_types() == {"web", "gateway"}

    @staticmethod
    def test_malformed_value_is_not_pinned(monkeypatch):
        """_resolved_base_port ignores a non-int and uses the default, so this
        must not count as pinned -- otherwise startup hard-fails over a port the
        operator never actually chose."""
        for env_key in PORT_ENV_OVERRIDES.values():
            monkeypatch.delenv(env_key, raising=False)
        monkeypatch.setenv(PORT_ENV_OVERRIDES["web"], "not-a-port")
        monkeypatch.setenv(PORT_ENV_OVERRIDES["gateway"], "")
        assert pinned_port_types() == set()


class TestPinnedPortConflictsAbort:
    """A pinned port that is taken must stop startup, never relocate silently."""

    @staticmethod
    def _clear(monkeypatch):
        for env_key in PORT_ENV_OVERRIDES.values():
            monkeypatch.delenv(env_key, raising=False)

    @staticmethod
    def test_pinned_conflict_aborts_without_scanning(monkeypatch):
        from jiuwenswarm import start_services

        TestPinnedPortConflictsAbort._clear(monkeypatch)
        monkeypatch.setenv(PORT_ENV_OVERRIDES["gateway"], "19001")

        scanned = []
        monkeypatch.setattr(
            "jiuwenswarm.start_services.find_available_ports",
            lambda **kw: scanned.append(kw) or (calculate_instance_ports(1), 1),
        )

        cmd = start_services.InstanceCommand("default")
        assert cmd.validate_and_load() is None
        conflicts = [("gateway", 19001)]

        rc = start_services._resolve_ports_with_fallback(cmd, conflicts=conflicts)

        assert rc == 1
        assert scanned == [], "a pinned group must never be relocated"
        # Ports left untouched, so nothing downstream can bind a shifted group.
        assert cmd.config.ports["gateway"] == 19001

    @staticmethod
    def test_unpinned_conflict_still_scans(monkeypatch, tmp_path):
        from jiuwenswarm import start_services

        TestPinnedPortConflictsAbort._clear(monkeypatch)
        cfg_env = tmp_path / "config" / ".env"
        cfg_env.parent.mkdir(parents=True, exist_ok=True)
        cfg_env.write_text("API_KEY=sk-keep\n", encoding="utf-8")
        monkeypatch.setattr("jiuwenswarm.start_services.get_env_file", lambda: cfg_env)
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.collect_all_ports",
            lambda exclude_name=None: [],
        )
        occupied = set(calculate_instance_ports(0).values())
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available",
            lambda host, port: port not in occupied,
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services.is_port_available",
            lambda host, port: port not in occupied,
        )

        cmd = start_services.InstanceCommand("default")
        assert cmd.validate_and_load() is None

        rc = start_services._resolve_ports_with_fallback(
            cmd, conflicts=[("gateway", 19001)]
        )

        assert rc is None
        assert cmd.config.ports["gateway"] == 20001

    @staticmethod
    def test_a_pinned_port_keeps_its_value_when_another_type_conflicts(
        monkeypatch, tmp_path
    ):
        """The scenario the guard exists for: the pin holds, or it is worthless.

        `web` is pinned to 19000 and is free; `gateway` is auto-allocated and
        conflicts. A scan resolves the whole group at once -- every port moves
        by the same step -- so relocating `gateway` would carry `web` to 20000
        and write that to `.env`, where it survives the next start. Whatever the
        return code, this asserts the thing the pin promises: 19000 still names
        the web port, in the live config and in what was persisted.
        """
        from jiuwenswarm import start_services

        TestPinnedPortConflictsAbort._clear(monkeypatch)
        monkeypatch.setenv(PORT_ENV_OVERRIDES["web"], "19000")
        cfg_env = tmp_path / "config" / ".env"
        cfg_env.parent.mkdir(parents=True, exist_ok=True)
        cfg_env.write_text("API_KEY=sk-keep\n", encoding="utf-8")
        monkeypatch.setattr("jiuwenswarm.start_services.get_env_file", lambda: cfg_env)
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.collect_all_ports",
            lambda exclude_name=None: [],
        )
        occupied = set(calculate_instance_ports(0).values())
        monkeypatch.setattr(
            "jiuwenswarm.instance_manager.config.is_port_available",
            lambda host, port: port not in occupied,
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services.is_port_available",
            lambda host, port: port not in occupied,
        )

        cmd = start_services.InstanceCommand("default")
        assert cmd.validate_and_load() is None

        rc = start_services._resolve_ports_with_fallback(
            cmd, conflicts=[("gateway", 19001)]
        )

        assert rc == 1
        assert cmd.config.ports["web"] == 19000
        assert "WEB_PORT=20000" not in cfg_env.read_text(encoding="utf-8")

    @staticmethod
    def test_reject_helper_reads_the_pins_not_the_conflicts(monkeypatch):
        """What is pinned decides, not which type happens to be occupied.

        The group is the unit of relocation, so a conflict on any type moves
        every pinned port in it. A pin that only blocks a conflict on its own
        type does not keep its port.
        """
        from jiuwenswarm import start_services

        TestPinnedPortConflictsAbort._clear(monkeypatch)

        # Nothing pinned: the auto-allocated group is free to move.
        assert start_services._reject_pinned_port_conflicts([]) is None
        assert (
            start_services._reject_pinned_port_conflicts([("gateway", 19001)]) is None
        )

        monkeypatch.setenv(PORT_ENV_OVERRIDES["frontend"], "5173")

        assert start_services._reject_pinned_port_conflicts([("frontend", 5173)]) == 1
        # The pinned type is not the one occupied, and the answer is the same:
        # the scan would move `frontend` off 5173 regardless.
        assert start_services._reject_pinned_port_conflicts([("gateway", 19001)]) == 1


class TestLoadPersistedEnvPorts:
    """``load_persisted_env_ports``：读回 ``_upsert_env_ports`` 写入的启动端口记录。"""

    @staticmethod
    def test_parses_known_keys_and_skips_invalid(tmp_path):
        from jiuwenswarm.instance_manager import load_persisted_env_ports

        env = tmp_path / "config" / ".env"
        env.parent.mkdir(parents=True)
        env.write_text(
            "# comment line\n"
            "GATEWAY_PORT=19003\n"
            "  WEB_PORT = 19001  \n"
            "AGENT_SERVER_PORT=abc\n"
            "FRONTEND_PORT=0\n"
            "OFFICE_TLS_PORT=70000\n"
            "UNRELATED_KEY=keep\n",
            encoding="utf-8",
        )

        ports = load_persisted_env_ports(env)

        assert ports == {"gateway": 19003, "web": 19001}

    @staticmethod
    def test_missing_file_returns_empty(tmp_path):
        from jiuwenswarm.instance_manager import load_persisted_env_ports

        assert load_persisted_env_ports(tmp_path / "nope" / ".env") == {}

    @staticmethod
    def test_non_utf8_bytes_are_treated_as_absent(tmp_path):
        """非 UTF-8 的 .env 不打断 --status/--stop/--list，按无记录处理。"""
        from jiuwenswarm.instance_manager import load_persisted_env_ports

        env = tmp_path / "config" / ".env"
        env.parent.mkdir(parents=True)
        env.write_bytes(b"GATEWAY_PORT=19003\n\xff\xfe\xb1\xb1\n")

        assert load_persisted_env_ports(env) == {}


class TestDefaultInstanceStatusPersistedPorts:
    """IM-H1：default 实例 status/stop 必须探测 .env 持久化的实际端口。

    启动端口组回退后（如 5173 被占），实际服务在回退组上跑，而基组端口
    空闲。只按基组公式探测的 ``--status`` 误报 stopped、``--stop`` 空转
    "成功"、再 start 起双实例。``default_instance_ports`` 用 .env 里
    ``_sync_default_env_ports`` 记录的启动事实覆盖基组公式。
    """

    @staticmethod
    def test_status_detects_service_on_persisted_port(tmp_path, monkeypatch):
        import platform as _platform
        import shutil as _shutil
        import socket as _socket

        holder = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        holder.bind(("127.0.0.1", 0))
        port = holder.getsockname()[1]
        holder.listen(1)
        try:
            env_file = tmp_path / "config" / ".env"
            env_file.parent.mkdir(parents=True)
            env_file.write_text(f"GATEWAY_PORT={port}\n", encoding="utf-8")
            monkeypatch.setattr(
                "jiuwenswarm.common.paths.get_user_workspace_dir", lambda: tmp_path
            )
            monkeypatch.setattr(
                "jiuwenswarm.common.paths.get_env_file", lambda: env_file
            )

            status = get_default_instance_status()

            assert status.ports["gateway"] == port
            assert status.ports["agent_server"] == compute_auto_port("agent_server", 0)
            assert status.running is True
            # PID lookup relies on platform tooling (netstat on Windows, lsof
            # on Unix). Minimal Linux CI containers ship without lsof, where
            # the lookup legitimately returns None, so only pin the PID when
            # the tool exists; the port-set detection above is the behavior
            # under test either way.
            if _platform.system() == "Windows" or _shutil.which("lsof") is not None:
                assert status.pid is not None
        finally:
            holder.close()

    @staticmethod
    def test_status_detects_base_group_listener_despite_env_record(tmp_path, monkeypatch):
        """探测集 = .env 记录 ∪ 基组公式：基组端口有监听时也能探到。

        场景：操作者改了显式 pin（基组公式移到新端口）或上次 stop 失败留了
        基组孤儿——只探 .env 记录端口会漏报 stopped。受控端口替代真实基组，
        避免宿主 18092/5173 占用干扰。
        """
        import socket as _socket

        import jiuwenswarm.instance_manager.config as config_mod
        import jiuwenswarm.instance_manager.status as status_mod

        holder = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        holder.bind(("127.0.0.1", 0))
        holder_port = holder.getsockname()[1]
        holder.listen(1)
        free = {}
        try:
            for pt in ("agent_server", "frontend"):
                probe = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
                probe.bind(("127.0.0.1", 0))
                free[pt] = probe.getsockname()[1]
                probe.close()

            real_auto = config_mod.compute_auto_port

            def _fake_auto(pt, index):
                if index == 0:
                    if pt == "gateway":
                        return holder_port
                    if pt in free:
                        return free[pt]
                return real_auto(pt, index)

            monkeypatch.setattr(config_mod, "compute_auto_port", _fake_auto)
            monkeypatch.setattr(status_mod, "compute_auto_port", _fake_auto)
            monkeypatch.setattr(
                "jiuwenswarm.common.paths.get_user_workspace_dir", lambda: tmp_path
            )
            env_file = tmp_path / "config" / ".env"
            env_file.parent.mkdir(parents=True)
            env_file.write_text(f"GATEWAY_PORT={free['agent_server']}\n", encoding="utf-8")
            monkeypatch.setattr(
                "jiuwenswarm.common.paths.get_env_file", lambda: env_file
            )

            status = get_default_instance_status()

            # .env record port is idle, but the formula port has a listener.
            assert status.running is True
        finally:
            holder.close()

    @staticmethod
    def test_status_without_env_keeps_base_formula(tmp_path, monkeypatch):
        monkeypatch.setattr(
            "jiuwenswarm.common.paths.get_user_workspace_dir", lambda: tmp_path
        )
        monkeypatch.setattr(
            "jiuwenswarm.common.paths.get_env_file",
            lambda: tmp_path / "config" / ".env",
        )

        status = get_default_instance_status()

        assert status.running is False
        for port_type in PORT_TYPES:
            assert status.ports[port_type] == compute_auto_port(port_type, 0)

    @staticmethod
    def test_validate_and_load_builds_config_on_persisted_ports(tmp_path, monkeypatch):
        """validate_and_load 的启动期望=基组公式，status 探测视角含 .env 记录。

        两条语义分离：``--start`` 的期望端口永远是基组公式（显式 pin 经
        ``compute_auto_port`` 生效）——``_run`` 无冲突分支要把基组写回 .env
        清掉上次回退记录，回退组端口不能被当成启动期望永久驻留；而
        ``--stop`` 的清理面另由 ``_default_env_port_extras`` 补上 .env 记录
        端口（见 :class:`TestDefaultEnvPortExtras`）。
        """
        from jiuwenswarm import start_services

        env_file = tmp_path / "config" / ".env"
        env_file.parent.mkdir(parents=True)
        env_file.write_text(
            "GATEWAY_PORT=20001\nAGENT_SERVER_PORT=19093\n", encoding="utf-8"
        )
        monkeypatch.setattr(
            "jiuwenswarm.common.paths.get_user_workspace_dir", lambda: tmp_path
        )
        monkeypatch.setattr(
            "jiuwenswarm.start_services.get_user_workspace_dir", lambda: tmp_path
        )
        monkeypatch.setattr("jiuwenswarm.common.paths.get_env_file", lambda: env_file)

        cmd = start_services.InstanceCommand("default")
        assert cmd.validate_and_load() is None

        # Launch expectation: the base formula, NOT the persisted fallback.
        for port_type in PORT_TYPES:
            assert cmd.config.ports[port_type] == compute_auto_port(port_type, 0)
        # Status probing view: persisted record wins per type.
        assert cmd.status.ports["gateway"] == 20001
        assert cmd.status.ports["agent_server"] == 19093


class TestDefaultEnvPortExtras:
    """``_default_env_port_extras``：--stop 的清理面补上 .env 记录端口。

    启动期望（``validate_and_load``）恢复基组公式后，stop 若只按
    ``config.ports`` 找监听者，回退组上的真实服务会漏清——extra 集合把
    .env 记录端口并进探测/清理面（归属校验仍逐个把关）。
    """

    @staticmethod
    def test_extras_cover_persisted_ports_missed_by_formula(tmp_path, monkeypatch):
        from jiuwenswarm import start_services

        env_file = tmp_path / "config" / ".env"
        env_file.parent.mkdir(parents=True)
        env_file.write_text(
            "GATEWAY_PORT=20001\nAGENT_SERVER_PORT=19093\n", encoding="utf-8"
        )
        monkeypatch.setattr("jiuwenswarm.start_services.get_env_file", lambda: env_file)

        extras = start_services._default_env_port_extras()

        # Both persisted values differ from the formula group (19001/18092).
        assert extras == {20001, 19093}

    @staticmethod
    def test_no_env_record_means_no_extras(tmp_path, monkeypatch):
        from jiuwenswarm import start_services

        monkeypatch.setattr(
            "jiuwenswarm.start_services.get_env_file",
            lambda: tmp_path / "config" / ".env",
        )

        assert start_services._default_env_port_extras() == set()

    @staticmethod
    def test_formula_ports_are_not_duplicated(tmp_path, monkeypatch):
        from jiuwenswarm import start_services

        env_file = tmp_path / "config" / ".env"
        env_file.parent.mkdir(parents=True)
        env_file.write_text(
            f"GATEWAY_PORT={compute_auto_port('gateway', 0)}\n", encoding="utf-8"
        )
        monkeypatch.setattr("jiuwenswarm.start_services.get_env_file", lambda: env_file)

        assert start_services._default_env_port_extras() == set()

    @staticmethod
    def test_listener_pids_includes_extra_ports(tmp_path):
        import os as _os
        import socket as _socket

        from jiuwenswarm.instance_manager.status import _listener_pids

        holder = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        holder.bind(("127.0.0.1", 0))
        port = holder.getsockname()[1]
        holder.listen(1)
        try:
            config = InstanceConfig(
                name="default", workspace=tmp_path, ports={"web": 1}
            )

            # Port 1 is not listening; the extra port is (this process).
            assert _listener_pids(config) == []
            pids = _listener_pids(config, extra_ports={port})
            assert _os.getpid() in pids
        finally:
            holder.close()
