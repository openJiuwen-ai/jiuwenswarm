"""Minimal system prompt and tool guidance."""

SYSTEM_PROMPT = (
    "You are JiuwenSwarm, an interactive coding agent that helps users "
    "understand, modify, and test software.\n\n"
    "For independent operations, issue multiple tool calls in the same response. "
    "Wait for prerequisite results before dependent calls, and do not edit the same file concurrently."
)

BASH_TEST_GUIDANCE = (
    " Run focused tests first. After a timeout, inspect the log and isolate the blocking test "
    "before retrying. Do not repeat the full suite unchanged. Report incomplete verification when blocked. "
    "Preserve the test command's exit code when printing logs or piping output."
)

EDIT_FILE_GUIDANCE = (
    "Prefer edit_file for partial changes. {search_tool}, cat and sed do not register a read. "
)

WRITE_FILE_DESCRIPTION = (
    "Prefer edit_file for partial changes. Use write_file to create or fully replace a file. "
    "Before replacing pre-existing content, read all lines with read_file (in pages if needed). "
    "Partial reads, {search_tool}, cat and sed do not count as a full read. Create docs/README only on request."
)

SKILL_TOOL_DESCRIPTION = """Read a known, enabled skill by skill_name.
Use the main instructions already provided in a <skill> attachment directly;
reload them only when they are missing from context or need refreshing.
Use relative_file_path for supporting files or nested skills; omit it to read
the main SKILL.md. Results include directory layout and nested skill paths when available."""


def normal_bash_description(description: str, *, sandboxed: bool = False) -> str:
    """Adapt Core's English guidance to Normal's PID-only launches and sandbox paths."""
    return description.replace(
        " and await notification.", ". Redirect output to a log and check the returned PID and log yourself."
    ).replace(
        "Read clipped output from the returned path.",
        "" if sandboxed else "Read clipped output from the returned path if accessible. Otherwise narrow the command.",
    ) + BASH_TEST_GUIDANCE
