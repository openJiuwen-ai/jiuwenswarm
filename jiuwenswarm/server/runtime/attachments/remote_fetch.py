"""Bounded, SSRF-safe download for user-supplied file URLs.

``file.import_url`` accepts URLs from chat clients. Before this module the
download path trusted the URL and the caller-supplied filename. That allowed
``file://`` reads, private-network requests and writes outside the workspace.
Keep every rule in one place so other import paths can reuse them.

The connection is pinned to an address that passed the public-address check.
``urllib`` re-resolves the hostname, so a hostile DNS server could answer with
a public address during validation and a private address during connect. This
module builds the ``http.client`` connection itself and keeps the original
hostname for the ``Host`` header and TLS SNI.

A pinned connection cannot use an HTTP proxy: the proxy resolves the host
itself, so the public-address check would not cover the address the proxy
dials. When ``urllib.request.getproxies()`` reports a proxy for the request
scheme, and ``no_proxy`` does not bypass the host, this module raises
``ProxyEgressNotSupportedError``. A direct connection would otherwise fail
in proxy-only deployments or bypass an operator-mandated egress proxy.
"""

from __future__ import annotations

import http.client
import ipaddress
import logging
import os
import re
import shutil
import socket
import ssl
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from pathlib import Path, PurePosixPath
from typing import Final
from urllib.parse import ParseResult, urljoin, urlparse, urlunsplit
from urllib.request import getproxies, proxy_bypass

from jiuwenswarm.server.runtime.attachments.upload_storage import (
    unique_upload_path,
)

logger = logging.getLogger(__name__)

#: ``https`` is preferred. Plain ``http`` stays allowed for intranet links,
#: but every target must still resolve to a public address.
ALLOWED_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})

#: Hard cap for one imported file. Downloads stream to disk, so this bounds
#: disk use, not memory.
DEFAULT_MAX_BYTES: Final[int] = 256 * 1024 * 1024

#: Floor for the total wall-clock budget of one import. It covers DNS,
#: connect, TLS, redirects and a small body transfer on a slow link.
DEFAULT_TIMEOUT_SECONDS: Final[float] = 60.0

#: Slowest average rate the total budget still funds. A flat 60 s budget made
#: ``DEFAULT_MAX_BYTES`` nominal: 256 MiB needs about 36 Mbit/s to finish in
#: 60 s, so a 1-10 MB/s link failed on files of a few tens of MiB. Scale the
#: budget with the byte cap instead. A file at the cap gets 1024 s, so a link
#: slower than 256 KiB/s cannot import a file that large.
MIN_TRANSFER_RATE_BYTES_PER_SECOND: Final[int] = 256 * 1024

#: Upper bound for one connect or one read wait. A stalled peer drops in this
#: time even when the scaled total budget still has minutes left.
CONNECT_TIMEOUT_SECONDS: Final[float] = 15.0
READ_TIMEOUT_SECONDS: Final[float] = 60.0

#: DNS has no timeout argument, so run it on a small bounded pool and wait
#: with the remaining budget.
DNS_TIMEOUT_SECONDS: Final[float] = 10.0

_DNS_EXECUTOR: Final[ThreadPoolExecutor] = ThreadPoolExecutor(
    max_workers=4,
    thread_name_prefix="jiuwenswarm-dns",
)

MAX_REDIRECTS: Final[int] = 5

_READ_CHUNK_BYTES: Final[int] = 65536

_MAX_FILENAME_LENGTH: Final[int] = 200

_UNSAFE_FILENAME_CHARS = re.compile(r"[\x00-\x1f\x7f<>:\"|?*]")

#: Names that would resolve to a directory or the workspace root.
_RESERVED_FILENAMES: Final[frozenset[str]] = frozenset({"", ".", ".."})

_REDIRECT_STATUSES: Final[frozenset[int]] = frozenset({301, 302, 303, 307, 308})

_OK_STATUSES: Final[frozenset[int]] = frozenset({200, 206})


class UnsafeImportUrlError(ValueError):
    """The URL or filename can escape the import boundary."""


class ProxyEgressNotSupportedError(RuntimeError):
    """The URL needs an egress proxy that the pinned download cannot use.

    The download pins the connection to a checked public address. A proxy
    resolves the host itself, so the check would not cover the address the
    proxy dials. Refusing is safer than connecting directly: a direct
    connection fails in proxy-only deployments and bypasses an
    operator-mandated egress proxy.
    """


