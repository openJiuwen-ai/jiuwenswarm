import { spawnSync, type SpawnSyncOptions, type SpawnSyncReturns } from "node:child_process";
import { basename, dirname, extname, join } from "node:path";
import { existsSync, mkdirSync } from "node:fs";
import type { TUI } from "@mariozechner/pi-tui";

const GUI_EDITORS = [
  "code",
  "cursor",
  "windsurf",
  "codium",
  "subl",
  "atom",
  "notepad",
  "notepad++",
  "gedit",
  "kate",
  "mousepad",
];

const GUI_EDITOR_WAIT_FLAGS: Record<string, string[]> = {
  code: ["-w"],
  cursor: ["-w"],
  windsurf: ["-w"],
  codium: ["-w"],
  subl: ["--wait"],
  atom: ["--wait"],
};

export function getExternalEditor(): string {
  if (process.env.VISUAL?.trim()) return process.env.VISUAL.trim();
  if (process.env.EDITOR?.trim()) return process.env.EDITOR.trim();
  if (process.platform === "win32") return "start /wait notepad";
  return "vi";
}

export function getEditorInfo(): { source: string; value: string } {
  if (process.env.VISUAL) return { source: "$VISUAL", value: process.env.VISUAL };
  if (process.env.EDITOR) return { source: "$EDITOR", value: process.env.EDITOR };
  return {
    source: "default",
    value: process.platform === "win32" ? "start /wait notepad" : "vi",
  };
}

export function isGuiEditor(editor: string): boolean {
  // Check all parts of the command, not just the first word.
  // On Windows, the default editor is "start /wait notepad" — the actual
  // editor name ("notepad") is in the arguments, not the command itself.
  return editor.split(/\s+/).some((token) => {
    if (!token) return false;
    const base = basename(token);
    return GUI_EDITORS.some((gui) => base.includes(gui));
  });
}

export function parseEditorCommand(editor: string): { cmd: string; args: string[] } {
  const parts = editor.split(/\s+/);
  const cmd = parts[0];
  const baseArgs = parts.slice(1);

  const waitArgs = GUI_EDITOR_WAIT_FLAGS[cmd];
  if (waitArgs && !baseArgs.some((a) => waitArgs.includes(a))) {
    return { cmd, args: [...waitArgs, ...baseArgs] };
  }

  return { cmd, args: baseArgs };
}

function spawnFailed(result: SpawnSyncReturns<string | Buffer>): boolean {
  return result.status !== 0 || result.error != null;
}

/**
 * Open a file in the user's external editor.
 *
 * GUI editors (notepad, VS Code, Sublime, etc.) AND terminal editors both
 * use a synchronous blocking spawn (spawnSync). The TUI is stopped first —
 * tui.stop() removes stdin 'data' listeners and pauses stdin, so the TUI
 * is non-operable (frozen) while the editor holds the file open. This
 * mirrors Claude Code's editFileInEditor, which pauses Ink + suspends stdin
 * and runs execSync until the editor window closes.
 *
 * Why synchronous (not the old detached-async spawn): GUI editor launchers
 * like Windows code.cmd exit immediately when run WITHOUT a wait flag, so
 * a detached spawn's child.on('exit') fires while the editor window is still
 * open — the freeze is released prematurely (the bug with editor=code).
 * Forcing -w/--wait (EDITOR_OVERRIDES, see spawnGuiEditorSync) plus a
 * synchronous spawnSync makes onExit fire only after the window actually
 * closes, exactly like CC's `code -w` + execSync.
 *
 * @param onExit Called synchronously after the editor exits and tui.start()
 *               has restored input. Runs for both GUI and terminal editors.
 */
