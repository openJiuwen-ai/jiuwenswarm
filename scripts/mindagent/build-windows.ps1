# Build the desktop product's Windows x64 test installer from a release manifest.
param(
    [Parameter(Mandatory = $true)][string]$ExtensionsDirectory,
    [Parameter(Mandatory = $true)][string]$DeliveryDirectory,
    [string]$ReleaseManifest = ""
)

$ErrorActionPreference = "Stop"
if ($env:OS -ne "Windows_NT") { throw "Run this build on Windows with the x64 toolchain." }

$ProjectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$ExtensionsDirectory = (Resolve-Path -LiteralPath $ExtensionsDirectory).Path
# desktop-release.json is the branded product; desktop-release-plain.json is the plain WorkSwarm desktop.
if (-not $ReleaseManifest) { $ReleaseManifest = Join-Path $PSScriptRoot 'desktop-release.json' }
$ReleaseManifest = (Resolve-Path -LiteralPath $ReleaseManifest).Path
$DeliveryDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DeliveryDirectory)
if (Test-Path -LiteralPath $DeliveryDirectory) { throw "The delivery directory already exists: $DeliveryDirectory" }
$DeliveryParent = Split-Path -Parent $DeliveryDirectory
if (-not (Test-Path -LiteralPath $DeliveryParent -PathType Container)) {
    throw "The parent of the delivery directory must exist: $DeliveryParent"
}

$BuildId = [Guid]::NewGuid().ToString('N')
$Scratch = Join-Path ([IO.Path]::GetTempPath()) "mindagent-build-$BuildId"
$VerificationDirectory = Join-Path $Scratch 'verification-data'
$Brand = Join-Path $Scratch 'brand'
$MetadataFile = Join-Path $Scratch 'product.json'
$DeliveryStage = Join-Path $DeliveryParent ".mindagent-delivery-$BuildId"
$BuildEnvironment = @{
    PROCESSOR_ARCHITECTURE = 'AMD64'
    JIUWENSWARM_DATA_DIR = $VerificationDirectory
}
$PreviousEnvironment = @{}
foreach ($Variable in $BuildEnvironment.Keys) {
    $PreviousEnvironment[$Variable] = [Environment]::GetEnvironmentVariable($Variable, 'Process')
}

Push-Location $ProjectRoot
try {
    [IO.Directory]::CreateDirectory($VerificationDirectory) | Out-Null
    foreach ($Variable in $BuildEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($Variable, $BuildEnvironment[$Variable], 'Process')
    }
    uv sync --locked --extra dev --extra cua --python-platform x86_64-pc-windows-msvc
    if ($LASTEXITCODE -ne 0) { throw "Could not synchronize the Windows build dependencies." }

    $ProductJson = uv run --no-sync python -m scripts.mindagent.prepare_release $ExtensionsDirectory $Brand --release $ReleaseManifest
    if ($LASTEXITCODE -ne 0) { throw "Could not prepare the desktop product release." }
    $Product = $ProductJson | ConvertFrom-Json
    $ProductJson | Set-Content -LiteralPath $MetadataFile -Encoding UTF8

    & (Join-Path $ProjectRoot 'scripts\build-electron-exe.ps1') -Test -NoSign -ProductMetadataFile $MetadataFile
    if ($LASTEXITCODE -ne 0) { throw "Windows Electron packaging failed." }
    $Installer = Join-Path $ProjectRoot "dist\$($Product.name)-test-$($Product.version).exe"
    if (-not (Test-Path -LiteralPath $Installer -PathType Leaf)) {
        throw "The Windows build did not create the expected installer: $Installer"
    }

    [IO.Directory]::CreateDirectory($DeliveryStage) | Out-Null
    $InstallerName = "$($Product.name)-$($Product.version)-windows-x64.exe"
    Copy-Item -LiteralPath $Installer -Destination (Join-Path $DeliveryStage $InstallerName)
    if ($Product.archives.Count -gt 0) {
        Copy-Item -LiteralPath $Product.archives -Destination $DeliveryStage
    }
    $Checksums = foreach ($File in Get-ChildItem -LiteralPath $DeliveryStage -File | Sort-Object Name) {
        $Digest = (Get-FileHash -LiteralPath $File.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        "$Digest  ./$($File.Name)"
    }
    [IO.File]::WriteAllText((Join-Path $DeliveryStage 'SHA256SUMS'), ($Checksums -join "`n") + "`n")
    [IO.Directory]::Move($DeliveryStage, $DeliveryDirectory)
    Write-Host "Windows test delivery: $DeliveryDirectory"
} finally {
    Pop-Location
    foreach ($Variable in $PreviousEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($Variable, $PreviousEnvironment[$Variable], 'Process')
    }
    foreach ($TemporaryDirectory in @($DeliveryStage, $Scratch)) {
        if (Test-Path -LiteralPath $TemporaryDirectory) {
            Remove-Item -LiteralPath $TemporaryDirectory -Recurse -Force
        }
    }
}
