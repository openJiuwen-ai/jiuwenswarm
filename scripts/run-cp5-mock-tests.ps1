param(
    [Parameter(Mandatory=$true)][string]$LocalCorePath,
    [string]$Python = "$PSScriptRoot/../.venv/Scripts/python.exe",
    [string]$NativeDirectory = "$PSScriptRoot/../.venv/native-tools"
)
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath "$PSScriptRoot/..").Path
$core = (Resolve-Path -LiteralPath $LocalCorePath).Path
$pythonExe = (Resolve-Path -LiteralPath $Python).Path
function Resolve-NativeClient([string[]]$Candidates) {
    foreach ($candidate in $Candidates) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw "Build the native test clients first: $($Candidates -join ', ')"
}
$saved = @{}
foreach ($key in @('PYTHONPATH', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD', 'CP5_TEST_DLL', 'CP5_TEST_CLIENT', 'DLL_GUARD_TEST_CLIENT')) {
    $saved[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
}
try {
    $env:PYTHONPATH = "$core;$project;$project/jiuwenbox/src"
    $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
    $env:CP5_TEST_DLL = (Resolve-Path -LiteralPath "$NativeDirectory/jiuwen_runtime_guard.dll").Path
    $env:CP5_TEST_CLIENT = Resolve-NativeClient @("$NativeDirectory/cp5_client.exe", "$NativeDirectory/dll_guard/build/cp5_client.exe")
    $env:DLL_GUARD_TEST_CLIENT = Resolve-NativeClient @("$NativeDirectory/dll_guard_client.exe", "$NativeDirectory/dll_guard/build/client.exe")
    & $pythonExe "$PSScriptRoot/verify_cp5_core.py" --expected-root $core
    if ($LASTEXITCODE -ne 0) { throw 'Core pairing check failed' }
    Push-Location $core
    try {
        & $pythonExe -m pytest -p pytest_asyncio.plugin -o addopts= -o log_cli=false -q -ra `
            tests/unit_tests/harness/security tests/unit_tests/core/sys_operation/local/test_fs_operation.py `
            tests/integration_tests/harness/security/test_outbound_body_preview_http.py
        if ($LASTEXITCODE -ne 0) { throw 'Agent Core CP4/CP5 regression failed' }
    } finally { Pop-Location }
    Push-Location $project
    try {
        $runtimeTests = @(Get-ChildItem -LiteralPath 'tests/unit_tests/agentserver' -Filter 'test_runtime_guard*.py' |
            Sort-Object Name | ForEach-Object { $_.FullName })
        $nativeTests = @(Get-ChildItem -LiteralPath 'tests/integration' -Filter 'test_dll_guard_*.py' |
            Where-Object { $_.Name -ne 'test_dll_guard_desktop.py' } |
            Sort-Object Name | ForEach-Object { $_.FullName })
        & $pythonExe -m pytest -p pytest_asyncio.plugin -o addopts= -o log_cli=false -q -ra `
            -o faulthandler_timeout=60 --durations=15 `
            tests/unit_tests/agentserver/test_behavior_security.py `
            tests/unit_tests/agentserver/test_behavior_cp4_cp5.py `
            tests/unit_tests/agentserver/test_behavior_cp5_merge_regressions.py `
            @runtimeTests `
            tests/unit_tests/common/test_security_config_service.py `
            tests/unit_tests/agentserver/test_security_config_rpc.py `
            tests/integration/test_behavior_pipe.py
        if ($LASTEXITCODE -ne 0) { throw 'JiuwenSwarm CP4/CP5 mock and unit regression failed' }
        # Native integration runs in a fresh host after the mocked unit suite.
        & $pythonExe -m pytest -p pytest_asyncio.plugin -o addopts= -o log_cli=false -q -ra `
            -o faulthandler_timeout=60 --durations=15 --tb=native `
            tests/integration/test_behavior_cp5_native.py @nativeTests
        if ($LASTEXITCODE -ne 0) { throw 'JiuwenSwarm CP4/CP5 native regression failed' }
    } finally { Pop-Location }
} finally {
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key], 'Process') }
}
