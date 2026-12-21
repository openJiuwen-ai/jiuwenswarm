# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Local diagnostics for the no-argument jiuwenswarm-start deployment."""

import argparse
import json
import locale
import os
import sys
import time
from pathlib import Path

from agent_gateway.common.protocol_ids import is_valid_session_id
from jiuwenswarm.common import paths

from jwdiag import handoff
from jwdiag.analysis import analyze, compare, compare_heaps
from jwdiag.browser import har_events
from jwdiag.capture import collect, live, read_object, replay, run_folder, scope, write_new
from jwdiag.cases import test_evidence
from jwdiag.charts import diagram
from jwdiag.evidence import label, timestamp
from jwdiag.host import capabilities, discover, preferred_worker
from jwdiag.memory import native_summary, periodic, series
from jwdiag.profiles import cpu_profile
from jwdiag.readiness import prepare
from jwdiag.related import related
from jwdiag.render import localize, markdown


def arguments() -> argparse.Namespace:
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--lang", choices=("zh", "en"), help="Language for messages and Markdown")
    common.add_argument("--format", choices=("text", "json"))
    common.add_argument("--data-dir", type=Path, help="Default data root or an offline copy")
    common.add_argument("--core-log-dir", type=Path, help="Explicit Core log directory for custom logging.yaml")
    common.add_argument("--output-root", type=Path, help="Parent directory of private collections")
    parser = argparse.ArgumentParser(description=__doc__, parents=[common])
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=help_text, parents=[common])

    scenarios = ("general", "stall", "memory", "cpu", "ipc")
    readiness = add("prepare", "Inspect logging, trace settings, tool availability and process identity")
    readiness.add_argument("--scenario", choices=scenarios, default="general")
    readiness.add_argument("--probe-dir", type=Path)
    add("discover", "Find the default deployment and resident Worker")
    memory = add("memory", "Inspect a controlled experiment or Memray recording")
    inputs = memory.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--experiment", type=Path)
    inputs.add_argument("--snapshots", type=Path, help="Analyze numbered heap snapshots grouped by Worker birth")
    inputs.add_argument("--native", type=Path)
    memory.add_argument("--native-baseline", type=Path, help="Comparable Memray recording for --native")
    profile = add("profile", "Analyze folded CPU stacks or explicitly profile a target by identity")
    source = profile.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path)
    source.add_argument("--identity", help="Explicitly attach py-spy to a discovered PID@birth")
    source.add_argument("--resume", metavar="PROFILE_ID", help="Read an existing CPU capture result")
    source.add_argument("--begin", type=Path, help=argparse.SUPPRESS)
    source.add_argument("--finish", type=Path, help=argparse.SUPPRESS)
    profile.add_argument("--wait", type=float, default=0, help="Seconds to wait with --resume (0-600)")
    profile.add_argument("--duration", type=int, default=10)
    profile.add_argument("--gil", action="store_true", help="Sample only GIL holders during attach")
    profile.add_argument("--svg", type=Path, help="New flame graph file")
    for name in ("observe", "snapshot"):
        sub = add(name, "Create a bounded local collection without signalling application processes")
        sub.add_argument("--scenario", choices=scenarios, default="general")
        sub.add_argument("--probe-dir", type=Path)
        sub.add_argument("--storage-mib", type=int, default=1024, help="Admission budget across collections")
        sub.add_argument("--budget-mib", type=int, default=32, help="Total rolling journal budget (2-256)")
        sub.add_argument("--lookback", type=float, help="Seconds of recent events to include")
        sub.add_argument("--session-id")
        if name == "observe":
            sub.add_argument("--trigger-window", type=float, default=10, help="Seconds before and after first incident")
            sub.add_argument("--duration", type=float, required=True, help="Seconds (up to 24 hours)")
            sub.add_argument("--interval", type=float, help="Sampling interval in seconds (1-300)")
    for name in ("session", "timeline", "analyze", "report", "compare"):
        sub = add(name, "Read existing evidence and return a localized result")
        sub.add_argument("--since", help="Unix time or ISO 8601, including UTC offset")
        sub.add_argument("--until", help="Unix time or ISO 8601, including UTC offset")
        sub.add_argument("--request-id")
        sub.add_argument("--limit", type=int, default=60, help="Maximum visible timeline entries")
        if name in {"session", "analyze", "report"}:
            sub.add_argument("--test-report", type=Path, help="Associate failures from a local JUnit XML or Web E2E JSON")
            sub.add_argument("--related", action="store_true", help="Look up local bugfix and spec references")
        if name in {"analyze", "timeline", "report"}:
            sub.add_argument("--har", type=Path, help="Include explicit browser HAR timings only")
        if name == "compare":
            sub.add_argument("--baseline", required=True)
            sub.add_argument("--target", required=True)
            sub.add_argument("--kind", choices=("run", "session", "heap"), default="run")
        else:
            sub.add_argument("--session-id", required=name == "session")
            if name != "session":
                sub.add_argument("--incident", action="store_true", help="Replay the frozen incident only")
                sub.add_argument("--diagnosis-id", required=name == "report")
            if name == "report":
                sub.add_argument("--save", action="store_true", help="Create a new report in the run directory")
    args = parser.parse_args()
    if not hasattr(args, "lang"):
        lang = os.environ.get("JW_DIAGNOSE_LANG") or locale.getlocale()[0] or "en"
        args.lang = "zh" if lang.lower().startswith("zh") else "en"
    return args


