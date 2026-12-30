import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  getExplorerLaunch,
  openFolderInExplorer,
  parseEditorCommand,
  resolveFallbackLaunch,
  resolveWin32Launch,
  resolveWindowsExecutable,
  spawnEditorSync,
} from "../dist/core/utils/editor.js";

// ---------------------------------------------------------------------------
// 1. resolveWin32Launch — `start` translation (no shell involved)
// ---------------------------------------------------------------------------

// 默认编辑器：start /wait notepad <file>
assert.deepEqual(parseEditorCommand("start /wait notepad"), { cmd: "start", args: ["/wait", "notepad"] });
assert.deepEqual(resolveWin32Launch("start", ["/wait", "notepad", "C:\\a & b.txt"]), {
  program: "notepad",
  args: ["C:\\a & b.txt"],
});

// start /wait code <file>
assert.deepEqual(parseEditorCommand("start /wait code"), { cmd: "start", args: ["/wait", "code"] });
assert.deepEqual(resolveWin32Launch("start", ["/wait", "code", "C:\\x ^ (1).txt"]), {
  program: "code",
  args: ["C:\\x ^ (1).txt"],
});

// 裸 start（无程序名）→ 直接用 notepad 打开文件
assert.deepEqual(resolveWin32Launch("start", ["C:\\x.txt"]), {
  program: "notepad.exe",
  args: ["C:\\x.txt"],
});
assert.deepEqual(resolveWin32Launch("start", ["/wait", "C:\\x.txt"]), {
  program: "notepad.exe",
  args: ["C:\\x.txt"],
});

// 非 start：code / vim 原样透传
assert.deepEqual(parseEditorCommand("code"), { cmd: "code", args: ["-w"] });
assert.deepEqual(resolveWin32Launch("code", ["-w", "C:\\x.txt"]), {
  program: "code",
  args: ["-w", "C:\\x.txt"],
});
assert.deepEqual(parseEditorCommand("vim"), { cmd: "vim", args: [] });
assert.deepEqual(resolveWin32Launch("vim", ["C:\\x.txt"]), {
  program: "vim",
  args: ["C:\\x.txt"],
});

// 大小写不敏感 /WAIT 及常见无参开关
assert.deepEqual(resolveWin32Launch("START", ["/WAIT", "/B", "/MIN", "", "code", "C:\\x.txt"]), {
  program: "code",
  args: ["C:\\x.txt"],
});
assert.deepEqual(resolveWin32Launch("start", ["/B", "/Wait", "notepad", "C:\\x.txt"]), {
  program: "notepad",
  args: ["C:\\x.txt"],
});
assert.deepEqual(resolveWin32Launch("start", ["/separate", "/LOW", "/wait", "code", "C:\\x.txt"]), {
  program: "code",
  args: ["C:\\x.txt"],
});

// /d <path> 消费一个参数
assert.deepEqual(resolveWin32Launch("start", ["/wait", "/d", "C:\\work dir", "code", "C:\\x.txt"]), {
  program: "code",
  args: ["C:\\x.txt"],
});

// 未知 /xxx 开关保持原逻辑（当作程序名），且不会被 shell 解释
assert.deepEqual(resolveWin32Launch("start", ["/affinity", "1", "code", "C:\\x.txt"]), {
  program: "/affinity",
  args: ["1", "code", "C:\\x.txt"],
});
const unknownSwitch = resolveWin32Launch("start", ["/x & calc > pwned.txt", "C:\\x.txt"]);
assert.equal(unknownSwitch.program, "/x & calc > pwned.txt");

// 失败回退目标
assert.deepEqual(resolveFallbackLaunch("win32", "C:\\a & b.txt"), {
  program: "notepad.exe",
  args: ["C:\\a & b.txt"],
});
assert.deepEqual(resolveFallbackLaunch("linux", "/tmp/a & b.txt"), {
  program: "vi",
  args: ["/tmp/a & b.txt"],
});

