"""Runtime resource grants use the existing permission overlay/persistence format."""

from copy import copy, deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import ipaddress
import os
import re
import shlex
import shutil
import subprocess
from urllib.parse import urlsplit

from openjiuwen.harness.security.permission_engine.approve.operation_grants import (
    GRANT_MATCH_TYPE, matches_subject, scope_options, build_operation_grant,
)
from openjiuwen.harness.security.permission_engine.models import PermissionLevel, PermissionResult

LINKED_FILE_IDENTITIES = "_linked_file_identities"
_GIT_TARGET_DIRS = ("mingw64", "ucrt64", "mingw32")


def resource_source(subject):
    return "file_resource" if subject["kind"] == "file" else "dll_runtime_" + subject["kind"]


def single_dll_execution(subject):
    accesses = subject.get("accesses", [])
    if subject.get("kind") != "file" or not accesses or len({path for path, _action in accesses}) != 1:
        return False
    if not accesses[0][0].lower().endswith(".dll"):
        return False
    actions = {action for _path, action in accesses}
    return actions in ({"exec"}, {"read", "exec"})


COMMAND_TOOLS = frozenset({"bash", "powershell", "pwsh", "core.powershell", "mcp_exec_command"})


def is_command_tool(tool_name):
    from openjiuwen.harness.rails.security.tool_security_rail import TOOL_NAME_ALIASES

    return TOOL_NAME_ALIASES.get(tool_name, tool_name) in COMMAND_TOOLS


def program_tool_name(subject, source_tool=None):
    """Preserve the invoking tool identity; infer it only without host context."""
    from openjiuwen.harness.rails.security.tool_security_rail import TOOL_NAME_ALIASES
    source_tool = subject.get("source_tool", source_tool)
    source_tool = TOOL_NAME_ALIASES.get(source_tool, source_tool)
    if source_tool in COMMAND_TOOLS:
        return source_tool
    stem = Path(subject["exe"]).stem.lower()
    if stem in {"powershell", "pwsh"}:
        return "powershell"
    if stem in {"bash", "sh", "dash", "zsh"}:
        return "bash"
    if stem == "cmd":
        return "mcp_exec_command"
    return "bash"


def program_tool_args(subject, source_tool=None, source_shell=None):
    """Preserve shell command text; serialize native argv for its owning shell."""
    return _program_args(subject, source_tool, source_shell, policy_text=False)


def program_policy_args(subject, source_tool=None, source_shell=None):
    """Keep native argv literal without a PowerShell operator in the Bash AST."""
    return _program_args(subject, source_tool, source_shell, policy_text=True)


def _program_args(subject, source_tool, source_shell, *, policy_text):
    tool = program_tool_name(subject, source_tool)
    argv, stem = subject["argv"], Path(subject["exe"]).stem.lower()
    shell = subject.get("source_shell") or source_shell
    if stem in {"powershell", "pwsh"}:
        shell = "powershell"
    elif stem in {"bash", "sh", "dash", "zsh"}:
        shell = "bash"
    elif stem == "cmd":
        shell = "cmd"
    shell = shell or ("powershell" if tool in {"powershell", "pwsh", "core.powershell"} else
                      "cmd" if tool == "mcp_exec_command" else "bash")
    command = None
    if stem in {"powershell", "pwsh", "cmd"}:
        switches = {"-command", "-c"} if stem != "cmd" else {"/c", "/k"}
        for index, arg in enumerate(argv[:-1]):
            if arg.lower() in switches:
                command = " ".join(argv[index + 1:])
                break
    elif stem in {"bash", "sh", "dash", "zsh"} and len(argv) > 1 and re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", argv[0]):
        command = argv[1]
    if command is None:
        if shell == "powershell":
            # Windows argv quoting is not PowerShell quoting. Keep every value
            # literal, including operators, variable markers and empty arguments.
            words = [subject["exe"], *argv]
            command = " ".join("'" + arg.replace("'", "''") + "'" for arg in words)
            if not policy_text:
                command = "& " + command
        else:
            command = (shlex.join([Path(subject["exe"]).as_posix(), *argv]) if shell == "bash" else
                       subprocess.list2cmdline([subject["exe"], *argv]))
    return {"command": command, "workdir": subject["cwd"], "shell_type": shell}


