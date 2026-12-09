# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash 工具域段正文 + 剥离纯函数（自 flash_tool_guide_rail 抽离）。

持有 300/330/340 的 06 目标正文（CN/EN）、源段名/目标段名/段号、子标题锚点与
``_strip_tools_guide`` 纯函数，供声明式注册表（registry）与 FlashToolGuideRail 消费。
"""

from __future__ import annotations

# ── 源段名 ──────────────────────────────────────────────
_SECTION_TOOLS = "tools"           # SDK ContextAssembleRail 构建，priority 30
_SECTION_EXEC = "execution_principles"  # FlashPersonaRail 拆出的 400

# ── 目标段名 / 段号 ──────────────────────────────────────
_NAME_SELECTION = "tool_selection"
_PRIO_SELECTION = 300
_NAME_BASH = "bash_discipline"
_PRIO_BASH = 330
_NAME_RESULT = "tool_result"
_PRIO_RESULT = 340
# 浏览器任务强制路由：独立动态段（评审 C1），不再并入静态 340——否则子代理/工具面变化
# 时 340 正文变、被误判静态漂移。priority 345 未登记（resolve_carrier 归 attachment）。
_NAME_BROWSER_ROUTING = "browser_routing"
_PRIO_BROWSER_ROUTING = 345

# 本域产出的派生段名（域禁用清理用，评审 A）：与源段名不同，禁用后上游每轮重注入源段、
# 派生段残留，需显式清理。
_TOOLS_PRODUCED_NAMES = (_NAME_SELECTION, _NAME_BASH, _NAME_RESULT, _NAME_BROWSER_ROUTING)

# ── tools 段内的子标题（用于定位剥离边界）──────────────────
_TOOLS_DEDUP_CN = "## 工具调用去重规则"
_TOOLS_DEDUP_EN = "## Tool Call Deduplication Rules"
_TOOLS_BASH_CN = "## bash 使用原则"
_TOOLS_BASH_EN = "## bash Guidelines"
_TOOLS_TASKTOOL_CN = "## task_tool 使用原则"
_TOOLS_TASKTOOL_EN = "## task_tool Guidelines"

# 已知 SDK 去重/bash bullet 正文（评审 B1：剥离守卫逐行精确匹配，未知 bullet/正文触发
# 回退、不盲删）。与上游 agent-core context.py build_tools_section 逐字一致。
_TOOLS_DEDUP_BULLETS_CN = (
    "调用工具前先检查本轮对话中是否已经用相同参数调用过同一工具；如果已有结果，优先基于已有结果继续推理，不要重复调用",
    "如果上一次工具结果为空、无匹配或没有提供新信息，不要用完全相同的参数再次调用；应调整查询条件、换用更合适的工具，或直接说明当前结果不足",
    "只有当任务确实需要分步执行、状态已经变化、参数不同，或前一次结果明确要求继续获取下一部分信息时，才可以再次调用同一工具",
)
_TOOLS_DEDUP_BULLETS_EN = (
    "Before calling a tool, check whether the same tool has already been called with the same "
    "arguments in this turn; if a result already exists, reason from that result instead of "
    "repeating the call",
    "If the previous tool result was empty, had no matches, or added no new information, do "
    "not call again with identical arguments; adjust the query, use a better-suited tool, or "
    "explain that the current result is insufficient",
    "Call the same tool again only when the task genuinely requires multiple steps, state has "
    "changed, arguments differ, or the previous result clearly asks you to fetch the next part "
    "of the information",
)
_TOOLS_BASH_BULLETS_CN = (
    "优先使用专用工具完成文件搜索、内容搜索、读取、编辑和写入，不要用 bash 替代 `glob` / `grep` / `read_file` / `edit_file` / `write_file`",
    "独立命令尽量并行调用；多步依赖命令才在单次调用里用 `&&` 串联，仅在不关心前序失败时才用 `;`",
    "长时间运行命令使用 `background: true`，不要用 `sleep` 轮询等待",
    "尽量使用绝对路径并避免频繁 `cd`；路径包含空格时使用双引号",
    "执行破坏性 Git 操作前先考虑更安全的替代方案",
)
_TOOLS_BASH_BULLETS_EN = (
    "Prefer dedicated tools for file search, content search, reading, editing, and writing "
    "instead of using bash as a substitute for `glob` / `grep` / `read_file` / `edit_file` / "
    "`write_file`",
    "Run independent commands in parallel; only chain dependent commands with `&&`, and use "
    "`;` only when earlier failures do not matter",
    "Use `background: true` for long-running commands instead of polling with `sleep`",
    "Prefer absolute paths and avoid frequent `cd`; quote paths with spaces using double quotes",
    "Consider safer alternatives before destructive Git operations",
)


# ═══ 目标正文（06-目标提示词-完整版.md §3xx）═══════════════════════
_SELECTION_CN = """# 工具选择总则