export function openFileInEditor(tui: TUI, filePath: string, onExit?: () => void): void {
  const editor = getExternalEditor();
  const gui = isGuiEditor(editor);

  if (gui) {
    spawnGuiEditorSync(tui, editor, filePath, onExit);
    return;
  }

  // Terminal editor: spawnSync + tui.stop/start (blocks until editor exits)
  const { cmd, args } = parseEditorCommand(editor);

  tui.stop();

  try {
    // Enter alt screen + clear + show cursor.
    // The editor (vim/nano) will manage its own alt screen on top of ours.
    process.stdout.write("\x1b[?1049h\x1b[2J\x1b[H\x1b[?25h");

    if (process.stdin.setRawMode) {
      process.stdin.setRawMode(false);
    }
    process.stdin.resume();

    const result = spawnEditorSync(cmd, args, filePath);
    if (spawnFailed(result)) {
      spawnFallbackSync(filePath);
    }
  } finally {
    // ── Terminal recovery (mirrors claude-code's exitAlternateScreen) ──
    //
    // Terminal editors (vim, nano, less) write smcup/rmcup (?1049h/?1049l).
    // On exit, vim's rmcup drops us back to the MAIN screen — our alt screen
    // is already gone. Simply writing ?1049l is a no-op here.
    //
    // We re-enter alt screen → clear → exit alt screen, which gives a clean
    // main screen without wiping the user's scrollback. This is the key fix
    // for the "Win10 + git bash + vim → TUI stuck" bug.
    process.stdout.write("\x1b[?1049h\x1b[2J\x1b[H\x1b[?1049l\x1b[?25l");

    // Drain any buffered stdin data left by the editor process.
    // vim may leave escape sequences in the stdin buffer; if these reach
    // tui.start()'s Kitty protocol query handler, they can confuse input
    // parsing and cause the TUI to appear frozen.
    try {
      while (process.stdin.read() !== null) {
        // discard all buffered data
      }
    } catch {
      // stdin not readable or already destroyed — ignore
    }

    tui.start();
    tui.requestRender(true);
    onExit?.();
  }
}

// ---------------------------------------------------------------------------
// GUI editor: synchronous spawn (blocks until editor window closes)
// ---------------------------------------------------------------------------

/**
 * Spawn a GUI editor SYNCHRONOUSLY (blocking), mirroring Claude Code's
 * editFileInEditor (execSync + Ink pause/suspendStdin).
 *
 * The editor runs in its own window/process. Before spawning we call
 * tui.stop(), which removes stdin 'data' listeners and pauses stdin — so
 * the TUI is non-operable (frozen) for as long as spawnSync blocks. The
 * editor window closing is what unblocks spawnSync, so onExit fires exactly
 * when the user is done editing. This is the fix for editor=code on Windows:
 * code.cmd exits immediately without -w, so a detached-async spawn released
 * the freeze prematurely; the synchronous path with the forced wait flag
 * does not.
 *
 * Unlike terminal editors, GUI editors do NOT switch to the alt screen — the
 * editor opens in a separate window, so there is nothing for us to hand the
 * terminal off to. We only stop/restart stdin around the spawn, exactly as
 * CC only pauses Ink + suspends stdin for GUI editors.
 *
 * Wait flags (EDITOR_OVERRIDES equivalent): for editors whose launcher exits
 * immediately without a wait flag (code/cursor/windsurf/codium → -w,
 * subl/atom → --wait), parseEditorCommand prepends the wait flag from
 * GUI_EDITOR_WAIT_FLAGS unless the user already supplied it. This matches
 * CC's EDITOR_OVERRIDES = { code: 'code -w', subl: 'subl --wait' }.
 */
function spawnGuiEditorSync(tui: TUI, editor: string, filePath: string, onExit?: () => void): void {
  // Resolve cmd + args, forcing a wait flag for editors that need one.
  const { cmd, args } = parseEditorCommand(editor);

  tui.stop();

  try {
    const result = spawnEditorSync(cmd, args, filePath);
    if (spawnFailed(result)) {
      // GUI editor failed to launch — fall back to notepad/vi (still blocking).
      spawnFallbackSync(filePath);
    }
  } finally {
    // Drain any stdin the editor may have left buffered (defensive — GUI
    // editors shouldn't touch our stdin, but a shell-wrapped one might).
    try {
      while (process.stdin.read() !== null) {
        // discard buffered data
      }
    } catch {
      // stdin not readable — ignore
    }

    tui.start();
    tui.requestRender(true);
    onExit?.();
  }
}

