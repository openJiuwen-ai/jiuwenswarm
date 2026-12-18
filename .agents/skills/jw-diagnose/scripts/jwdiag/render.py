# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Localize human-facing results independently of stable field and event names."""

from datetime import datetime, timezone

MESSAGES = {
    "custom_dir": (
        "Core has a custom log_path. Verify its resolved destination and pass --core-log-dir if needed.",
        "Core 配置了 log_path。请核对实际输出位置，必要时通过 --core-log-dir 指定目录。"),
    "core_missing": (
        "No logging.yaml. Worker setup can silence existing Core loggers below CRITICAL. Check output per process.",
        "未找到 logging.yaml。Worker 初始化可能把已有 Core 日志级别提高到 CRITICAL，请分进程核对输出。"),
    "core_unknown": (
        "Core configuration is unreadable or malformed. Verify the logging mapping and startup warnings.",
        "Core 日志配置不可读或格式异常。请核对 logging 配置段和启动告警。"),
    "trace": (
        "One or both trace switches are not confirmed on. Check each store for the incident window.",
        "至少一类轨迹未确认开启。请分别核对运行轨迹和会话轨迹是否覆盖异常时段。"),
    "loop": (
        "Worker loop beat age reached 5 s. Compare repeated business stacks with host CPU and disk activity.",
        "Worker 业务心跳年龄达到 5 秒。请对照多次业务栈快照、主机 CPU 和磁盘活动。"),
    "ipc_alive": (
        "IPC received data recently while the business beat was stale. Inspect Worker scheduling first.",
        "业务心跳滞后时 IPC 仍有近期收包。优先检查 Worker 业务调度。"),
    "front_lag": (
        "Supervisor loop lag reached 1 s. Check the AgentServer thread and async snapshots.",
        "Supervisor 事件循环延迟达到 1 秒。请检查 AgentServer 的线程和协程快照。"),
    "queued": (
        "Pending frames were observed. Check queue direction and progress across samples before inferring backpressure.",
        "观察到排队消息。请对照多次采样的队列方向和消费进度，再判断是否存在背压。"),
    "delivery": ("Delivery to Gateway failed. Check route, connection and dispatch generation.",
                 "向 Gateway 投递失败。请检查路由、连接和调度代次。"),
    "error": ("Error or unsuccessful completion observed. Trace the earliest deviation before this result.",
              "观察到错误或失败终态。请回溯这一结果之前最早的行为偏差。"),
    "wait": ("Pending tasks or waiters found. Confirm owners and repeated lack of progress before diagnosing deadlock.",
             "存在等待任务。确认持有者、等待关系和持续无进展后再判断死锁。"),
    "unmatched_tool": ("Tool calls lack a matching result in this window. Check cancellation, truncation and later events.",
                       "当前窗口存在未匹配结果的工具调用。请检查取消、截断和后续事件。"),
    "orphan_result": ("Tool results lack matching calls here. Check earlier history and subagent identity.",
                      "当前窗口存在未匹配调用的工具结果。请查看更早的历史和子智能体标识。"),
    "rss_growth": ("RSS increased across repeated samples. Compare equal workloads, idle recovery and traced heap.",
                   "多次采样中 RSS 上升。请比较等量负载、空闲回落和 Python 堆，暂不能确认泄漏。"),
    "resource_growth": ("A resource count is rising. Check cleanup after workload completion.",
                        "资源计数呈上升趋势。请核对任务完成后的资源释放。"),
    "worker_change": ("Multiple Worker identities observed. Verify restart or overlap before joining events.",
                      "观察到多个 Worker 身份。请先确认进程重启或重叠情况，再关联事件。"),
    "cpu": ("Average CPU exceeded 85% of one core. Check per-thread CPU and sampled stacks.",
            "进程平均 CPU 达到单核的 85%。请核对各线程 CPU 和采样栈。"),
    "host_cpu": ("Host CPU reached 90%. Compare process use and external resource competition.",
                 "主机 CPU 达到 90%。请对照进程消耗和其他程序的资源竞争。"),
    "memory_pressure": ("Host memory use reached 90%. Check available memory and swap activity.",
                        "主机内存使用率达到 90%。请检查可用内存和交换活动。"),
    "disk": ("Free space below 512 MiB. Check write errors on this volume.", "剩余空间不足 512 MiB。请检查该磁盘的写入错误。"),
    "no_process": ("No matching process sample. Check the launch and data root or access permissions.",
                   "没有匹配的进程样本。请核对启动方式、数据目录和访问权限。"),
    "gaps": ("Evidence is incomplete. Review coverage before interpreting missing events.",
             "证据不完整。请检查覆盖范围，不能从缺失记录推断事件未发生。"),
    "no_data": ("Insufficient evidence. Verify the session, time window and log settings.",
                "证据不足。请核对会话、时间范围和日志设置。"),
}
STATUS = {
    "missing": ("missing", "缺失"), "invalid": ("invalid", "格式异常"), "present": ("present", "存在"),
    "unreadable": ("unreadable", "不可读"), "too_large": ("over budget", "超过读取上限"),
}
GAPS = {
    "log_truncated": ("Log truncated", "日志被截断"),
    "log_tail_only": ("Only the log tail was read", "仅检查了日志尾部"),
    "log_unreadable": ("Log unavailable", "日志不可读"),
    "unknown_time": ("Records without an event time", "缺少事件时间的记录"),
    "metadata_unavailable": ("Session metadata unavailable", "无法读取会话元数据"),
    "invalid_history": ("Invalid or partial history rows", "不完整或无效的历史记录"),
    "history_oversize": ("Oversized history rows skipped", "已跳过过大的历史记录"),
    "history_unavailable": ("History unavailable", "会话历史不可读"),
    "history_limit": ("Earlier history rows omitted", "已省略较早的历史记录"),
    "team_limit": ("Team query capped", "团队查询达到上限"),
    "team_unavailable": ("Team database unavailable", "无法读取团队数据库"),
    "team_table_unavailable": ("Team tables unavailable", "无法查询部分团队表"),
    "session_trace_absent": ("Session trace not found", "未找到会话轨迹"),
    "session_trace_unavailable": ("Session trace unreadable", "会话轨迹不可读"),
    "runtime_unavailable": ("Runtime trace unreadable", "运行轨迹不可读"),
    "trace_limit": ("Span limit reached", "轨迹记录达到上限"),
    "runtime_file_limit": ("Runtime file limit reached", "运行轨迹文件达到上限"),
    "process_unavailable": ("Skipped process samples", "已跳过部分进程样本"),
    "space_limit": ("Stopped for low disk space", "磁盘空间不足，已停止采集"),
    "interrupted": ("Collector interrupted", "采集已中断"),
    "session_unavailable": ("Session unavailable at collection end", "采集结束时未找到会话"),
    "segments_evicted": ("Older journal segments evicted", "早期采样分段已被轮转"),
    "records_dropped": ("Oversized records dropped", "过大的记录已丢弃"),
    "incomplete": ("Collection still open or incomplete", "采集尚未结束或未完整保存"),
    "incomplete_line": ("Damaged journal rows", "采样记录不完整"),
    "sample_limit": ("Earlier samples omitted", "已省略较早的采样"),
    "event_limit": ("Earlier events omitted", "已省略较早的事件"),
    "no_correlated_events": ("No matching events", "未找到匹配事件"),
}


