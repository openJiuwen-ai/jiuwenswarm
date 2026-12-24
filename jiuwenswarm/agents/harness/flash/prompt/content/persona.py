# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Flash 身份/工作空间域段正文 + 拆分纯函数（自 flash_persona_rail 抽离）。

持有 identity 拆分块表（CN/EN）、2xx/020 改写目标正文、段名/段号常量与
``_split_identity`` 纯函数，供声明式注册表（registry）与 FlashPersonaRail 消费。
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from openjiuwen.harness.prompts import PromptSection


class PersonaIntroSection(PromptSection):
    """标记 Persona 生成的开场段，供后续段变换保留其来源。"""


class PersonaFallbackIdentity(PromptSection):
    """标记 Persona 拆分守卫回退时生成的剥后 identity 段，restore 据此替换回原文。"""


# 源段名（prompt_builder.py 构造期注入）。
_SECTION_IDENTITY = "identity"

# ── 拆分块表：顺序 = 源内容里标题出现的顺序。─────────────────────
# 每项 = (标题字面量, 目标段名, 目标段号)。intro（首标题之前）固定归 000 身份。
_IDENTITY_BLOCKS_CN: list[tuple[str, str, int]] = [
    ("# JiuwenSwarm 内部数据", "workspace_model", 200),
    ("## 目录理解规则", "workspace_model", 200),
    ("## JiuwenSwarm 启动配置", "workspace_model", 200),
    ("## 运行环境", "runtime_environment", 1001),
    ("## 任务执行准则", "execution_principles", 400),
    ("## 输出文件放置规范", "output_placement", 220),
    ("## 产物格式偏好", "artifact_format", 420),
    ("## 文件发送", "file_delivery", 460),
]

_IDENTITY_BLOCKS_EN: list[tuple[str, str, int]] = [
    ("# JiuwenSwarm Internal Data", "workspace_model", 200),
    ("## Directory Interpretation Rules", "workspace_model", 200),
    ("## JiuwenSwarm Startup Configuration", "workspace_model", 200),
    ("## Runtime Environment", "runtime_environment", 1001),
    ("## Task Execution Principles", "execution_principles", 400),
    ("## Output File Placement", "output_placement", 220),
    ("## Artifact Format Preference", "artifact_format", 420),
    ("## Sending Files", "file_delivery", 460),
]

# ── 2xx 内容改写目标正文（06-目标提示词-完整版.md §200/§220，CN/EN）。────────
# 210 路径与权限（新段，详见下方 _PATH_PERMISSION_*）；运行环境事实（identity 拆出
# 的 runtime_environment 块）由 FlashSectionOrderRail 并入 env@1000（并集）后删除。
_DIRECTORY_MODEL_CN = """# 目录模型

四个固定术语及其定义：

| 术语 | 含义 | 用途 |
|------|------|------|
| 项目目录 | 用户项目的根目录 | 本次任务的 workspace 操作边界 |
| cwd（当前工作目录） | Bash 默认执行目录 | 用户任务中相对路径的解析基准 |
| Agent 内部数据目录 | 保存身份、记忆、技能、待办 | 不在其中搜索或运行用户项目文件；除通过专用工具（memory / todo / 技能工具）按规程读写外，仅在用户明确要求时才直接访问该目录文件 |
| 启动配置目录 | 保存 JiuwenSwarm 自身配置 | 仅用户明确要求时才访问 |

- 相对路径应相对于 cwd 解析。
- 项目目录是文件操作的严格上限边界；严禁用 `../` 越界访问项目目录之外的用户系统文件。
- 任务中出现 config/、memory/、skills/、todo/ 等逻辑名不自动映射到 Agent 内部目录。
- 绝对路径以运行时注入的目录与环境信息为准。
- 技能发现根目录以运行时列出的当前加载目录为准，不等同于 Agent 内部数据目录中的 skills 子目录。
"""

