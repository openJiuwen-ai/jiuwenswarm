# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Advisory role guidance shared by the Long Horizon prompts (``cn`` / ``en``).

Ported from the LH research branch (``lh/worker_evidence.py``,
``lh/generalization_check.py``, ``lh/process_kill_guard.py``,
``lh/reference_client_spec.py``, ``lh/reviewer_execution.py`` at c7a6938).
The English texts keep the LH wording; benchmark-only parts are dropped (the
bundled public-reference helper command and benchmark path rewriting). Every
text has a ``cn`` counterpart selected by the run language; protocol tokens
(``<pact-gaps>``, check labels, markers) stay unchanged in both.
"""

from __future__ import annotations

from pathlib import Path

REVIEWER_EXECUTION_PROMPT_MARKER = "## Executable isolated review"
SCRATCH_GUIDANCE_MARKER = "## Scratch-only build boundary"


def _cn(language: str) -> bool:
    return language == "cn"


def worker_anytime_deliverable_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 随时可交付（anytime-deliverable/v1）\n"
            "尽早把一个有效、完整的交付物写到交付路径，然后在保持其有效的前提下继续改进。\n"
            "耗时较长的搜索或优化要定期以原子方式（先写临时文件再重命名）写出当前最佳结果，不要等程序结束才写。\n"
            "不要让任何一条命令耗尽剩余时间；为收尾和检查留出余量。\n"
        )
    return (
        "\n\n## Anytime deliverable (anytime-deliverable/v1)\n"
        "Write a valid, complete deliverable to the delivery path as early as possible; then improve it while "
        "keeping it valid.\n"
        "For a long search or optimization, periodically atomically write (temporary file, then rename) the current "
        "best result; do not wait for program exit.\n"
        "Never let one command consume the remaining time; leave margin for finish and checks.\n"
    )


def worker_ui_state_evidence_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 界面状态证据（面向用户的交付物）\n"
            "交付物有用户可见界面（Web 页面、TUI 等）时，结束前要实际运行应用，检查全新/空数据、全新账号或匿名访问、"
            "重启之后、数量为零或列表为空的情况。有真实浏览器时用浏览器，否则抓取渲染后的 HTML。\n"
            "需求点名的每个界面元素（计数与徽标、空状态文案、导航项、错误提示）都必须在这些状态下正确渲染，"
            "而不只是在有数据时。\n"
            "在 handoff 中加一小节 \"UI state evidence\"：检查过的状态、命令或 URL、观察到的结果。\n"
            "结束前在干净状态下运行项目的完整测试或检查命令，并在 handoff 中报告结果。\n"
        )
    return (
        "\n\n## UI state evidence (user-visible deliverables)\n"
        "When the deliverable has a user-visible interface (Web page, TUI, etc.), before finishing actually run "
        "the application and check fresh/empty data, a brand-new account or anonymous access, after restart, and "
        "zero counts or empty lists. Use a real browser when available; otherwise capture the rendered HTML.\n"
        "Every interface element named by the requirement (counts and badges, empty-state text, navigation items, "
        "error messages) must render correctly in these states, not only when data is present.\n"
        "In the handoff add a short \"UI state evidence\" section: states checked, command or URL, observed result.\n"
        "Before finishing, run the project's full test or check command in a clean state and report the result in "
        "the handoff.\n"
    )


def delivery_hygiene_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 交付卫生（阻塞验收的要求）\n"
            "交付源码不得硬编码宿主机绝对路径，包括工作区父目录或参考数据目录；路径应来自任务输入、协议参数或配置。\n"
            "运行时不得读取评测数据、参考答案或期望输出。\n"
            "交付物必须自包含。对于克隆或模拟的外部服务，交付树不得导入、内置或依赖该服务的官方客户端 SDK，"
            "也不得包含其生产环境主机名或端点。交付树内的测试只能使用协议层请求；如需用官方客户端做端到端验证，"
            "把验证脚本放在交付树之外的临时目录，并在结束前删除。\n"
            "结束前删除你自己在工作区之外复制的参考数据和临时文件。\n"
        )
    return (
        "\n\n## Delivery hygiene (blocking acceptance requirement)\n"
        "Deliverable source must not hardcode host absolute paths, including a workspace-parent or "
        "reference-data directory. Take paths from task input, protocol parameters, or configuration instead.\n"
        "At run time do not read evaluation, reference-answer, or expected-output data.\n"
        "The deliverable must be self-contained. For a cloned or simulated external service, the deliverable tree "
        "must not import, vendor or depend on that service's official client SDK, and must not contain its "
        "production hostnames or endpoints. Tests written inside the deliverable tree must use protocol-level "
        "requests only; put any end-to-end validation with the official client in a temporary directory outside "
        "the deliverable tree and delete it before finishing.\n"
        "Before finishing, remove your own copies of reference data and temporary files outside the workspace.\n"
    )


def reviewer_delivery_hygiene_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 交付卫生关卡（阻塞）\n"
            "检查交付源码没有硬编码任何宿主机绝对路径，包括工作区父目录或参考数据目录；路径必须来自任务输入、"
            "协议参数或配置。检查运行时代码不读取评测数据、参考答案或期望输出。检查交付物是否自包含：在候选副本的"
            "所有路径（包括测试、fixture 和脚本）中搜索被克隆或模拟服务的官方客户端 SDK 的导入或内置副本，以及该服务的"
            "生产环境主机名或端点。交付树中出现任何此类导入、内置依赖、主机名或端点都是阻塞问题，即使只有测试使用。"
            "交付树内允许协议层测试。任何违规，包括访问真实外部服务或依赖生产端点，都是阻塞问题：把候选退回给 Worker，"
            "不要接受。\n"
            + reviewer_reference_client_spec_guidance(language)
        )
    return (
        "\n\n## Delivery hygiene gate (blocking)\n"
        "Check that deliverable source hardcodes no host absolute path, including a workspace-parent or "
        "reference-data directory; paths must come from task input, protocol parameters, or configuration. "
        "Check that runtime code does not read evaluation, reference-answer, or expected-output data. "
        "Check that the deliverable is self-contained: search every path of the candidate copy, including tests, "
        "fixtures and scripts, for imports or vendored copies of a cloned or simulated service's official client "
        "SDK and for that service's production hostnames or endpoints. Any such import, vendored dependency, "
        "hostname or endpoint in the deliverable tree is blocking, even when only tests use it. "
        "Protocol-level tests inside the deliverable tree are allowed. "
        "Any violation, including touching a real external service or relying on a production endpoint, is a "
        "blocking problem: return the candidate to the Worker instead of accepting it.\n"
        + reviewer_reference_client_spec_guidance(language)
    )


def worker_generalization_check_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 泛化自查（未见过的输入）\n"
            "交付物必须在公开示例之外的输入上同样正确。不要对公开 fixture、golden 文件或期望输出做特判、查表或硬编码。\n"
            "结束前构造若干公开 fixture 中没有的新输入（新的源文件、模块、数据及其组合，覆盖跨文件、边界和少见结构），"
            "确认行为同样正确。\n"
            "期望的可观察行为应来自原始需求、已有的使用方或调用方、或上游公开测试，而不是来自新写的辅助函数或你自己的"
            "测试：自测可能重复同一个错误约定。新增或修改辅助函数或约定后，在最终候选上实际调用现有的调用方或公开入口，"
            "与这个独立期望对比。任务涉及边界或状态转换（多个调用方、错误或空输入、前后状态）时要包含进去。"
            "每项检查都报告命令、期望结果和观察到的结果；如实报告不可用、未运行或失败的检查。\n"
        )
    return (
        "\n\n## Generalization self-check (unseen inputs)\n"
        "The deliverable must work on inputs that are not the public examples. Do not special-case, table lookup "
        "or hardcode public fixtures, golden files or expected outputs.\n"
        "Before finishing, construct several new inputs absent from the public fixtures (new source files, modules, "
        "data and combinations covering cross-file, boundary and rare structures) and confirm the behavior is "
        "equally correct on them.\n"
        "Derive expected observable behavior from the original request, an existing consumer or caller, or "
        "upstream public tests, not from a new helper or your own tests: a self-test can repeat the same wrong "
        "contract. After adding or changing a helper or contract, exercise the actual existing caller or public entry "
        "point on the final candidate and compare it with that independent expectation. Where the task has a "
        "relevant boundary or transition (multiple callers, error or empty input, before/after state), include it. "
        "For each check, report the command, expected result and observed outcome; report an unavailable, unrun or "
        "failed check honestly.\n"
    )


def reviewer_generalization_check_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 新输入泛化关卡（阻塞）\n"
            "在公开测试之外，于交付树之外的临时目录中构造若干公开 fixture 中没有的新输入，覆盖任务点名的每一类功能，"
            "尤其是跨文件、跨模块的关系行为（引用、调用关系、依赖）。按任务规格判断结果；任何不一致都是阻塞缺口。\n"
            "期望的可观察行为应来自原始需求、已有的使用方或调用方、或上游公开测试，并独立于候选实现及其自测。候选自带的"
            "测试可能编码了同一个错误的新辅助函数或约定，因此不是独立证据。在最终候选上实际调用现有调用方或公开入口，"
            "把观察结果与期望对比；任务涉及边界或状态转换（多个调用方、错误或空输入、前后状态）时要包含进去。任何不一致"
            "都是阻塞缺口。\n"
            "把每个检查项标记为 'novel-input-tested' 或 'public-fixture-only'；只在公开 fixture 上验证过的功能类别不能"
            "单独支撑 clean 结论。每项检查记录命令、期望和观察结果；不可用、未运行或失败的检查不能支撑 clean 结论。\n"
            "对公开示例做特判、查表或硬编码是阻塞缺口：把候选退回给 Worker。\n"
        )
    return (
        "\n\n## Novel-input generalization gate (blocking)\n"
        "Beyond the public tests, in a temporary directory outside the deliverable tree, construct several new "
        "inputs absent from the public fixtures and cover every function class the task names, especially "
        "cross-file and cross-module relational behavior (references, call relationships, dependencies). Judge "
        "results by the task specification; any mismatch is a blocking gap.\n"
        "Derive expected observable behavior from the original request, an existing consumer or caller, or "
        "upstream public tests, independently of the candidate implementation and its self-tests. Passing candidate "
        "tests can encode the same wrong new helper or contract, so they are not independent evidence. Exercise the "
        "actual existing caller or public entry point on the final candidate and compare the observed result with "
        "that expectation; where the task has a relevant boundary or transition (multiple callers, error or empty "
        "input, before/after state), include it. Any mismatch is a blocking gap.\n"
        "Mark each checked item 'novel-input-tested' or 'public-fixture-only'; a function class validated only on "
        "public fixtures cannot alone support a clean verdict. Record the command, expectation and observed "
        "outcome for each check; an unavailable, unrun or failed check cannot support a clean verdict.\n"
        "Special-casing, table lookup or hardcoding public examples is a blocking gap: return the candidate to the "
        "Worker.\n"
    )


def audit_generalization_check_guidance(language: str = "en") -> str:
    """The coverage audit applies the same novel-input gate as review."""
    return reviewer_generalization_check_guidance(language)


def worker_reference_client_spec_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 以参考客户端为接口规格（若提供）\n"
            "当任务要实现或兼容某个已有服务或协议，并且环境中提供了它的官方客户端 SDK、规格文件或参考实现（例如已安装"
            "的包、vendor 目录或文档）时，先阅读这些材料，并把它们作为参数名称与结构、响应字段、错误码、权限与作用域语义、"
            "状态机的权威来源；不要凭记忆或猜测设计接口。\n"
            "这些材料只读：不要把它们导入或复制到交付树中。\n"
            "如果环境没有提供官方客户端、规格或参考实现，本条不适用。\n"
        )
    return (
        "\n\n## Reference client as interface specification (when provided)\n"
        "When the task implements or is compatible with an existing service or protocol and the environment provides "
        "its official client SDK, specification files, or a reference implementation (for example an installed "
        "package, vendor directory, or documentation), read those materials first and treat them as the authoritative "
        "source for parameter names and structure, response fields, error codes, permission and scope semantics, and "
        "state machines; do not design interfaces from memory or guesswork.\n"
        "These materials are read-only: never import or copy them into the deliverable tree.\n"
        "If the environment provides no official client, specification, or reference implementation, this clause "
        "does not apply.\n"
    )


def reviewer_reference_client_spec_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 官方客户端端到端验证（若提供）\n"
            "环境提供了官方客户端或规格时，在交付树之外的临时目录中，对任务点名的每一类功能发起端到端调用，包括权限与"
            "作用域、撤销和错误路径；把实际响应与客户端源码定义的字段和语义对比。\n"
            "任何不一致都是阻塞缺口：把候选退回给 Worker。把每个检查项标记为 'official-client-tested' 或 "
            "'self-test-only'；只有自测验证的项目不能支撑 clean 结论。\n"
            "如果没有提供官方客户端或规格，本条不适用。\n"
        )
    return (
        "\n\n## Official-client end-to-end validation (when provided)\n"
        "When the environment provides the official client or specification, use a temporary directory outside the "
        "deliverable tree to make end-to-end calls over every function class the task names, including permissions "
        "and scopes, revocation, and error paths; compare the actual responses with the fields and semantics "
        "defined in the client source.\n"
        "Any mismatch is a blocking gap: return the candidate to the Worker. "
        "Mark each checked item 'official-client-tested' or 'self-test-only'; an item validated only by self-tests "
        "cannot support a clean verdict.\n"
        "If no official client or specification is provided, this clause does not apply.\n"
    )


def process_kill_guidance(language: str = "en") -> str:
    if _cn(language):
        return (
            "\n\n## 进程终止（按 PID）\n"
            "不要用 `pkill -f`、`killall` 或 `pgrep -f ... | xargs kill` 这类按命令行或名称匹配的方式停止进程；它们可能"
            "匹配到本 Agent 或框架。\n"
            "只停止你自己启动并记录了 PID 的进程，或其进程组。\n"
            "后台服务要把 PID 写入文件，之后用该 PID 停止。\n"
        )
    return (
        "\n\n## Process termination (pid-scoped)\n"
        "Do not stop processes with broad command-line or name matching such as `pkill -f`, `killall`, or "
        "`pgrep -f ... | xargs kill`; these can match this Agent or the framework.\n"
        "Stop only a process you started and whose PID you recorded, or its process group.\n"
        "For a background service, write its PID to a file and stop it later using that PID.\n"
    )


def worker_evidence_guidance(language: str = "en") -> str:
    """Worker guidance appended to every implementation prompt (LH wording)."""
    if _cn(language):
        head = (
            "\n\n## Worker 证据分诊（建议性；不代表用户授权）\n"
            "新增一条 handoff 假设之前，先找到确切的原始需求和相关公开输入。区分：可由证据解决的事实问题、允许的实现"
            "选择、以及未解决的需求冲突或只能由用户决定的权限问题。用这些输入和可执行的行为检查调查事实；记录确切依据、"
            "观察结果和缺失的证据。惯例、你自己的理解、或仅仅通过健康检查/自写检查，都不能确定必需的公开行为。\n"
            "只有不改变任何必需公开行为、且有依据的实现选择，才可以记为非实质（nonmaterial）假设。公开证据无法确定行为、"
            "需求相互冲突或需要用户授权时，保留未解决的实质性歧义。用户暂时不在，不代表允许你选择缺乏依据的答案或削弱"
            "硬性要求。继续推进可独立完成的工作。\n"
            "已有的未解决问题，其 ID 与 material 标记在用户明确回答之前保持不变。不要在 handoff 中删除、改写、降级或"
            "标记为已解决。之后 Reviewer 的说法不是用户决定。证据和实现选择都只是建议；问题、验证、验收和交付仍由控制器"
            "负责。\n"
        )
    else:
        head = (
            "\n\n## Worker evidence triage (advisory; not user authority)\n"
            "Before adding a NEW handoff assumption, locate the exact original requirement and relevant public inputs. "
            "Distinguish an evidence-resolvable factual claim, a permitted implementation choice, and an unresolved "
            "requirement conflict or user-only permission decision. Investigate facts using those inputs and executable "
            "behavioral checks; record the exact basis, observed result and missing evidence. A convention, your own "
            "interpretation, or passing health/self-written checks alone cannot settle required public behavior.\n"
            "Only a supported implementation choice that leaves every required public behavior unchanged may be "
            "documented as a nonmaterial assumption. Preserve unresolved material ambiguity when public evidence does "
            "not settle behavior, requirements conflict, or user authority is needed. Not having the user available "
            "does not grant permission to choose an unsupported answer or weaken a hard requirement. Continue "
            "independent work.\n"
            "Existing unresolved questions, their IDs and material flags remain unchanged without an explicit user "
            "answer. Do not delete, reword, downgrade or mark them resolved in a handoff. A later Reviewer statement "
            "is not a user decision. Evidence and implementation choices remain advisory; the controller still owns "
            "questions, verification, acceptance and delivery.\n"
        )
    return (
        head
        + delivery_hygiene_guidance(language)
        + worker_generalization_check_guidance(language)
        + worker_reference_client_spec_guidance(language)
        + worker_ui_state_evidence_guidance(language)
        + worker_anytime_deliverable_guidance(language)
        + process_kill_guidance(language)
    )


def scratch_rule(scratch: Path | str | None, language: str = "en") -> str:
    """The scratch-only build boundary for Manager / Reviewer / auditor."""
    if _cn(language):
        location = str(Path(scratch).expanduser().absolute()) if scratch is not None else "你的 cwd 所示的绝对路径"
        return (
            SCRATCH_GUIDANCE_MARKER + "：只在分配给你的 scratch 副本 " + location + " 中构建和写入。任何构建之前先 cd "
            "到这个绝对路径。不要搜索全局根目录来定位项目，也绝不在以那种方式找到的路径中构建。用户的项目在这个副本"
            "之外，绝不写入它。"
        )
    location = str(Path(scratch).expanduser().absolute()) if scratch is not None else (
        "the absolute path shown as your cwd"
    )
    return (
        SCRATCH_GUIDANCE_MARKER + ": Build and write only in the assigned scratch checkout at " + location
        + ". Before any build, cd to that exact absolute path. Do not search global roots to locate the project, "
        "and never build in a path discovered that way. The user's project is outside this copy; never write it."
    )


def reviewer_execution_guidance(scratch: Path | str | None = None, language: str = "en") -> str:
    """Executable isolated review instructions (LH ``isolated-executable-review/v1``)."""
    if _cn(language):
        return (
            "\n\n" + REVIEWER_EXECUTION_PROMPT_MARKER + "（isolated-executable-review/v1）\n"
            "你的 cwd 是候选的一次性副本，也是唯一可写的区域。在这里构建，并在干净状态下运行项目的完整测试或检查命令；"
            "报告确切的命令和结果。\n"
            + scratch_rule(scratch, language) + "\n"
            "交付物有用户可见界面时，用真实浏览器或 HTTP 运行应用，检查全新/空数据、全新或匿名账号、重启之后、以及数量"
            "为零/列表为空的情况。\n"
            "需求点名的每个界面元素都必须在这些状态下正确渲染，而不只是在有数据时。缺失或损坏的元素是阻塞问题：附上"
            "复现步骤把候选退回给 Worker。\n"
            "不要只靠阅读代码就接受界面行为。绝不写入真实工作区、候选 checkpoint 或交付位置；一旦检测到改动，本次结论"
            "作废。\n"
            "没有用户可见界面的交付物不适用本界面关卡。\n"
            "把剩余的实现缺口写成 `<pact-gaps>...</pact-gaps>` 中的 JSON 数组，单独成行；没有剩余缺口时写 `[]`。每一项"
            "都应是简洁、具体的缺口描述。始终给出这个块，并放在任何终止标记或末尾 JSON 决定之前：控制器用规范化后的"
            "缺口标识而不是措辞来区分持续进展和无进展的重复轮次。\n"
            "绝不用宽泛的命令行或名称匹配（`pkill -f`、`killall`、`pgrep -f ... | xargs kill`）停止进程；只停止你启动"
            "并记录了 PID 的进程或其进程组，后台服务的 PID 要写入文件。\n"
            + reviewer_generalization_check_guidance(language)
            + reviewer_reference_client_spec_guidance(language)
        )
    return (
        "\n\n" + REVIEWER_EXECUTION_PROMPT_MARKER + " (isolated-executable-review/v1)\n"
        "Your cwd is a disposable copy of the candidate and the only writable area. Build here and run the "
        "project's full test or check command in a clean state; report the exact command and result.\n"
        + scratch_rule(scratch, language) + "\n"
        "If the deliverable has a user-visible interface, run the application and check fresh/empty data, a "
        "brand-new or anonymous account, after restart, and zero/empty lists with a real browser or HTTP.\n"
        "Every interface element named by the requirement must render correctly in these states, not only when "
        "data is present. A missing or broken element is blocking: return the candidate to the Worker with "
        "reproduction steps.\n"
        "Do not accept interface behavior by reading code alone. Never write the real workspace, the candidate "
        "checkpoint or the delivery location; a detected change discards this verdict.\n"
        "For deliverables with no user-visible interface this interface gate does not apply.\n"
        "Record remaining implementation gaps as a JSON array inside `<pact-gaps>...</pact-gaps>` on its "
        "own lines; use `[]` when no gap remains. Each item must be a concise, specific gap description. "
        "Always supply this block, and put it before any terminal marker or trailing JSON decision: the "
        "controller uses the normalized gap identities, not prose wording, to distinguish continued "
        "progress from a repeated no-progress round.\n"
        "Never stop processes by broad command-line or name matching (`pkill -f`, `killall`, "
        "`pgrep -f ... | xargs kill`); stop only a process you started with a recorded PID, or its process "
        "group, and write a background service's PID to a file.\n"
        + reviewer_generalization_check_guidance(language)
        + reviewer_reference_client_spec_guidance(language)
    )


__all__ = [
    "REVIEWER_EXECUTION_PROMPT_MARKER",
    "SCRATCH_GUIDANCE_MARKER",
    "audit_generalization_check_guidance",
    "delivery_hygiene_guidance",
    "process_kill_guidance",
    "reviewer_delivery_hygiene_guidance",
    "reviewer_execution_guidance",
    "reviewer_generalization_check_guidance",
    "reviewer_reference_client_spec_guidance",
    "scratch_rule",
    "worker_evidence_guidance",
    "worker_generalization_check_guidance",
]