def time_arg(raw: str | None, default: float) -> float:
    value = timestamp(raw) if raw else default
    if value is None or value > 253402300799:
        raise ValueError("time")
    return value


def summarize(data: dict, limit: int = 12) -> dict:
    result = analyze(data)
    result["events"] = data["events"][-limit:]
    result["capabilities"] = data["capabilities"]
    return result


def execute(args: argparse.Namespace, root: Path) -> dict:
    name = args.command
    if name == "memory":
        if args.native_baseline and not args.native:
            raise ValueError("native")
        if args.snapshots:
            return periodic(args.snapshots)
        return series(args.experiment) if args.experiment else native_summary(args.native, args.native_baseline)
    if name == "profile":
        if args.resume:
            if args.gil or args.svg:
                raise ValueError("resume")
            return handoff.resume(root, args.resume, args.wait)
        if args.wait:
            raise ValueError("wait")
        if args.begin:
            return handoff.begin(args.begin)
        if args.finish:
            return handoff.finish(args.finish, args.svg, args.lang)
        if args.identity:
            return handoff.capture(root, args.identity, args.duration, args.gil, args.svg, args.lang)
        if args.gil:
            raise ValueError("gil")
        return cpu_profile(args.input, args.svg)
    sid = getattr(args, "session_id", None)
    if sid is not None and (not is_valid_session_id(sid) or Path(sid).name != sid):
        raise ValueError("session_id")
    if name in {"discover", "prepare"}:
        processes = discover()
        if name == "discover":
            return {"processes": processes, "worker_candidate": preferred_worker(processes)}
        caps = capabilities()
        result = analyze({"session": {}, "events": [], "samples": [], "capabilities": caps, "gaps": {},
                          "since": 0, "until": time.time()})
        plan = prepare(args.scenario, processes, args.probe_dir)
        caps["log_bounds"] = plan.pop("log_bounds")
        plan["commands"][-1] += f" --lang {args.lang}"
        return {"capabilities": caps, "processes": processes, "preparation": plan,
                "worker_candidate": preferred_worker(processes),
                "observations": [item for item in result["observations"] if item["code"] != "no_data"]}
    if name in {"observe", "snapshot"}:
        interval = getattr(args, "interval", None)
        if interval is None:
            interval = {"stall": 1, "ipc": 1, "memory": 10}.get(args.scenario, 5)
        duration = getattr(args, "duration", 0)
        lookback = args.lookback if args.lookback is not None else (900 if name == "snapshot" else 0)
        if not (1 <= interval <= 300 and 2 <= args.budget_mib <= 256 and 0 <= lookback <= 86400):
            raise ValueError("budget")
        if name == "observe" and not 0 < duration <= 86400:
            raise ValueError("duration")
        window = getattr(args, "trigger_window", 10)
        if not 1 <= window <= 300 or args.storage_mib < args.budget_mib + 4:
            raise ValueError("storage")
        run = collect(root, duration, interval, args.budget_mib, sid, args.scenario, lookback,
                      args.probe_dir, window, args.storage_mib)
        data = replay(root, run)
        scope(data, sid, None, 0, time.time())
        return summarize(data)
    start = time_arg(args.since, 0)
    stop = time_arg(args.until, time.time())
    if start > stop or not 1 <= args.limit <= 1000:
        raise ValueError("window")
    if args.request_id is not None and label(args.request_id) != args.request_id:
        raise ValueError("request_id")

    def load(run: str | None, session: str | None) -> dict:
        incident = getattr(args, "incident", False)
        if incident and not run:
            raise ValueError("incident")
        data = replay(root, run, incident) if run else live(session, start, stop)
        if getattr(args, "har", None):
            data["events"].extend(har_events(args.har))
        scope(data, session, args.request_id, start, stop)
        return data

    if name == "compare":
        if args.kind == "heap":
            return compare_heaps(read_object(Path(args.baseline)), read_object(Path(args.target)))
        if args.kind == "session":
            return compare(load(None, args.baseline), load(None, args.target))
        return compare(load(args.baseline, None), load(args.target, None))
    run = getattr(args, "diagnosis_id", None)
    data = load(run, sid)
    result = summarize(data, args.limit)
    if getattr(args, "test_report", None):
        result["test_evidence"] = test_evidence(args.test_report, data["events"])
    if getattr(args, "related", False):
        result["related"] = related(result["observations"])
    if name == "report" and args.save:
        result["_diagram"] = diagram(data, result, args.lang)
    if name == "timeline":
        return {key: result[key] for key in ("diagnosis_id", "session_id", "window", "events", "gaps", "counts", "transport", "causality", "observations")}
    return result