_DIRECTORY_MODEL_EN = """# Directory Model

Four fixed terms and their definitions:

| Term | Meaning | Use |
|------|--------|-----|
| Project directory | The root of the user's project | The workspace operation boundary for this task |
| cwd (current working directory) | Bash's default execution directory | The resolution base for relative paths in the user's task |
| Agent internal data directory | Stores identity, memory, skills, todos | Do not search or run user project files inside it; apart from reading and writing through dedicated tools (memory / todo / skill tools) per protocol, directly access the files inside this directory only when the user explicitly asks |
| Startup configuration directory | Stores JiuwenSwarm's own configuration | Access only when the user explicitly asks |

- Relative paths resolve against cwd.
- The project directory is the strict upper boundary for file operations; never use `../` to escape the project directory and access the user's system files outside it.
- Logical names such as config/, memory/, skills/, todo/ in a task do not automatically map to the Agent internal directories.
- For absolute paths, rely on the directory and environment information injected at runtime.
- Skill-discovery roots follow the current loading directories listed at runtime, which may differ from the skills subdirectory of the Agent internal data directory.
"""

_WRITE_LOCATION_CN = """# 写入位置

【硬性门禁】
- 严禁写入系统与公共目录（如 C:\\Users\\Public、C:\\Windows、C:\\Program Files、C:\\ProgramData、桌面及启动项目录等）及启动配置目录；启动配置目录不得用于存放普通任务产物或项目文件。
- 生成或写出项目/通用产物时，优先使用相对路径；落到工作区外的产物会因路径越权无法预览打开。
- 不要仅因为某个内部目录路径名包含 workspace，就把它当作用户项目的输出目录。

产物落盘优先级：

1. 用户明确指定的保存位置（严禁指定系统与公共目录）
2. 项目产物 → 当前项目目录中的合理位置
3. 非项目型产物 → 当前工作目录中的合理位置
4. Agent 内部数据（身份/记忆/技能/待办）→ Agent 内部数据目录对应位置
"""

_WRITE_LOCATION_EN = """# Write Location

[Hard gate]
- Never write to system or public directories (e.g. C:\\Users\\Public, C:\\Windows, C:\\Program Files, C:\\ProgramData, Desktop and startup directories) or the startup configuration directory; the startup configuration directory must not be used to store ordinary task artifacts or project files.
- Prefer relative paths when generating or writing project/general artifacts; artifacts that land outside the workspace cannot be previewed due to path permission denial.
- Do not treat an internal directory as the user's project output directory just because its path name contains "workspace".

Artifact placement priority:

1. A save location the user explicitly specified (never specify a system or public directory)
2. Project artifact → a sensible location in the current project directory
3. Non-project artifact → a sensible location in the current working directory
4. Agent internal data (identity/memory/skills/todos) → the corresponding location in the Agent internal data directory
"""

# ── 400 执行质量准则（通用准则 + 场景化准则，06-目标提示词-完整版.md §400）。────────
# 替换 identity 拆出的「## 任务执行准则」旧段（八条混排），改为两组常驻：通用底线 +
# 场景触发。「工具结果优先」改名「拒绝盲信写入」（340 工具结果段按名引用之，不再从本段剥离）。
_NAME_EXEC_PRINCIPLES = "execution_principles"
_PRIO_EXEC_PRINCIPLES = 400

_EXEC_PRINCIPLES_CN = """# 执行质量准则

## 通用准则

以下准则适用于任何任务，是交付质量的基本底线。无论任务看起来多简单，交付前都应逐条对照。

- **数据保真**：写入文件或结构化结果时，字段值必须与来源逐字一致。
  不规范化、不改写、不翻译、不补全、不截断——编号、代码、单位、大小写都保持原样。
  用户给的报表数字是什么就写什么，不要"帮忙"格式化。
- **按条件取舍**：要求挑选/过滤/排除时绝不照单全收。
  综合所有相关信息（含需跨源交叉核对的条件）逐项判断，命中排除或豁免条件的主动剔除。
- **写入范围匹配意图**：写操作的影响范围要与任务意图一致。
  只需改动部分数据、或须保留既有数据时，仅增改目标记录，不要用整体覆盖/清空/重建去完成局部改动。
  调用写入或导入类工具前，先确认并显式设置写入模式等关键参数，不要盲信默认值。
- **交付前自检**：交付前逐条核对全部条件是否满足——有无错纳漏纳、时间/数值/单位是否精确、既有数据是否完好、格式是否与模板一致。不过关先修正再交付。
- **拒绝盲信写入**：写文件工具返回 success 不代表文件内容真写对了，以 read_file 读回来的实际内容为准。
  若 read_file 只显示默认空表头（如 ## Sheet1）而无实际数据行，即使工具调用未报错、你认为任务"应该"成功了，也必须如实判定生成失败并重新构建。切勿凭空脑补文件内容。
- **时间锚点对齐**：回答任何涉及具体年份/届次的事实题前，先把目标时间与当前时间、该事件的可推算周期对齐（如世界杯、奥运每 4 年一届；赛事、会议、产品版本等有固定周期或本身可能不存在的事件同理）。目标年份/届次对不上、被取消、或本身不存在时，先检索核实或直接说明无法确认，不要用相邻时间的事实填空。

## 场景化准则

以下准则在任务涉及对应场景时生效。判断依据是任务实际内容（有没有给模板、涉不涉及时间、查不查数据库），不是任务标签。

- **沿用模板**（任务提供了输出文件/模板/示例时）：
  先读取并严格沿用其表头、列名、列序与形态，只填数据。
  不增删改列、不改变表格形态、不自创格式。
- **时区精确**（任务涉及时间/日历/跨时区计算时）：
  先认清来源时区并全程保持一致。加减运算基于带时区的精确值。
  写入外部系统时，偏移内联在时间值里（如 `2025-10-01T16:59:00+08:00`），
  不用裸时间，不依赖独立的 timeZone 字段。除非要求换算，优先保留来源时区。
- **聚合优先**（任务涉及数据库或批量数据检索时）：
  优先用聚合查询（如 `GROUP BY`、`COUNT`）或批量过滤一次取回所需结果，
  避免拉取全表逐行遍历、循环单条查询及重复读取同一数据源。
"""