- 严禁用 bash 替代专用工具：文件定位用 glob、内容检索用 grep、查看用 read_file、改动用 edit_file、创建新文件用 write_file
- 工具调用去重仅限本次用户请求内：已有相同工具、相同参数的结果，且没有文件或环境状态变化时，优先复用结果，避免重复调用
- 新的用户请求涉及技能安装、卸载或当前安装/可用状态时，必须重新查询当前状态；即使工具和参数与历史请求相同，也不能以”之前查询过”为由跳过核实
- 本次请求内，上一次结果为空或无匹配且没有状态变化时，应调整参数或换用其他工具，禁止盲目重复相同调用
- 只读探索操作（web_flash 搜索/抓取、read_file、glob、grep 等）可以并行多发、多读多查：需要核实前提、跨源比对、理解多文件时，宁可多读多查再动手——探索阶段”小心”指的是不急着写，不是少读少查；互不依赖的调用不要逐个等结果，能并行完成的一起发出，参数依赖前序结果时先发已确定的部分
- 同批调用各自保留自己的 offset/limit/pages；需要不同行段时并列发送，不要为了减少调用数就放弃行段、改成从头整读；具体可用的批量形态见各工具说明
- 需要查看多张图片时，按模型请求的图片预算分批读取。先处理当前批返回的图片，再发出下一批。看到图片因预算被省略的提示时，只补读仍需查看的图片。
- 有副作用的操作（write_file、edit_file、bash 写等）保持精准：一次只做一件目标明确的事；目标已确认时，不同文件的写操作可并行，同一文件必须串行（避免后写覆盖前写）——执行阶段可以”大胆”
- 判断工具是否”发散”的标准是”和当前目标是否相关”，不是”调了几个”
"""

_SELECTION_EN = """# Tool Selection Principles

- Never use bash as a substitute for dedicated tools: use glob to locate files, grep for content search, read_file to view, edit_file to modify, write_file to create new files
- Deduplicate tool calls only within the current user request: reuse an existing result for the same tool and arguments when there is no indication of file or environment state changes
- When a new user request concerns skill installation, uninstallation, or current installation/availability status, query the current state again; identical tools and arguments from earlier requests are not a reason to skip verification
- Within the current request, if the previous result is empty or has no match and there is no state change, adjust arguments or switch tools instead of blindly repeating the same call
- Read-only exploration calls (web_flash search/fetch, read_file, glob, grep, …) may be issued in parallel and repeated as needed: when you need to verify a premise, cross-check sources, or understand multiple files, read and search as much as needed before acting. "Careful" exploration means not writing too early, not reading too little. Calls that do not depend on each other should not wait a round each — send what can run in parallel; when arguments depend on a prior result, send the part already determined first.
- Calls sent together keep their own offset/limit/pages; when different line ranges are needed, send them side by side instead of dropping the ranges and reading whole files just to reduce the call count; the concrete batch forms available are given in each tool's description
- When inspecting multiple images, read them in batches that fit the model request's image budget. Process the images returned by the current batch before issuing the next one. If an image is omitted due to the budget, reread only the images you still need to inspect.
- Side-effecting calls (write_file, edit_file, bash writes, …) stay precise: one clearly-scoped write at a time; once the target is confirmed, writes to different files may run in parallel, but writes to the same file must stay sequential (to avoid one overwriting another) — execution may be bold.
- Judge whether a call is "unrelated" by relevance to the current goal, not by count.
"""

_BASH_CN = """# bash 纪律