def clock(value: float | None) -> str:
    if value is None:
        return "?"
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="milliseconds")


def localize(result: dict, lang: str) -> None:
    for entry in result.get("observations", []):
        entry["message"] = MESSAGES[entry["code"]][int(lang == "zh")]
    for key in ("baseline", "target"):
        if key in result:
            localize(result[key], lang)


def size(value: int | None) -> str:
    return "?" if value is None else f"{value / 1024**2:.2f} MiB"


def markdown(result: dict, lang: str) -> str:
    zh = lang == "zh"

    def tr(en: str, cn: str) -> str:
        return cn if zh else en

    def switch(flag: bool) -> str:
        return tr("yes", "是") if flag else tr("no", "否")

    lines = ["# " + tr("JiuwenSwarm diagnosis", "JiuwenSwarm 诊断结果")]
    if "stack_samples" in result:
        total = result["stack_samples"]
        lines.append(tr("Stack samples", "调用栈样本数") + f"  {total}")
        lines.append(tr("Skipped lines", "跳过的行数") + f"  {result['skipped_lines']}")
        for key, title in (("deepest_python", tr("Deepest recognized frame", "最深的可识别栈帧")),
                           ("inclusive", tr("Stacks containing this frame", "包含该栈帧的样本"))):
            lines.append("## " + title)
            lines.extend(f"- {frame}  {weight} / {total} ({weight / total:.1%})" for frame, weight in result[key])
        return "\n".join(lines)
    if "baseline" in result:
        diff = result["first_difference"]
        lines.append(tr("First observed sequence difference", "首个可见的事件序列差异"))
        if diff:
            lines.append(f"- #{diff['index'] + 1}  " + " → ".join(
                f"{diff[k].get('type', '∅')} {diff[k].get('tool_name') or ''} {diff[k].get('ref', '')}"
                for k in ("baseline", "target")))
        else:
            lines.append(tr("No difference in compared event shapes.", "对比的事件类型、工具名称和结果状态一致。"))
        for key, title in (("baseline", tr("Baseline", "基线")), ("target", tr("Target", "目标"))):
            lines.extend(["", "## " + title, markdown(result[key], lang).split("\n", 1)[1]])
        return "\n".join(lines)
    if "matched_delta" in result:
        lines.extend([tr("Matched heap sites and counts", "两次快照共有的分配位置和计数"),
                      f"- RSS Δ {size(result['rss_delta'])}",
                      f"- tracemalloc Δ {size(result['traced_bytes_delta'])}"])
        for section, title in (("allocations", tr("Allocations (bytes)", "内存分配（字节）")),
                               ("objects", tr("Object counts", "对象数量")), ("tasks", tr("Pending tasks", "等待任务"))):
            lines.append("## " + title)
            lines.extend(f"- {key}  {value:+}" for key, value in result["matched_delta"][section])
        return "\n".join(lines)
    if result.get("diagnosis_id"):
        lines.append(tr("Collection ID", "诊断编号") + f"  {result['diagnosis_id']}")
    if result.get("session_id"):
        lines.append(tr("Session", "会话") + f"  {result['session_id']}")
    if "window" in result:
        lines.append(tr("Window (UTC)", "时间范围（UTC）") + "  " + " — ".join(clock(t) for t in result["window"]))
    caps = result.get("capabilities")
    if caps:
        lines.extend(["", "## " + tr("Observation readiness", "观测能力"),
                      "- " + tr("Collector Python", "采集器 Python") + f"  {caps['collector']['python']}",
                      "- " + tr("Free space on data volume", "数据盘剩余空间") +
                      "  " + size(caps.get("free_bytes", {}).get("data")),
                      "- " + tr("Core configuration", "Core 日志配置") + "  " +
                      STATUS[caps["core_config"]][int(zh)] + " " + (caps["core_level"] or ""),
                      "- " + tr("Runtime tracing configured", "配置开启运行轨迹") + "  " +
                      switch(caps["runtime_trace_configured"]),
                      "- " + tr("Session tracing configured", "配置开启会话轨迹") + "  " +
                      switch(caps["session_trace_configured"]),
                      "- " + tr("Log files found", "找到的日志文件数") + f"  {len(caps['logs'])}",
                      "- " + tr("Collector tools", "采集器可用工具") + "  " +
                      " · ".join(f"{k} {switch(v)}" for k, v in caps["tools"].items())])
    if "observations" in result:
        lines.extend(["", "## " + tr("Observations and next checks", "诊断线索与验证建议"),
                      tr("These observations need verification against the workload and code.",
                         "以下线索需要结合实际负载和源码验证。")])
        if not result["observations"]:
            lines.append(tr("No configured threshold was crossed.", "当前证据未触发预设的异常条件。"))
        for item in result["observations"]:
            lines.append(f"- {item['message']} {item['subject']}  " + " · ".join(item["refs"]))
    if result.get("system"):
        system = result["system"]
        lines.extend(["", "## " + tr("Host peaks", "主机峰值"),
                      f"- CPU {system['peak_cpu_pct']}%  {system['peak_cpu_ref']}",
                      "- " + tr("Memory", "内存") + f" {system['peak_memory_pct']}%  {system['peak_memory_ref']}",
                      "- " + tr("Minimum free data volume space", "数据盘最小剩余空间") +
                      "  " + size(system.get("data_min_free_bytes"))])
        io = system.get("io_bytes_per_second")
        if io:
            lines.append("- " + tr("Average disk read / write per second", "磁盘每秒平均读取 / 写入") +
                         f"  {size(io.get('read_bytes'))} / {size(io.get('write_bytes'))}")
    if "processes" in result and not result["processes"]:
        lines.append(tr("No matching processes in this sample.", "此样本中没有匹配的进程。"))
    if result.get("processes") and "samples" not in result:
        lines.extend(["", "## " + tr("Process topology", "进程拓扑"),
                      tr("| Role | PID and birth | Parent PID |", "| 进程角色 | PID 与创建时间 | 父进程 PID |"),
                      "|---|---|---:|"])
        lines.extend(f"| {p['role']} | {p['identity']} | {p['ppid']} |" for p in result["processes"])
    elif result.get("processes"):
        lines.extend(["", "## " + tr("Observed processes", "进程观测"),
                      tr("| Role | PID and birth | Samples | CPU % | RSS | RSS Δ | Threads |",
                         "| 角色 | PID 与创建时间 | 样本数 | CPU % | RSS | RSS 变化 | 线程数 |"),
                      "|---|---|---:|---:|---:|---:|---:|"])
        for p in result["processes"]:
            lines.append(f"| {p['role']} | {p['identity']} | {p.get('samples', 1)} | {p.get('cpu_pct_one_core', '?')} "
                         f"| {size(p.get('rss'))} | {size(p.get('rss_delta'))} | {p.get('threads', '?')} |")
    if result.get("counts"):
        lines.extend(["", "## " + tr("Event counts", "事件统计"),
                      " · ".join(f"{name} × {count}" for name, count in result["counts"].items())])
    if result.get("session"):
        meta = result["session"]
        lines.extend(["", "## " + tr("Session context", "会话信息"),
                      "- " + tr("Mode", "模式") + f"  {meta.get('mode', '?')}",
                      "- " + tr("Archived", "已归档") + "  " + switch(meta["archived"]),
                      "- " + tr("Matched / unmatched tool calls", "已匹配 / 未匹配的工具调用") +
                      f"  {result.get('tool_pairs', 0)} / {result.get('unmatched', 0)}"])
        for table, rows in meta.get("team", {}).items():
            lines.append(f"- {table}  {len(rows)}")
    if result.get("longest_intervals"):
        lines.extend(["", "## " + tr("Observed event gaps, including any unobserved work", "相邻事件间隔（可能包含未记录的工作）")])
        for hop in result["longest_intervals"][:5]:
            lines.append(f"- {hop['from']} → {hop['to']}  {hop['gap_ms']} ms  " + " · ".join(hop["refs"]))
    if "events" in result:
        lines.extend(["", "## " + tr("Timeline and evidence", "时间线与证据")])
        for event in result["events"]:
            details = [str(event[key]) for key in ("request_id", "frame", "tool_name", "severity") if event.get(key)]
            details.extend(f"{key}={event[key]}" for key in (
                "duration_ms", "worker_loop_beat_age", "last_rx_age", "send_pending", "receive_pending",
                "forward_queued", "pending", "waiters", "delivered_to_gateway",
            ) if key in event)
            if event.get("stack"):
                details.append(" → ".join(event["stack"][:3]))
            lines.append(f"- {clock(event['timestamp'])}  {event['type']}  {' · '.join(details)}  {event['ref']}")
    if result.get("gaps"):
        lines.extend(["", "## " + tr("Coverage gaps", "证据缺口"),
                      " · ".join(f"{GAPS.get(k, (k, k))[int(zh)]} × {v}" for k, v in result["gaps"].items())])
    return "\n".join(lines)