// explorer 启动参数（win32 走 explorer.exe，路径作为字面 argv）
assert.deepEqual(getExplorerLaunch("C:\\a & b (1)", "win32"), {
  program: "explorer.exe",
  args: ["C:\\a & b (1)"],
});
assert.deepEqual(getExplorerLaunch("/tmp/a b", "darwin"), {
  program: "open",
  args: ["-R", "/tmp/a b"],
});
assert.deepEqual(getExplorerLaunch("/tmp/a b", "linux"), {
  program: "xdg-open",
  args: ["/tmp/a b"],
});

// ---------------------------------------------------------------------------
// 2. resolveWindowsExecutable — PATH/PATHEXT shim resolution
// ---------------------------------------------------------------------------

const tempRoot = mkdtempSync(join(tmpdir(), "jiuwenswarm-editor-test-"));

try {
  const shimDir = join(tempRoot, "bin");
  mkdirSync(shimDir, { recursive: true });
  writeFileSync(join(shimDir, "code.cmd"), "@echo off\r\n");
  writeFileSync(join(shimDir, "mytool.exe"), "");
  writeFileSync(join(shimDir, "runner.bat"), "@echo off\r\n");

  const savedPath = process.env.PATH;
  const savedPathExt = process.env.PATHEXT;
  process.env.PATH = shimDir;
  process.env.PATHEXT = ".COM;.EXE;.BAT;.CMD";
  try {
    assert.equal(resolveWindowsExecutable("code"), join(shimDir, "code.cmd"));
    assert.equal(resolveWindowsExecutable("mytool"), join(shimDir, "mytool.exe"));
    assert.equal(resolveWindowsExecutable("runner"), join(shimDir, "runner.bat"));
    // 带路径/带扩展名的 program
    assert.equal(resolveWindowsExecutable(join(shimDir, "code.cmd")), join(shimDir, "code.cmd"));
    // 找不到时返回原 program（由调用方走失败回退）
    assert.equal(resolveWindowsExecutable("missing-editor-xyz"), "missing-editor-xyz");

    // PATHEXT 大小写不敏感
    process.env.PATHEXT = ".cmd;.exe";
    assert.equal(resolveWindowsExecutable("code"), join(shimDir, "code.cmd"));

    // 无 PATHEXT 时回退 .COM;.EXE;.BAT;.CMD
    delete process.env.PATHEXT;
    assert.equal(resolveWindowsExecutable("code"), join(shimDir, "code.cmd"));

    // 无 PATH 时返回原 program
    delete process.env.PATH;
    assert.equal(resolveWindowsExecutable("code"), "code");
  } finally {
    process.env.PATH = savedPath;
    if (savedPathExt === undefined) {
      delete process.env.PATHEXT;
    } else {
      process.env.PATHEXT = savedPathExt;
    }
  }

  // 失败回退：不存在的程序 spawn 返回失败（调用方据此走 spawnFallbackSync）
  const missingResult = spawnEditorSync("definitely-not-a-real-editor-xyz", [], join(tempRoot, "x.txt"));
  assert.ok(
    missingResult.error != null || missingResult.status !== 0,
    "missing editor must report spawn failure so the fallback editor is used",
  );

  // 无法启动 shim 的参数边界：含 `"` / 换行时拒绝执行，不产生副作用
  if (process.platform === "win32") {
    const captureFile = join(tempRoot, "capture.json");
    const captureScript = join(tempRoot, "capture.mjs");
    const shimPath = join(tempRoot, "echo-args.cmd");
    writeFileSync(
      captureScript,
      [
        'import { writeFileSync } from "node:fs";',
        "writeFileSync(process.env.CAPTURE_OUT, JSON.stringify(process.argv.slice(2)));",
        "",
      ].join("\r\n"),
    );
    writeFileSync(
      shimPath,
      ["@echo off", `node "${captureScript}" %*`, ""].join("\r\n"),
    );

    const runShim = (args, filePath) => {
      if (existsSync(captureFile)) rmSync(captureFile);
      const result = spawnEditorSync(shimPath, args, filePath);
      assert.equal(result.status, 0, `shim should exit 0 (stderr: ${result.stderr?.toString() ?? ""})`);
      return JSON.parse(readFileSync(captureFile, "utf8"));
    };

    const savedEnv = {
      CAPTURE_OUT: process.env.CAPTURE_OUT,
      FOO: process.env.FOO,
      BAR: process.env.BAR,
    };
    process.env.CAPTURE_OUT = captureFile;
    process.env.FOO = "EXPANDED";
    process.env.BAR = "EXPANDED";
    try {
      // 元字符 + 空格 + %VAR% + !VAR! 原样作为单个 argv 传递
      const metachars = "a & b | c > d < e ^ f (g) %FOO% !BAR! 100% done.txt";
      assert.deepEqual(runShim(["-w"], metachars), ["-w", metachars]);
      assert.deepEqual(runShim(["--wait"], "C:\\Program Files (x86)\\My App\\a b.txt"), [
        "--wait",
        "C:\\Program Files (x86)\\My App\\a b.txt",
      ]);

      // 注入 payload 不产生副作用
      const pwnedPath = join(tempRoot, "pwned-abs.txt");
      const absPayload = `a & echo pwned > ${pwnedPath}`;
      assert.deepEqual(runShim([], absPayload), [absPayload]);
      assert.equal(existsSync(pwnedPath), false, "injection payload must not create pwned file");
      assert.deepEqual(runShim([], "a & echo pwned > pwned.txt"), ["a & echo pwned > pwned.txt"]);
      assert.equal(existsSync(join(process.cwd(), "pwned.txt")), false);
      assert.equal(existsSync(join(tempRoot, "pwned.txt")), false);

      // 含 `"` 的参数无法安全穿过 cmd，必须拒绝执行（shim 不被调用）
      if (existsSync(captureFile)) rmSync(captureFile);
      const rejected = spawnEditorSync(shimPath, [], 'a" & echo pwned > pwned.txt');
      assert.ok(rejected.error != null || rejected.status !== 0);
      assert.equal(existsSync(captureFile), false, "shim must not run with unsafe arguments");

      // PATH 上的裸名（echo-args）解析到 .cmd shim
      const savedPathForShim = process.env.PATH;
      process.env.PATH = `${tempRoot};${savedPathForShim ?? ""}`;
      try {
        if (existsSync(captureFile)) rmSync(captureFile);
        const result = spawnEditorSync("echo-args", ["-w"], "C:\\a & b.txt");
        assert.equal(result.status, 0);
        assert.deepEqual(JSON.parse(readFileSync(captureFile, "utf8")), ["-w", "C:\\a & b.txt"]);
      } finally {
        process.env.PATH = savedPathForShim;
      }
    } finally {
      for (const [key, value] of Object.entries(savedEnv)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
    }
  }

  // openFolderInExplorer：headless Linux 返回 false 并确保目录存在
  const platformDescriptor = Object.getOwnPropertyDescriptor(process, "platform");
  const savedDisplay = process.env.DISPLAY;
  const savedWaylandDisplay = process.env.WAYLAND_DISPLAY;
  try {
    Object.defineProperty(process, "platform", { value: "linux", configurable: true });
    delete process.env.DISPLAY;
    delete process.env.WAYLAND_DISPLAY;
    const newFolder = join(tempRoot, "created", "folder");
    assert.equal(openFolderInExplorer(newFolder), false);
    assert.equal(existsSync(newFolder), true);
  } finally {
    if (platformDescriptor) Object.defineProperty(process, "platform", platformDescriptor);
    if (savedDisplay === undefined) delete process.env.DISPLAY;
    else process.env.DISPLAY = savedDisplay;
    if (savedWaylandDisplay === undefined) delete process.env.WAYLAND_DISPLAY;
    else process.env.WAYLAND_DISPLAY = savedWaylandDisplay;
  }
} finally {
  rmSync(tempRoot, { recursive: true, force: true });
}

console.log("editor-launch tests passed");
