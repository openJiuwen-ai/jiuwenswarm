# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""出厂工作区模板工具名一致性守卫（Trace 回流修复②③）。

出厂工作区模板（resources/agent/workspace）跨 profile 全局共享，而各面
注册面不同：deep 面 FlashBashSysOperationRail、flash 面 SlimSysOperationRail
（不注册 powershell / list_files，记忆收敛为单工具 ``memory``）、code 面
stock SysOperationRail、team 面 AccelSysOperationRail。模板宣传某面永不
注册的工具名时，模型会尝试调用并产生 missing_called_tools 回流。

词汇表三分法（与各 rail 实际注册名对齐，注意 ListDirTool 真名是
``list_files`` 不是 ``list_dir``）：

- UNIVERSAL：所有主面恒注册，任何位置可承诺。
- CONDITIONAL：按面/配置门控的真实名（如 deep 记忆五件套、flash 的
  ``memory``、code 面的 ``web_fetch_webpage``、wiki 智能体的三件套）。
  正文提及允许（技能本就描述自己的执行方式），但 frontmatter
  ``allowed_tools`` 禁止——技能可被任意面加载，承诺面必须恒成立。
- FORBIDDEN：历史名（已被 bash / mcp_exec_command 取代）或错拼名，
  任何位置禁止。

检测句式：反引号精确包裹、中文「xx 工具」行、frontmatter
``allowed_tools`` 条目。未进词汇表的 snake_case 词不判罚（正文里大量
配置键/参数名与本守卫无关），新历史名漂移进词汇表后立即被覆盖。
"""

from __future__ import annotations

import re
from pathlib import Path

# ---------------------------------------------------------------------------
# 词汇表：与 SysOperationRail 家族 init 的实际注册名一一对应
# ---------------------------------------------------------------------------

# 所有主面（deep/flash/code/team）恒注册：修复①后含 code。
UNIVERSAL_TOOLS = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "glob",
        "grep",
        "bash",
        "code",
    }
)

# 真实存在但按面/配置门控的名字。
CONDITIONAL_TOOLS = frozenset(
    {
        # 面收敛差异：Slim rail（flash 面）不注册下面两个
        "powershell",  # 另受 Windows 平台门控
        "list_files",  # ListDirTool 真名（非 list_dir）
        # 记忆族：deep 面 = 五件套（记忆启用时），flash 面 = memory，team 面 = memory_search
        "memory",
        "read_memory",
        "write_memory",
        "edit_memory",
        "memory_search",
        "memory_get",
        # 技能/知识库
        "skill_tool",
        "wiki_ingest",
        "wiki_query",
        "wiki_lint",
        # 网络（deep/flash 用 fetch_webpage，code 面用 web_fetch_webpage）
        "web_search",
        "fetch_webpage",
        "web_fetch_webpage",
        "web_image_search",
        "mcp_fetch_webpage",
        # 命令桥 / 任务
        "mcp_exec_command",
        "task_tool",
    }
)

# 历史名或错拼名：任何面都不注册，出现即回流源。
FORBIDDEN_TOOLS = frozenset(
    {
        "shell",  # 历史名，由 bash 覆盖
        "create_terminal",  # 历史名，已下线
        "exec_command",  # 历史名，由 bash / mcp_exec_command 覆盖
        "list_dir",  # 错拼名，ListDirTool 注册名是 list_files
    }
)

_ALL_KNOWN = UNIVERSAL_TOOLS | CONDITIONAL_TOOLS | FORBIDDEN_TOOLS

# ---------------------------------------------------------------------------
# 扫描设施
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKSPACE_ROOT = _REPO_ROOT / "jiuwenswarm" / "resources" / "agent" / "workspace"

_BACKTICK_TOOL = re.compile(r"`([a-z][a-z0-9_]{2,})`")
_SNAKE_CASE = re.compile(r"\b([a-z][a-z0-9_]{2,})\b")
_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)


def _template_files() -> list[Path]:
    return sorted(_WORKSPACE_ROOT.rglob("*.md"))


def _frontmatter_allowed_tools(text: str) -> list[str]:
    fm_match = _FRONTMATTER.match(text)
    if not fm_match:
        return []
    frontmatter = fm_match.group(1)

    bracket = re.search(r"^allowed_tools:\s*\[(.*)\]\s*$", frontmatter, re.MULTILINE)
    if bracket:
        return [e.strip().strip("'\"") for e in bracket.group(1).split(",") if e.strip()]

    dash = re.search(r"^allowed_tools:\s*\n((?:\s*-\s+\S+.*\n?)+)", frontmatter)
    if dash:
        return [
            m.group(1).strip("'\"")
            for line in dash.group(1).splitlines()
            if (m := re.match(r"\s*-\s+(\S+)", line))
        ]
    return []


def _body_text(text: str) -> str:
    fm_match = _FRONTMATTER.match(text)
    if not fm_match:
        return text
    return text[fm_match.end():]


# ---------------------------------------------------------------------------
# 守卫
# ---------------------------------------------------------------------------


def test_vocabulary_sets_are_disjoint() -> None:
    assert not (UNIVERSAL_TOOLS & CONDITIONAL_TOOLS)
    assert not (FORBIDDEN_TOOLS & (UNIVERSAL_TOOLS | CONDITIONAL_TOOLS))


def test_frontmatter_allowed_tools_are_universal() -> None:
    """allowed_tools 是模型直读的承诺面：技能可被任意面加载，只能承诺恒注册名。"""
    files = _template_files()
    assert len(files) >= 6, f"模板扫描数异常（{len(files)}），路径可能失效"

    violations: list[str] = []
    for path in files:
        entries = _frontmatter_allowed_tools(path.read_text(encoding="utf-8"))
        for entry in entries:
            rel = path.relative_to(_REPO_ROOT)
            if entry in FORBIDDEN_TOOLS:
                violations.append(f"{rel}: allowed_tools 含历史名 {entry!r}")
            elif entry not in UNIVERSAL_TOOLS:
                kind = "面/配置门控名" if entry in CONDITIONAL_TOOLS else "未分类名（先在词汇表归类）"
                violations.append(f"{rel}: allowed_tools 含{kind} {entry!r}，只允许 {sorted(UNIVERSAL_TOOLS)}")

    assert not violations, "frontmatter allowed_tools 违规:\n" + "\n".join(violations)


def test_templates_never_mention_forbidden_tools() -> None:
    """正文/反引号/「xx 工具」句式出现历史名即失败：那是存量回流污染源。"""
    violations: list[str] = []
    for path in _template_files():
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(_REPO_ROOT)

        for m in _BACKTICK_TOOL.finditer(text):
            if m.group(1) in FORBIDDEN_TOOLS:
                violations.append(f"{rel}: 反引号提及历史名 {m.group(1)!r}")

        for line in _body_text(text).splitlines():
            if "工具" not in line:
                continue
            for m in _SNAKE_CASE.finditer(line):
                if m.group(1) in FORBIDDEN_TOOLS:
                    violations.append(f"{rel}: 「xx 工具」行提及历史名 {m.group(1)!r}: {line.strip()!r}")

    assert not violations, "模板提及历史工具名:\n" + "\n".join(violations)