// ---------------------------------------------------------------------------
// Terminal editor: synchronous spawn (blocking)
// ---------------------------------------------------------------------------

const WIN32_START_BOOLEAN_SWITCHES = new Set([
  "/wait",
  "/b",
  "/min",
  "/max",
  "/separate",
  "/shared",
  "/low",
  "/normal",
  "/high",
  "/realtime",
  "/abovenormal",
  "/belownormal",
  "/i",
  "/unix",
]);

/**
 * Resolve the real executable + argv for a Windows launch.
 *
 * `start` is a cmd.exe builtin, so it used to be launched through a shell
 * (`start /wait "" notepad "<path>"`). Translate it into a direct executable
 * call instead: the file path then travels as a literal argv entry and shell
 * metacharacters such as `& | > ^ ( )` are never interpreted.
 *
 * `start` switches are matched case-insensitively (`/WAIT` == `/wait`), the
 * common value-less switches (`/b`, `/min`, `/max`, ...) are skipped, and
 * `/d <dir>` consumes its directory argument. Unknown `/xxx` switches keep
 * the legacy behaviour (treated as the program name) — they simply fail to
 * spawn, and because no shell is involved they cannot be interpreted.
 */
export function resolveWin32Launch(
  cmd: string,
  fullArgs: string[],
): { program: string; args: string[] } {
  if (cmd.toLowerCase() !== "start") {
    return { program: cmd, args: fullArgs };
  }

  let rest = fullArgs;
  let titleConsumed = false;
  while (rest.length > 0) {
    const token = rest[0];
    const lower = token.toLowerCase();
    if (token === "" && !titleConsumed) {
      // `start` reads a leading empty token ("") as the window title.
      titleConsumed = true;
      rest = rest.slice(1);
      continue;
    }
    if (WIN32_START_BOOLEAN_SWITCHES.has(lower)) {
      rest = rest.slice(1);
      continue;
    }
    if (lower === "/d") {
      // `/d <path>` sets the working directory and consumes one argument.
      rest = rest.slice(2);
      continue;
    }
    break;
  }

  const [program, ...programArgs] = rest;
  if (!program || programArgs.length === 0) {
    // Nothing launchable after `start` (e.g. EDITOR="start"): open the file
    // with notepad directly, which also needs no shell.
    return { program: "notepad.exe", args: rest };
  }

  return { program, args: programArgs };
}

// Executable extensions we know how to launch directly (`.exe`/`.com`) or via
// cmd.exe (`.cmd`/`.bat`). Other PATHEXT entries (`.vbs`, `.js`, ...) are
// ignored because spawnSync cannot run them without a host interpreter.
const WIN32_EXECUTABLE_EXTENSIONS = [".com", ".exe", ".bat", ".cmd"];

function getWin32ExecutableExtensions(): string[] {
  const fromPathExt = (process.env.PATHEXT ?? "")
    .split(";")
    .map((ext) => ext.trim().toLowerCase())
    .filter((ext) => WIN32_EXECUTABLE_EXTENSIONS.includes(ext));
  return fromPathExt.length > 0 ? fromPathExt : WIN32_EXECUTABLE_EXTENSIONS;
}