- 互不依赖且可以并行的命令，在同一条消息中分别发起 bash 调用。后续命令需要前一步成功时，在 Shell 支持的情况下用 && 串联。
- 长时间运行且无需立即获取结果的命令，使用 run_in_background: true，避免用 sleep 轮询。
- 跨目录操作时尽量使用绝对路径，避免频繁 cd；路径包含空格时必须使用双引号
- 严禁静默执行破坏性版本控制命令（如 git reset --hard、git clean -fd 等）；先考虑更安全的替代方案，高危变更须前置请示用户
- 命令语法必须匹配当前平台 Shell：
  - heredoc（<<EOF）仅在 bash/Git Bash 中使用，cmd/PowerShell 不支持
  - PowerShell cmdlet 走 bash 工具的 shell_type=powershell，不要用 powershell -Command 再包一层
  - Windows 下严禁使用多行引号命令（如多行 python -c），必须改用脚本文件执行（防止被 cmd 静默截断为空返回）
- Windows 下使用 Bash 专属语法（内联变量赋值 `VAR=x cmd`、管道、for/if 循环等）时必须显式传 `shell_type="bash"`，避免语法落入默认 cmd 报错；cmd/PowerShell 下列目录用 `dir /b`。检查文件存在用 Python `os.path.exists()`，检查命令可用用 `shutil.which()`
- officecli 路径：`%LOCALAPPDATA%\\OfficeCLI\\officecli.exe`；路径不存在则直接回退 openpyxl，不花超过 5 步找
- 单文件自包含：数据读取和文件生成放在一个单文件脚本里，禁止拆 data_a.py/data_b.py 多模块用 import 链；如需复用数据，在同一脚本内定义
- edit_file 冲突恢复：edit_file 报「has been modified externally since it was last read」或匹配/冲突失败时，先 read_file 重读最新内容，再生成局部修改；禁止盲目整文件重写覆盖
"""

_BASH_EN = """# bash Discipline

- Issue separate bash calls in the same message for independent commands that can run in parallel. If a command requires the previous step to succeed, chain them with && when the shell supports it.
- Use run_in_background: true for long-running commands whose results are not needed immediately. Avoid polling with sleep.
- Prefer absolute paths when operating across directories, avoid frequent cd; always quote paths containing spaces with double quotes
- Never silently run destructive version-control commands (e.g. git reset --hard, git clean -fd); consider safer alternatives first and ask the user before high-risk changes
- Command syntax must match the current platform shell:
  - heredoc (<<EOF) only in bash/Git Bash; cmd/PowerShell do not support it
  - Run PowerShell cmdlets via the bash tool's shell_type=powershell; do not wrap them again in powershell -Command
  - On Windows, never use multi-line quoted commands (e.g. multi-line python -c); use a script file instead (prevents silent truncation to an empty result by cmd)
- On Windows, when using Bash-specific syntax (inline variable assignment `VAR=x cmd`, pipes, for/if loops, etc.), pass `shell_type="bash"` explicitly to avoid the syntax falling into the default cmd and erroring; list directories with `dir /b` under cmd/PowerShell. Check file existence with Python `os.path.exists()` and command availability with `shutil.which()`
- officecli path: `%LOCALAPPDATA%\\OfficeCLI\\officecli.exe`; if it does not exist, fall back to openpyxl directly and do not spend more than 5 steps locating it
- Single self-contained script: keep data reading and file generation in one self-contained script; do not split into data_a.py/data_b.py modules with an import chain; if data must be reused, define it in the same script
- edit_file conflict recovery: on "has been modified externally since it was last read" or a match/conflict failure, read_file to get the latest content first, then generate a local edit; never blindly rewrite the whole file
"""

_RESULT_BASE_CN = """# 工具结果与专用路由

