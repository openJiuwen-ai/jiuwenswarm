param(
    [string]$OutputDirectory = "$PSScriptRoot/..",
    [switch]$BuildTestClient,
    [switch]$Diagnostics
)
$ErrorActionPreference = 'Stop'
# Use the same MSVC + Windows SDK environment as softdelete/build_softdelete.bat.
$compiler = Get-Command cl.exe -CommandType Application -ErrorAction SilentlyContinue
if (-not $compiler) {
    throw 'MSVC cl.exe is not on PATH. Install Visual Studio C++ Build Tools and Windows SDK, then open x64 Native Tools Command Prompt or run vcvars64.bat first.'
}
$linker = Join-Path (Split-Path -Parent $compiler.Source) 'link.exe'
if (-not (Test-Path -LiteralPath $linker -PathType Leaf)) {
    throw 'MSVC link.exe is missing beside cl.exe. Repair Visual Studio C++ Build Tools.'
}
if ($env:VSCMD_ARG_TGT_ARCH -and $env:VSCMD_ARG_TGT_ARCH -ne 'x64') {
    throw 'DLL Guard requires the x64 MSVC target environment. Run vcvars64.bat first.'
}
$buildDirectory = Join-Path $PSScriptRoot 'build'
$objectDirectory = Join-Path $buildDirectory 'msvc'
New-Item -ItemType Directory -Force -Path $OutputDirectory, $objectDirectory | Out-Null
$OutputDirectory = (Resolve-Path -LiteralPath $OutputDirectory).Path
$mh = Join-Path $PSScriptRoot 'minhook'
$diagnosticFlags = @()
if ($Diagnostics) { $diagnosticFlags += '/DGUARD_DIAGNOSTICS' }
# Static CRT keeps the injected DLL independent of an installed VC runtime.
$compileFlags = @('/nologo', '/utf-8', '/std:c17', '/O2', '/W3', '/MT', '/DUNICODE', '/D_UNICODE')
& $compiler.Source @compileFlags @diagnosticFlags "/I$mh/include" "/I$mh/src" "/Fo$objectDirectory/" /c `
    "$PSScriptRoot/guard.c" "$mh/src/hook.c" "$mh/src/buffer.c" "$mh/src/trampoline.c" "$mh/src/hde/hde64.c"
if ($LASTEXITCODE -ne 0) { throw 'DLL Guard compilation failed' }
& $linker /nologo /DLL /MACHINE:X64 /INCREMENTAL:NO /Brepro `
    "/OUT:$OutputDirectory/jiuwen_runtime_guard.dll" "/IMPLIB:$objectDirectory/jiuwen_runtime_guard.lib" `
    "$objectDirectory/guard.obj" "$objectDirectory/hook.obj" "$objectDirectory/buffer.obj" `
    "$objectDirectory/trampoline.obj" "$objectDirectory/hde64.obj" kernel32.lib user32.lib ws2_32.lib winhttp.lib dnsapi.lib
if ($LASTEXITCODE -ne 0) { throw 'DLL Guard build failed' }
$manifest = @{
    protocol = 5
    behavior_events = 1
    architecture = 'x64'
    sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath "$OutputDirectory/jiuwen_runtime_guard.dll").Hash.ToLowerInvariant()
}
$manifest | ConvertTo-Json | Set-Content -LiteralPath "$OutputDirectory/jiuwen_runtime_guard.manifest.json" -Encoding utf8
if ($BuildTestClient) {
    & $compiler.Source @compileFlags "/Fo$objectDirectory/client.obj" "/Fe$buildDirectory/client.exe" `
        "$PSScriptRoot/../../../../../tests/integration/dll_guard_client.c" `
        /link /MACHINE:X64 /INCREMENTAL:NO kernel32.lib ws2_32.lib winhttp.lib dnsapi.lib
    if ($LASTEXITCODE -ne 0) { throw 'DLL Guard integration client build failed' }
    & $compiler.Source @compileFlags "/Fo$objectDirectory/cp5_client.obj" "/Fe$buildDirectory/cp5_client.exe" `
        "$PSScriptRoot/../../../../../tests/integration/cp5_client.c" `
        /link /MACHINE:X64 /INCREMENTAL:NO kernel32.lib user32.lib ws2_32.lib winhttp.lib
    if ($LASTEXITCODE -ne 0) { throw 'CP5 integration client build failed' }
}