/**
 * Resolve a Windows program name to the real file on disk.
 *
 * On Windows, tools like `code`, `cursor` or `windsurf` are `.cmd` shims
 * (e.g. `code.cmd`) found through `PATH`. Spawning the bare name with
 * `shell: false` fails with ENOENT/EINVAL, which used to make every GUI
 * editor silently fall back to notepad. Search `PATH` (or the directory of
 * `program` when it contains a path) using `PATHEXT` order, falling back to
 * `.COM;.EXE;.BAT;.CMD`. Matching is case-insensitive via the Windows
 * filesystem. Returns `program` unchanged when nothing is found (the caller
 * then fails over to the fallback editor).
 */
export function resolveWindowsExecutable(program: string): string {
  if (!program) return program;

  const hasPathSeparator = /[\\/]/.test(program);
  const directories = hasPathSeparator
    ? [dirname(program)]
    : (process.env.PATH ?? process.env.Path ?? "")
        .split(";")
        .map((entry) => entry.trim().replace(/^"(.*)"$/, "$1"))
        .filter((entry) => entry.length > 0);
  if (directories.length === 0) return program;

  const base = hasPathSeparator ? basename(program) : program;
  if (!base) return program;

  const candidates = [base];
  const lowerBase = base.toLowerCase();
  for (const ext of getWin32ExecutableExtensions()) {
    if (!lowerBase.endsWith(ext)) {
      candidates.push(`${base}${ext}`);
    }
  }

  for (const directory of directories) {
    for (const candidate of candidates) {
      const fullPath = join(directory, candidate);
      if (existsSync(fullPath)) {
        return fullPath;
      }
    }
  }

  return program;
}