#: Environment names reported in the proxy error, per request scheme.
_PROXY_ENV_NAMES: Final[dict[str, str]] = {
    "http": "HTTP_PROXY",
    "https": "HTTPS_PROXY",
}


def _redact_proxy(proxy: str) -> str:
    """Return a proxy URL without user info for error messages."""
    has_scheme = "://" in proxy
    parsed = urlparse(proxy if has_scheme else f"//{proxy}")
    if parsed.username is None and parsed.password is None:
        return proxy
    try:
        port = parsed.port
    except ValueError:
        port = None
    netloc = parsed.hostname or ""
    if port:
        netloc = f"{netloc}:{port}"
    if has_scheme:
        return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))
    suffix = parsed.path
    if parsed.query:
        suffix = f"{suffix}?{parsed.query}"
    return netloc + suffix


def _proxy_for_url(parsed: ParseResult) -> str | None:
    """Return the proxy the default urllib opener would use, or ``None``.

    ``urllib.request.urlopen`` used the scheme proxy from ``getproxies()``
    and skipped hosts matched by ``no_proxy``. Keep that rule so this module
    does not change egress behavior without saying so.
    """
    scheme = parsed.scheme.lower()
    proxy = getproxies().get(scheme)
    if not proxy:
        return None
    port = parsed.port
    host = f"{parsed.hostname}:{port}" if port else str(parsed.hostname or "")
    try:
        if proxy_bypass(host):
            return None
    except OSError:
        # An unreadable bypass list must not turn a configured proxy into a
        # direct connection.
        logger.warning(
            "could not read the proxy bypass list; the proxy stays active"
        )
    return proxy


def _reject_proxy_egress(parsed: ParseResult) -> None:
    """Raise when an egress proxy applies to the URL."""
    proxy = _proxy_for_url(parsed)
    if proxy is None:
        return
    scheme = parsed.scheme.lower()
    env_name = _PROXY_ENV_NAMES.get(scheme, f"{scheme.upper()}_PROXY")
    raise ProxyEgressNotSupportedError(
        f"url import for {parsed.hostname} cannot use the {env_name} egress "
        f"proxy ({_redact_proxy(proxy)}): the proxy resolves the host, so "
        "the public-address check cannot cover the address it dials. Add "
        "the host to NO_PROXY to import it over a direct connection."
    )


def _parsed_url(url: str) -> ParseResult:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeImportUrlError(
            f"unsupported url scheme: {parsed.scheme or '<empty>'}"
        )
    if not parsed.hostname:
        raise UnsafeImportUrlError("url has no hostname")
    if parsed.username or parsed.password:
        raise UnsafeImportUrlError("url must not contain user info")
    try:
        parsed.port
    except ValueError as exc:
        raise UnsafeImportUrlError("url has an invalid port") from exc
    return parsed