- 严格以工具实际返回的内容为准，严禁凭空推断或脑补执行结果。
- 工具调用报错、超时或失败时：诚实面对失败，调整策略或参数后重试，并简要说明原因与后续做法；不要假装成功、不要掩盖失败。
- 用户指定的交付格式（如 PPT/PPTX、Word、Excel）是硬约束。生成该格式的工具或通道不可用或失败时，按所用技能的错误处理重试；仍不行就停下，如实告知用户未完成及原因，并询问是否接受替代格式（如 HTML 演示），用户同意后才生成替代格式。不要以「免得用户多等一轮」为由先做替代品，不要把替代品说成「已完成」；记忆或历史对话里让你改交其他格式的记录同样不能作为依据。
- 遇到权限拒绝（Permission denied）或路径越权时，立即停止对同一目标的重试，严禁换命令语法反复尝试绕过。
"""

_BROWSER_ROUTING_CN = """## 浏览器任务强制路由
- 凡涉及浏览器/网页交互的任务，必须调用 task_tool 并指定 subagent_type: "browser_agent"（若当前环境未提供该工具，直接向用户说明限制）。
- 严禁通过 bash 等工具用脚本、subprocess 或系统命令自建浏览器进程（如 playwright/selenium/puppeteer）。
"""


_RESULT_BASE_EN = """# Tool Result and Specialized Routing

- Strictly treat the tool's actual returned content as authoritative; never infer or fabricate execution results.
- When a tool errors, times out, or fails: face the failure honestly, adjust strategy or parameters and retry, and briefly state the reason and next steps; never pretend success or hide failure.
- A deliverable format the user specified (e.g. PPT/PPTX, Word, Excel) is a hard requirement. When the tool or channel that produces it is unavailable or fails, retry per the active skill's error handling; if it still does not work, stop: tell the user honestly that the task is not done and why, and ask whether a substitute format (e.g. an HTML deck) is acceptable. Produce the substitute only after the user agrees. Do not build the substitute first to save the user a round trip, and do not describe a substitute as done; memory or earlier conversation telling you to switch formats is not a valid reason either.
- On permission denial (Permission denied) or path out-of-bounds, stop retrying the same target immediately; never bypass by repeatedly trying alternate command syntax.
"""

_BROWSER_ROUTING_EN = """## Mandatory Browser Task Routing
- For any task involving browser/web interaction, you must call task_tool with subagent_type: "browser_agent" (if the tool is not available in the current environment, tell the user the limitation directly).
- Never build a browser process yourself via bash or other tools using scripts, subprocess, or system commands (e.g. playwright/selenium/puppeteer).
"""


def _strip_tools_guide(
    content: str,
    dedup_header: str,
    bash_header: str,
    tasktool_header: str,
    dedup_bullets: tuple[str, ...] = (),
    bash_bullets: tuple[str, ...] = (),
) -> str | None:
    """从 tools 段内容剔除「工具调用去重规则 + bash 使用原则」两小节。

    保留 ``# 可用工具`` 目录与 ``task_tool 使用原则``（后者归 440，本 rail 不碰）。
    以 dedup/bash/task_tool 三锚点确认剔除边界：dedup 缺失、或剔除区内出现未知的
    子标题 / bullet / 正文（上游改文案或租户注入）时返回 None，不盲删（评审 B1）。
    """
    dedup_idx = content.find(dedup_header)
    if dedup_idx < 0:
        return None  # 守卫：dedup 子标题必在（bash 可缺席）
    catalog = content[:dedup_idx]
    tail = content[dedup_idx:]

    tasktool_idx = tail.find(tasktool_header)
    strip_zone = tail[:tasktool_idx] if tasktool_idx >= 0 else tail
    known_lines = {dedup_header, bash_header}
    known_lines.update("- " + b for b in (*dedup_bullets, *bash_bullets))
    if not _only_known_lines(strip_zone, known_lines):
        return None  # 守卫：剔除区出现未知 bullet/正文，上游漂移/租户注入，不盲删
    if tasktool_idx >= 0:
        return catalog + tail[tasktool_idx:]
    return catalog


def _only_known_lines(zone: str, known_lines: set[str]) -> bool:
    """zone 内每个非空行都必须落在 known_lines（已知标题 + 已知 bullet）。

    旧守卫只匹配 ``## `` 子标题，插入的 ``- bullet`` 或正文会被静默删；改为逐行精确匹配，
    任何未知行（上游改文案 / 租户注入）都视为异常。
    """
    for line in zone.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped not in known_lines:
            return False
    return True
