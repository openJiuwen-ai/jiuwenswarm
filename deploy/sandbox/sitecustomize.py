"""sitecustomize: patch Python zipfile default permissions 0600 -> 0644.

Problem: Python stdlib ``zipfile.ZipFile.writestr()`` defaults
``external_attr`` to ``0o600 << 16`` when called with a plain filename
string. Files created this way (python-docx, agent scripts, skill tools)
become mode 0600 on extraction, making them unreadable by NFS sync tools,
backup agents, and any process running as a different user.

Fix: This module patches only PUBLIC zipfile APIs (no protected member
access, per G.CLS.11):

  1. ``writestr()`` defaults to 0o644 for regular files (0o755 for dirs)
  2. ``extractall()`` normalizes extracted files from 0600 to 0644

Verified on 2026-12-01 (master00, Python 3.11.6, python-docx 1.2.0):
  - zip entries: 0o644 (was 0o600)
  - extracted files: 0o644 (was 0o600)
  - python-docx .docx on NFS: -rw-r--r-- (was -rw-------)

Deployment: installed into jiuwenbox container image at
/opt/jiuwenbox-pip/lib/pythonX.Y/site-packages/ (version detected at build
time, exposed via /opt/jiuwenbox-pip/current symlink)
"""
import zipfile as _zf
import os as _os
import stat as _stat
import time as _time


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
            # 显式 None 判断：compress_type=0（ZIP_STORED）是合法值，不能被 or 吞掉。
            zinfo.compress_type = (
                compress_type if compress_type is not None else self.compression
            )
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
            # Only the stdlib's own 0600 default is rewritten; caller-set
            # modes are kept. Low 16 bits (MS-DOS flags) are preserved.
            if attr == 0o600:
                zinfo_or_arcname.external_attr = (
                    zinfo_or_arcname.external_attr & 0xFFFF
                ) | (0o644 << 16)
        return _orig_writestr(self, zinfo_or_arcname, data, compress_type,
                              compresslevel=compresslevel)

    _zf.ZipFile.writestr = _patched_writestr

    # ---- Patch 2: extractall() post-extraction normalization (public API) ----
    def _member_paths(root, members):
        """Resolve the on-disk paths zipfile wrote for these members.

        Mirrors zipfile's own sanitization (strip drive/leading separators,
        drop "."/".." components) so pre-existing files elsewhere under
        ``root`` are never touched.
        """
        root_abs = _os.path.abspath(root)
        targets = set()
        for name in members:
            # 镜像 CPython zipfile._extract_member 的路径规整：'/' 转 os.sep
            # （POSIX 不把 '\' 当分隔符——反斜杠保留在文件名内）、去盘符、
            # 丢弃 "."/".." 段。
            arcname = str(name).replace("/", _os.sep)
            if _os.path.altsep:
                arcname = arcname.replace(_os.path.altsep, _os.sep)
            arcname = _os.path.splitdrive(arcname)[1]
            parts = [p for p in arcname.split(_os.sep) if p and p not in (".", "..")]
            if not parts:
                continue
            path = root_abs
            for part in parts:
                path = _os.path.join(path, part)
                targets.add(path)
        return {
            p for p in targets
            if _os.path.abspath(p).startswith(root_abs + _os.sep)
        }

    def _normalize_dir_perms(root, members=None):
        """Fix files 0600->0644 and dirs 0700->0755.

        Scoped to ``members`` when given; whole-tree scan otherwise.
        """
        if members is not None:
            for fpath in _member_paths(root, members):
                try:
                    mode = _stat.S_IMODE(_os.stat(fpath).st_mode)
                except OSError:
                    continue
                if _os.path.isdir(fpath) and mode == 0o700:
                    new_mode = 0o755
                elif not _os.path.isdir(fpath) and mode == 0o600:
                    new_mode = 0o644
                else:
                    continue
                try:
                    _os.chmod(fpath, new_mode)
                except OSError:
                    pass
            return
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
        names = [
            m.filename if isinstance(m, _zf.ZipInfo) else m
            for m in (members if members is not None else self.namelist())
        ]
        _normalize_dir_perms(str(path), members=names)

    _zf.ZipFile.extractall = _patched_extractall