def approved_programs(operation):
    """Resolve literal approved commands with the SDK's actual launcher plan.

    An unresolved interpreter, dynamic syntax or unknown shell state cannot
    grant arbitrary descendants. Full executable paths, argv and cwd are bound
    before any user code runs; a basename match is never sufficient.
    """
    from openjiuwen.core.sys_operation.local.shell_operation import ShellOperation
    from openjiuwen.core.sys_operation.shell import ShellType

    if operation.get("kind") != "command" or "arguments" in operation:
        return []
    try:
        # Reuse execution semantics rather than reimplementing shell selection.
        plan, use_shell, shell = ShellOperation._resolve_execution_plan(  # pylint: disable=protected-access
            operation["command"], ShellType(operation["shell_type"]))
    except (KeyError, ValueError, RuntimeError):
        return []
    if use_shell or not isinstance(plan, list):
        return []
    cwd = str(Path(operation["cwd"]).resolve())
    executable = shutil.which(plan[0])
    if not executable:
        return []
    interpreters = [Path(executable).resolve()]
    # Git's bin/bash.exe launcher starts usr/bin/bash.exe with the same args.
    if shell in {"bash", "sh"} and interpreters[0].parent.name.lower() == "bin":
        sibling = interpreters[0].parent.parent / "usr/bin" / interpreters[0].name
        if sibling.is_file():
            interpreters.append(sibling.resolve())
    programs = [{"kind": "program", "exe": str(path), "argv": plan[1:], "cwd": cwd} for path in interpreters]
    if shell == "powershell":
        from openjiuwen.harness.security.permission_engine.approve.command_identity import (
            literal_command_identity, literal_shell_words,
        )

        words = literal_shell_words(plan[-1], shell)
        identity = literal_command_identity(operation["command"], cwd, shell)
        # A cmdlet is executed inside PowerShell, not as a separate EXE.
        if words and identity and not identity["name"]:
            programs.append({"kind": "program", "exe": identity["exe"], "argv": words[1:], "cwd": cwd})
        return _with_configured_launcher_targets(programs)
    if shell not in {"bash", "sh"}:
        return programs  # No Bash parser applied to PowerShell/CMD syntax.
    search = os.pathsep.join([*(str(path.parent) for path in reversed(interpreters)), os.environ.get("PATH", "")])
    interpreter_dirs = {path.parent for path in interpreters}
    pending = [(argv, directory, interpreters, plan[1:], 0) for argv, directory in _literal_programs(plan[-1], cwd)]
    for argv, command_cwd, launchers, shell_args, depth in pending:
        command_cwd = str(Path(command_cwd).resolve())
        # MSYS implements fork by starting bash with its original argv, even
        # after cd. Bind those continuations to the script's reachable CWDs too.
        for interpreter in launchers:
            continuation = {"kind": "program", "exe": str(interpreter), "argv": shell_args, "cwd": command_cwd}
            if continuation not in programs:
                programs.append(continuation)
        token = argv[0]
        if "/" in token or "\\" in token:
            candidate = Path(token)
            candidate = candidate if candidate.is_absolute() else Path(command_cwd) / candidate
            resolved = str(candidate.resolve()) if candidate.is_file() else None
        else:
            resolved = shutil.which(token, path=search)
        if resolved:
            path = Path(resolved).resolve()
            programs.append({"kind": "program", "exe": str(path), "argv": argv[1:],
                             "cwd": command_cwd})
            # A literal inline script uses the same rules in its own CWD scope.
            # Only the selected Bash installation is recognized as an interpreter.
            if (path.parent in interpreter_dirs and path.stem.lower() in {"bash", "sh"} and len(argv) >= 3
                    and re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", argv[1]) and depth < 4):
                pending.extend((child, directory, [path], argv[1:], depth + 1)
                               for child, directory in _literal_programs(argv[2], command_cwd))
    return _with_configured_launcher_targets(programs)


def _with_configured_launcher_targets(programs):
    """Expand only the host-selected Git installation's known forwarding layout.

    Like the existing bin/bash -> usr/bin/bash handoff, this is an explicit
    installation relationship, never permission for arbitrary same-name EXEs.
    Keep the exact argv/cwd and leave every target's DENY/exec checks active.
    """
    configured = os.environ.get("CLAW_GIT_EXE", "").strip().strip('"')
    if os.name != "nt" or not configured:
        return programs
    launcher = Path(configured).resolve()
    if launcher.name.lower() != "git.exe" or launcher.parent.name.lower() not in {"cmd", "bin"}:
        return programs
    root = launcher.parent.parent
    for program in list(programs):
        if os.path.normcase(program["exe"]) != os.path.normcase(str(launcher)):
            continue
        for directory in _GIT_TARGET_DIRS:
            target = (root / directory / "bin/git.exe").resolve()
            if target.is_file() and target.is_relative_to(root):
                forwarded = {**program, "exe": str(target)}
                if forwarded not in programs:
                    programs.append(forwarded)
    return programs


def git_replay_plan(tool_name, inputs):
    """Identify a single literal Git invocation from the host's tool call."""
    if os.name != "nt" or not isinstance(inputs, dict) or not is_command_tool(tool_name):
        return None
    command = inputs.get("command")
    source = program_tool_name({"exe": "git.exe"}, tool_name)
    shell = inputs.get("shell_type") or ("bash" if source == "bash" else "powershell")
    from openjiuwen.harness.security.permission_engine.approve.command_identity import literal_shell_words

    words = literal_shell_words(command, shell)
    if words and Path(words[0]).name.lower() in {"git", "git.exe"}:
        return tool_name, shell, command, str(inputs.get("workdir") or inputs.get("cwd") or "")
    return None


def _git_image_stat(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def git_program_replay_key(plan, subject):
    """Bind replay to one approved Windows Git image, argv and working directory."""
    try:
        exe = Path(subject["exe"]).resolve(strict=True)
        if exe.name.lower() != "git.exe" or exe.parent.name.lower() not in {"cmd", "bin"}:
            return None
        root = exe.parent.parent
        if root.name.lower() in _GIT_TARGET_DIRS and exe.parent.name.lower() == "bin":
            root = root.parent
        if not (root / "cmd/git.exe").is_file():
            return None
        with exe.open("rb") as image:
            opened = os.fstat(image.fileno())
            before = _git_image_stat(opened)
            digest = hashlib.file_digest(image, "sha256").digest()
            after = os.fstat(image.fileno())
            # Windows stat and fstat can expose different ctime values for the same image.
            if (before != _git_image_stat(after) or opened.st_ctime_ns != after.st_ctime_ns
                    or before != _git_image_stat(exe.stat())):
                return None
    except (OSError, RuntimeError, ValueError):
        return None
    return (plan, os.path.normcase(str(exe)), before, digest,
            tuple(subject["argv"]), os.path.normcase(subject["cwd"]))


def approved_program_matches(approved, subject, source_tool=None, source_shell=None):
    """Reuse the SDK identity for this execution's verified literal children."""
    if subject.get("kind") != "program":
        return False
    tool = program_tool_name(subject, source_tool)
    candidate = _native_operation(subject, tool, source_shell)
    if not candidate.get("command_identity"):
        return False
    for program in approved:
        if (os.path.normcase(program["exe"]) != os.path.normcase(subject["exe"])
                or os.path.normcase(program["cwd"]) != os.path.normcase(subject["cwd"])):
            continue
        operation = _native_operation(program, tool, source_shell)
        if operation.get("command_identity") and matches_subject({
                "match_type": GRANT_MATCH_TYPE, "action": "allow",
                "pattern": json.dumps({"scope": "exact", "subject": operation})}, candidate):
            return True
    return False


def approved_bash_glob_read(operation):
    """Bind a confirmed `cat directory/*.ext` to the SDK's trusted reader and directory."""
    if (operation.get("kind") != "command" or "arguments" in operation
            or operation.get("shell_type") not in {"auto", "bash", "sh"}):
        return None
    command = operation["command"]
    pattern = re.search(r"/\*(\.[A-Za-z0-9]+)\s*\Z", command)
    if pattern is None or command.count("*") != 1:
        return None

    from openjiuwen.harness.security.permission_engine.approve.command_identity import literal_command_identity

    # Let the SDK validate the shell grammar and image using a literal in place of `*`.
    sample = command[:pattern.start()] + "/jiuwen-glob-read" + pattern[1]
    identity = literal_command_identity(sample, operation["cwd"], operation["shell_type"])
    if not _is_native_cat_reader(identity) or len(identity["argv"]) != 1:
        return None
    path, _ = identity["accesses"][0]
    return identity["exe"], operation["cwd"], Path(path).parent, pattern[1]


def _approved_bash_glob_matches(approval, subject, identity):
    if approval is None or not _is_native_cat_reader(identity):
        return False
    exe, cwd, directory, suffix = approval
    if (os.path.normcase(subject["exe"]) != os.path.normcase(exe)
            or os.path.normcase(subject["cwd"]) != os.path.normcase(cwd)):
        return False
    paths = (Path(path) for path, _ in identity["accesses"])
    return all(
        path.parent == directory and path.name.endswith(suffix) and not path.name.startswith(".")
        for path in paths
    )


def _native_operation(subject, tool, source_shell):
    from openjiuwen.harness.security.permission_engine.approve.command_identity import (
        bind_native_command, native_command_identity,
    )
    from openjiuwen.harness.security.permission_engine.approve.operation_grants import operation_subject

    args = program_policy_args(subject, tool, source_shell)
    identity = native_command_identity(subject["exe"], subject["argv"], subject["cwd"], args["shell_type"])
    with bind_native_command(tool, args, identity, words=[subject["exe"], *subject["argv"]]):
        return operation_subject(tool, args, {})


def _literal_programs(command, cwd):
    """Bind literal Bash commands to the directories reachable in this script.

    Track cd success/failure across &&, || and sequences. Subshells, pipelines
    and background lists keep their directory changes local. Dynamic shell state
    is left to runtime approval; no shell is executed to predict its effects.
    """
    try:
        from tree_sitter import Language, Parser
        import tree_sitter_bash

        parser = Parser(Language(tree_sitter_bash.language()))
    except (ImportError, TypeError):
        return []
    source = command.encode("utf-8")
    root = parser.parse(source).root_node
    if root.has_error:
        return []
    allowed = {"program", "list", "pipeline", "command", "command_name", "word", "string", "raw_string",
               "string_content", "concatenation", "redirected_statement", "file_redirect", "file_descriptor", "number",
               "subshell", "compound_statement", "comment"}
    stack, commands = [root], {}
    while stack:
        node = stack.pop()
        if node.is_named and node.type not in allowed:
            return []
        text = source[node.start_byte:node.end_byte].decode("utf-8")
        if node.type == "word" and re.search(r"[$*?~{}]", text):
            return []
        if node.type == "command":
            try:
                argv = shlex.split(text, posix=True)
            except ValueError:
                return []
            if not argv or argv[0].lower() in {"pushd", "popd", "export", "set", "unset", "alias", "unalias",
                                               "source", ".", "eval", "exec", "env", "command", "builtin", "hash"}:
                return []
            commands[node.id] = argv
        stack.extend(reversed(node.children))

    programs = []

    def visit(node, directories):
        if not directories:
            return set(), set()
        if node.type == "command":
            argv = commands[node.id]
            if argv[0] == "cd":
                args, physical = argv[1:], False
                while args and args[0] in {"-L", "-P", "--"}:
                    flag, args = args[0], args[1:]
                    if flag == "--":
                        break
                    physical = flag == "-P"
                if len(args) != 1 or args[0] == "-" or not args[0]:
                    raise ValueError("cd requires a literal directory")
                target = args[0]
                if os.name == "nt" and target.startswith("/"):
                    # Git Bash drive paths; other MSYS mounts need runtime resolution.
                    if not re.match(r"^/[a-zA-Z](?:/|$)", target):
                        raise ValueError("Unknown shell mount")
                    target = target[1] + ":/" + target[3:]
                destinations = {os.path.abspath(os.path.join(directory, target)) for directory in directories}
                if physical:
                    destinations = {str(Path(directory).resolve()) for directory in destinations}
                return destinations, directories  # Failed cd leaves CWD unchanged.
            for directory in sorted(directories):
                programs.append((argv, directory))
            return directories, directories
        if node.type == "redirected_statement":
            body = node.child_by_field_name("body")
            if body is None:  # A redirection alone, e.g. >file, keeps CWD.
                return directories, directories
            success, failure = visit(body, directories)
            return success, failure | directories  # Redirection can fail before cd.
        if node.type == "list":
            left, right = [child for child in node.named_children if child.type != "comment"]
            success, failure = visit(left, directories)
            operator = next(child.type for child in node.children if not child.is_named)
            if operator == "&&":
                after_success, after_failure = visit(right, success)
                return after_success, failure | after_failure
            after_success, after_failure = visit(right, failure)
            return success | after_success, after_failure
        if node.type == "pipeline":
            for child in node.named_children:
                visit(child, directories)
            return directories, directories
        success, failure = directories, set()
        for index, child in enumerate(node.children):
            if not child.is_named or child.type == "comment":
                continue
            before = success | failure
            success, failure = visit(child, before)
            if index + 1 < len(node.children) and node.children[index + 1].type == "&":
                success, failure = before, set()
        if node.type == "subshell":
            return directories if success else set(), directories if failure else set()
        return success, failure

    try:
        visit(root, {cwd})
    except ValueError:
        return []
    return programs


def url_domain_subject(subject):
    """An approved URL can resolve its exact host, never authorize an IP."""
    if subject.get("kind") != "url":
        return None
    parsed = urlsplit(subject["url"])
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        return None
    try:
        ipaddress.ip_address(parsed.hostname)
        return None
    except ValueError:
        return {"kind": "domain", "hostname": canonical_domain(parsed.hostname)}


def canonical_domain(name):
    """Canonical DNS identity, without inventing a URL or a socket grant."""
    if not isinstance(name, str) or not name or name != name.strip():
        raise ValueError("Invalid runtime domain")
    name = name.removesuffix(".")
    if any(char in name for char in "/\\:@?#[]%"):
        raise ValueError("Invalid runtime domain")
    try:
        name = name.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise ValueError("Invalid runtime domain") from exc
    labels = name.split(".")
    if len(name) > 253 or any(not label or len(label) > 63 or
            any(not (char.isascii() and (char.isalnum() or char in "_-")) for char in label) for label in labels):
        raise ValueError("Invalid runtime domain")
    return name


async def evaluate_resource(engine, subject, *, command_approved=False, source_tool=None, source_shell=None,
                            approved_glob_read=None):
    """Keep file/command/URL/transport identities distinct at the policy boundary."""
    allow = PermissionResult(PermissionLevel.ALLOW)
    kind = subject["kind"]
    if kind == "process":
        # No executable/file rule can preauthorize an arbitrary target PID.
        # Explicit tool rules may cover this concrete operation; unmatched is
        # resolved by the host using its CP5 switch and ordinary fallback.
        return await engine.check_permission("process_kill", {"pid": subject["pid"]})
    if kind == "file":
        return engine.check_file_accesses([(Path(path), "write" if action == "delete" else action)
                                          for path, action in subject["accesses"]])
    if kind == "program":
        executable = engine.check_file_accesses([(Path(subject["exe"]), "exec")])
        if executable.is_denied:
            return executable
        from openjiuwen.harness.security.permission_engine.approve.command_identity import (
            bind_native_command, native_command_identity,
        )

        tool = program_tool_name(subject, source_tool)
        args = program_policy_args(subject, source_tool, source_shell)
        identity = native_command_identity(subject["exe"], subject["argv"], subject["cwd"], args["shell_type"])
        glob_approved = _approved_bash_glob_matches(approved_glob_read, subject, identity)
        with bind_native_command(tool, args, identity, words=[subject["exe"], *subject["argv"]]):
            command = await engine.check_permission(tool, args, file_accesses=[(Path(subject["exe"]), "exec")])
            if glob_approved and command.is_denied and _only_file_read_denials(command):
                # Restart the same program check without combining FileGuard reads into its result.
                # The executable has its own verdict above and strict Guard checks every file open.
                program_engine = copy(engine)
                program_engine.update_config({**engine.config, "file_guard": {
                    **engine.config.get("file_guard", {}), "enabled": False,
                }})
                command = await program_engine.check_permission(tool, args, file_accesses=[(Path(subject["exe"]), "exec")])
        if command.is_denied:
            return command
        if command_approved or glob_approved or subject.get("root_command_approved"):
            return executable
        if not executable.needs_approval:
            return command
        return executable
    if not engine.permission_checks_enabled:
        return allow
    if kind == "domain":
        name = canonical_domain(subject["hostname"])
        return engine.check_network_access(name)
    if kind == "url":
        return engine.check_network_access(subject["url"])
    if kind == "endpoint":
        address = str(ipaddress.ip_address(subject["address"]))
        port = subject["port"]
        if not isinstance(port, int) or not 0 < port <= 65535 or subject["protocol"] not in {"tcp", "udp"}:
            return PermissionResult(PermissionLevel.DENY)
        endpoint = f"[{address}]:{port}" if ":" in address else f"{address}:{port}"
        return engine.check_network_access(endpoint)
    return PermissionResult(PermissionLevel.DENY, reason="Unknown runtime resource")


OUTSIDE_WORKSPACE_DELETE_RULE = "del_guard:outside_workspace_delete"


def is_outside_workspace_delete(result) -> bool:
    return OUTSIDE_WORKSPACE_DELETE_RULE in (result.matched_rule or "").split("|")


def require_outside_workspace_delete_approval(engine, subject, result, *, event_name=None):
    """Tighten only explicit deletes; ordinary writes and compound access keep their policy."""
    if event_name != "file_delete" or subject.get("kind") != "file" or result.is_denied:
        return result
    root = getattr(engine, "_workspace_root", None)
    try:
        root = root.expanduser().resolve(strict=False) if root is not None else None
    except (OSError, RuntimeError):
        root = None
    outside = []
    for raw_path, action in subject.get("accesses", []):
        if action != "delete":
            continue
        path = Path(raw_path)
        try:
            path = path.expanduser().resolve(strict=False)
            inside = root is not None and path != root and path.is_relative_to(root)
        except (OSError, RuntimeError):
            inside = False
        if not inside:
            outside.append(path)
    if not outside:
        return result
    matched_rule = "|".join(filter(None, (result.matched_rule, OUTSIDE_WORKSPACE_DELETE_RULE)))
    external_paths = list(dict.fromkeys([
        *(result.external_paths or []), *(path.as_posix() for path in outside)
    ]))
    return replace(result, permission=PermissionLevel.ASK, matched_rule=matched_rule,
                   reason="删除工作目录外的文件需要逐次确认", external_paths=external_paths)


def _is_native_cat_reader(identity):
    return (bool(identity) and identity["dialect"] in {"bash", "sh"} and identity["schema"].partition(":")[0] == "cat"
            and bool(identity["accesses"]) and len(identity["argv"]) == len(identity["accesses"])
            and all(action == "read" for _, action in identity["accesses"]))


def _only_file_read_denials(result):
    from openjiuwen.harness.security.permission_engine.models import PermissionLevel

    denials = [match for match in result.matches if match.permission == PermissionLevel.DENY]
    return bool(denials) and all(match.category == "file" and match.operation == "read" for match in denials)


class SessionResourceGrants:
    """Session-only fallback grants and exact Git program approvals."""

    def __init__(self):
        self.version = None
        self.grants = []
        self.git_programs = set()

    def _refresh(self, version):
        if self.version != version:
            self.clear()
            self.version = version

    def remember(self, grant, version):
        self._refresh(version)
        self.grants.append(deepcopy(grant))

    def matches(self, subject, version):
        self._refresh(version)
        return any(resource_grant_matches(grant, subject) for grant in self.grants)

    def remember_git(self, key, version):
        self._refresh(version)
        self.git_programs.add(key)

    def matches_git(self, key, version):
        self._refresh(version)
        return key in self.git_programs

    def clear(self):
        self.grants.clear()
        self.git_programs.clear()
        self.version = None


def resource_grant(subject: dict, answer, *, source_tool=None, source_shell=None) -> dict:
    """Derive scope from a host-resolved subject, never from frontend paths."""
    scope = answer.authorization_scope or "exact"
    mode = answer.authorization_mode or ("allow" if scope == "exact" else "allow_with_scope")
    if mode not in {"allow", "allow_with_scope"} or (mode == "allow" and scope != "exact"):
        raise ValueError("Invalid runtime authorization mode")
    if scope not in {item["value"] for item in scope_options(subject)}:
        raise ValueError("Invalid runtime authorization scope")
    approved = deepcopy(subject)
    if subject["kind"] == "program":
        operation = _native_operation(subject, program_tool_name(subject, source_tool), source_shell)
        if operation.get("command_identity"):
            approved["command_identity"] = operation["command_identity"]
    if scope == "parent":
        approved["accesses"] = sorted({(str(Path(path).parent), action) for path, action in subject["accesses"]})
    elif scope == "domain" and subject["kind"] == "url":
        grant = build_operation_grant("mcp_fetch_webpage", {"url": subject["url"]}, {}, mode=mode, scope=scope)
        approved = json.loads(grant["pattern"])["subject"]
    elif scope != "exact":
        raise ValueError("Unsupported runtime authorization scope")
    pattern = json.dumps({"scope": scope, "subject": approved}, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    source = resource_source(subject)
    return {"id": "operation_" + hashlib.sha256((source + pattern).encode()).hexdigest()[:24],
            "tools": [source], "match_type": GRANT_MATCH_TYPE, "pattern": pattern, "action": "allow"}


def resource_grant_matches(grant: dict, subject: dict, *, exact_only=False) -> bool:
    """Match scopes with one declared source, retaining file-subset matching."""
    tools = grant.get("tools")
    if not isinstance(tools, list) or len(tools) != 1 or not isinstance(tools[0], str):
        return False
    is_file = subject.get("kind") == "file"
    if exact_only or is_file:
        try:
            payload = json.loads(grant["pattern"])
            approved = payload["subject"]
            if not isinstance(approved, dict) or (exact_only and payload["scope"] != "exact"):
                return False
            if is_file and subject.get(LINKED_FILE_IDENTITIES) != approved.get(LINKED_FILE_IDENTITIES):
                return False
        except (KeyError, TypeError, ValueError):
            return False
    if matches_subject(grant, subject):
        return True
    if grant.get("match_type") != GRANT_MATCH_TYPE or grant.get("action") != "allow" or not is_file:
        return False
    try:
        if payload["scope"] != "exact" or approved["kind"] != "file":
            return False
        permitted = {(os.path.normcase(path), action) for path, action in approved["accesses"]}
        return bool(subject["accesses"]) and all((os.path.normcase(path), action) in permitted
                                                for path, action in subject["accesses"])
    except (KeyError, TypeError, ValueError):
        return False


def remembered_resource(config: dict, subject: dict) -> bool:
    return any(isinstance(grant, dict) and resource_grant_matches(grant, subject)
               for grant in config.get("approval_overrides", []) or [])


def remembered_resource_grants(config: dict, subject: dict) -> list[dict]:
    """Return the actual matching grants so lifetime is not inferred from a label."""
    return [grant for grant in config.get("approval_overrides", []) or []
            if isinstance(grant, dict) and resource_grant_matches(grant, subject)]


def has_permanent_resource_grant(config: dict, subject: dict) -> bool:
    """Only grants present in the disk snapshot are permanent; session overlays are excluded."""
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import _disk_permissions

    permanent_ids = {str(grant.get("id") or "") for grant in _disk_permissions().get("approval_overrides", [])}
    return any(str(grant.get("id") or "") in permanent_ids
               for grant in remembered_resource_grants(config, subject))


def persist_resource_grant(session_id: str, config: dict, grant: dict, *, permanent: bool) -> bool:
    """Persist only the approved delta; never promote another session's grants."""
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_persist import (
        persist_merged_allow_rule_snapshot, persist_session_allow_rule,
    )
    if permanent:
        return persist_merged_allow_rule_snapshot(config, approval_grants=[grant])
    return persist_session_allow_rule(config, session_id=session_id, approval_grants=[grant])