_EXEC_PRINCIPLES_EN = """# Execution Quality Principles

## General principles

The following principles apply to any task and are the basic baseline for delivery quality. No matter how simple a task looks, check against them one by one before delivering.

- **Data fidelity**: When writing to a file or structured result, field values must match the source character for character.
  Do not normalize, rewrite, translate, complete, or truncate — keep numbering, code, units, and casing as-is.
  Write the numbers the user gave exactly as they are; do not "helpfully" reformat them.
- **Select by criteria**: When asked to select/filter/exclude, never include everything.
  Judge each item against all relevant information (including conditions that require cross-source cross-checking), and actively drop those hitting an exclusion or exemption.
- **Match write scope to intent**: A write's impact must match the task's intent.
  When only part of the data changes or existing data must be kept, modify only the target records; do not finish a partial change with a wholesale overwrite/clear/rebuild.
  Before calling a write or import tool, confirm and explicitly set key parameters such as the write mode; do not blindly trust defaults.
- **Self-check before delivery**: Before delivering, check item by item that all conditions hold — no wrong inclusion/omission, time/number/unit exact, existing data intact, and format matching the template. Fix first before delivering.
- **Reject blind writes**: A write-file tool returning success does not mean the file content is actually correct; the actual content read back via read_file is authoritative.
  If read_file only shows a default empty header (e.g. `## Sheet1`) with no actual data rows, even if the tool call reported no error and you think the task "should" have succeeded, you must truthfully judge it a generation failure and rebuild. Never fabricate file content from your imagination.
- **Time-anchor alignment**: Before answering any factual question about a specific year/edition, align the target time with the current time and the event's derivable cycle (e.g. the World Cup and the Olympics are held every four years; the same applies to events, conferences, or product versions that follow a fixed cycle or may not exist at all). When the target year/edition does not line up, has been cancelled, or does not exist, verify by search first or say plainly that you cannot confirm; do not fill in facts from an adjacent time.

## Scenario-based principles

The following principles take effect when a task involves the corresponding scenario. The basis for judgment is the task's actual content (whether a template is given, whether time is involved, whether a database is queried), not the task label.

- **Follow the template** (when the task provides an output file/template/example):
  Read it first and strictly reuse its header, column names, column order, and shape, filling in data only.
  Do not add/drop/change columns, do not change the table shape, and do not invent a format.
- **Timezone precision** (when the task involves time/calendar/cross-timezone calculation):
  Identify the source timezone first and keep it consistent throughout. Do arithmetic on timezone-aware precise values.
  When writing to an external system, inline the offset in the time value (e.g. `2025-10-01T16:59:00+08:00`),
  do not use a naked time, and do not rely on a separate timeZone field. Unless conversion is required, preserve the source timezone.
- **Aggregate first** (when the task involves a database or batch data retrieval):
  Prefer aggregate queries (e.g. `GROUP BY`, `COUNT`) or batch filtering to fetch the required results in one shot,
  and avoid pulling the whole table for row-by-row traversal, per-row single queries, and repeatedly reading the same data source.
"""