def _reject_non_public_address(address: str) -> None:
    """Reject one resolved address unless it is globally routable."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError as exc:
        raise UnsafeImportUrlError(f"unresolvable address: {address}") from exc
    if not ip.is_global:
        raise UnsafeImportUrlError(
            f"url resolves to a non-public address: {ip}"
        )


def _resolve_public_addresses(
    parsed: ParseResult, *, deadline: float | None = None
) -> tuple[str, ...]:
    """Return every resolved address after checking all of them.

    A host that resolves to one public and one private address is rejected,
    because the connection may pick either result. DNS has no timeout
    argument, so the lookup runs on a bounded pool and the caller stops
    waiting when the import deadline expires.
    """
    host = str(parsed.hostname or "").strip()
    default_port = 443 if parsed.scheme.lower() == "https" else 80
    wait = DNS_TIMEOUT_SECONDS
    if deadline is not None:
        wait = min(wait, _remaining(deadline))
    future = _DNS_EXECUTOR.submit(
        socket.getaddrinfo,
        host,
        parsed.port or default_port,
        type=socket.SOCK_STREAM,
    )
    try:
        infos = future.result(timeout=wait)
    except FuturesTimeout as exc:
        future.cancel()
        raise RuntimeError("dns resolution timed out") from exc
    except socket.gaierror as exc:
        raise UnsafeImportUrlError(f"url host does not resolve: {host}") from exc
    addresses = tuple(
        dict.fromkeys(str(info[4][0]) for info in infos if info[4])
    )
    if not addresses:
        raise UnsafeImportUrlError(f"url host does not resolve: {host}")
    for address in addresses:
        _reject_non_public_address(address)
    return addresses


def validate_import_url(url: str) -> ParseResult:
    """Return parsed URL facts, or raise when the target is unsafe."""
    parsed = _parsed_url(url)
    _reject_proxy_egress(parsed)
    _resolve_public_addresses(parsed)
    return parsed


def sanitize_filename(raw: object, *, fallback: str = "download") -> str:
    """Return one safe basename for a workspace file.

    Strips directory components, control characters and Windows-reserved
    characters. The result never contains ``/`` or ``\\`` and never names a
    directory.
    """
    text = str(raw or "").replace("\\", "/")
    name = PurePosixPath(text).name
    name = _UNSAFE_FILENAME_CHARS.sub("_", name).strip().strip(".").strip()
    name = name.lstrip(".")
    if name in _RESERVED_FILENAMES:
        name = fallback
    if len(name) > _MAX_FILENAME_LENGTH:
        suffix = PurePosixPath(name).suffix
        keep = max(1, _MAX_FILENAME_LENGTH - len(suffix))
        name = name[:keep] + suffix
    if not name:
        name = fallback
    return name


def _resolve_target(workspace: Path, filename: str, *, overwrite: bool) -> Path:
    root = workspace.resolve(strict=False)
    candidate = (root / filename).resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise UnsafeImportUrlError("filename escapes the workspace") from exc
    if candidate == root:
        raise UnsafeImportUrlError("filename resolves to the workspace root")
    if overwrite:
        return candidate
    if candidate.exists():
        return unique_upload_path(candidate)
    return candidate


class _SocketHolder:
    """Latest live socket for one request, shared with the deadline guard."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._socket: socket.socket | None = None

    def set(self, sock: socket.socket | None) -> None:
        with self._lock:
            self._socket = sock

    def get(self) -> socket.socket | None:
        with self._lock:
            return self._socket


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP connection that dials a validated address, not a fresh DNS result."""

    def __init__(
        self,
        host: str,
        *,
        pinned_address: str,
        socket_holder: _SocketHolder,
        **kwargs,
    ) -> None:
        super().__init__(host, **kwargs)
        self._pinned_address = pinned_address
        self._socket_holder = socket_holder

    def connect(self) -> None:
        self.sock = self._create_connection(
            (self._pinned_address, self.port),
            self.timeout,
            self.source_address,
        )
        self._socket_holder.set(self.sock)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection pinned to an address while keeping SNI and cert checks."""

    def __init__(
        self,
        host: str,
        *,
        pinned_address: str,
        socket_holder: _SocketHolder,
        **kwargs,
    ) -> None:
        super().__init__(host, **kwargs)
        self._pinned_address = pinned_address
        self._socket_holder = socket_holder

    def connect(self) -> None:
        raw = self._create_connection(
            (self._pinned_address, self.port),
            self.timeout,
            self.source_address,
        )
        self._socket_holder.set(raw)
        # Split wrap and handshake so the guard can reach the SSLSocket while
        # the TLS handshake is still running. A slow handshake must not outlive
        # the request deadline.
        try:
            ssl_sock = self._context.wrap_socket(
                raw,
                server_hostname=self.host,
                do_handshake_on_connect=False,
            )
        except BaseException:
            raw.close()
            raise
        self._socket_holder.set(ssl_sock)
        try:
            ssl_sock.do_handshake()
        except BaseException:
            ssl_sock.close()
            raise
        self.sock = ssl_sock


