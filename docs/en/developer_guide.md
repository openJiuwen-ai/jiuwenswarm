# Developer Guide

This document is intended for developers of the JiuwenSwarm project, covering how to set up a development environment from source and run tests.

## Prerequisites

| Dependency | Version Requirement | Description |
|------------|---------------------|-------------|
| Operating System | Windows 10/11, macOS 10.15+, Linux | Mainstream OS supported |
| Python | ≥3.11 | Python 3.11 recommended |
| Git | Latest | For cloning the repository |
| Node.js | ≥18.x | For frontend interface |
| Bun | Latest | For building TUI frontend packages |

## 1. Clone the Repository

```bash
git clone <repository-url> jiuwenswarm
cd jiuwenswarm
```

## 2. Set Up Development Environment with `uv`

### Install `uv`

If you haven't installed `uv` yet, install it first:

```bash
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

### Create a Virtual Environment

Use `uv` to create a new virtual environment (supports Python 3.11, 3.12, 3.13, or 3.14):

```bash
uv venv --python=3.11
```

### Activate the Environment

```bash
# macOS / Linux
source .venv/bin/activate

# Windows
.venv\Scripts\activate
```

### Run uv Sync

Run the following command in the project root directory `jiuwenswarm/`:

```bash
uv sync
```

This command installs all dependencies based on `pyproject.toml` and `uv.lock`, including development dependencies (such as `pytest`, `pytest-cov`, `pytest-asyncio`, etc.).

## 3. Install Bun (For Building TUI Frontend Packages)

The TUI frontend packages require [Bun](https://bun.sh/) for compilation. Installation methods:

```bash
# macOS, Linux, and WSL
curl -fsSL https://bun.sh/install | bash

# Windows (via PowerShell)
powershell -c "irm bun.sh/install.ps1 | iex"

# Or install via npm
npm install -g bun
```

After installation, verify:

```bash
bun --version
```

## 4. Development

Once the environment is set up, you can start developing the source code and test cases.

### Project Structure Overview

```
jiuwenswarm/
├── jiuwenswarm/           # Project source code
├── tests/
│   ├── unit_tests/       # Unit tests
│   ├── system_tests/     # System tests
│   └── ...
├── docs/                 # Documentation
├── pyproject.toml        # Project configuration and dependency declarations
├── uv.lock               # Dependency lock file
└── pytest.ini            # pytest configuration
```

### Adding Dependencies

- **Runtime dependencies**: `uv add <package>`
- **Development dependencies** (testing, linting, etc.): `uv add --dev <package>`

For example:

```bash
uv add --dev pytest-cov pytest-asyncio
```

### Self-Verification Development Workflow

After modifying code, you need to build and verify according to the type of changes made:

#### One-Command Debug Mode (Recommended)

`debug` mode chains "rebuild + reinstall dependencies + start in background" into a
single command, which is handy for a full verification pass after a change:

```bash
uv run jiuwenswarm-start debug
```

It runs, in order:

1. `npm install` in `jiuwenswarm/channels/web/frontend`
2. `npm run build` in the same directory, regenerating `frontend/dist`
3. `uv sync` at the repository root
4. Starts all services in the background, redirecting terminal output to
   `logs/swarm-<timestamp>.log`

When only Python code changed, the frontend build (steps 1-2) is wasted time -
pass `--skip-build` to reuse the existing `frontend/dist`:

```bash
uv run jiuwenswarm-start debug --skip-build
```

If `frontend/dist` is missing or empty the flag errors out and tells you to run a
full build first, rather than starting a service whose UI would 404.

The terminal then echoes the ports the services actually bound, and they keep
running in the background. Follow the log with:

```bash
tail -f logs/swarm-<timestamp>.log
```

Stop the background service (this also terminates the AgentServer / Gateway / Web
subprocesses it spawned):

```bash
uv run jiuwenswarm-stop
```

Notes:

- `debug` must run from a source checkout (it builds the frontend and runs `uv sync`);
  for a package installation use `jiuwenswarm-start all` instead
- `debug` cannot be combined with `--name` - it only serves the default instance; use
  `jiuwenswarm-start --name <name>` for multi-instance debugging
- Starting a second debug service is refused while one is running; run
  `uv run jiuwenswarm-stop` first
- Log files are never rotated or removed automatically; delete `logs/swarm-*.log`
  manually when they pile up

Runtime exception logs retain file names, line numbers, function names, exception chains/groups,
and redacted messages and notes. Source lines and local variables are omitted. Redaction reads
the traceback in memory without source lookup through `linecache`, keeping slow filesystem
access off the business thread. Frames, exception count, and nesting depth have limits.
Individual exception text, the assembled diagnostic, and its redacted result each use a 64 KiB
UTF-8 byte budget; omitted content is marked explicitly. Unreadable notes are omitted.
Formatting or redaction failures produce fixed safe summaries and release raw arguments and
exception frames; source failures remain counted in `_source_masking_failures`.
Long tracebacks retain the innermost 64 locations within a bounded scan of 4096 frames.
Reaching the scan limit explicitly marks deeper locations as unavailable.

#### Backend Code Changes

After modifying backend Python code, run the following commands to reinitialize and start the service:

```bash
uv run jiuwenswarm-init
uv run jiuwenswarm-start
```

#### Frontend Code Changes

After modifying frontend code, rebuild the frontend assets:

```bash
npm run build
```

#### Select one file in a system dialog

Use `selectProjectFile` from `src/features/workspace/projectDirectoryPicker.ts`. For example, pass
`{ initialPath: 'D:\\data', extensions: ['.xlsx', '.csv'] }` to select a spreadsheet. An existing directory opens
directly. A file path opens its containing directory. The desktop app opens a local dialog. The browser uses
`path.select_file` to open the dialog on the machine running the gateway.
Browser filtering requires a Gateway version that supports `extensions`. Older versions may open the parent
directory and ignore the filter. The frontend still checks the selected file's extension.

Filters apply to one request only. Omit `extensions` or pass `null` or `[]` to keep the existing behavior. For
third-party agents, Windows still shows executables first and offers an all-files option. Other platforms allow
any extension. If the desktop host cannot apply the requested filter, the result is `unsupported`. The caller
can suggest upgrading the host or entering the path manually.

#### TUI Changes

After modifying TUI (Terminal User Interface) related code, run the development mode for debugging:

```bash
npm run dev
```

## 5. Running Tests

> **Important**: Always use `uv run pytest` instead of running `pytest` directly to ensure that dependencies from the `uv`-managed virtual environment are used.

### Run All Unit Tests

```bash
uv run pytest tests/unit_tests/
```

### Run All System Tests

```bash
uv run pytest tests/system_tests/
```

### Run a Specific Test File

```bash
uv run pytest tests/unit_tests/agentserver/test_team_config_loader.py
```

### Troubleshooting

**Issue: `ModuleNotFoundError: No module named 'xxx'`**

Cause: The system `pytest` was run directly without using the `uv` environment. Solution:

```bash
# Wrong - uses system Python
pytest tests/