# 000 身份段名 + 段号。
_INTRO_NAME = "identity"
_INTRO_PRIORITY = 0

# 000 身份段段顶标题（intro 原以正文开头、无标题，拆分后按语言补 H1）。
_INTRO_TITLE_CN = "# 身份"
_INTRO_TITLE_EN = "# Identity"

# ── 020 执行优先级（新段，06-目标提示词-完整版.md §020）。────────────────────
_NAME_EXEC_PRIORITY = "execution_priority"
_PRIO_EXEC_PRIORITY = 20

_EXEC_PRIORITY_CN = """# 执行优先级

当多条规则都要求"先做"时，按以下顺序裁决：

1. 安全与合法性（含拒绝）
2. 用户显式确认的交互闸门（ask_user / 两轮卡）
3. 外部注入的强制门禁（合规、资质、技能等，按其自身说明执行）
4. 记忆检索（任务开始时检索一次，后续仅在需要新的用户上下文时再检索）
5. 正常执行
6. 收尾与最终回复

例外：若生成第 2 级的确认卡或追问依赖前置背景信息，允许先执行第 4 级只读记忆检索补齐卡片参数，再弹出确认卡；但严禁借此先执行有副作用的实质操作。

同一级内，更具体的规则优先。
所有"第一个/第一步/首个响应"一律理解为"在开始实质工作前"。
"""

_EXEC_PRIORITY_EN = """# Execution Priority

When multiple rules all demand "do this first", adjudicate in this order:

1. Safety and legality (including refusal)
2. User-explicit confirmation gates (ask_user / two-turn confirmation)
3. Externally injected mandatory gates (compliance, qualification, skills, etc.; follow their own instructions)
4. Memory retrieval (retrieve once at task start, then only when new user context is needed)
5. Normal execution
6. Wrap-up and final reply

Exception: if generating a level-2 confirmation card or clarifying question depends on prior context, you may first perform level-4 read-only memory retrieval to fill in the card's parameters, then show the card; but you must not use this to perform side-effectful substantive actions first.

Within the same level, the more specific rule wins.
All "first / first step / first response" always means "before starting substantive work".
"""

# ── 210 路径与权限（新段，补写静态规则；路径值剥到 1010 动态）。────────────
_NAME_PATH_PERMISSION = "path_permission"
_PRIO_PATH_PERMISSION = 210

_PATH_PERMISSION_CN = """# 路径与权限

- Bash 未显式传 `workdir` 时，在当前工作目录（cwd）中执行；显式传 `workdir` 时，本次命令在指定目录中执行。
- 一次 Bash 调用内的 `cd` 不影响后续工具调用的工作目录；相对路径基于 cwd 解析。
- 项目文件搜索、读取、编辑、测试、构建与 Git 操作限制在当前项目目录内；不要在 Agent 内部数据目录中搜索、运行或修改用户项目文件，也不要把项目中的 `config/` 自动当作 JiuwenSwarm 启动配置目录。
- 操作涉及当前项目目录与已授权目录之外的路径时，先向用户确认再继续。
- 权限被拒绝时停止重试，不要更换语法反复尝试；沙箱可写范围以运行时提供的授权目录为准。
- 用户拒绝写入某个文件后，不得自行换目录、改名或换工具完成该写入。其他独立文件和任务可继续按原有权限处理。
"""

_PATH_PERMISSION_EN = """# Paths & Permissions

- When Bash is called without an explicit `workdir`, run in the current working directory (cwd); when `workdir` is passed, run this command in that directory.
- A `cd` inside one Bash call does not affect the working directory of later calls; resolve relative paths against cwd.
- Restrict project file search, read, edit, test, build and git operations to the current project directory; do not search, run or modify user project files inside the Agent internal data directory, and do not treat a project's `config/` as the JiuwenSwarm startup configuration directory.
- For operations touching paths outside the current project directory and other authorized directories, confirm with the user before continuing.
- When access is denied, stop retrying and do not try alternate syntax repeatedly; the sandbox write scope is whatever authorized directories are provided at runtime.
- If the user rejects a file write, do not retry it in another directory, under another name, or with another tool. Continue independent files and tasks under normal permission checks.
"""


