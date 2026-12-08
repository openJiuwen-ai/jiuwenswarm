"""Reject an old installed Core before freezing or running CP4/CP5 tests."""

import argparse
import inspect
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-root", type=Path)
    args = parser.parse_args()
    try:
        from openjiuwen.harness.security.permission_engine import PermissionEngine, PermissionMatch, PermissionResult
        from openjiuwen.core.sys_operation.local.operation_observer import before_operation_sync
    except ImportError as error:
        raise SystemExit("CP4/CP5 requires the paired Agent Core checkout; use -LocalCorePath.") from error
    source = Path(inspect.getfile(PermissionEngine)).resolve()
    if args.expected_root and not source.is_relative_to(args.expected_root.resolve()):
        raise SystemExit(f"Unexpected Core import: {source}; expected {args.expected_root}")
    if (not hasattr(PermissionEngine, "inspect_tool_resources") or not callable(before_operation_sync)
            or "source" not in PermissionMatch.__dataclass_fields__
            or "matches" not in PermissionResult.__dataclass_fields__):
        raise SystemExit("Agent Core lacks CP4/CP5 permission provenance APIs")
    print(f"CP4/CP5 Core verified: {source}")


if __name__ == "__main__":
    main()
