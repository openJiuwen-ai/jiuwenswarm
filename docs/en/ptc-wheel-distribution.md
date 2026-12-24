# PTC wheel distribution and offline deployment

The WorkSwarm main wheel retains its `py3-none-any` tag. PTC-enabled releases embed a manifest of compatible V8 native wheels archived by version in OBS or the artifact service. Users install and start WorkSwarm as usual and select PTC when the configuration and permissions allow it. The service prepares the component for its interpreter in the background. The first PTC request waits for readiness while ordinary modes remain available.

## Release pipeline

Omit the target to build on the current runner and run an isolated installation and smoke test. Verify the actual Linux wheel tags and system library compatibility in the applicable manylinux environment.

```bash
python scripts/ptc_v8_release.py build --out-dir dist/ptc-v8-native
```

An Apple Silicon Mac can also build all four targets with Python 3.11, packaging, uv, Rust and Xcode Command Line Tools. Maturin uses Zig for Linux cross builds with a default of `manylinux_2_28`. Override it with `--compatibility`. For Windows, Maturin uses xwin and Rust LLD. Replace the path below with the directory containing `python3.lib` from Windows x64 CPython 3.11.

```bash
rustup target add aarch64-unknown-linux-gnu x86_64-unknown-linux-gnu x86_64-pc-windows-msvc
python scripts/ptc_v8_release.py build --target macos-arm64
python scripts/ptc_v8_release.py build --target linux-arm64
python scripts/ptc_v8_release.py build --target linux-x64
PYO3_CROSS_LIB_DIR=/path/to/windows/python311/libs python scripts/ptc_v8_release.py build --target windows-x64
```

The default output directory is `dist/ptc-v8-native`. Native builds exercise an async tool in an isolated environment. Cross builds check metadata and target tags only. Transfer the same trusted wheel to its target runner, check its SHA-256 and run `python scripts/ptc_v8_release.py smoke --wheel <wheel-path>`. The command exits with status 0 when the tool returns 42.

Collect approved artifacts for the release platform matrix (Windows x64, macOS ARM64, Linux x64/ARM64 as applicable). Keep artifacts immutable within a version. Upload them to the approved versioned HTTPS download directory and set the pipeline variable `PTC_V8_DOWNLOAD_URL` to that directory. Generate the manifest and validate every artifact from the user-facing endpoint.

```bash
python scripts/ptc_v8_release.py manifest --wheel-dir dist/ptc-v8-native --base-url "$PTC_V8_DOWNLOAD_URL" --output dist/ptc-v8-manifest.json
python scripts/ptc_v8_release.py verify-remote --manifest dist/ptc-v8-manifest.json
```

Repeat `--base-url` to add mirrors. Complete remote verification before releasing a PTC-enabled wheel. Use fixed HTTPS addresses accessible from user networks. Artifact publishing credentials stay in the release infrastructure.

Pass the verified manifest when building the main wheel. On POSIX:

```bash
export JIUWENSWARM_PTC_V8_MANIFEST="$PWD/dist/ptc-v8-manifest.json"
export JIUWENSWARM_PTC_ENABLED=true
bash scripts/build.sh
```

On Windows PowerShell:

```powershell
$env:JIUWENSWARM_PTC_V8_MANIFEST = (Resolve-Path dist/ptc-v8-manifest.json).Path
$env:JIUWENSWARM_PTC_ENABLED = 'true'
.\scripts\build.ps1
```

The manifest is embedded at `jiuwenswarm/resources/ptc-v8-manifest.json`. Wheels with a manifest enable PTC by default. Environment settings override `ptc.enabled`, which overrides the manifest default. Ordinary wheel builds need no manifest or Rust toolchain. Frozen desktop builds enable PTC by default and can opt out with `JIUWENSWARM_PTC_ENABLED=0`.

## Offline delivery

Include the release's `ptc-v8-manifest.json` and `ptc-wheels/` directory in the existing archive or image. In the deployment pipeline, run preseed using the target interpreter and the actual WorkSwarm data root (the runtime configuration supplies the root when omitted).

```bash
python scripts/ptc_v8_release.py preseed --manifest ptc-v8-manifest.json --wheel-dir ptc-wheels --data-root "$JIUWENSWARM_DATA_DIR"
```

Preseeded wheels reside under the local `cache/ptc-v8/wheels/` directory. Worker startup and PTC admission use the same verification and installation flow. Installed components are isolated by version and hash for rollback, and older generations are retained for running workers. Persistent download failures and unsupported platforms report PTC as unavailable when requested. Other modes remain available.
