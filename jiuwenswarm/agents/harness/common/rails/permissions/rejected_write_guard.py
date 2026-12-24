# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Turn-local write rejection fingerprints. No raw paths or contents are persisted."""

import hashlib
import json
import ntpath
import os

from openjiuwen.core.session import InteractiveInput

_REJECTED_WRITES = "__rejected_write_keys__"
WRITE_GUIDANCE = "请勿重试本次写入，也不要更换目录、文件名或工具代写。其他独立任务可以继续。"


class RejectedWriteGuard:
    @staticmethod
    def reset_for_query(session, query):
        if isinstance(query, InteractiveInput):
            query = query.raw_inputs
        if query and session and session.get_state(_REJECTED_WRITES):
            session.update_state({_REJECTED_WRITES: []})

    @staticmethod
    def matches(session, args, resolve):
        rejected = session.get_state(_REJECTED_WRITES)
        return bool(rejected and RejectedWriteGuard._keys(args, resolve).intersection(rejected))

    @staticmethod
    def remember(session, args, resolve):
        rejected = set(session.get_state(_REJECTED_WRITES) or [])
        rejected.update(RejectedWriteGuard._keys(args, resolve))
        session.update_state({_REJECTED_WRITES: sorted(rejected)})

    @staticmethod
    def _keys(args, resolve) -> set[str]:
        path = args.get("file_path")
        if not isinstance(path, str) or not path:
            return set()
        # A remote Windows workspace may be served by a POSIX host.
        root = str(resolve() or "") if resolve else ""
        paths = ntpath if ntpath.splitdrive(path)[0] or ntpath.splitdrive(root)[0] else os.path
        target = paths.normcase(paths.normpath(paths.join(root, path)))

        def fingerprint(*parts):
            return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()

        keys = {fingerprint(target)}
        content = args.get("content")
        if isinstance(content, str):
            keys.add(fingerprint(paths.basename(target), content))
        return keys