def _build_connection(
    parsed: ParseResult,
    address: str,
    timeout: float,
    socket_holder: _SocketHolder,
) -> http.client.HTTPConnection:
    host = str(parsed.hostname or "")
    default_port = 443 if parsed.scheme.lower() == "https" else 80
    port = parsed.port or default_port
    if parsed.scheme.lower() == "https":
        return _PinnedHTTPSConnection(
            host,
            pinned_address=address,
            socket_holder=socket_holder,
            port=port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
    return _PinnedHTTPConnection(
        host,
        pinned_address=address,
        socket_holder=socket_holder,
        port=port,
        timeout=timeout,
    )


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise RuntimeError("download timed out")
    return remaining


def _set_read_timeout(sock: socket.socket | None, timeout: float) -> None:
    if sock is None:
        return
    try:
        sock.settimeout(max(0.001, timeout))
    except OSError:
        return


def _shutdown_socket(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def _response_socket(
    response: http.client.HTTPResponse | None,
) -> socket.socket | None:
    fp = getattr(response, "fp", None)
    raw = getattr(fp, "raw", None)
    return getattr(raw, "_sock", None)


def _response_fileno(response: http.client.HTTPResponse | None) -> int | None:
    fp = getattr(response, "fp", None)
    if fp is None:
        return None
    try:
        return fp.fileno()
    except (OSError, ValueError):
        return None


def _temp_file(target: Path) -> Path:
    descriptor, name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".part",
        dir=str(target.parent),
    )
    os.close(descriptor)
    return Path(name)


def _commit_temp(temp_path: Path, target: Path, *, overwrite: bool) -> Path:
    """Move the finished temp file into place without losing an older file."""
    if overwrite:
        os.replace(temp_path, target)
        return target

    candidate = target
    for _ in range(1000):
        try:
            os.link(temp_path, candidate)
        except FileExistsError:
            candidate = unique_upload_path(candidate)
            continue
        except OSError:
            # Filesystems without hard links: create the target exclusively,
            # then copy. The old file is never touched.
            try:
                descriptor = os.open(
                    str(candidate),
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
            except FileExistsError:
                candidate = unique_upload_path(candidate)
                continue
            try:
                out = os.fdopen(descriptor, "wb")
            except BaseException:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
                candidate.unlink(missing_ok=True)
                raise
            try:
                with out, temp_path.open("rb") as src:
                    shutil.copyfileobj(src, out)
            except BaseException:
                candidate.unlink(missing_ok=True)
                raise
        temp_path.unlink(missing_ok=True)
        return candidate
    raise RuntimeError("could not allocate a unique filename")


class _DeadlineGuard:
    """Shut down the live socket when the total deadline expires.

    The guard starts before ``connection.request()``, so it covers the TCP
    connect and TLS handshake. ``_SocketHolder`` receives the socket as soon
    as it exists. ``HTTPConnection.getresponse()`` can close
    ``connection.sock`` for ``Connection: close``; the response fd is still
    live, so the guard also shuts it through a duplicate.
    """

    def __init__(
        self,
        connection: http.client.HTTPConnection,
        socket_holder: _SocketHolder,
        deadline: float,
    ) -> None:
        self._connection = connection
        self._holder = socket_holder
        self._socket = socket_holder.get()
        self._response: http.client.HTTPResponse | None = None
        self.expired = threading.Event()
        self._timer = threading.Timer(
            max(0.0, deadline - time.monotonic()), self._expire
        )
        self._timer.daemon = True
        self._timer.start()

    @property
    def read_socket(self) -> socket.socket | None:
        sock = getattr(self._connection, "sock", None)
        if sock is not None:
            return sock
        return self._holder.get()

    def attach_response(self, response: http.client.HTTPResponse) -> None:
        self._response = response
        response_socket = _response_socket(response)
        if response_socket is not None:
            self._socket = response_socket

    def cancel(self) -> None:
        self._timer.cancel()

    def _expire(self) -> None:
        self.expired.set()
        _shutdown_socket(self._socket)
        _shutdown_socket(self._holder.get())
        _shutdown_socket(getattr(self._connection, "sock", None))
        fd = _response_fileno(self._response)
        if fd is None or fd < 0:
            return
        try:
            duplicate = os.dup(fd)
        except OSError:
            return
        try:
            sock = socket.socket(fileno=duplicate)
        except OSError:
            os.close(duplicate)
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass


def _request_once(
    parsed: ParseResult,
    addresses: tuple[str, ...],
    *,
    deadline: float,
) -> tuple[
    http.client.HTTPConnection,
    http.client.HTTPResponse,
    _DeadlineGuard,
]:
    path = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    headers = {
        "User-Agent": "jiuwenswarm-agent",
        "Host": parsed.netloc,
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    last_error: BaseException | None = None
    for address in addresses:
        remaining = _remaining(deadline)
        connect_timeout = min(remaining, CONNECT_TIMEOUT_SECONDS)
        holder = _SocketHolder()
        connection = _build_connection(
            parsed, address, connect_timeout, holder
        )
        # Start the guard before request(): HTTPS performs the TCP connect and
        # TLS handshake inside request(), and both must respect the deadline.
        guard = _DeadlineGuard(connection, holder, deadline)
        success = False
        try:
            connection.request("GET", path, headers=headers)
            if guard.expired.is_set():
                connection.close()
                raise RuntimeError("download timed out")
            response = connection.getresponse()
            guard.attach_response(response)
            success = True
            return connection, response, guard
        except (OSError, http.client.HTTPException) as exc:
            if guard.expired.is_set():
                connection.close()
                raise RuntimeError("download timed out") from exc
            last_error = exc
        finally:
            if not success:
                guard.cancel()
        connection.close()
    raise RuntimeError(f"download failed: {last_error}")


def default_timeout_for(max_bytes: int) -> float:
    """Return the total import budget that funds ``max_bytes``.

    The budget never drops below :data:`DEFAULT_TIMEOUT_SECONDS`. Above that,
    it follows the slowest acceptable average rate, so the byte cap stays
    reachable on a slow link.
    """
    return max(
        DEFAULT_TIMEOUT_SECONDS,
        max(1, int(max_bytes)) / MIN_TRANSFER_RATE_BYTES_PER_SECOND,
    )


def download_url_to_workspace(
    url: str,
    workspace: Path | str,
    *,
    preferred_name: object = "",
    fallback_name: str = "download",
    overwrite: bool = False,
    timeout: float | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> Path:
    """Download ``url`` to ``workspace`` and return the written path.

    The total wall-clock budget is ``timeout``. ``None`` derives it from
    ``max_bytes`` with :func:`default_timeout_for`. A slow peer cannot extend
    the budget by sending one byte now and then. One stalled read waits at
    most :data:`READ_TIMEOUT_SECONDS`.

    Raises ``UnsafeImportUrlError`` when the URL or name is unsafe,
    ``ProxyEgressNotSupportedError`` when an egress proxy applies to the
    target, and ``RuntimeError`` when the transfer is too large, times out,
    or fails.
    """
    budget = default_timeout_for(max_bytes) if timeout is None else float(timeout)
    deadline = time.monotonic() + max(0.001, budget)
    workspace_dir = Path(workspace)
    workspace_dir.mkdir(parents=True, exist_ok=True)
    filename = sanitize_filename(preferred_name, fallback=fallback_name)
    target = _resolve_target(workspace_dir, filename, overwrite=overwrite)

    current_url = str(url).strip()
    redirects = 0
    temp_path: Path | None = None
    while True:
        parsed = _parsed_url(current_url)
        _reject_proxy_egress(parsed)
        addresses = _resolve_public_addresses(parsed, deadline=deadline)
        connection, response, guard = _request_once(
            parsed, addresses, deadline=deadline
        )

        try:
            if response.status in _REDIRECT_STATUSES:
                location = response.getheader("Location")
                if not location:
                    raise RuntimeError("redirect response has no Location header")
                redirects += 1
                if redirects > MAX_REDIRECTS:
                    raise RuntimeError("too many redirects")
                current_url = urljoin(current_url, location)
                continue

            if response.status not in _OK_STATUSES:
                raise RuntimeError(f"download failed: HTTP {response.status}")

            declared = response.getheader("Content-Length")
            declared_length = int(declared) if declared and declared.isdigit() else None
            if declared_length is not None and declared_length > max_bytes:
                raise RuntimeError(f"remote file is too large: {declared} bytes")

            temp_path = _temp_file(target)
            written = 0
            with temp_path.open("wb") as out:
                while True:
                    _set_read_timeout(
                        guard.read_socket,
                        min(_remaining(deadline), READ_TIMEOUT_SECONDS),
                    )
                    # ``read`` loops until the requested size or EOF, so one
                    # call can outlive the deadline when the peer sends a
                    # trickle. ``read1`` performs at most one socket read.
                    chunk = response.read1(_READ_CHUNK_BYTES)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise RuntimeError(
                            f"remote file exceeds the {max_bytes} byte limit"
                        )
                    out.write(chunk)
            if guard.expired.is_set():
                raise RuntimeError("download timed out")
            if declared_length is not None and written != declared_length:
                raise RuntimeError("download failed: incomplete body")
            committed = _commit_temp(temp_path, target, overwrite=overwrite)
            temp_path = None
            return committed
        except (OSError, http.client.HTTPException) as exc:
            if guard.expired.is_set():
                raise RuntimeError("download timed out") from exc
            raise RuntimeError(f"download failed: {exc}") from exc
        finally:
            guard.cancel()
            connection.close()
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