# Correct - runs through uv
uv run pytest tests/
```

**Issue: `error: unrecognized arguments: --cov=...`**

Cause: `pytest.ini` is configured with the `--cov` parameter, but `pytest-cov` is not installed in the current environment. Solution:

```bash
uv add --dev pytest-cov pytest-asyncio
```

**Issue: Tests fail unexpectedly due to state leakage between tests**

If a test passes when run individually but fails during a full test run, it is usually because a test file modifies `sys.modules` or global state at the module level, affecting the collection or execution of subsequent tests. You can use binary search to locate the issue:

```bash
# Runs successfully on its own
uv run pytest tests/unit_tests/xxx/test_foo.py

```

**Issue: How to install Node.js**

Frontend development requires Node.js. It is recommended to install via [nvm](https://github.com/nvm-sh/nvm) (Node Version Manager):

```bash
# Install nvm (macOS / Linux)
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash

# Reload shell configuration
source ~/.bashrc

# Install and use Node.js 18
nvm install 18
nvm use 18
```

Windows users can use [nvm-windows](https://github.com/coreybutler/nvm-windows) or download the installer directly from the [Node.js website](https://nodejs.org/).

After installation, verify the version:

```bash
node --version
# Expected output: v18.x.x or higher
```

## 6. Building Packages

The project supports two distribution formats: **Python wheel packages** (`.whl`) and **desktop executables** (`.exe` / `.dmg`).

### 6.1 Building Wheel Packages

The project contains two independent wheel packages:

| Package | Description | Config File |
|---------|-------------|-------------|
| `workswarm` | Backend service main package (includes Web frontend build artifacts) | `pyproject.toml` |

#### 6.1.1 Build All (Recommended)

Run from the project root directory:

```bash
# macOS / Linux
bash scripts/build.sh
```

The script will execute the following steps in order:
1. Build the Web frontend (runs `npm run build` in `jiuwenswarm/channels/web/frontend`)
2. Build the main package `workswarm.whl`

Artifacts are output to the following directory:
- `./dist/workswarm-<version>-py3-none-any.whl` (main package)

Ordinary main wheel builds skip Rust/V8. To include PTC, provide the verified
`JIUWENSWARM_PTC_V8_MANIFEST` and set `JIUWENSWARM_PTC_ENABLED=true`.
The shell build also requires Rust and Cargo. Wheels with a bundled manifest
enable PTC by default. Set `JIUWENSWARM_PTC_ENABLED=0` to disable it at launch.
See the [PTC distribution guide](ptc-wheel-distribution.md).

**Bundle four PTC targets on an Apple Silicon Mac**

Use the source matching the main wheel. Install Python 3.11, Xcode command line tools,
stable Rust via rustup, maturin 1.17.0 and Zig 0.14.1 on PATH. Supply the libs directory
containing python3.lib from Windows x64 CPython 3.11. The first build needs network
access for V8, MSVC and the Windows SDK. Ensure you can use these tools under their
licenses. Docker is not required.

```bash
rustup target add aarch64-unknown-linux-gnu x86_64-unknown-linux-gnu x86_64-pc-windows-msvc
python3.11 scripts/build_ptc_bundle.py dist/workswarm-*-py3-none-any.whl --python-lib /path/to/windows/libs
```

The script reuses the main wheel and builds V8 for macOS ARM64, Windows x64 and
Linux ARM64/x64 (glibc 2.28+). It replaces `dist/whl-bundle.zip` on success.
Use `--output` to choose another path. Follow the included README to install one
matching extension. Verify runtime behavior on each target system.

**Bundle three PTC targets on Windows x64**

Use matching sources in an x64 Visual Studio Developer PowerShell with MSVC C++ Build Tools,
Windows SDK, 64-bit CPython 3.11, stable Rust (x86_64-pc-windows-msvc), maturin 1.17.0
and Zig 0.14.1 on PATH. The first build downloads dependencies.

```powershell
rustup target add aarch64-unknown-linux-gnu x86_64-unknown-linux-gnu
python scripts/build_ptc_bundle.py dist/workswarm-0.2.12-py3-none-any.whl
```

Replace the example main wheel path with your own. The default `dist/whl-bundle.zip`
contains the main wheel and V8 wheels for Windows x64 and Linux x64/ARM64 (glibc 2.28+).
Optionally append `--macos-wheel PATH` to include a macOS ARM64 wheel built from the same
native sources. The script checks version, filename and platform tag. Verify source
consistency separately. Omit `--python-lib` on Windows. Test on each target system.

#### 6.1.2 Build the jiuwenbox Package Alone

`jiuwenbox` is a standalone sandbox system package (config file: `jiuwenbox/pyproject.toml`). You can skip the main package and TUI sidecar via `scripts/build_python_packages.py` to build only the jiuwenbox wheel:

```bash
python scripts/build_python_packages.py --skip-root --skip-sidecar --clean
```

This command will:

1. Clean `dist/`, `build/`, and `jiuwenbox.egg-info` under `jiuwenbox/` (triggered by `--clean`)
2. Run `uv build --wheel` in the `jiuwenbox/` directory, outputting artifacts to `jiuwenbox/dist/`

Artifact: `./jiuwenbox/dist/jiuwenbox-<version>-py3-none-any.whl`

> Note: `build_python_packages.py` builds the main package, TUI sidecar, and jiuwenbox by default. Use `--skip-root --skip-sidecar` only when you need to produce the jiuwenbox package alone. If all three are skipped (passing `--skip-root --skip-sidecar --skip-jiuwenbox` together), the script exits with an error.

> Note: `jiuwenbox` requires Python `>=3.11`. If the build machine's system Python is below this version, explicitly invoke the script with a 3.11 interpreter (e.g. `python3.11 scripts/build_python_packages.py --skip-root --skip-sidecar --clean`); otherwise the build fails due to dependency resolution errors.

### 6.2 Desktop EXE / DMG Packaging

The desktop version uses [PyInstaller](https://pyinstaller.org/) to package the Python application into a standalone executable.

#### 6.2.1 Prerequisites

- `uv` and `Node.js` installed
- Install development dependencies via `uv sync --extra dev` (includes PyInstaller)

#### 6.2.2 Windows Packaging (EXE)

For signed Windows Electron builds, `scripts/build-electron-exe.ps1` verifies existing vendor signatures in the transcription wheel, signs and timestamps unsigned native libraries, then updates the wheel RECORD, size and SHA-256. When PTC is enabled, a failed JavaScript probe in the assembled backend stops packaging.

**Using batch script (recommended):**

```cmd
scripts\build-exe.bat
```

**Using PowerShell script:**

```powershell
.\scripts\build-exe.ps1
```

Output: `dist\jiuwenswarm\jiuwenswarm.exe`

#### 6.2.3 macOS Packaging (DMG)

```bash
bash scripts/build-macos.sh
```

Both macOS entry points sign native libraries in the bundled transcription wheel with the Developer ID and update its checksums. With `NOTARIZE=1`, each artifact (app and DMG) must receive `Accepted` from Apple before its ticket is stapled.

The script will execute the following steps in order:
1. Install Python dependencies (`uv sync --extra dev`)
2. Build the Web frontend (`npm run build`)
3. Package with PyInstaller to generate `JiuwenSwarm.app`
4. Create a DMG installer image using `hdiutil`

Output: `dist/JiuwenSwarm-<version>.dmg`
