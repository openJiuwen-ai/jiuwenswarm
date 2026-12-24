"""Windows x64 suspended-process import injection and Job ownership.

Kept in the host: the SDK only exposes an optional subprocess launch adapter.
"""

from __future__ import annotations

import ctypes as ct
from ctypes import wintypes as wt
from pathlib import Path
import struct
import logging


def skip_behavior_injection(image: Path) -> bool:
    """Mirror soft-delete's exclusions; POSIX delete helpers remain eligible."""
    directory, name = image.parent, image.name.lower()
    if name in {"conhost.exe", "openconsole.exe", "explorer.exe"}:
        return True
    if (directory / "libwinpthread-1.dll").exists():
        return True
    if name in {"rm.exe", "rmdir.exe", "unlink.exe", "shred.exe"}:
        return False
    if name == "bash.exe" and (directory / "../usr/bin/bash.exe").exists() and (
        directory / "../usr/bin/msys-2.0.dll"
    ).exists():
        return True
    return any((directory / leaf).exists() for leaf in ("msys-2.0.dll", "cygwin1.dll"))


class InjectionRollbackError(OSError):
    """A partially patched image must never be resumed."""


class WindowsJob:
    """Own a kill-on-close process tree and query kernel-enforced membership."""

    def __init__(self) -> None:
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.ntdll = ct.WinDLL("ntdll", use_last_error=True)
        self.close_handle = self.api("CloseHandle", wt.BOOL, wt.HANDLE)
        create = self.api("CreateJobObjectW", wt.HANDLE, ct.c_void_p, wt.LPCWSTR)
        self.handle = create(None, None)
        self.check_result(self.handle, "CreateJobObjectW")
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on Windows x64 (144 bytes).
        limits = ct.create_string_buffer(144)
        struct.pack_into("<I", limits, 16, 0x2000)  # KILL_ON_JOB_CLOSE
        set_info = self.api("SetInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD)
        try:
            self.check_result(set_info(self.handle, 9, limits, len(limits)), "SetInformationJobObject")
        except BaseException:
            self.close()
            raise

    def api(self, name, result, *args, library=None):
        function = getattr(library or self.kernel, name)
        function.restype, function.argtypes = result, list(args)
        return function

    @staticmethod
    def check_result(value, operation):
        if not value:
            raise OSError(ct.get_last_error(), operation)
        return value

    def open_process(self, pid: int, access: int = 0x1000):
        return self.check_result(self.api("OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)(access, False, pid),
                           "OpenProcess")

    def contains(self, pid: int) -> bool:
        if not self.handle:
            return False
        try:
            process = self.open_process(pid)
        except OSError:
            return False
        try:
            result = wt.BOOL()
            check = self.api("IsProcessInJob", wt.BOOL, wt.HANDLE, wt.HANDLE, ct.POINTER(wt.BOOL))
            return bool(check(process, self.handle, ct.byref(result)) and result.value)
        finally:
            self.close_handle(process)

    def process_start_time(self, pid: int) -> int:
        """Return the kernel creation time so a recycled PID cannot reuse a verdict."""
        process = self.open_process(pid)
        try:
            creation, exit_, kernel, user = (wt.FILETIME() for _ in range(4))
            query = self.api(
                "GetProcessTimes", wt.BOOL, wt.HANDLE,
                ct.POINTER(wt.FILETIME), ct.POINTER(wt.FILETIME),
                ct.POINTER(wt.FILETIME), ct.POINTER(wt.FILETIME),
            )
            self.check_result(query(process, ct.byref(creation), ct.byref(exit_),
                                    ct.byref(kernel), ct.byref(user)), "Query process creation time")
            return (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        finally:
            self.close_handle(process)

    def inject_and_resume(self, pid: int, dll: Path, config: bytes, *, allow_excluded=False) -> bool:
        process = self.open_process(pid, 0x1FFFFF)
        try:
            collecting = config[:4] == struct.pack("<I", 0x44474334)
            injected = False
            image = Path(self.process_image(pid))
            try:
                excluded = collecting and skip_behavior_injection(image)
                if excluded and not allow_excluded:
                    logging.getLogger(__name__).info(
                        "CP5 injection skipped reason=excluded pid=%s image=%s dll=%s",
                        pid, image, dll,
                    )
                    raise RuntimeError("CP5 injection unavailable reason=excluded; process was not resumed")
                if excluded:
                    logging.getLogger(__name__).warning(
                        "CP5 process resumed without injection reason=excluded pid=%s image=%s dll=%s",
                        pid, image, dll,
                    )
                else:
                    self._inject_import(process, dll, config)
                    injected = True
            except InjectionRollbackError:
                raise
            except (OSError, ValueError, UnicodeError) as exc:
                if not collecting:
                    raise
                logging.getLogger(__name__).warning(
                    "CP5 injection failed reason=injector_error pid=%s image=%s dll=%s error_type=%s winerror=%s",
                    pid, image, dll, type(exc).__name__, getattr(exc, "winerror", None), exc_info=True,
                )
                raise RuntimeError(
                    "CP5 injection unavailable reason=injector_error; process was not resumed"
                ) from exc
            resume = self.api("NtResumeProcess", ct.c_long, wt.HANDLE, library=self.ntdll)
            if resume(process) != 0:
                raise OSError("NtResumeProcess failed")
            return injected
        finally:
            self.close_handle(process)

    def attach(self, pid: int) -> None:
        process = self.open_process(pid, 0x1FFFFF)
        try:
            assign = self.api("AssignProcessToJobObject", wt.BOOL, wt.HANDLE, wt.HANDLE)
            self.check_result(assign(self.handle, process), "AssignProcessToJobObject")
        finally:
            self.close_handle(process)

    def process_image(self, pid: int) -> str:
        process = self.open_process(pid)
        try:
            buffer, size = ct.create_unicode_buffer(32768), wt.DWORD(32768)
            query = self.api("QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD,
                             wt.LPWSTR, ct.POINTER(wt.DWORD))
            self.check_result(query(process, 0, buffer, ct.byref(size)), "Query process image")
            return buffer.value
        finally:
            self.close_handle(process)

    def _inject_import(self, process, dll: Path, config: bytes) -> None:
        if len(config) != 1028 or config[:4] not in (struct.pack("<I", 0x44474333), struct.pack("<I", 0x44474334)):
            raise ValueError("Invalid DLL Guard bootstrap configuration")
        read = self.api("ReadProcessMemory", wt.BOOL, wt.HANDLE, ct.c_void_p, ct.c_void_p,
                         ct.c_size_t, ct.POINTER(ct.c_size_t))
        write = self.api("WriteProcessMemory", wt.BOOL, wt.HANDLE, ct.c_void_p, ct.c_void_p,
                          ct.c_size_t, ct.POINTER(ct.c_size_t))
        protect = self.api("VirtualProtectEx", wt.BOOL, wt.HANDLE, ct.c_void_p, ct.c_size_t,
                            wt.DWORD, ct.POINTER(wt.DWORD))

        def read_bytes(address, size):
            buffer, count = ct.create_string_buffer(size), ct.c_size_t()
            self.check_result(read(process, address, buffer, size, ct.byref(count)), "ReadProcessMemory")
            if count.value != size:
                raise OSError("Incomplete process memory read")
            return buffer.raw

        def write_bytes(address, data):
            count, buffer = ct.c_size_t(), ct.create_string_buffer(data)
            self.check_result(write(process, address, buffer, len(data), ct.byref(count)), "WriteProcessMemory")
            if count.value != len(data):
                raise OSError("Incomplete process memory write")

        query = self.api("NtQueryInformationProcess", ct.c_long, wt.HANDLE, wt.ULONG, ct.c_void_p,
                          wt.ULONG, ct.c_void_p, library=self.ntdll)
        info = (ct.c_void_p * 6)()
        if query(process, 0, info, ct.sizeof(info), None):
            raise OSError("Cannot query process image")
        image = struct.unpack("<Q", read_bytes(info[1] + 0x10, 8))[0]
        header = read_bytes(image, 4096)
        pe = struct.unpack_from("<I", header, 0x3C)[0]
        if header[:2] != b"MZ" or pe > 3000 or header[pe:pe + 4] != b"PE\0\0":
            raise ValueError("Invalid executable image")
        opt = pe + 24
        if struct.unpack_from("<H", header, opt)[0] != 0x20B:
            raise ValueError("DLL Guard supports only Windows x64 processes")
        image_size = struct.unpack_from("<I", header, opt + 56)[0]
        import_rva = struct.unpack_from("<I", header, opt + 120)[0]
        entries = []
        if import_rva:
            for index in range(128):
                entry = read_bytes(image + import_rva + index * 20, 20)
                if entry == bytes(20):
                    break
                entries.append(entry)
            else:
                raise ValueError("Import table exceeds supported size")
        allocate = self.api("VirtualAllocEx", ct.c_void_p, wt.HANDLE, ct.c_void_p, ct.c_size_t,
                             wt.DWORD, wt.DWORD)
        start = (image + image_size + 65535) & ~65535
        remote = None
        for delta in range(0, 64 * 1024 * 1024, 65536):
            remote = allocate(process, start + delta, 8192, 0x3000, 4)
            if remote:
                break
        self.check_result(remote, "Allocate import table")
        rva = remote - image
        if not 0 < rva < 0xFFFFFFFF:
            raise ValueError("Import table address out of range")
        # PE imports use the Windows ANSI code page, not UTF-8. Reject lossy
        # conversions rather than load a different path. Common CJK installation
        # paths work on matching Windows code pages as well as ASCII paths.
        encoded_name = str(dll).encode("mbcs", errors="strict")
        if encoded_name.decode("mbcs") != str(dll):
            raise ValueError("DLL path is not representable in the Windows ANSI code page")
        name = encoded_name + b"\0"
        count = len(entries) + 2
        name_offset = (count * 20 + 7) & ~7
        ilt = (name_offset + len(name) + 7) & ~7
        iat, symbol = ilt + 16, ilt + 32
        label = b"\0\0GuardMarker\0"
        if symbol + len(label) > 4096:
            raise ValueError("DLL import path exceeds supported size")
        # The second page carries per-process configuration. DllMain reads it
        # relative to the injected import directory; no sidecar or env mutation.
        payload = bytearray(8192)
        payload[4096:4096 + len(config)] = config
        # Install Guard outside the already installed soft-delete hook chain.
        # Only trust the exact module loaded by this host, never a basename
        # supplied by the target executable's import table.
        insertion = 0
        module = self.api("GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)("jiuwen_softdelete.dll")
        if module and entries:
            loaded = ct.create_string_buffer(32768)
            get_name = self.api("GetModuleFileNameA", wt.DWORD, wt.HMODULE, ct.c_void_p, wt.DWORD)
            self.check_result(get_name(module, loaded, len(loaded)), "Query soft-delete module")
            entry_name = struct.unpack_from("<I", entries[0], 12)[0]
            imported = bytearray()
            for offset in range(32768):
                character = read_bytes(image + entry_name + offset, 1)
                if character == b"\0":
                    break
                imported.extend(character)
            if bytes(imported).lower() == loaded.value.lower():
                insertion = 1
        guard_entry = struct.pack("<IIIII", rva + ilt, 0, 0, rva + name_offset, rva + iat)
        entries.insert(insertion, guard_entry)
        for index, entry in enumerate(entries):
            payload[index * 20:(index + 1) * 20] = entry
        payload[name_offset:name_offset + len(name)] = name
        struct.pack_into("<Q", payload, ilt, rva + symbol)
        struct.pack_into("<Q", payload, iat, rva + symbol)
        payload[symbol:symbol + len(label)] = label
        write_bytes(remote, bytes(payload))
        old = wt.DWORD()
        self.check_result(protect(process, image, 4096, 4, ct.byref(old)), "Unprotect PE header")
        try:
            write_bytes(image + opt + 120, struct.pack("<II", rva, count * 20))
            write_bytes(image + opt + 200, bytes(8))
        except BaseException:
            try:
                write_bytes(image + opt + 120, header[opt + 120:opt + 128])
                write_bytes(image + opt + 200, header[opt + 200:opt + 208])
            except BaseException as error:
                raise InjectionRollbackError("Cannot restore executable import table") from error
            raise
        finally:
            unused = wt.DWORD()
            if not protect(process, image, 4096, old.value, ct.byref(unused)):
                raise InjectionRollbackError("Cannot restore executable header protection")

    def close(self) -> None:
        if self.handle:
            self.check_result(self.close_handle(self.handle), "CloseHandle(Job)")
            self.handle = None

    def active_processes(self) -> int:
        """Count descendants as well as the original asyncio subprocess."""
        if not self.handle:
            return 0
        info = ct.create_string_buffer(48)
        query = self.api("QueryInformationJobObject", wt.BOOL, wt.HANDLE, ct.c_int,
                         ct.c_void_p, wt.DWORD, ct.c_void_p)
        self.check_result(query(self.handle, 1, info, len(info), None), "Query Job process count")
        return struct.unpack_from("<I", info, 40)[0]


def windows_argv(command: str) -> list[str]:
    """Decode the actual Windows command line without invoking a shell."""
    shell = ct.WinDLL("shell32", use_last_error=True)
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    shell.CommandLineToArgvW.restype = ct.POINTER(wt.LPWSTR)
    shell.CommandLineToArgvW.argtypes = [wt.LPCWSTR, ct.POINTER(ct.c_int)]
    kernel.LocalFree.argtypes = [ct.c_void_p]
    kernel.LocalFree.restype = ct.c_void_p
    count = ct.c_int()
    pointer = shell.CommandLineToArgvW(command, ct.byref(count))
    if not pointer:
        raise ValueError("Invalid Windows command line")
    try:
        return [pointer[index] for index in range(count.value)]
    finally:
        kernel.LocalFree(pointer)