// Characters that cannot be passed safely through cmd.exe / a Windows path:
// `"` cannot appear in a Windows filename, and CR/LF/NUL would break out of
// the command line. Refuse to launch a shim with such arguments (the caller
// falls back to the fallback editor) instead of trying to escape them.
const WIN32_CMD_UNSAFE_ARG = /["\r\n\0]/;

function failedSpawnResult(error: Error): SpawnSyncReturns<string | Buffer> {
  return {
    pid: 0,
    output: [null, null, null],
    stdout: null,
    stderr: null,
    status: 1,
    signal: null,
    error,
  } as unknown as SpawnSyncReturns<string | Buffer>;
}

/**
 * Launch a `.cmd`/`.bat` shim (e.g. `code.cmd`) through cmd.exe without ever
 * letting an argument be parsed as shell syntax.
 *
 * `cmd /c` expands `%VAR%` even inside double quotes, and `^` does not escape
 * `%` inside quotes, so arguments cannot be embedded literally in the command
 * line. Instead each token is placed in its own environment variable and the
 * command line only contains quoted references (`"%NAME%"`). cmd expands a
 * `%NAME%` reference in a single pass, so `%`, `!`, `&`, `|`, `>`, `<`, `^`,
 * `(`, `)` and spaces inside the value are delivered verbatim as one argv
 * entry instead of being re-parsed as metacharacters or variable references.
 * Delayed expansion is explicitly disabled (`/v:off`) so `!` stays literal.
 */
function spawnWin32CommandScriptSync(
  scriptPath: string,
  args: string[],
): SpawnSyncReturns<string | Buffer> {
  const tokens = [scriptPath, ...args];
  if (tokens.some((token) => WIN32_CMD_UNSAFE_ARG.test(token))) {
    return failedSpawnResult(new Error("Unsafe argument for Windows command script launch"));
  }

  const env: NodeJS.ProcessEnv = { ...process.env };
  const references = tokens.map((token, index) => {
    const name = `JIUWENSWARM_TUI_CMD_ARG_${index}`;
    env[name] = token;
    return `"%${name}%"`;
  });
  const commandLine = references.join(" ");
  const comspec = process.env.ComSpec || "cmd.exe";

  // windowsVerbatimArguments: Node must not re-quote the command line; cmd
  // `/s` strips the outer pair of quotes added here and then parses the
  // quoted `%VAR%` references as the command + its arguments.
  return spawnSync(comspec, ["/d", "/v:off", "/s", "/c", `"${commandLine}"`], {
    stdio: "inherit",
    shell: false,
    windowsVerbatimArguments: true,
    env,
  });
}

function spawnWin32ProgramSync(
  program: string,
  args: string[],
): SpawnSyncReturns<string | Buffer> {
  const resolved = resolveWindowsExecutable(program);
  const extension = extname(resolved).toLowerCase();
  if (extension === ".cmd" || extension === ".bat") {
    return spawnWin32CommandScriptSync(resolved, args);
  }
  // .exe/.com (or an unresolved program): direct spawn, no shell involved.
  return spawnSync(resolved, args, { stdio: "inherit", shell: false });
}

export function spawnEditorSync(
  cmd: string,
  args: string[],
  filePath: string,
): SpawnSyncReturns<string | Buffer> {
  const spawnOptions: SpawnSyncOptions = { stdio: "inherit", shell: false };
  const fullArgs = [...args, filePath];

  if (process.platform === "win32") {
    const launch = resolveWin32Launch(cmd, fullArgs);
    return spawnWin32ProgramSync(launch.program, launch.args);
  }

  return spawnSync(cmd, fullArgs, spawnOptions);
}

export function resolveFallbackLaunch(
  platform: NodeJS.Platform,
  filePath: string,
): { program: string; args: string[] } {
  if (platform === "win32") {
    // notepad.exe takes the path as a literal argv entry — no shell involved.
    return { program: "notepad.exe", args: [filePath] };
  }
  return { program: "vi", args: [filePath] };
}

function spawnFallbackSync(filePath: string): SpawnSyncReturns<string | Buffer> {
  const launch = resolveFallbackLaunch(process.platform, filePath);
  return spawnSync(launch.program, launch.args, { stdio: "inherit", shell: false });
}

// ---------------------------------------------------------------------------
// Folder opening (file explorer)
// ---------------------------------------------------------------------------

/**
 * Open a folder in the system file explorer (not an editor).
 * - Windows: explorer
 * - macOS: open -R (reveals in Finder)
 * - Linux: xdg-open (requires a GUI/Display; falls back gracefully on headless servers)
 *
 * Returns true if an explorer was (likely) launched, false if the platform
 * has no GUI explorer available (e.g. a headless Linux server). Callers can
 * use the false return to show a copyable path hint instead.
 */
export function getExplorerLaunch(
  folderPath: string,
  platform: NodeJS.Platform = process.platform,
): { program: string; args: string[] } {
  if (platform === "win32") {
    // explorer.exe takes the path as a literal argv entry — no shell involved,
    // so `& | > ^ ( )` in the folder name are not interpreted.
    return { program: "explorer.exe", args: [folderPath] };
  }
  if (platform === "darwin") {
    return { program: "open", args: ["-R", folderPath] };
  }
  return { program: "xdg-open", args: [folderPath] };
}

export function openFolderInExplorer(folderPath: string): boolean {
  const spawnOptions: SpawnSyncOptions = { stdio: "inherit", shell: false };
  const launch = getExplorerLaunch(folderPath);

  // Ensure folder exists before opening (explorer opens Documents if path doesn't exist)
  if (!existsSync(folderPath)) {
    try {
      mkdirSync(folderPath, { recursive: true });
    } catch {
      // Ignore errors - just try to open anyway
    }
  }

  if (process.platform === "win32" || process.platform === "darwin") {
    spawnSync(launch.program, launch.args, spawnOptions);
    return true;
  } else {
    // Headless Linux server: no xdg-open, no DISPLAY → don't block on a
    // spawnSync that will just hang or error out. Tell the caller to fall
    // back to a path hint.
    const hasDisplay = !!process.env.DISPLAY || !!process.env.WAYLAND_DISPLAY;
    if (!hasDisplay) {
      return false;
    }
    try {
      const res = spawnSync(launch.program, launch.args, spawnOptions);
      return res.status === 0 || res.status === null;
    } catch {
      return false;
    }
  }
}
