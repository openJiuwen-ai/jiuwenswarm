$script:PtcEnabledEnvironmentVariable = "JIUWENSWARM_PTC_ENABLED"
$script:PtcTrueValues = @("1", "true", "yes", "on", "enabled")
$script:PtcFalseValues = @("0", "false", "no", "off", "disabled")

function Get-PtcBuildEnabled {
    [CmdletBinding()]
    param(
        [AllowNull()]
        [string]$Value
    )

    if (-not $PSBoundParameters.ContainsKey("Value")) {
        $Value = [Environment]::GetEnvironmentVariable($script:PtcEnabledEnvironmentVariable)
    }
    if ([string]::IsNullOrWhiteSpace($Value)) {
        return $false
    }

    $Normalized = $Value.Trim().ToLowerInvariant()
    if ($script:PtcTrueValues -contains $Normalized) {
        return $true
    }
    if ($script:PtcFalseValues -contains $Normalized) {
        return $false
    }
    return $false
}

function Invoke-PtcNativeBuild {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)]
        [string]$ProjectRoot,
        [Parameter(Mandatory)]
        [string]$PythonPath,
        [string]$UvPath = "uv"
    )

    $NativeRoot = Join-Path $ProjectRoot "packages\ptc-v8-native"
    $CargoManifest = Join-Path $NativeRoot "Cargo.toml"
    if (-not (Test-Path -LiteralPath $CargoManifest -PathType Leaf)) {
        throw "PTC native package manifest is missing: $CargoManifest"
    }

    $NativeDist = Join-Path $ProjectRoot "dist\ptc-v8-native"
    New-Item -ItemType Directory -Path $NativeDist -Force | Out-Null

    Write-Host "[ptc] Building jiuwenswarm-ptc-v8 (Rust + rusty_v8)..." -ForegroundColor Yellow
    & $UvPath run --no-project --python $PythonPath `
        --with "maturin>=1.7,<2.0" maturin build --release --locked `
        --manifest-path $CargoManifest --out $NativeDist | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "PTC native wheel build failed"
    }

    $Wheel = Get-ChildItem -LiteralPath $NativeDist -Filter "*.whl" -File |
        Where-Object { $_.Name -match "ptc" } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if (-not $Wheel) {
        throw "PTC native wheel was not produced in $NativeDist"
    }

    Write-Host "[ptc] Installing native wheel into the packaging environment: $($Wheel.Name)" -ForegroundColor Gray
    & $UvPath pip install --python $PythonPath --force-reinstall $Wheel.FullName | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "PTC native wheel installation failed"
    }

    & $PythonPath -c "import jiuwenswarm_ptc_v8" | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw "PTC native module import failed after installation"
    }

    return $Wheel.FullName
}

Export-ModuleMember -Function Get-PtcBuildEnabled, Invoke-PtcNativeBuild