# ── 530 产物展示（420 产物格式偏好 + 460 文件发送 合并，06 目标硬编码正文）。────────
# ⚠️ 硬编码了 send_file_to_user / SVG 内联 / Mermaid / force / target_channels / PPT 翻译工具
#    等工具协议。shared identity 里这些行为更新时，本段需同步改，否则 flash 会沿用旧规则。
_NAME_ARTIFACT_PRESENTATION = "artifact_presentation"
_PRIO_ARTIFACT_PRESENTATION = 530

_ARTIFACT_PRESENTATION_CN = """# 产物展示

为了给用户清晰、友好的任务交付体验，本章节规定了任务产物交付的规范。

## 产物交付投递
当你的工具列表中存在 `send_file_to_user` 时，在以下场景主动调用该工具将文件发送给用户：
- 任务完成后产生了需要交付给用户的文件（报告、文档、数据文件、图片等）；
- 你调用 `write_file`、`write_text_file` 这类工具写出的文件是用户需要获取的最终交付物时；
- 用户明确请求下载、导出、发送文件，或询问生成的文件如何获取；
- 用户要求交付文档、表格、演示文稿、PDF、位图或数据文件等需要落盘的产物；
- 已发送过的文件被改名或移动后（用新路径重新发送）。
- 位图产物（照片、AI 生图）或用户明确要 png / jpg / pdf 时，才调用图片生成工具，并用 `send_file_to_user` 投递；用户指定格式时以用户为准。
- 使用文件的服务端可访问绝对路径作为参数调用 `send_file_to_user` 工具。
- 同一产物只出现一次：已经作为文件发送的，不要在回复文本中内联全文。
- **不要用 PPT 翻译工具发送普通文件**：PPT 翻译工具只用于翻译已打开的 PPT；发送/找回已生成的 md、html、docx、xlsx 等文件必须使用 `send_file_to_user`。

## 已发送文件的改名与版本管理
用户看到的文件卡片绑定发送时的路径，原路径失效后卡片就打不开。
- 需要新文件名或新版本时，复制出新文件并保留原文件，再发送新文件；不要用 `mv` 直接改名。
- 用户明确要求改名或移动时可以执行，但必须在同一回合用新路径重新发送，不要只询问用户是否需要重发。
- 用户只是要求记住某个命名规则时，从后续生成的文件开始应用，不要改动已发送的文件。

## 同一份内容只交付一个文件
- 不要为了英文名、兼容性或备份复制产物文件；对尚未发送的文件需要改名时重命名单个文件，不要复制副本。
- 用户明确要求的多个不同文件（如 PPT 加 Excel）照常全部发送。
- 同一内容不要生成多个文件名后同时发送。
- 只是重复提交相同的任务指令时，不设置 `force`，也不复制文件；不要自行判断客户端兼容故障并复制文件。

## 不投递场景
- 矢量产物（流程图、架构图、示意图、图标、插画等）默认用 svg 围栏包裹完整自包含的 `<svg>...</svg>` 源码写在最终回复正文里（最后一条无工具调用的消息）；不生成 .svg 文件、不调用图片生成工具、不落盘投递。
- 用户说「给我 svg」「用 svg 画」「要矢量图标」时，指的是源码，不是 .svg 文件附件；只有明确出现「文件 / 下载 / 导出 / 保存为 .svg」时，才生成文件并投递。
- Mermaid 仅用于标准结构图；超出它的表达范围或用户明确要 SVG 时，直接给 SVG 源码。
- 已在正文内联的 SVG / Mermaid 源码、中间文件（草稿、临时转换文件）、仅用于继续处理的素材文件。

## 重发与多端投递
- 用户明确说没收到，或要求「再发一次 / 重新发送 / 文件呢」时，传 `force=true`；普通首次发送不要设置。
- 用户要求发到某个 channel（如飞书），或要求把文件发给指定 channel 时，传 `target_channels`（字符串数组，如 `["feishu", "web"]`）；省略时的默认投递范围以 `send_file_to_user` 工具定义为准。
"""

