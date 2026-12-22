# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Localize human-facing results independently of stable field and event names."""

from datetime import datetime, timezone

MESSAGES = {
    "team_publish": ("Core reported a Team event publication failure. Check subsequent mailbox or board activity.",
                     "Core 记录了团队事件发布失败，请核对后续收件箱或看板活动。"),
    "team_deferred": ("A pending interrupt deferred mailbox delivery. Check resumption and subsequent attempts.",
                      "待处理中断延后了收件箱投递，请检查恢复与后续投递。"),
    "skill_omitted": ("Skill prompt branches omitted. Check selection before inferring invocation.",
                      "Skill 提示中有分支被省略，请核对检索和实际调用记录。"),
    "skill_stale": ("The session used a stale skill index snapshot.", "该会话的 Skill 索引快照已过期。"),
    "ambiguous_tool": ("Repeated call ID in the same scope. Pairing is ambiguous.",
                       "同一作用域内调用编号重复，无法唯一匹配工具结果。"),
    "worker_stack": ("Three diagnostics repeated a Worker stack. Verify with fresh probes in case of a cached heartbeat.",
                     "三条诊断记录中的 Worker 栈一致，可能复用了缓存心跳，请使用独立探针复核。"),
    "gateway_lock": ("A Front send waited for the lock. Verify the request in the slow-send log before attribution.",
                     "Front 发送有锁等待，请先用慢发送日志核实对应的请求。"),
    "gateway_send": ("A WebSocket write was slow. Verify the request in the Front slow-send log.",
                     "WebSocket 写入较慢，请先用 Front 慢发送日志核实对应的请求。"),
    "ipc_lock": ("IPC writers waited for the write lock. Check the current writer and flow control.",
                 "IPC 写入方等待写锁，请检查当前写入者和流控状态。"),
    "schedule": ("Loop callback delayed. Inspect this loop's thread and awaiting tasks.",
                 "事件循环回调延迟，请查看对应线程和等待中的协程。"),
    "repeated_stack": ("The delayed loop thread repeated a stack. Check the blocking call.",
                       "延迟的事件循环线程连续出现相同调用栈，请检查阻塞点。"),
    "busy_loop": ("High CPU coincided with a delayed loop. Compare GIL-holder stacks and business progress.",
                  "事件循环延迟期间出现高 CPU，请对比 GIL 持有栈和业务进展，排查忙循环。"),
    "lock_cycle": ("A directed wait cycle persisted. Verify ownership, cancellation and timeouts.",
                   "连续快照显示循环等待，请核实持有关系、取消机制和超时，排查死锁。"),
    "pool": ("Default executor at capacity with repeated queueing. Check pool starvation.",
             "默认线程池达到容量上限且持续排队，请排查线程池饥饿。"),
    "fd_pressure": ("File descriptor usage reached 90% of the soft limit.", "文件描述符使用量达到软限制的 90%。"),
    "rss_jump": ("RSS increased by at least 32 MiB in one interval.", "单个采样间隔内 RSS 增长至少 32 MiB。"),
    "competition": ("High host CPU with competing processes. Check external load.",
                    "主机 CPU 繁忙且有其他高占用进程，请检查外部负载。"),
    "attach": ("CPU capture unavailable. Check tool, target compatibility and attach permissions.",
               "CPU 采样不可用，请检查工具、目标解释器兼容性和附加权限。"),
    "ack_missing": ("Required ACK unseen in this window. Check later logs and generation.",
                    "窗口内未观察到必需的 ACK，请核对后续日志和连接代次。"),
    "transport": ("First observed delivery or sequence deviation. Selective logging may omit stream frames.",
                  "观测到首个投递或序号偏差。流式帧可能未逐条记入日志。"),
    "backlog": ("Queue grew in three observations. Check consumer progress.",
                "连续三次观测到队列增长，请核对消费进度。"),
    "credits": ("Credit pressure observed. Check receive and release rates at the peer.",
                "观测到流控额度紧张，请核对对端接收和释放速率。"),
    "unbounded_growth": ("An LRU cache without a size bound kept growing. Verify key cardinality and lifetime.",
                         "无容量上限的 LRU 缓存持续增长，请核对键的种类数量和生命周期。"),
    "bounded_growth": ("A bounded LRU cache grew. Check whether it stabilizes at capacity.",
                       "有容量上限的 LRU 缓存正在增长，请核对达到上限后是否趋稳。"),
    "at_capacity": ("A bounded LRU cache stabilized at its limit. Check reuse before attributing a leak.",
                    "有界 LRU 缓存达到上限后趋稳，请先核对复用情况。"),
    "retaining_path": ("Object counts grew and a sampled owner path recurred. Verify when the owner releases it.",
                       "对象数量持续增长且重复观测到同一类持有路径，请核实持有者的释放时机。"),
    "surviving_task": ("New tasks survived multiple samples. Check completion, cancellation and subscriptions.",
                       "新增异步任务在多次采样中持续存活，请核对完成、取消和订阅清理。"),
    "growing_stack": ("Tracked memory and a matched allocation site grew repeatedly. Inspect the release path.",
                      "跟踪堆和同一分配位置持续增长，请检查对应释放路径。"),
    "tracer_growth": ("The tracer's own memory grew. Repeat without tracing to estimate its impact.",
                      "跟踪器自身内存持续增长，请关闭跟踪后复测以估计影响。"),
    "periodic_growth": ("Growth during sampling. Verify comparable work and idle recovery before diagnosing a leak.",
                        "定时采样期间出现增长，请在等量负载下核对空闲回收情况后再判断泄漏。"),
    "heap_incomplete": ("Insufficient or inconsistent Worker snapshots. Trend analysis omitted for this identity.",
                        "Worker 堆快照不足或记录不一致，已跳过该身份的趋势推断。"),
    "heap_gap": ("Missing readings. Only compare complete idle series.", "部分读数缺失，仅比较完整的空闲期序列。"),
    "post_idle": ("Retained growth after equal batches. Inspect owner lifetime and cache bounds.",
                  "等量负载空闲后仍持续增长，请核实持有者生命周期和缓存上限。"),
    "plateau": ("Tracked heap returned near baseline. Check warm reuse.", "跟踪堆已回落至基线附近，请核对预热复用。"),
    "untraced": ("RSS grew without matching traced growth. Check native allocation and allocator retention.",
                 "RSS 增长与跟踪堆趋势不一致，请检查原生分配和分配器保留。"),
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
    "wire_rejected": ("A frame failed forwarding or received a negative ACK. Check the route and later replay.",
                      "发现帧转发失败或否定回执，请核对路由及后续重放。"),
    "delivery": ("Delivery unconfirmed at completion. Check cancellation, later ACKs and explicit forwarding errors.",
                 "完成时未确认投递，请检查取消记录、后续回执及明确的转发错误。"),
    "terminal_conflict": ("Terminal records disagree. Verify dispatch and generation before assigning the failure.",
                          "终态记录相互矛盾，请先核对调度编号与代次再判断故障位置。"),
    "forward_rejected": ("Dispatch reported success but forwarding failed for at least one frame. Check the route and replay.",
                         "调度结果为成功，但至少一帧转发失败。请检查路由与重放记录。"),
    "client_failure": ("Forwarding and a client rendering failure were both observed. Check client event identity and state.",
                       "同次请求观察到转发成功和客户端渲染失败，请核对客户端事件标识与状态。"),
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
    "skill_profile_invalid": ("Skill snapshot unavailable or failed validation", "Skill 检索快照不可读或校验失败"),
    "probe_missing": ("Target has no fresh verified probe", "目标进程缺少有效的实时探针记录"),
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
    "model_input_limit": ("Trace input decoding budget reached", "轨迹输入解析达到限额"),
    "model_input_unavailable": ("Trace payload or model input unavailable", "轨迹载荷或模型输入不可用"),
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


PROFILE_STATUS = {
    "manual_required": (
        "Run this single command in your own terminal within 15 minutes. Enter the password only there. "
        "Only py-spy runs as root. The result and flame graph are generated automatically.",
        "请在 15 分钟内在本机终端执行下方整条命令，密码只在终端输入。仅 py-spy 以管理员权限运行，完成后自动分析并生成火焰图。",
    ),
    "ready": ("Process identity verified. Starting capture.", "已核对进程身份，即将开始采样。"),
    "pending": ("Waiting for the manual capture. Resume with the same profile ID.",
                "正在等待手动采样完成，可用同一采样编号继续读取。"),
    "expired": ("This capture request expired. Rediscover the target before requesting another sample.",
                "采样请求已过期，请重新发现目标进程并生成采样命令。"),
    "manual_failed": ("Capture failed or was cancelled. Check the terminal and request a new sample.",
                      "采样失败或已取消，请查看终端提示，重新生成采样命令。"),
}


BOUNDARY = {
    "worker_stall": ("The Worker reported a stalled request. Compare loop stacks with IPC and CPU progress.",
                     "Worker 报告请求停滞，请对照事件循环栈、IPC 收包和 CPU 进展。"),
    "gateway_lock": ("Front spent most of the slow send waiting for the Gateway lock. Check who held it.",
                     "Front 的慢发送主要耗时在等待 Gateway 发送锁，请核对持锁者。"),
    "gateway_write": ("The WebSocket write dominated the slow send. Check peer reads and backpressure.",
                      "慢发送主要耗时在 WebSocket 写入，请核对对端读取和背压。"),
    "ipc_retained": ("IPC delivery was deferred or an ACK could not be sent. Check reattachment and replay.",
                     "IPC 投递延后或回执未能发出，请核对重连和重放。"),
    "negative_ack": ("A frame was rejected or negatively acknowledged. Check forwarding and later replay.",
                     "帧被拒收或收到否定回执，请核对转发与后续重放。"),
    "gateway_forward": ("Forwarding to Gateway failed. Check route lifetime and connection state.",
                        "Gateway 转发出现失败，请核对路由有效期和连接状态。"),
    "worker_failure": ("Worker execution or publication failed. Inspect the earliest failure reference.",
                       "Worker 执行或发布失败，请检查最早的异常记录。"),
    "client_render": ("A client rendering failure was recorded. Verify the event and reducer state.",
                      "客户端记录了渲染失败，请核对事件和状态处理。"),
    "business_error": ("History recorded an application error. Check the producing operation.",
                       "会话历史记录了业务错误，请检查产生该错误的操作。"),
}
SUPPORT = {
    "observed": ("Observed boundary only", "仅确认异常边界"),
    "wire": ("Matched send, rejection and negative ACK on one wire", "已匹配同一帧的发送、拒收和否定回执"),
    "probe": ("Two independent probes matched the delayed loop frame", "两次独立探针采样匹配到延迟循环中的同一栈帧"),
}
CHAIN_GAPS = {
    "ambiguous_attempt": ("Conflicting identities for one dispatch", "同一调度存在身份冲突"),
    "unbound_stall": ("Stall missing an exact active Worker dispatch", "停滞记录无法绑定到唯一在执行的 Worker 调度"),
    "missing_birth": ("No valid same-birth Worker samples bracketing the stall", "停滞前后缺少同一创建时间的有效 Worker 样本"),
    "unconfirmed_wire": ("No unique ordered send, rejection and negative ACK on one wire",
                         "无法按顺序匹配同一帧的唯一发送、拒收和否定回执"),
    "unconfirmed_stack": ("No independent repeated loop-frame match", "缺少独立采样的重复循环栈帧匹配"),
    "untimed": ("Untimed deviations excluded from ordering", "异常事件缺少时间，未参与排序"),
    "no_dispatch": ("Deviation without a unique dispatch", "异常无法绑定唯一调度"),
}


def localize(result: dict, lang: str) -> None:
    if result.get("attach") in PROFILE_STATUS:
        result["message"] = PROFILE_STATUS[result["attach"]][int(lang == "zh")]
    if result.get("hotspot"):
        top = result["hotspot"]
        description = "样本中最常见的最深 Python 栈帧" if lang == "zh" else "Most frequent deepest Python frame"
        result["message"] = (
            f"{description}  {top['frame']} · {top['samples']}/{result['stack_samples']} ({top['share_pct']}%)"
        )
    causality = result.get("causality", {})
    for chain in causality.get("chains", []):
        chain["message"] = BOUNDARY[chain["boundary"]][int(lang == "zh")]
        chain["support_message"] = SUPPORT[chain["support"]][int(lang == "zh")]
    for gap in causality.get("gaps", []):
        gap["message"] = CHAIN_GAPS[gap["code"]][int(lang == "zh")]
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
    if result.get("profile_id"):
        lines.append(tr("CPU profile ID", "CPU 采样编号") + f"  {result['profile_id']}")
    if result.get("identity"):
        lines.append(f"- {result.get('role', '')} {result['identity']}")
    if result.get("attach") in PROFILE_STATUS:
        lines.append(result["message"])
        if result["attach"] == "manual_required":
            lines.extend(["", "```sh", result["command"], "```"])
        return "\n".join(lines)
    if "live_bytes" in result:
        lines.extend(["## " + tr("Memray allocations live at capture end", "Memray 采集结束时仍存活的分配"),
                      tr("Native frames", "原生栈") + " " + switch(result["native_traces"]),
                      tr("Peak / live", "峰值 / 存活") + f" {size(result['peak_bytes'])} / {size(result['live_bytes'])}"])
        lines.extend(f"- {size(value)}  {stack}" for stack, value in result["live_stacks"])
        comparison = result.get("native_comparison")
        if comparison:
            lines.append("## " + tr("Changes from the Memray baseline", "相对 Memray 基线的变化"))
            lines.append(tr("Peak / live change", "峰值变化 / 存活量变化") +
                         f"  {size(comparison['peak_delta'])} / {size(comparison['live_delta'])}")
            for row in comparison["changes"]:
                lines.append(f"- {row['stack']}  {size(row['before'])} → {size(row['after'])}  Δ {row['delta']:+} B")
            lines.append(tr("Verify equal work and cleanup. End-of-capture allocations may still be in use.",
                            "请核对等量负载和清理时机。采集结束时仍存活的分配可能还在使用。"))
        return "\n".join(lines)
    if "stack_samples" in result:
        if result.get("profile_id"):
            lines.append(tr("Capture window (UTC)", "采样窗口（UTC）") +
                         f"  {clock(result['started'])} — {clock(result['ended'])}")
            lines.append(tr("Requested duration and rate", "指定采样时长与频率") +
                         f"  {result['duration']} s · {result['rate_hz']} Hz")
        resource = result.get("resources")
        if resource:
            lines.append(tr("Process CPU (% of one core)", "进程 CPU（单核占比）") +
                         f"  {resource['cpu_pct_one_core']}% · {resource['seconds']} s")
            lines.append("- RSS  " + " → ".join(size(v) for v in resource["rss"]))
            lines.append("- " + tr("Threads", "线程数") + "  " + " → ".join(map(str, resource["threads"])))
        progress = result.get("worker_progress")
        if progress:
            if progress.get("received"):
                lines.append(tr("Worker received / finished / OK / delivered to Gateway",
                                "Worker 接收 / 完成 / 成功 / 已投递 Gateway") + "  " +
                             " / ".join(str(progress[k]) for k in ("received", "finished", "ok", "delivered")))
                if progress.get("finished"):
                    slow = progress["slowest"]
                    lines.append(tr("Median / longest measured dispatch", "已匹配请求耗时中位数 / 最大值") +
                                 f"  {progress['median_ms']} / {slow['ms']} ms · " + " → ".join(slow["refs"]))
            else:
                lines.append(tr("No attributable Worker receive events in the sampled log window.",
                                "日志窗口内未找到可归属到该 Worker 的请求接收记录。"))
            if progress["gaps"]:
                lines.append(tr("Worker log coverage is incomplete.", "Worker 日志覆盖不完整。"))
        if result.get("gil_only"):
            lines.append(tr("Only GIL holders sampled.", "仅采样 GIL 持有线程。"))
        total = result["stack_samples"]
        if result.get("svg"):
            lines.append(tr("Flame graph", "火焰图") + f"  `{result['svg']}`")
        if result.get("report"):
            lines.append(tr("Saved report", "已保存报告") + f"  `{result['report']}`")
        lines.append(tr("Stack samples", "调用栈样本数") + f"  {total}")
        if result.get("hotspot"):
            lines.append(result["message"])
            if result.get("hot_path"):
                path = result["hot_path"]
                lines.append(tr("Most frequent call path", "最常见的调用路径") +
                             f"  {path['samples']}/{total}  " + " → ".join(path["frames"]))
            lines.append(tr("This share describes sampled stacks. Check workload progress and thread CPU before attribution.",
                            "该比例表示调用栈样本占比。请结合业务进展和线程 CPU 判断原因。"))
        lines.append(tr("Skipped lines", "跳过的行数") + f"  {result['skipped_lines']}")
        for key, title in (("deepest_python", tr("Deepest recognized frame", "最深的可识别栈帧")),
                           ("inclusive", tr("Stacks containing this frame", "包含该栈帧的样本"))):
            lines.append("## " + title)
            lines.extend(f"- {frame}  {weight} / {total} ({weight / total:.1%})" for frame, weight in result[key])
        return "\n".join(lines)
    if "baseline" in result:
        stages = result["stages"]
        lines.append("## " + tr("Execution comparison", "执行阶段对比"))
        lines.append(tr("Matched executions / differences", "匹配执行数 / 差异数") +
                     f"  {stages['matched']} / {stages['difference_count']}")
        for change in stages["differences"][:12]:
            state = {"added": tr("added", "新增"), "missing": tr("missing", "缺失"),
                     "changed": tr("changed", "变化")}[change["kind"]]
            lines.append(f"- {change['source']} · {change['stage']} · {state} · #{change['step']}  " +
                         " → ".join(f"{change[k].get('type', '∅')} {change[k].get('tool_name') or ''} "
                                    f"{change[k].get('ref', '')}" for k in ("baseline", "target")))
            for call in change["call_count_changes"]:
                lines.append("  - " + tr("Observed calls", "观测调用次数") +
                             f" · {call['tool']}  {call['counts'][0]} → {call['counts'][1]}")
            for key in ("ok", "delivered", "delivered_to_gateway", "status_code", "rendered", "error_type"):
                a, b = change["baseline"].get(key), change["target"].get(key)
                if a != b:
                    lines.append(f"  - {key}  " + " → ".join(
                        switch(value) if isinstance(value, bool) else str(value) if value is not None else "?"
                        for value in (a, b)
                    ))
        if stages["median_durations"]:
            lines.append("## " + tr("Median duration by stage", "各阶段耗时中位数"))
            for stage, values in stages["median_durations"].items():
                lines.append(f"- {stage}  {values['baseline_ms']} → {values['target_ms']} ms "
                             f"({values['delta_ms']:+} ms) · n={values['counts']}")
        if stages["resources"]:
            lines.append("## " + tr("Resource changes by role", "各进程角色的资源变化"))
            for role, row in stages["resources"].items():
                if not row["delta"]:
                    lines.append(f"- {role}  " + tr("No unique comparable sample", "缺少可唯一匹配的样本"))
                    continue
                lines.append(f"- {role}  " + " · ".join(
                    f"{k} {v:+}" if k == "cpu_pct_one_core" else f"{k} {size(v)}" +
                    ("/s" if k.endswith("_per_sec") else "") for k, v in row["delta"].items()
                ))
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
    if "heap_runs" in result or "retention" in result:
        runs = result["heap_runs"] if "heap_runs" in result else [result["retention"]]
        for run in runs:
            heading = (tr("After idle", "空闲后") if run["basis"] == "equal_idle"
                       else tr("Periodic heap samples", "定时堆采样"))
            lines.append("## " + heading + " · " + run["identity"])
            lines.append(" → ".join(run["refs"]))
            if run["basis"] == "periodic":
                for key, series in run["counters"].items():
                    lines.append(f"- {key}  " + " → ".join("?" if v is None else str(v) for v in series))
            for group, sites in run["sites"].items():
                if sites:
                    lines.append("### " + tr("Consistently growing entries", "持续增长的条目") + f" · {group}")
                for site in sites[:5]:
                    unit = f" · {site['per_unit']:+.2f}" + tr(" per unit", " / 单位负载") if "per_unit" in site else ""
                    lines.append(f"- {site['site']}  Δ {site['delta']:+}{unit}")
            owner = run["owner"]
            if owner:
                lines.append("- " + owner["type"] + "  " + " → ".join(map(str, owner["counts"])))
                for path in owner["paths"]:
                    lines.append("  - " + tr("Repeated owner path", "重复持有路径") +
                                 f" × {path['samples']}  " + " ← ".join(path["chain"]))
                if owner.get("cache_site"):
                    lines.append("  - " + tr("Observed holding cache", "观测到的持有缓存") + "  " + owner["cache_site"])
            for cache in run["caches"]:
                limit = cache["limit"] if cache["limit"] is not None else tr("unbounded", "无限制")
                lines.append(f"- LRU {cache['site']}  " + " → ".join(map(str, cache["entries"])) +
                             " · " + tr("Capacity", "容量") + f" {limit}")
            for task in run["surviving_tasks"]:
                lines.append("- " + tr("Still pending since", "持续等待起点") +
                             f" {run['refs'][task['first_index']]} · {task['site']} × {task['count']}")
        if "heap_runs" in result:
            lines.extend(f"- {item['message']} {item['subject']} · " + " · ".join(item["refs"])
                         for item in result["observations"])
            return "\n".join(lines)
    if "matched_delta" in result:
        lines.extend([tr("Matched heap sites and counts", "两次快照共有的分配位置和计数"),
                      f"- RSS Δ {size(result['rss_delta'])}",
                      f"- tracemalloc Δ {size(result['traced_bytes_delta'])}"])
        for section, title in (("allocations", tr("Allocations (bytes)", "内存分配（字节）")),
                               ("objects", tr("Object counts", "对象数量")), ("tasks", tr("Pending tasks", "等待任务"))):
            lines.append("## " + title)
            lines.extend(f"- {key}  {value:+}" for key, value in result["matched_delta"][section])
        for group, entries in result.get("entered_top", {}).items():
            if entries:
                lines.append("## " + tr("New in top entries", "新进入前列的条目") + f" · {group}")
                lines.extend(f"- {key}  {value}" for key, value in entries[:8])
        for chain in result.get("holders", []):
            lines.append(tr("Possible retaining path", "可能的持有路径") + "  " + " ← ".join(chain))
        if result.get("trends"):
            lines.append("## " + tr("After idle · per workload unit", "空闲后趋势及每单位工作量增量"))
            for key, trend in result["trends"].items():
                readings = ", ".join(str(value) if value is not None else "?" for value in trend["idle"])
                lines.append(f"- {key}  [{readings}]  Δ {trend.get('per_unit', '?')}")
            lines.extend("- " + item["message"] + " " + item["subject"] for item in result["observations"])
        return "\n".join(lines)
    if result.get("chart"):
        caption = tr("Resource and communication charts", "资源与通信图表")
        lines.extend(["", f"![{caption}]({result['chart']})", ""])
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
    if result.get("preparation"):
        plan = result["preparation"]
        lines.append("## " + tr("Controlled reproduction in two terminals", "受控复现（两个终端分别执行）"))
        lines.append(tr("Only run after authorizing a new launch and instrumentation.",
                        "仅在已授权新启动和探针采集后执行。"))
        lines.extend(["```", *plan["commands"], "```"])
        lines.append(tr("Tool versions", "工具版本") + "  " + str(plan["tool_versions"]))
        if any(item.get("attach") == "permission_required" for item in result["processes"]):
            lines.append(tr(
                "py-spy needs permission. Use profile --identity for the selected target to get a manual command.",
                "py-spy 需要额外权限。选定目标后，用 profile --identity 获取手动执行的采样命令。",
            ))
        for target in result["processes"]:
            runtime = target.get("runtime")
            lines.append(f"- {target['identity']} " + (runtime["python"] if runtime else
                         tr("Runtime unverified", "运行时未验证")))
    for target in result.get("runtime", []) or result.get("processes", []):
        runtime = target.get("runtime")
        if not runtime:
            continue
        lines.append("## " + tr("Verified runtime", "已核实的运行时") + f" · {target['role']} {target['identity']}")
        lines.append(f"- Python {runtime['python']} · faulthandler {switch(runtime['fault_handler'])} · "
                     f"tracemalloc {switch(runtime['tracing'])}")
        for name, package in runtime["packages"].items():
            version = package.get("loaded_version") or package.get("distribution_version") or "?"
            lines.append(f"- {name} {version}")
        for logger in runtime["loggers"][:10]:
            handlers = ", ".join(f"{s['kind']}({s['level']})" for s in logger["handlers"])
            lines.append(f"- {logger['name']} · {logger['effective_level']} · {handlers}")
    if caps and caps.get("log_bounds"):
        lines.append("## " + tr("Observed log bounds, continuity unverified", "日志可见起止时间（连续性待核实）"))
        for key, bounds in caps["log_bounds"].items():
            lines.append(f"- {key}  {clock(bounds[0])} — {clock(bounds[1])}")
    if result.get("partial_log_bounds"):
        lines.append(tr("Observed timestamps do not span the entire window", "已有时间戳未覆盖整个窗口")
                     + "  " + ", ".join(result["partial_log_bounds"]))
    if result.get("observer"):
        cost = result["observer"]
        lines.append(tr("Collector sample loop", "采集循环开销") +
                     f"  {cost['seconds']} s · CPU {cost['cpu_pct_one_core']}% · RSS {size(cost['rss_peak'])}")
    if result.get("coverage"):
        coverage = result["coverage"]
        lines.append("## " + tr("Whole deployment across the collection", "全程部署观测"))
        lines.append(tr("Sampled / requested time", "采样跨度 / 计划时长") +
                     f"  {coverage.get('sampled_seconds', 0)} / {coverage['requested_seconds']} s")
        lines.append(tr("Retained / collected samples", "保留 / 已采样本") +
                     f"  {coverage['retained_samples']} / {coverage['samples']} · " +
                     tr("Retained since", "保留起点") + " " + clock(coverage["retained_since"]))
        lines.append(tr("Longest sample interval", "最长采样间隔") +
                     f"  {coverage['max_gap_seconds']} s · " + tr("Late intervals", "超时采样间隔数") +
                     f" {coverage['late_intervals']} · " + tr("Samples without a Worker", "未观测到 Worker 的样本") +
                     f" {coverage['no_worker_samples']}")
        extrema = {
            "cpu_pct": tr("Peak host CPU", "主机 CPU 峰值"),
            "memory_available": tr("Minimum available memory", "最低可用内存"),
            "read_bytes_per_second": tr("Peak disk read rate", "磁盘读取速率峰值"),
            "write_bytes_per_second": tr("Peak disk write rate", "磁盘写入速率峰值"),
            "program_free": tr("Minimum free space on program volume", "程序盘最低剩余空间"),
            "data_free": tr("Minimum free space on data volume", "数据盘最低剩余空间"),
            "temp_free": tr("Minimum free space on temporary volume", "临时目录所在盘最低剩余空间"),
            "logs_free": tr("Minimum free space on log volume", "日志盘最低剩余空间"),
        }
        for key, point in coverage["extrema"].items():
            value = point["value"]
            display = f"{value}%" if key == "cpu_pct" else size(value)
            if key.endswith("_per_second"):
                display += "/s"
            lines.append(f"- {extrema.get(key, key)}  {display} · " + clock(point["timestamp"]))
        if coverage["trigger_samples"]:
            lines.append(tr("Samples by trigger", "各触发条件的样本数") + "  " +
                         " · ".join(f"{key} × {count}" for key, count in coverage["trigger_samples"].items()))
        if coverage["worker_evictions"]:
            lines.append(tr("Worker summaries evicted", "Worker 汇总淘汰次数") + f"  {coverage['worker_evictions']}")
        for worker in coverage["workers"]:
            lines.append(f"- {worker['identity']} · " + tr("First / peak / last RSS", "首次 / 峰值 / 末次 RSS") +
                         "  " + " / ".join(size(worker[k]) for k in ("rss_first", "rss_peak", "rss_last")))
            if len(worker["windows"]) > 1:
                lines.append("  - " + tr("Recent five-minute RSS minima", "近期每五分钟最低 RSS") + "  " +
                             " · ".join(f"+{w['offset_seconds']}s {size(w['rss_min'])} (n={w['samples']})"
                                        for w in worker["windows"][-6:]))
        lines.append(tr("Detailed findings use retained samples. Check window counts before inferring growth.",
                        "详细分析使用保留的样本。判断增长前请核对各时间段的样本数。"))
    if result.get("incident"):
        info = result["incident"]
        lines.append("## " + tr("First incident", "首次触发现场") + "  " + clock(info["timestamp"]))
        lines.append(tr("Before / after / dropped", "触发前 / 触发后 / 丢弃") +
                     f"  {info['before']} / {info['after']} / {info['dropped']}")
        lines.extend("- " + MESSAGES[k][int(zh)] for k in info["reasons"])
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
        if "read_ms" in system or "write_ms" in system:
            lines.append("- " + tr("Mean disk read / write time", "平均磁盘读 / 写耗时") +
                         f"  {system.get('read_ms', '?')} / {system.get('write_ms', '?')} ms")
    if result.get("competitors"):
        lines.append("## " + tr("External load at last detailed sample", "最近一次详细采样的外部负载"))
        for process in result["competitors"][-1]["processes"]:
            lines.append(f"- PID {process['pid']} · CPU {process.get('cpu_pct', '?')}% · RSS {size(process['rss'])} · "
                         f"IO {size(process.get('io_bytes_per_sec'))}/s")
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
    if "worker_candidate" in result:
        for proc in result.get("processes", []):
            endpoint = proc.get("endpoint")
            if not endpoint:
                continue
            state = {
                "socket": tr("socket present", "套接字存在"), "missing": tr("socket missing", "套接字缺失"),
                "not_socket": tr("unexpected file type", "文件类型异常"), "unknown": tr("unverified", "未验证"),
            }[endpoint["state"]]
            scope = {
                "current": tr("current deployment", "当前部署"), "legacy": tr("legacy endpoint", "旧版端点"),
                "override": tr("explicit override", "指定端点"), "unverified": tr("scope unverified", "归属未核实"),
            }[endpoint["scope"]]
            lines.append(f"- {proc['identity']} · {scope} · {state} · " +
                         tr("AgentServer parent", "父进程为 AgentServer") + " " + switch(endpoint["agentserver_parent"]))
        if result["worker_candidate"]:
            lines.append(tr("Worker candidate, verify workload before attaching", "候选 Worker，采样前请核对业务进展") +
                         "  " + result["worker_candidate"])
        elif any(p["role"] == "worker" for p in result["processes"]):
            lines.append(tr("No unambiguous Worker candidate. Check launch and endpoint evidence.",
                            "无法选出唯一的候选 Worker，请核对启动与端点证据。"))
    if result.get("runtime"):
        lines.append("## " + tr("Runtime probes", "运行时探针"))
        for row in result["runtime"]:
            lines.append(f"- {row['role']} {row['identity']} · Python {row['runtime']['python']} · "
                         + tr("Peak loop lag", "事件循环最大延迟") + f" {row['peak_lag']:.3f} s")
            for edge in row["locks"][:8]:
                lines.append(f"  - {edge['waiter']} → {edge['lock']} → {edge['owner'] or '?'}")
            for stack in row["persistent"][:4]:
                lines.append(f"  - {stack['actor']} ×{stack['count']} " + " → ".join(stack["stack"][-5:]))
    causal = result.get("causality", {})
    if causal.get("chains") or causal.get("gaps"):
        lines.append("## " + tr("Cross-component evidence", "跨组件归因证据"))
        for chain in causal["chains"][-12:]:
            lines.append(f"### {chain['request_id']} · {chain['dispatch_id']} · " +
                         tr("Peer generation", "协议代次") + f" {chain.get('generation', '?')}")
            lines.extend([chain["message"], chain["support_message"]])
            for title, row in ((tr("Last progress", "异常前进展"), chain["last_progress"]),
                               (tr("First observed deviation", "首个可见偏差"), chain["first_deviation"])):
                detail = f"{clock(row['timestamp'])} · {row['type']} · {row['ref']}" if row else "?"
                lines.append(f"- {title}  {detail}")
            if chain.get("wire_path"):
                lines.append("- " + " → ".join(f"{p['type']} ({p['ref']})" for p in chain["wire_path"]))
            stall = chain.get("stall")
            if stall:
                lines.append("- " + tr("Heartbeat age / last IPC receive age", "心跳年龄 / IPC 最近收包距今") +
                             f"  {stall['worker_loop_beat_age']} s / {stall.get('last_rx_age', '?')} s · "
                             f"PID {stall['pid']} · {stall['receipt_ref']}")
                if stall.get("stack"):
                    lines.append("  - " + " ← ".join(stall["stack"][:4]))
            resource = chain.get("resources")
            if resource:
                lines.append(f"- {resource['identity']} · CPU {resource['cpu_pct_one_core']}% · "
                             f"RSS Δ {size(resource['rss_delta'])} · " + " → ".join(resource["refs"]))
                lines.append("  - " + tr("Host CPU / memory", "主机 CPU / 内存") +
                             f"  {resource['host_cpu_pct']}% / {resource['host_memory_pct']}%")
                if "read_bytes_per_second" in resource or "write_bytes_per_second" in resource:
                    lines.append("  - " + tr("Worker read / write", "Worker 读 / 写") +
                                 f"  {resource.get('read_bytes_per_second', '?')} / "
                                 f"{resource.get('write_bytes_per_second', '?')} B/s")
                if resource.get("matched_frame"):
                    lines.append(f"  - {resource['thread']} · {resource['matched_frame']}")
                if resource.get("task_candidates"):
                    lines.append("  - " + tr("Possible tasks on this loop", "该循环中的候选协程任务") +
                                 "  " + ", ".join(resource["task_candidates"]))
            for activity in chain["overlapping"]:
                lines.append("- " + tr("Overlapping activity", "同期活动") +
                             f"  {activity.get('tool_name') or activity['type']} · {activity['ref']}" +
                             (f" → {activity['end_ref']}" if activity.get("end_ref") else "") +
                             (f" · {activity['subject']}" if activity.get("subject") else ""))
            if chain["subsequent"]:
                lines.append("- " + tr("Later events", "后续事件") + "  " +
                             " → ".join(f"{p['type']} ({p['ref']})" for p in chain["subsequent"]))
        for gap in causal["gaps"]:
            lines.append(f"- {gap['message']} × {gap['count']} · " + " · ".join(gap["refs"]))
        if causal["chains"]:
            lines.append(tr("Overlap and event order alone cannot establish causation.",
                            "仅凭时间重叠和事件先后无法确认因果关系。"))
    transport = result.get("transport", {})
    if transport.get("lifecycle"):
        lines.append("## " + tr("Lifecycle and recovery", "生命周期与恢复"))
        for event in transport["lifecycle"][-12:]:
            facts = " · ".join(f"{key}={event[key]}" for key in (
                "worker_pid", "worker_instance", "generation", "worker_exit_code", "reason_code", "attempt",
                "backoff_ms", "outcome",
            ) if key in event)
            lines.append(f"- {clock(event['timestamp'])} {event['type']} {facts} {event['ref']}")
    if transport.get("routes"):
        lines.append("## " + tr("Protocol handoffs", "协议交接"))
        for route in transport["routes"][-12:]:
            lines.append(f"- {route['request_id']} · {route.get('dispatch_id', '?')} · "
                         + tr("Generation", "代次") + f" {route.get('generation', '?')} · {route['last_observed']}")
            outcomes = route.get("outcomes")
            if outcomes:
                states = {"unknown": "未知", "ok": "成功", "failed": "失败", "positive": "肯定",
                          "negative": "否定", "unconfirmed": "未确认", "mixed": "有成功也有失败",
                          "conflict": "冲突", "cancelled": "已取消", "rendered": "已渲染",
                          "forwarded": "已转发", "rejected": "转发失败"}
                for name, title in (("dispatch", tr("Dispatch", "调度")), ("receipt", tr("Receipt at completion", "完成时回执")),
                                    ("forwarding", tr("Frame forwarding", "帧转发")), ("wire_ack", tr("Wire ACK", "帧回执")),
                                    ("client", tr("Client rendering", "客户端渲染"))):
                    state = outcomes[name]["state"]
                    detail = " · ".join([states[state] if zh else state, *outcomes[name]["refs"]])
                    lines.append(f"  - {title}  {detail}")
            for hop in route["hops"][:16]:
                lines.append(f"  - {hop['from']} → {hop['to']}  {hop['ms']} ms  " + " · ".join(hop["refs"]))
    if transport.get("queues") or transport.get("credit_rates"):
        lines.append("## " + tr("Queues and flow control per second", "队列与流控（每秒）"))
        for queue in transport["queues"]:
            lines.append(f"- {queue['queue']}  Δ {queue['net_per_sec']}  " + " · ".join(queue["refs"]))
        for rate in transport["credit_rates"][-8:]:
            lines.append(f"- {rate['identity']}  {rate['per_second']}  " + " · ".join(rate["refs"]))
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
        profile = meta.get("skill_profile", {})
        if profile:
            lines.append("## " + tr("Skill retrieval snapshot", "Skill 检索快照"))
            lines.append(tr("Enabled", "已启用") + "  " + switch(profile["enabled"]) + " · " + profile["ref"])
            if profile["enabled"]:
                lines.append(tr("Estimated candidate tokens / budget", "候选估算词元数 / 预算") +
                             f"  {profile.get('estimated_candidate_tokens', '?')} / {profile.get('candidate_budget_tokens', '?')}")
                lines.append(tr("Prompt entries / total candidates", "提示条目 / 候选总数") +
                             f"  {profile.get('entry_count', '?')} / {profile.get('total_count', '?')}")
                lines.append(tr("Omitted branches", "省略分支") + f"  {profile.get('omitted_branch_count', '?')}")
        execution = result.get("execution", {})
        if execution.get("model_calls"):
            lines.append("## " + tr("Recorded model inputs", "轨迹记录的模型输入"))
            for call in execution["model_calls"][-12:]:
                lines.append(f"- {call.get('request_id') or '?'} · {call.get('subject') or '?'} · {call['ref']}")
                lines.append("  - " + tr("Messages / system blocks / tools / tool responses", "消息 / 系统块 / 工具 / 工具响应") +
                             "  " + " / ".join(str(call.get(key, "?")) for key in
                                              ("messages", "system_blocks", "tools", "tool_responses")))
                for match in call["matches"]:
                    comparison = tr("ID matched", "调用 ID 匹配")
                    if "same_text" in match:
                        comparison = (tr("Recorded texts match", "记录文本一致") if match["same_text"]
                                      else tr("Recorded texts differ", "记录文本不同"))
                    lines.append(f"  - {match['tool_call_id']} · {comparison} · {match['ref']}")
        if execution.get("turns"):
            lines.append("## " + tr("Requests and context windows", "请求与上下文窗口"))
            for turn in execution["turns"][-16:]:
                scope = " · ".join(turn[k] for k in ("request_id", "member_name", "subagent_id", "context_owner_id")
                                   if turn.get(k))
                lines.append(f"- {scope or '?'}  " + " → ".join(turn["outcomes"]) + " · " + " → ".join(turn["refs"]))
                if turn["tool_calls"]:
                    lines.append("  - " + tr("Calls", "工具调用") + "  " +
                                 " · ".join(f"{k} × {v}" for k, v in turn["tool_calls"].items()))
                point = turn.get("latest_context")
                if point:
                    lines.append("  - " + tr("Window tokens", "窗口词元数") +
                                 f"  {point.get('tokens_used', '?')} / {point.get('context_max', '?')} "
                                 f"({point.get('usage_pct', '?')}%) · {point['ref']}")
                    for name, part in point.get("parts", {}).items():
                        lines.append(f"    - {name}  {part.get('tokens', '?')}")
                for boundary in turn["compactions"]:
                    before = boundary.get("before", {}).get("tokens_used", "?")
                    after = boundary.get("after", {}).get("tokens_used", "?")
                    lines.append("  - " + tr("Windows around compaction", "压缩前后观测窗口") +
                                 f"  {before} → {after} · {boundary['ref']}")
        handoffs = execution.get("team_handoffs")
        if handoffs:
            lines.append("## " + tr("Team messages, task events and wake signals", "团队消息、任务事件与唤醒信号"))
            for path in handoffs["paths"][-16:]:
                lines.append("- " + (path.get("message_id") or path["task_id"]))
                for step in path["steps"]:
                    lines.append(f"  - {step['stage']} · {step.get('recipient', '')} · {step['ref']}")
                if "read" in path:
                    lines.append("  - " + tr("Read at collection", "采集时已读") + "  " + switch(path["read"]))
                if path.get("broadcast"):
                    receipt = " · ".join(f"{who} {switch(flag)}" for who, flag in path["handled"].items())
                    lines.append("  - " + tr("Broadcast handled", "广播处理回执") + "  " + (receipt or "?"))
            for wake in handoffs["wake_signals"][-8:]:
                lines.append(f"- {wake['stage']} · {wake.get('recipient', '?')} · {wake['ref']}")
            lines.append(tr("A wake signal or receipt alone cannot confirm model consumption.",
                            "仅凭唤醒信号或回执无法确认模型已消费消息。"))
        team = execution.get("team_snapshot", {})
        if team:
            lines.append("## " + tr("Team snapshot at collection", "采集时的团队快照"))
            if "unread_direct" in team:
                lines.append(tr("Unread direct messages", "未读直达消息") + f"  {team['unread_direct']}")
            for member, count in team.get("broadcasts_after_cursor", {}).items():
                lines.append(tr("Broadcasts after read cursor", "读取游标后的广播") + f"  {member} · {count}")
            for edge in team.get("unresolved", [])[:20]:
                lines.append(f"- {edge['task']} " + tr("depends on", "依赖") + f" {edge['requires']}")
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
                "lock_wait_seconds", "ws_send_seconds", "write_lock_seconds", "worker_exit_code",
                "forward_queued", "pending", "waiters", "delivered_to_gateway",
            ) if key in event)
            if event.get("stack"):
                details.append(" → ".join(event["stack"][:3]))
            lines.append(f"- {clock(event['timestamp'])}  {event['type']}  {' · '.join(details)}  {event['ref']}")
    if "test_evidence" in result:
        evidence = result["test_evidence"]
        labels = {"session": tr("session only", "仅会话匹配"), "request": tr("request", "请求匹配"),
                  "unlinked": tr("no match", "未关联"), "ambiguous": tr("ambiguous request", "请求归属不明确")}
        lines.append("## " + tr("Test failures and runtime evidence", "失败用例与运行证据"))
        lines.append(tr("Failures / cases", "失败数 / 用例数") + f"  {evidence['failed']} / {evidence['cases']}")
        for case in evidence["failures"]:
            lines.append(f"- {evidence['source']} #{case['case']} · {labels[case['match']]}  " +
                         " → ".join(case["refs"]))
            if case.get("errors"):
                lines.append("  - " + tr("Error signals", "异常信号") + "  " + " · ".join(case["errors"]))
            if case.get("final_seen"):
                lines.append("  - " + tr("Final response recorded. Verify the assertion and UI projection.",
                                         "已记录最终响应，请核对断言与界面展示。"))
    if "related" in result:
        related = result["related"]
        lines.append("## " + tr("Related local records", "本地相关记录"))
        lines.append(tr("Check the running revision before applying historical explanations.",
                        "历史记录仅供排查，请核对当前运行版本。"))
        for item in related["matches"]:
            lines.append(f"- {item['id']} · `{item['path']}`")
            for signal, refs in item["signals"].items():
                lines.append(f"  - {signal} · " + " · ".join(refs))
        if related["unavailable"]:
            lines.append(tr("Unavailable indexes", "不可用索引") + "  " + ", ".join(related["unavailable"]))
        if not related["matches"]:
            lines.append(tr("No matching records found.", "未发现匹配记录。"))
    if result.get("gaps"):
        lines.extend(["", "## " + tr("Coverage gaps", "证据缺口"),
                      " · ".join(f"{GAPS.get(k, (k, k))[int(zh)]} × {v}" for k, v in result["gaps"].items())])
    return "\n".join(lines)