def main() -> int:
    args = arguments()
    if hasattr(args, "core_log_dir"):
        os.environ["JW_DIAGNOSE_CORE_DIR"] = str(args.core_log_dir.expanduser().resolve())
    if hasattr(args, "data_dir"):
        os.environ["JIUWENSWARM_DATA_DIR"] = str(args.data_dir.expanduser().resolve())
        paths.reset_path_caches()
    root = getattr(args, "output_root", paths.get_user_workspace_dir() / "diagnostics" / "jw-diagnose")
    output_json = getattr(args, "format", "text") == "json"
    try:
        result = execute(args, root)
        localize(result, args.lang)
        if getattr(args, "save", False):
            folder = run_folder(root, args.diagnosis_id)
            base = f"report-{args.lang}-{time.time_ns()}"
            result["chart"] = base + ".svg"
            write_new(folder / result["chart"], result.pop("_diagram"))
        text = markdown(result, args.lang)
        if getattr(args, "save", False):
            write_new(folder / (base + ".md"), text + "\n")
            write_new(folder / (base + ".json"), json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
            result["saved"] = base
            text += "\n\n" + ("已保存 " if args.lang == "zh" else "Saved ") + base + ".{md,json,svg}"
        print(json.dumps(result, ensure_ascii=False, allow_nan=False) if output_json else text)
        return 0
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
        code = type(exc).__name__
        message = ("请检查数据目录、会话或诊断编号、输入格式、采样范围和可用空间。" if args.lang == "zh" else
                   "Check the data root, session or collection ID, input format, sampling bounds and free space.")
        if getattr(args, "begin", None) or getattr(args, "finish", None):
            message = ("未完成采样。请核对进程身份、请求有效期和输出文件，重新申请采样。" if args.lang == "zh" else
                       "Capture incomplete. Check process identity, request expiry and output files before a fresh request.")
        print(json.dumps({"error": code, "message": message}, ensure_ascii=False) if output_json
              else f"{code} — {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
