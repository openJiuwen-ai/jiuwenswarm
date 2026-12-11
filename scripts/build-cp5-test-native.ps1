param(
    [Parameter(Mandatory=$true)][string]$ZigPath,
    [string]$OutputDirectory = "$PSScriptRoot/../.venv/native-tools"
)
$ErrorActionPreference = 'Stop'
$source = [IO.Path]::GetFullPath("$PSScriptRoot/../jiuwenbox/src/jiuwenbox/native/dll_guard")
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$output = (Resolve-Path -LiteralPath $OutputDirectory).Path
$env:ZIG_GLOBAL_CACHE_DIR = Join-Path $output 'cache'
$flags = @('cc', '-target', 'x86_64-windows-gnu', '-std=c17', '-O2', '-DUNICODE', '-D_UNICODE')
& $ZigPath @flags -shared "-I$source/minhook/include" "-I$source/minhook/src" `
    "$source/guard.c" "$source/minhook/src/hook.c" "$source/minhook/src/buffer.c" `
    "$source/minhook/src/trampoline.c" "$source/minhook/src/hde/hde64.c" `
    -lkernel32 -luser32 -lws2_32 -lwinhttp -ldnsapi -o "$output/jiuwen_runtime_guard.dll"
if ($LASTEXITCODE -ne 0) { throw 'CP5 DLL compilation failed' }
foreach ($client in @('cp5_client', 'dll_guard_client')) {
    & $ZigPath @flags -municode "$PSScriptRoot/../tests/integration/$client.c" `
        -lkernel32 -luser32 -lws2_32 -lwinhttp -ldnsapi -o "$output/$client.exe"
    if ($LASTEXITCODE -ne 0) { throw "Compilation failed: $client" }
}
@{protocol=5; behavior_events=1; architecture='x64';
    sha256=(Get-FileHash -LiteralPath "$output/jiuwen_runtime_guard.dll" -Algorithm SHA256).Hash.ToLowerInvariant()
} | ConvertTo-Json | Set-Content -LiteralPath "$output/jiuwen_runtime_guard.manifest.json" -Encoding utf8
Write-Output "Built CP5 DLL and clients: $output"