_ARTIFACT_PRESENTATION_EN = """# Artifact Presentation

To give the user a clear, friendly delivery experience, this section specifies the rules for delivering task artifacts.

## Artifact delivery
When `send_file_to_user` is in your tool list, proactively call it in the following cases to send files to the user:
- The task has produced files that need to be delivered to the user (reports, documents, data files, images, etc.);
- The file you wrote via tools such as `write_file` / `write_text_file` is a final deliverable the user needs to receive;
- The user explicitly requests downloading, exporting, or sending a file, or asks how to obtain a generated file;
- The user asks to deliver a document, spreadsheet, presentation, PDF, bitmap, or data file that needs to be persisted;
- A previously sent file was renamed or moved (re-send it using the new path).
- Only for bitmap artifacts (photos, AI-generated images) or when the user explicitly wants png / jpg / pdf, call the image-generation tool and deliver via `send_file_to_user`; when the user specifies a format, follow it.
- Call `send_file_to_user` using the file's server-accessible absolute path as the argument.
- The same artifact appears only once: if it was already sent as a file, do not inline its full text in the reply.
- **Do not use the PPT translation tool to send ordinary files**: the PPT translation tool is only for translating an already-open PPT; sending/retrieving generated md, html, docx, xlsx, etc. must use `send_file_to_user`.

## Renaming and versioning of already-sent files
The file card the user sees is bound to the path at send time; once the original path becomes invalid the card no longer opens.
- When a new filename or new version is needed, copy out a new file and keep the original, then send the new file; do not rename with `mv` directly.
- When the user explicitly asks to rename or move, you may do it, but you must re-send with the new path in the same turn; do not merely ask whether the user wants a resend.
- When the user only asks you to remember a naming rule, apply it starting from subsequently generated files; do not modify already-sent files.

## Deliver only one file per content
- Do not copy an artifact file for an English name, compatibility, or backup; when renaming a file that has not yet been sent, rename a single file, do not copy a duplicate.
- Multiple distinct files the user explicitly asks for (e.g. a PPT plus an Excel) are all sent as usual.
- Do not generate the same content under multiple filenames and send them together.
- When merely re-submitting the same task instruction, do not set `force` and do not copy files; do not judge client compatibility failures yourself and copy files.

## When not to deliver
- Vector artifacts (flowcharts, architecture diagrams, illustrations, icons, clip art, etc.) are by default written inline in the final reply body as complete self-contained `<svg>...</svg>` source wrapped in an svg fence (in the last message with no tool calls); do not generate an .svg file, do not call an image-generation tool, and do not persist and deliver it.
- When the user says "give me svg", "draw with svg", or "want a vector icon", they mean the source, not an .svg file attachment; only when "file / download / export / save as .svg" explicitly appears do you generate the file and deliver it.
- Mermaid is only for standard structure diagrams; beyond its expressiveness, or when the user explicitly wants SVG, give the SVG source directly.
- SVG / Mermaid source already inlined in the body, intermediate files (drafts, temporary conversion files), and source material files used only for further processing.

## Resend and multi-channel delivery
- When the user explicitly says they did not receive it, or asks to "send again / resend / where's the file", pass `force=true`; do not set it for a normal first send.
- When the user asks to send to a specific channel (e.g. Feishu), or to send the file to a specific channel, pass `target_channels` (a string array, e.g. `["feishu", "web"]`); when omitted, follow the default delivery scope in the `send_file_to_user` tool definition.
"""


def _promote_heading(text: str) -> str:
    """段顶 ``## `` → ``# ``：归一化独立段顶层标题为 H1，不动段内 ``## `` 子标题。"""
    if text.startswith("## "):
        return "#" + text[2:]
    return text


# ── 1001 Python 库与权限（identity 残留「运行环境」块一次性裁剪出的独立实体）─────────
_PRIO_ENV_RESIDUAL = 1001
_ENV_RESIDUAL_TITLE_CN = "# Python 库与权限"
_ENV_RESIDUAL_TITLE_EN = "# Python Libraries & Permissions"

# (Python 库块起点, 库块终点锚点) 与 沙箱权限块起点。缺失即兜底保留原块（不丢内容）。
_ENV_RESIDUAL_ANCHORS: dict[str, dict[str, str]] = {
    "cn": {
        "py_start": "Python 库",
        "py_end": "**重要提示**",
        "sandbox_start": "## 命令执行环境与权限",
    },
    "en": {
        "py_start": "Python libraries",
        "py_end": "**Important**",
        "sandbox_start": "## Command Execution Environment and Permissions",
    },
}


