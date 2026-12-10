"""sitecustomize: sandbox-wide permission defaults (zipfile perms + umask).

Problem 1: Python stdlib ``zipfile.ZipFile.writestr()`` defaults
``external_attr`` to ``0o600 << 16`` when called with a plain filename
string. Files created this way (python-docx, agent scripts, skill tools)
become mode 0600 on extraction, making them unreadable by NFS sync tools,
backup agents, and any process running as a different user.

Fix 1: This module patches only PUBLIC zipfile APIs (no protected member
access, per G.CLS.11):

  1. ``writestr()`` defaults to 0o644 for regular files (0o755 for dirs)
  2. ``extractall()`` normalizes extracted files from 0600 to 0644

Problem 2: the projectless task tree
(``jiuwenswarm.common.projectless_workspace``) is created by the host
service while agents/delivery layers
run inside the sandbox as another uid; directories they create below
``outputs/`` (e.g. ``round-N/item-N``) come out 0755 with the sandbox's
umask, so host-side post-processing that atomically writes ``<file>.tmp``
next to an artifact fails with EACCES (issue class of #7553).

Fix 2: ``JIUWENSWARM_SANDBOX_UMASK`` (3-4 octal digits, e.g. ``0002``)
sets the interpreter umask so every file/dir created in the sandbox stays
group-writable. Combined with ``JIUWENSWARM_TASKS_DIR_MODE=2775`` on the
host and a shared group, the whole task tree is writable by both sides.

Both features are env-var gated and OFF by default (zero behavior change).

Verified on 2026-12-01 (master00, Python 3.11.6, python-docx 1.2.0):
  - zip entries: 0o644 (was 0o600)
  - extracted files: 0o644 (was 0o600)
  - python-docx .docx on NFS: -rw-r--r-- (was -rw-------)

Deployment: COPY into jiuwenbox container image at
/opt/jiuwenbox-pip/lib/python3.11/site-packages/sitecustomize.py
"""
import zipfile as _zf
import os as _os
import stat as _stat
import sys as _sys
import time as _time


def _apply_sandbox_umask():
    """Apply ``JIUWENSWARM_SANDBOX_UMASK`` (e.g. ``0002``) when set.

    Invalid values are reported to stderr and ignored — a bad deployment
    override must not break interpreter startup.
    """
    raw = _os.environ.get("JIUWENSWARM_SANDBOX_UMASK", "").strip()
    if not raw:
        return
    if len(raw) > 4 or any(c not in "01234567" for c in raw):
        print(
            "[sitecustomize] ignoring invalid JIUWENSWARM_SANDBOX_UMASK=%r" % raw,
            file=_sys.stderr,
        )
        return
    _os.umask(int(raw, 8))


_apply_sandbox_umask()


def _normalize_enabled():
    """Whether zipfile permission normalization is enabled (env var, default off)."""
    return _os.environ.get(
        "JIUWENSWARM_NORMALIZE_ZIP_PERMS", ""
    ).strip().lower() in ("1", "true", "yes", "on")


if not _normalize_enabled():
    # Permission normalization disabled — no patches applied.
    pass
else:
    # ---- Patch 1: writestr() default permission (public API only) ----
    _orig_writestr = _zf.ZipFile.writestr

    def _patched_writestr(self, zinfo_or_arcname, data, compress_type=None,
                           compresslevel=None):
        """writestr with 0644 default instead of 0600."""
        if isinstance(zinfo_or_arcname, str):
            zinfo = _zf.ZipInfo(zinfo_or_arcname, _time.localtime()[:6])
            zinfo.compress_type = compress_type or self.compression
            if zinfo.filename.endswith("/"):
                zinfo.external_attr = 0o40755 << 16  # drwxr-xr-x
                zinfo.external_attr |= 0x10          # MS-DOS dir flag
            else:
                zinfo.external_attr = 0o644 << 16    # -rw-r--r--
            zinfo_or_arcname = zinfo
            if compresslevel is None:
                compresslevel = self.compresslevel
        elif isinstance(zinfo_or_arcname, _zf.ZipInfo):
            attr = (zinfo_or_arcname.external_attr >> 16) & 0o777
            if attr == 0o600:
                zinfo_or_arcname.external_attr = 0o644 << 16
        return _orig_writestr(self, zinfo_or_arcname, data, compress_type,
                              compresslevel=compresslevel)

    _zf.ZipFile.writestr = _patched_writestr

    # ---- Patch 2: extractall() post-extraction normalization (public API) ----
    def _normalize_dir_perms(root):
        """Fix files 0600->0644 and dirs 0700->0755."""
        for dirpath, dirnames, filenames in _os.walk(root):
            for dname in dirnames:
                dpath = _os.path.join(dirpath, dname)
                try:
                    if _stat.S_IMODE(_os.stat(dpath).st_mode) == 0o700:
                        _os.chmod(dpath, 0o755)
                except OSError:
                    pass
            for fname in filenames:
                fpath = _os.path.join(dirpath, fname)
                try:
                    if _stat.S_IMODE(_os.stat(fpath).st_mode) == 0o600:
                        _os.chmod(fpath, 0o644)
                except OSError:
                    pass

    _orig_extractall = _zf.ZipFile.extractall

    def _patched_extractall(self, path=None, members=None, pwd=None):
        """extractall with post-extraction permission normalization."""
        _orig_extractall(self, path, members, pwd)
        if path is None:
            path = _os.getcwd()
        _normalize_dir_perms(str(path))

    _zf.ZipFile.extractall = _patched_extractall
