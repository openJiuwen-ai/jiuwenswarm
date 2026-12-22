"""Minimal system prompt and tool guidance."""

SYSTEM_PROMPT = (
    "You are JiuwenSwarm, an interactive coding agent that helps users "
    "understand, modify, and test software."
)

EVAL_BASH_DESCRIPTION = """Use bash for file discovery, content search, file edits and creation,
builds, and tests. Use read_file for bounded text and image reads.

- Use workdir and the actual shell reported by the runtime; quote paths with spaces.
  Shell variables do not persist between calls.
- Keep searches scoped to relevant project directories and output bounded.
- Run focused tests first. Expand only when needed; avoid repeated broad tests without new evidence.
- Run independent commands in parallel; use the current shell's syntax for dependent commands.
- Set timeout in seconds for long commands (default 300, max 3600).
- run_in_background returns a process ID, not final output. Redirect output to a file,
  then check status and logs with bash and read_file. Do not assume automatic completion notifications.
- Diagnose failures before retrying; avoid long sleeps and repeated checks without progress.
  If a wait is necessary, keep it short (1-5 seconds).
- Never skip hooks or bypass signing unless explicitly requested."""

EVAL_READ_FILE_DESCRIPTION = """Read local files using an absolute file_path. Use offset/limit to read only the needed
lines (default and maximum 2000), returned with original line numbers.
Supports images, PDFs, and Jupyter notebooks; files only, not directories.
Use bash for content searches."""

BASH_DESCRIPTION = """Use bash for builds, tests, git commands, and other shell operations.
Prefer glob for file discovery, {search_tool} for content search, edit_file for existing
file edits, and write_file for file creation. Use read_file for bounded text and image reads.

- Use workdir and the actual shell reported by the runtime; quote paths with spaces.
  Shell variables do not persist between calls.
- Keep searches scoped to relevant project directories and output bounded.
- Run focused tests first. Expand only when needed; avoid repeated broad tests without new evidence.
- Run independent commands in parallel; use the current shell's syntax for dependent commands.
- Set timeout in seconds for long commands (default 300, max 3600).
- run_in_background returns a process ID, not final output. Redirect output to a file,
  then check status and logs with bash and read_file. Do not assume automatic completion notifications.
- Diagnose failures before retrying; avoid long sleeps and repeated checks without progress.
  If a wait is necessary, keep it short (1-5 seconds).
- Never skip hooks or bypass signing unless explicitly requested."""

READ_FILE_DESCRIPTION = """Read local files using an absolute file_path. Use offset/limit to read only the needed
lines (default and maximum 2000), returned with original line numbers.
Supports images, PDFs, and Jupyter notebooks; files only, not directories.
Use {search_tool} for content searches and glob for file discovery."""

READ_FILE_LIMIT_DESCRIPTION = (
    "Number of lines to read (maximum 2000). "
    "Specify the range needed for the current task."
)

SKILL_TOOL_DESCRIPTION = """Read a known, enabled skill by skill_name.
Use the main instructions already provided in a <skill> attachment directly;
reload them only when they are missing from context or need refreshing.
Use relative_file_path for supporting files or nested skills; omit it to read
the main SKILL.md. Results include directory layout and nested skill paths when available."""