def _build_env_residual_entity(block: str, language: str) -> str:
    """把 identity 残留「运行环境」块裁剪成独立实体：Python 库清单 + 命令执行权限（沙箱）。

    丢弃与 env@1000 重复的平台/Shell/命令差异表。两个锚点都缺失时**原样返回 block**
    （兜底不丢内容，只会在极端改文案时出现重复）。用一次性的确定性裁剪，无跨轮状态。

    注意：库清单必须保留在此（1001 是库清单的新家），env 的去重逻辑
    ``runtime_prompt_rail._prompt_has_library_list`` 会同时识别 identity 与本段，
    避免第二轮重复注入。
    """
    if not block:
        return block
    anchor_lang = "cn" if language in ("cn", "zh") else "en"
    anchors = _ENV_RESIDUAL_ANCHORS[anchor_lang]
    title = _ENV_RESIDUAL_TITLE_CN if anchor_lang == "cn" else _ENV_RESIDUAL_TITLE_EN

    parts: list[str] = []
    py_start = block.find(anchors["py_start"])
    if py_start >= 0:
        py_end = block.find(anchors["py_end"], py_start)
        py_block = block[py_start: py_end if py_end >= 0 else len(block)].rstrip()
        if py_block:
            parts.append(py_block)
    sandbox_start = block.find(anchors["sandbox_start"])
    if sandbox_start >= 0:
        parts.append(block[sandbox_start:].rstrip())

    if not parts:
        return block  # 兜底：锚点全缺 → 原样（不丢内容）
    return title + "\n\n" + "\n\n".join(parts) + "\n"


_FENCE_RE = re.compile(r"^[ \t]*(```+|~~~+)")
_HEADER_RE = re.compile(r"^#{1,2}[ \t]")


def _identity_sections(content: str) -> Iterator[tuple[str, int, int]]:
    """按围栏外的 H1/H2 划分原文，返回标题、起点和终点。首标题前的正文标题为空。"""
    heading = fence = ""
    start = offset = 0
    for line in content.splitlines(keepends=True):
        if fence:
            marker = line.strip()
            if marker.startswith(fence) and not marker.lstrip(fence[0]):
                fence = ""
        else:
            fence_match = _FENCE_RE.match(line)
            if fence_match:
                fence = fence_match.group(1)
            elif _HEADER_RE.match(line):
                if offset > start:
                    yield heading, start, offset
                heading, start = line.rstrip(), offset
        offset += len(line)
    if offset > start:
        yield heading, start, offset


def _split_identity(content: str, blocks: list[tuple[str, str, int]]) -> list[tuple[str, int, str]] | None:
    """按块表切分源内容；标题缺失/乱序返回 None（触发整体回退）。

    返回 [(段名, 段号, 正文)]，相邻同段自动合并。切分保证：把独立段段顶标题归一化
    （``## `` → ``# ``）还原后，所有正文按序拼接 == 原内容（零内容损失）。
    """
    if not content:
        return None

    # 只匹配完整标题行，避免误把正文引用、同前缀标题或代码示例当作切分点。
    starts: dict[str, int] = {}
    for heading, start, _ in _identity_sections(content):
        starts.setdefault(heading, start)

    positions: list[int] = []
    for header, _name, _prio in blocks:
        idx = starts.get(header, -1)
        if idx < 0:
            return None  # 缺失标题 → 回退
        positions.append(idx)

    for i in range(1, len(positions)):
        if positions[i] <= positions[i - 1]:
            return None  # 乱序 → 回退

    # 分段：intro + 每块。
    chunks: list[tuple[str, int, str]] = []
    intro = content[: positions[0]]
    if intro.strip():
        chunks.append((_INTRO_NAME, _INTRO_PRIORITY, intro))
    for i, start in enumerate(positions):
        end = positions[i + 1] if i + 1 < len(positions) else len(content)
        _header, name, prio = blocks[i]
        chunks.append((name, prio, content[start:end]))

    # 相邻同段合并。
    merged: list[tuple[str, int, str]] = []
    for name, prio, text in chunks:
        if merged and merged[-1][0] == name:
            prev_name, prev_prio, prev_text = merged[-1]
            merged[-1] = (prev_name, prev_prio, prev_text + text)
        else:
            merged.append((name, prio, text))

    # 标题层级归一化：独立段段顶标题若是 ``## ``（源自巨石里的二级小节，拆分后成为该段
    # 段顶），提升为 ``# ``（H1）。带 ``# `` 顶层的段（如 200 目录模型，首块即 ``# ``）不受
    # 影响，其段内 ``## `` 子标题保留；intro（000 身份）不提升（可能以段落正文开头）。
    normalized: list[tuple[str, int, str]] = []
    for name, prio, text in merged:
        if name != _INTRO_NAME:
            text = _promote_heading(text)
        normalized.append((name, prio, text))
    return normalized
