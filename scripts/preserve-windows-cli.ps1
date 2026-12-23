#requires -Version 5.1
# Preserve complete Node prefixes before an installer replaces application files.
# Never execute npm or package code, merge into user npm, or remove source data.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$InstallDir,
    [ValidateSet('Preserve','Initialize','PreserveConfig','DescribeBundle')][string]$Mode = 'Preserve',
    [Parameter(Mandatory=$true)][string]$ReportPath,
    [string]$ProgressPath = '',
    [switch]$ReplacingElectronNode,
    [switch]$PreparingElectronNodeOverlay,
    [ValidateSet('Auto','None','Python','Electron')][string]$BundledNodeLayout = 'Auto',
    [string]$LegacyUninstaller = '',
    [string]$LegacyNativeSubkey = '',
    [string]$LegacyWowSubkey = ''
)
$ErrorActionPreference = 'Stop'
# Use this interpreter's built-in modules even when Setup was launched from pwsh.
$env:PSModulePath=Join-Path $PSHOME 'Modules'
$utf8 = New-Object Text.UTF8Encoding($false)
$safeRoot=$false
$script:pathWarning=''
$script:progressValue=0
$script:progressWritten=[DateTime]::MinValue
$script:dataRoot=''
$timings=[ordered]@{inventory_ms=0.0; copy_ms=0.0; verification_ms=0.0}

# A separate, atomically replaced progress file keeps UI polling independent of
# the recovery report. Progress is advisory: failures must never weaken backup.
function Report-Progress([int]$Percent, [string]$Status, [string]$Detail = '', [switch]$Force) {
    if (-not $ProgressPath) { return }
    $script:progressValue=[Math]::Max($script:progressValue,[Math]::Min(100,$Percent))
    if (-not $Force -and ([DateTime]::UtcNow-$script:progressWritten).TotalMilliseconds -lt 200) { return }
    try {
        $stage=$ProgressPath+'.new'
        [IO.File]::WriteAllText($stage,([string]$script:progressValue+"`n"+$Status+"`n"+$Detail+"`n"),$utf8)
        if ([IO.File]::Exists($ProgressPath)) { [IO.File]::Replace($stage,$ProgressPath,[NullString]::Value) }
        else { [IO.File]::Move($stage,$ProgressPath) }
        $script:progressWritten=[DateTime]::UtcNow
    } catch { } # Installation success is determined by the recovery report/exit code.
}

# Runtime capability probe: injected protection components can trigger .NET path
# APIs before AppContext switches load, locking legacy path handling in place
# (observed as security-software injection on Win11 25H2 / .NET 4.8.9363; the
# servicing revision is environment background, not the root cause). Legacy mode
# rejects the device-path prefix during normalization. Fall back to plain paths
# when unsupported.
$script:DevicePathSupported=$true
# Win32 probe handle; the P/Invoke type compiles on first use (Test-DevicePathExists).
$script:NativePathProbe=$null
try { [void][IO.File]::GetAttributes('\\?\'+$env:SystemRoot) }
catch [ArgumentException] { $script:DevicePathSupported=$false }
catch [NotSupportedException] { $script:DevicePathSupported=$false }
catch { $script:DevicePathSupported=$true }

function Full-Path([string]$Path) {
    [IO.Path]::GetFullPath($Path).TrimEnd('\')
}
function Long-Path([string]$Path) {
    if ($Path.StartsWith('\\?\')) { return $Path }
    # Runtime without device-path support: degrade to a normalized plain path.
    if (-not $script:DevicePathSupported) { return [IO.Path]::GetFullPath($Path) }
    $full=[IO.Path]::GetFullPath($Path)
    if ($full.StartsWith('\\')) { return '\\?\UNC\'+$full.Substring(2) }
    '\\?\'+$full
}
function Normal-Path([string]$Path) {
    if ($Path.StartsWith('\\?\UNC\')) { return '\\'+$Path.Substring(8) }
    if ($Path.StartsWith('\\?\')) { return $Path.Substring(4) }
    $Path
}
function Test-DevicePathExists([string]$Path) {
    # Win32 existence probe that bypasses .NET path normalization: the device-path
    # form goes straight to the kernel, so legacy switches cannot hide long paths.
    if (-not $script:NativePathProbe) {
        $script:NativePathProbe=Add-Type -MemberDefinition '[DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)] public static extern uint GetFileAttributesW(string lpFileName);' -Name 'NativePathProbe' -Namespace 'WorkSwarmInstaller' -PassThru
    }
    $device= if ($Path.StartsWith('\\')) { '\\?\UNC\'+$Path.Substring(2) } else { '\\?\'+$Path }
    $attributes=$script:NativePathProbe::GetFileAttributesW($device)
    # INVALID_FILE_ATTRIBUTES (0xFFFFFFFF) signals any failure, not only absence.
    $invalidFileAttributes=[uint32]'0xFFFFFFFF'
    if ($attributes -ne $invalidFileAttributes) { return $true }
    # Only FILE_NOT_FOUND(2)/PATH_NOT_FOUND(3) count as absent; any other error
    # keeps the conservative "exists" verdict so the guard aborts, never skips.
    $errorCode=[Runtime.InteropServices.Marshal]::GetLastWin32Error()
    $fileNotFound=2    # Win32 ERROR_FILE_NOT_FOUND
    $pathNotFound=3    # Win32 ERROR_PATH_NOT_FOUND
    return ($errorCode -ne $fileNotFound) -and ($errorCode -ne $pathNotFound)
}
function Inside([string]$Path, [string]$Root) {
    $a=Full-Path $Path; $b=Full-Path $Root
    $a.Equals($b,[StringComparison]::OrdinalIgnoreCase) -or $a.StartsWith($b+'\',[StringComparison]::OrdinalIgnoreCase)
}
function Test-SafeDataRootLink([string]$LinkPath) {
    # A user data root may legitimately be a junction (e.g. ~/.jiuwenswarm ->
    # D:\.jiuwenswarm). Resolve the link target and accept it only when it
    # cannot reach the installation or OS directories. Links anywhere else
    # (recovery roots, preserved trees) stay rejected by Check-Parents.
    try {
        $item=Get-Item -LiteralPath (Long-Path $LinkPath) -Force -ErrorAction Stop
        $target=@($item.Target) | Where-Object { $_ } | Select-Object -First 1
        if (-not $target) { return $false }
        if (-not [IO.Path]::IsPathRooted($target)) { $target=Join-Path (Split-Path $LinkPath -Parent) $target }
        $resolved=Full-Path $target
    } catch { return $false }
    # Windows PowerShell 5.1 has no recursive link resolution, so a chained
    # junction (data root -> junction -> install/OS directory) would pass the
    # checks below only because they inspect the first hop. Reject any resolved
    # target that is itself a reparse point: fail closed on chained links.
    try {
        if ([IO.File]::GetAttributes((Long-Path $resolved)) -band [IO.FileAttributes]::ReparsePoint) { return $false }
    } catch { return $false }
    if ($resolved.Equals($LinkPath,[StringComparison]::OrdinalIgnoreCase)) { return $false }
    if (Inside $resolved $InstallDir) { return $false }
    foreach ($blocked in @($env:SystemRoot,$env:ProgramFiles,${env:ProgramFiles(x86)})) {
        if ($blocked -and (Inside $resolved $blocked)) { return $false }
    }
    return $true
}
function Check-Parents([string]$Path) {
    $current=Full-Path $Path
    while ($current) {
        $extended=Long-Path $current
        if ([IO.Directory]::Exists($extended) -or [IO.File]::Exists($extended)) {
            if ([IO.File]::GetAttributes($extended) -band [IO.FileAttributes]::ReparsePoint) {
                if ($script:dataRoot -and $current.Equals($script:dataRoot,[StringComparison]::OrdinalIgnoreCase) -and (Test-SafeDataRootLink $current)) {
                    Write-Warning "User data directory is a linked path; using its resolved target: $current"
                } else {
                    throw "Linked path requires manual preservation: $current"
                }
            }
        }
        $parent=[IO.Path]::GetDirectoryName($current)
        if ($parent -eq $current) { break }
        $current=$parent
    }
}
function Tree-Files([string]$Root) {
    Report-Progress $script:progressValue 'Scanning CLI environment...' 'Discovering files; total size is not yet known.'
    foreach ($entry in [IO.Directory]::GetFileSystemEntries((Long-Path $Root))) {
        $attributes=[IO.File]::GetAttributes($entry)
        if ($attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Linked content requires manual preservation: $entry" }
        if ($attributes -band [IO.FileAttributes]::Directory) { Tree-Files (Normal-Path $entry) }
        else { [pscustomobject]@{FullName=(Normal-Path $entry); Length=([IO.FileInfo]::new($entry)).Length} }
    }
}
function File-Hash([string]$Path) {
    $stream=[IO.File]::Open((Long-Path $Path),[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::Read)
    $sha=[Security.Cryptography.SHA256]::Create()
    try { ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-','').ToLowerInvariant() }
    finally { $stream.Dispose(); $sha.Dispose() }
}
function Bytes-Hash([byte[]]$Value) {
    $sha=[Security.Cryptography.SHA256]::Create()
    try { ([BitConverter]::ToString($sha.ComputeHash($Value))).Replace('-','').ToLowerInvariant() }
    finally { $sha.Dispose() }
}
function Text-Hash([string]$Value) { Bytes-Hash ($utf8.GetBytes($Value)) }
function Inventory([string]$Root, [switch]$Verify) {
    # Bundle identities cross machines; do not depend on the installing user's locale.
    $timer=[Diagnostics.Stopwatch]::StartNew()
    try {
    $files=@(Tree-Files $Root | Sort-Object FullName -Culture en-US)
    $completed=0
    $rows=@(foreach ($file in $files) {
        Report-Progress $script:progressValue 'Verifying CLI files...' ("{0} / {1} files" -f $completed,$files.Count)
        $completed++
        [pscustomobject]@{path=$file.FullName.Substring($Root.Length+1); length=$file.Length; sha256=(File-Hash $file.FullName)}
    })
    ConvertTo-Json -InputObject $rows -Depth 4 -Compress
    } finally {
        $phase=if ($Verify) { 'verification_ms' } else { 'inventory_ms' }
        $timings[$phase]+=$timer.Elapsed.TotalMilliseconds
    }
}
function Write-Json([string]$Path, $Value) {
    [IO.File]::WriteAllText((Long-Path $Path),(ConvertTo-Json -InputObject $Value -Depth 8),$utf8)
}
function Write-PhaseTimings([string]$Path) {
    try {
        [IO.File]::WriteAllLines("$Path.timing", [string[]]@(
            foreach ($phase in $timings.Keys) { "$phase=$([Math]::Round($timings[$phase], 1))" }
        ), $utf8)
    } catch {
        Write-Warning "Could not save optional CLI timings: $($_.Exception.Message)"
    }
}
function Read-BundleDigest([string]$Path) {
    Check-Parents $Path
    if (-not [IO.File]::Exists((Long-Path $Path))) { return $null }
    try {
        $record=[IO.File]::ReadAllText((Long-Path $Path)) | ConvertFrom-Json
        if ($record.schema -eq 1 -and $record.digest -cmatch '^[0-9a-f]{64}$') { return [string]$record.digest }
    } catch { }
    return $null
}
function Bundle-RecordPath([string]$Source) {
    Join-Path (Join-Path $npmRoot 'bundled-node') ((Text-Hash $Source.ToLowerInvariant())+'.json')
}
function Is-UnmodifiedBundle([string]$Source, [string]$Digest) {
    if ($PreparingElectronNodeOverlay -and $Source -ieq $electronNode) { return $false }
    $path=Bundle-RecordPath $Source
    Check-Parents $path
    try {
        $record=[IO.File]::ReadAllText((Long-Path $path)) | ConvertFrom-Json
        return ($record.schema -eq 1 -and $record.source -ceq $Source -and
            $record.digest -cmatch '^[0-9a-f]{64}$' -and $record.digest -ceq $Digest)
    } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
        # The released 0.2.9 Electron payload can predate the per-user record.
        # Legacy .NET can also report an unreachable long path as missing.
        $electron029Digest='32e6e1e2fd5eda2af93c37abc20db26e6849a800ef39331f6cbff3be23c176a9'
        return ($ReplacingElectronNode -and $Digest -ceq $electron029Digest -and
            $Source -ieq (Join-Path $InstallDir 'resources\backend\runtime\node-runtime') -and
            ($script:DevicePathSupported -or -not (Test-DevicePathExists $path)))
    } catch { return $false } # Unknown identity must take the full preservation path.
}
function Register-Bundle([string]$Source, [string]$Digest) {
    $path=Bundle-RecordPath $Source
    Check-Parents $path
    [IO.Directory]::CreateDirectory((Long-Path ([IO.Path]::GetDirectoryName($path)))) | Out-Null
    $pending=$path+'.'+[guid]::NewGuid().ToString('N')+'.pending'
    Write-Json $pending @{schema=1; source=$Source; digest=$Digest}
    if ([IO.File]::Exists((Long-Path $path))) { [IO.File]::Replace((Long-Path $pending),(Long-Path $path),[NullString]::Value) }
    else { [IO.File]::Move((Long-Path $pending),(Long-Path $path)) }
}

function Preserve-UpgradeConfig() {
    # Legacy uninstallers reset agent configuration. Keep a user-bound encrypted
    # snapshot only around that uninstall; normal upgrades/uninstalls do not use it.
    $root=Join-Path $dataRoot 'runtime\upgrade-config'
    Check-Parents $root
    [IO.Directory]::CreateDirectory((Long-Path $root)) | Out-Null
    $pending=Join-Path $root 'pending.json'
    Check-Parents $pending
    $config=Join-Path $dataRoot 'config\config.yaml'
    Check-Parents $config
    if (-not [IO.File]::Exists((Long-Path $config))) { return }
    $bytes=[IO.File]::ReadAllBytes((Long-Path $config))
    $before=Bytes-Hash $bytes
    if ([IO.File]::Exists((Long-Path $pending))) {
        $saved=[IO.File]::ReadAllText((Long-Path $pending)) | ConvertFrom-Json
        if ($saved.before_sha256 -ne $before) { throw 'A previous administrator upgrade configuration needs recovery first.' }
    }
    Add-Type -AssemblyName System.Security
    $encrypted=[Security.Cryptography.ProtectedData]::Protect($bytes,$null,[Security.Cryptography.DataProtectionScope]::CurrentUser)
    $record=@{schema=1; config=$config; before_sha256=$before; encrypted=[Convert]::ToBase64String($encrypted)}
    if ((File-Hash $config) -ne $before) { throw 'Configuration changed while preserving it.' }
    $stage=Join-Path $root ('.pending-'+[guid]::NewGuid().ToString('N'))
    Write-Json $stage $record
    if ([IO.File]::Exists((Long-Path $pending))) { [IO.File]::Replace((Long-Path $stage),(Long-Path $pending),[NullString]::Value) }
    else { [IO.File]::Move((Long-Path $stage),(Long-Path $pending)) }
}

function Record-AbsentUpgradeConfig() {
    # On an I/O error, let the backend perform its normal check.
    try {
        $pending=Join-Path $dataRoot 'runtime\upgrade-config\pending.json'
        Check-Parents $pending
        try { [void][IO.File]::GetAttributes((Long-Path $pending)); return }
        catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
            if (-not $script:DevicePathSupported -and (Test-DevicePathExists $pending)) { return }
        }
        [IO.File]::WriteAllText("$ReportPath.no-config-restore", '', $utf8)
    } catch { } # Optional check: leave recovery enabled if absence cannot be established.
}

function Invoke-LegacyUninstaller([string]$Filename) {
    Report-Progress 95 'Removing previous administrator installation...' '' -Force
    Check-Parents $legacyUninstallState
    $name=[IO.Path]::GetFileName($Filename)
    Write-Json $legacyUninstallState @{process_id=0; name=$name}
    try {
        $process=Start-Process -FilePath $Filename -Verb RunAs -PassThru -WindowStyle Hidden `
            -ArgumentList '/VERYSILENT','/NORESTART','/SUPPRESSMSGBOXES'
    } catch {
        [IO.File]::Delete((Long-Path $legacyUninstallState))
        throw
    }
    try {
        $deadline=[Diagnostics.Stopwatch]::StartNew()
        # Keep a retry from racing the old process after a timeout or interruption.
        $pendingState=$legacyUninstallState+'.'+$PID+'.pending'
        Write-Json $pendingState @{process_id=$process.Id; name=$name}
        [IO.File]::Replace((Long-Path $pendingState),(Long-Path $legacyUninstallState),[NullString]::Value)
        $lock.Dispose()
        if (-not $process.WaitForExit(120000)) { throw 'The old uninstaller did not exit within 120 seconds.' }
        if ($process.ExitCode -ne 0) { throw "The old uninstaller returned exit code $($process.ExitCode)." }
        # Inno starts the TEMP phase as a direct child and can let the original
        # process exit before that child finishes removing directories.
        $filter="ParentProcessId = $($process.Id) AND Name = '_unins.tmp'"
        $registry=[Microsoft.Win32.RegistryKey]::OpenBaseKey(
            [Microsoft.Win32.RegistryHive]::LocalMachine,[Microsoft.Win32.RegistryView]::Registry64)
        try {
            do {
                $hasRegistration=$false
                foreach ($subkey in @($LegacyNativeSubkey,$LegacyWowSubkey)) {
                    if (-not $subkey) { continue }
                    $entry=$registry.OpenSubKey($subkey)
                    if ($entry) {
                        $entry.Dispose()
                        $hasRegistration=$true
                        break
                    }
                }
                if (-not $hasRegistration -and -not [IO.File]::Exists((Long-Path $Filename)) -and
                    -not (Get-CimInstance -ClassName Win32_Process -Filter $filter -OperationTimeoutSec 1)) {
                    [IO.File]::Delete((Long-Path $legacyUninstallState))
                    return
                }
                if ($deadline.ElapsedMilliseconds -ge 120000) { throw 'The old uninstaller did not finish cleanup within 120 seconds.' }
                Start-Sleep -Milliseconds 100
            } while ($true)
        } finally { $registry.Dispose() }
    } finally { $process.Dispose() }
}

function Assert-LegacyUninstallFinished() {
    if (-not [IO.File]::Exists((Long-Path $legacyUninstallState))) { return }
    Check-Parents $legacyUninstallState
    $record=[IO.File]::ReadAllText((Long-Path $legacyUninstallState)) | ConvertFrom-Json
    $previous=[int]$record.process_id
    if ($previous -lt 0 -or -not $record.name) { throw 'The previous uninstaller state is invalid.' }
    $filter=if ($previous) { "ProcessId = $previous OR (ParentProcessId = $previous AND Name = '_unins.tmp')" }
        else { "Name = '_unins.tmp' OR Name = '$($record.name.Replace("'","''"))'" }
    $active=Get-CimInstance -ClassName Win32_Process -Filter $filter -OperationTimeoutSec 1 |
        Where-Object { -not $previous -or $_.ParentProcessId -eq $previous -or $_.Name -ieq $record.name }
    if ($active) {
        throw 'The previous administrator uninstaller is still running. Retry after it finishes.'
    }
    [IO.File]::Delete((Long-Path $legacyUninstallState))
}
function Copy-Tree([string]$Source, [string]$Target) {
    Report-Progress $script:progressValue 'Backing up CLI environment...' 'Copying files to the user data directory.'
    $timer=[Diagnostics.Stopwatch]::StartNew()
    try { Copy-TreeEntries $Source $Target }
    finally { $timings.copy_ms+=$timer.Elapsed.TotalMilliseconds }
}

function Copy-TreeEntries([string]$Source, [string]$Target) {
    [IO.Directory]::CreateDirectory((Long-Path $Target)) | Out-Null
    foreach ($entry in [IO.Directory]::GetFileSystemEntries((Long-Path $Source))) {
        $attributes=[IO.File]::GetAttributes($entry)
        if ($attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Linked content requires manual preservation: $entry" }
        $destination=Join-Path $Target ([IO.Path]::GetFileName($entry))
        if ($attributes -band [IO.FileAttributes]::Directory) { Copy-TreeEntries (Normal-Path $entry) $destination }
        else { [IO.File]::Copy($entry,(Long-Path $destination),$false) }
    }
}
function Remove-FailedInitializeStage([string]$Stage) {
    try {
        $path=Long-Path $Stage
        if (-not [IO.Directory]::Exists($path)) { return }
        Check-Parents $Stage
        foreach ($file in Tree-Files $Stage) {
            $filePath=Long-Path $file.FullName
            $attributes=[IO.File]::GetAttributes($filePath)
            if ($attributes -band [IO.FileAttributes]::ReadOnly) {
                [IO.File]::SetAttributes($filePath,($attributes -band (-bnot [IO.FileAttributes]::ReadOnly)))
            }
        }
        [IO.Directory]::Delete($path,$true)
    } catch {
        Write-Warning "Could not remove the failed CLI initialization staging directory: $($_.Exception.Message)"
    }
}
function Stop-BundledEmailMcp($ProcessInfo, [string]$Command) {
    # npx can pass the entry as node_modules\.bin\..\@codefuturist\email-mcp\dist\main.js.
    $invocation=[regex]::Match($Command, '^(?:"[^"]+"|[^\s"]+)\s+(?:"(?<entry>[^"]+)"|(?<entry>[^\s"]+))\s+stdio\s*$', 'IgnoreCase')
    if (-not $invocation.Success -or
        $invocation.Groups['entry'].Value -notmatch '^(?:[a-z]:\\|\\\\).*\\node_modules\\(?:\.bin\\+\.\.\\+)?@codefuturist\\email-mcp\\dist\\main\.js$') {
        return $false
    }

    try { $process=[Diagnostics.Process]::GetProcessById($ProcessInfo.ProcessId) }
    catch [ArgumentException] { return $true } # The enumerated PID is gone.
    catch [InvalidOperationException], [System.ComponentModel.Win32Exception] { return $false }

    try {
        # Pin the process handle and compare identity at CIM's microsecond precision.
        [void]$process.Handle
        if ([Math]::Abs(($process.StartTime - $ProcessInfo.CreationDate).Ticks) -ge 10) { return $false }
        $process.Kill()
        if ($process.WaitForExit(3000)) { return $true }
        Write-Warning "Bundled email-mcp (PID $($ProcessInfo.ProcessId)) did not exit within 3 seconds."
        return $false
    } catch [InvalidOperationException], [System.ComponentModel.Win32Exception] {
        return $false
    } finally { $process.Dispose() }
}

function Assert-PrefixIdle([string]$Source, [switch]$ExecutableOnly, [switch]$StopBundledEmailMcp) {
    # Match a path argument or descendant, not a sibling such as node-runtime-backup.
    $reference='(?i)(?:^|[\s"''=])'+[regex]::Escape($Source)+'(?=$|[\\\s"''])'
    foreach ($process in @(Get-CimInstance -ClassName Win32_Process)) {
        if ($process.ProcessId -eq $PID) { continue }
        $executable=[string]$process.ExecutablePath
        $command=([string]$process.CommandLine).Replace('/','\')
        if (($executable -and (Inside $executable $Source)) -or
            (-not $ExecutableOnly -and $command -match $reference)) {
            if ($StopBundledEmailMcp -and $executable -ieq (Join-Path $Source 'node.exe') -and
                (Stop-BundledEmailMcp $process $command)) { continue }
            throw "Close the CLI process using $Source before upgrading (PID $($process.ProcessId))."
        }
    }
}
function Preserve-Prefix([string]$Source, [string]$RuntimeName = '') {
    $Source=Full-Path $Source
    # Read attributes instead of suppressing access/long-path errors as absence.
    try { $attributes=[IO.File]::GetAttributes((Long-Path $Source)) }
    catch [IO.FileNotFoundException] { return $null }
    catch [IO.DirectoryNotFoundException] {
        # Plain-path degrade mode reports existing MAX_PATH-boundary directories as
        # missing. Re-probe via Win32 device path: an existing directory must never
        # be treated as absent, or cleanup could erase an unbacked-up CLI install.
        if (-not $script:DevicePathSupported -and (Test-DevicePathExists $Source)) {
            throw "Existing CLI directory is unreachable through plain paths on this runtime (path length at the MAX_PATH boundary): $Source -- skipping backup would risk cleanup data loss, aborting"
        }
        return $null
    }
    if (-not ($attributes -band [IO.FileAttributes]::Directory)) { throw "Expected a runtime directory: $Source" }
    Check-Parents $Source
    # The installed updater may predate email-mcp cleanup. Setup has already checked the app mutex.
    Assert-PrefixIdle $Source -StopBundledEmailMcp:($Mode -eq 'Preserve' -and $ReplacingElectronNode -and $Source -ieq $electronNode)
    Report-Progress 5 'Scanning CLI environment...' 'Checking the existing environment before replacement.' -Force
    $before=Inventory $Source
    if (-not $RuntimeName -and (Is-UnmodifiedBundle $Source (Text-Hash $before))) {
        Report-Progress 55 'Bundled runtime unchanged.' 'Keeping your existing CLI environment.' -Force
        return [pscustomobject]@{source=$Source; digest=(Text-Hash $before); bundle_only=$true}
    }
    Report-Progress 15 'Backing up CLI environment...' 'Preparing a verified recovery copy.' -Force
    $digest=Text-Hash $before
    $id=(Text-Hash $Source.ToLowerInvariant()).Substring(0,8)+'-'+$digest.Substring(0,16)
    $sdk=[bool]$RuntimeName
    $installed=Join-Path $npmRoot 'installed'
    if ($sdk) {
        $store=Join-Path $dataRoot 'runtime\external-cli-preserved'
        $installed=Join-Path $dataRoot 'runtime\external-cli'
        Check-Parents $store
        Check-Parents $installed
        [IO.Directory]::CreateDirectory((Long-Path $store)) | Out-Null
    }
    $target=Join-Path $store $id
    $prefix=Join-Path $target 'prefix'
    Check-Parents $prefix
    $activeDirectory=Join-Path $installed $id
    $active=Join-Path $activeDirectory 'prefix'
    if ($sdk) {
        $activeDirectory=Join-Path $installed $RuntimeName
        $active=Join-Path $activeDirectory 'site-packages'
        if (-not (Inside $active $installed)) { throw 'SDK destination escapes the user runtime directory.' }
    }
    $previous=@(foreach ($directory in [IO.Directory]::GetDirectories((Long-Path $store))) {
        if ([IO.Path]::GetFileName($directory).StartsWith('.')) { continue }
        $record=Join-Path (Normal-Path $directory) 'mapping.json'
        Check-Parents $record
        $saved=[IO.File]::ReadAllText((Long-Path $record)) | ConvertFrom-Json
        if ($saved.schema -ne 1 -or -not $saved.source -or -not $saved.target) { throw "Invalid CLI mapping: $record" }
        if ($saved.source -eq $Source -and $saved.target -ne $active -and (Inside $saved.target $installed)) { [string]$saved.target }
    })
    if (Test-Path -LiteralPath $target) {
        $manifest=Get-Content -LiteralPath (Join-Path $target 'manifest.json') -Raw | ConvertFrom-Json
        if ($manifest.source -ne $Source -or $manifest.digest -ne $digest -or (Inventory $prefix -Verify) -ne $before) { throw "Existing preservation is incomplete or changed: $target" }
    } else {
        $stage=Join-Path $store ('.pending-'+[guid]::NewGuid().ToString('N'))
        $copy=Join-Path $stage 'prefix'
        # Pending/failed copies are intentionally retained for diagnosis/recovery.
        Copy-Tree $Source $copy
        Report-Progress 35 'Verifying CLI backup...' 'Checking the recovery copy and original files.' -Force
        if ((Inventory $copy -Verify) -ne $before -or (Inventory $Source -Verify) -ne $before) { throw "Source changed or preservation verification failed: $Source" }
        Assert-PrefixIdle $Source
        $manifest=[ordered]@{schema=1; source=$Source; target=$active; backup=$prefix; digest=$digest; files=($before | ConvertFrom-Json); created_utc=[DateTime]::UtcNow.ToString('o')}
        Write-Json (Join-Path $stage 'manifest.json') $manifest
        Write-Json (Join-Path $stage 'mapping.json') @{schema=1; source=$Source; target=$active}
        [IO.Directory]::Move((Long-Path $stage),(Long-Path $target))
    }
    # The verified backup is never placed on PATH. A separate working copy may
    # be updated by the CLI without damaging the recovery material.
    Check-Parents $active
    Report-Progress 55 'Preparing CLI working environment...' 'Keeping recovery copies separate from working files.' -Force
    if ($sdk) {
        [IO.Directory]::CreateDirectory((Long-Path $activeDirectory)) | Out-Null
        $agentLock=[IO.File]::Open((Join-Path $activeDirectory '.install.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
        try {
            # Keep a runtime already installed in the stable user location.
            # Python validates its pins against the new manifest before import.
            if (-not [IO.Directory]::Exists((Long-Path $active)) -or
                [IO.Directory]::GetFileSystemEntries((Long-Path $active)).Count -eq 0) {
                $stage=Join-Path $activeDirectory ('.migration-'+[guid]::NewGuid().ToString('N'))
                Copy-Tree $prefix $stage
                if ((Inventory $stage -Verify) -ne $before) { throw "SDK working copy verification failed: $Source" }
                if ([IO.Directory]::Exists((Long-Path $active))) { [IO.Directory]::Delete((Long-Path $active),$false) }
                [IO.Directory]::Move((Long-Path $stage),(Long-Path $active))
            }
        } finally { $agentLock.Dispose() }
    } elseif (Test-Path -LiteralPath $activeDirectory) {
        $origin=Get-Content -LiteralPath (Join-Path $activeDirectory 'origin.json') -Raw | ConvertFrom-Json
        if ($origin.source -ne $Source -or $origin.initial_digest -ne $digest) { throw "Conflicting CLI destination: $activeDirectory" }
        if (-not [IO.Directory]::Exists((Long-Path $active)) -or
            ([IO.File]::Exists((Long-Path (Join-Path $Source 'node.exe'))) -and
             -not [IO.File]::Exists((Long-Path (Join-Path $active 'node.exe'))))) {
            throw "The existing working CLI prefix is incomplete: $active"
        }
    } else {
        [IO.Directory]::CreateDirectory((Long-Path $installed)) | Out-Null
        $stage=Join-Path $installed ('.pending-'+[guid]::NewGuid().ToString('N'))
        Copy-Tree $prefix (Join-Path $stage 'prefix')
        if ((Inventory (Join-Path $stage 'prefix') -Verify) -ne $before) { throw "Working copy verification failed: $Source" }
        Write-Json (Join-Path $stage 'origin.json') @{source=$Source; initial_digest=$digest}
        [IO.Directory]::Move((Long-Path $stage),(Long-Path $activeDirectory))
    }
    if (-not $sdk) {
        # npm's local .bin shims look beside themselves for node.exe before
        # falling back to PATH. Keep their original ABI when the app upgrades Node.
        $localBin=Join-Path $active 'node_modules\.bin'
        $localNode=Join-Path $localBin 'node.exe'
        if ([IO.Directory]::Exists((Long-Path $localBin)) -and
            [IO.File]::Exists((Long-Path (Join-Path $active 'node.exe'))) -and
            -not [IO.File]::Exists((Long-Path $localNode))) {
            Check-Parents $localNode
            $nodeStage=Join-Path $localBin ('.node-pending-'+[guid]::NewGuid().ToString('N'))
            $nodeSource=Join-Path $active 'node.exe'
            [IO.File]::Copy((Long-Path $nodeSource),(Long-Path $nodeStage),$false)
            if ((File-Hash $nodeStage) -ne (File-Hash $nodeSource)) { throw 'Local shim Node verification failed.' }
            [IO.File]::Move((Long-Path $nodeStage),(Long-Path $localNode))
        }
    }
    [pscustomobject]@{source=$Source; target=$active; backup=$prefix; digest=$digest; previous=$previous}
}
function Normalize-UserPath([string]$Value, [bool]$Expand) {
    $Value=$Value.Trim().Trim('"')
    if ($Expand) { $Value=[Environment]::ExpandEnvironmentVariables($Value) }
    $Value.Replace('/','\').TrimEnd('\')
}

function Add-UserPaths($Mappings, $Additional, [switch]$PromotingManagedPrefix) {
    if (-not @($Mappings).Count -and -not @($Additional).Count) { return }
    $key=$null
    try {
        $key=[Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
        $raw=[string]$key.GetValue('Path','',[Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $kind=[Microsoft.Win32.RegistryValueKind]::ExpandString
        if ($key.GetValueNames() -contains 'Path') { $kind=$key.GetValueKind('Path') }
        $expand=$kind -eq [Microsoft.Win32.RegistryValueKind]::ExpandString
        $parts=New-Object 'Collections.Generic.List[string]'
        $seen=@{}
        $existing=@{}
        foreach ($part in @($raw -split ';')) {
            $identity=(Normalize-UserPath $part $expand).ToLowerInvariant()
            $existing[$identity]=$true
        }
        foreach ($part in @($raw -split ';')) {
            $value=$part
            $expanded=Normalize-UserPath $part $expand
            foreach ($mapping in @($Mappings)) {
                foreach ($suffix in @('','\node_modules\.bin')) {
                    if ($expanded.Equals($mapping.source+$suffix,[StringComparison]::OrdinalIgnoreCase)) { $value=$mapping.target+$suffix }
                    foreach ($old in @($mapping.previous)) {
                        $newPath=$mapping.target+$suffix
                        $identity=$newPath.ToLowerInvariant()
                        if ($expanded.Equals($old+$suffix,[StringComparison]::OrdinalIgnoreCase) -and
                            -not $existing.ContainsKey($identity) -and -not $seen.ContainsKey($identity)) {
                            $parts.Add($newPath); $seen[$identity]=$true
                        }
                    }
                }
            }
            $identity=(Normalize-UserPath $value $expand).ToLowerInvariant()
            $parts.Add($value); $seen[$identity]=$true
        }
        foreach ($part in @($Additional)) {
            if (-not $part) { continue }
            $identity=(Full-Path $part).ToLowerInvariant()
            if (-not $seen.ContainsKey($identity)) { $parts.Add($part); $seen[$identity]=$true }
        }
        # npm installs write into global; activate those commands ahead of all
        # preserved generations, including an old layout absent after cleanup.
        $managed=Join-Path $npmRoot 'global'
        if ($PromotingManagedPrefix -or (Test-Path -LiteralPath (Join-Path $managed '.workswarm-prefix.json') -PathType Leaf)) {
            $ordered=New-Object 'Collections.Generic.List[string]'
            $inserted=$false
            $owned=(Join-Path $npmRoot 'installed')+'\'
            foreach ($part in $parts) {
                $expanded=Normalize-UserPath $part $expand
                if ($expanded.Equals($managed,[StringComparison]::OrdinalIgnoreCase)) {
                    if (-not $inserted) { $ordered.Add($managed); $inserted=$true }
                    continue
                }
                if (-not $inserted -and $expanded.StartsWith($owned,[StringComparison]::OrdinalIgnoreCase)) {
                    $ordered.Add($managed); $inserted=$true
                }
                $ordered.Add($part)
            }
            if (-not $inserted) { $ordered.Add($managed) }
            $parts=$ordered
        }
        $updated=$parts -join ';'
        if ($updated -ne $raw) {
            # Save the unexpanded original before changing only HKCU Path.
            $journal=Join-Path $npmRoot ('path-before-'+[guid]::NewGuid().ToString('N')+'.json')
            Write-Json $journal @{raw=$raw; kind=[string]$kind; updated=$updated}
            $key.SetValue('Path',$updated,$kind)
        }
    } catch [UnauthorizedAccessException], [Security.SecurityException] {
        # Copies have already been verified. The EXE entry point discovers them
        # and configures its own PATH; SDK activation uses the stable user store.
        $script:pathWarning='User PATH access was denied. CLI tools remain available inside WorkSwarm through its process environment.'
    } finally { if ($key) { $key.Dispose() } }
}
try {
    $InstallDir=Full-Path $InstallDir
    $electronNode=Join-Path $InstallDir 'resources\backend\runtime\node-runtime'
    if ($Mode -eq 'DescribeBundle') {
        Check-Parents $InstallDir
        Write-Json $ReportPath @{schema=1; digest=(Text-Hash (Inventory $InstallDir))}
        exit 0
    }
    $data=$env:JIUWENSWARM_DATA_DIR
    if (-not $data) {
        $homeDirectory=$env:JIUWENSWARM_HOME
        if (-not $homeDirectory) { $homeDirectory=$env:USERPROFILE }
        $data=Join-Path $homeDirectory '.jiuwenswarm'
    }
    if (-not [IO.Path]::IsPathRooted($data)) { throw 'The user data directory must be an absolute path for upgrade preservation.' }
    $dataRoot=Full-Path $data
    $script:dataRoot=$dataRoot
    $npmRoot=Full-Path (Join-Path $dataRoot 'runtime\npm')
    if (Inside $dataRoot $InstallDir) { throw 'The CLI preservation directory must be outside the installation directory.' }
    Check-Parents $npmRoot
    $safeRoot=$true
    $store=Join-Path $npmRoot 'preserved'
    New-Item -ItemType Directory -Path $store -Force | Out-Null
    $lockPath=Join-Path $npmRoot '.migration.lock'
    $legacyUninstallState=Join-Path $npmRoot '.legacy-uninstall.json'
    $lock=[IO.File]::Open($lockPath,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
    try {
        Assert-LegacyUninstallFinished
        if ($Mode -eq 'PreserveConfig') {
            Report-Progress 5 'Preserving upgrade settings...' '' -Force
            try { Preserve-UpgradeConfig }
            catch { throw "Could not back up legacy configuration: $($_.Exception.Message)" }
            Write-Json $ReportPath @{success=$true; mode=$Mode}
            if ($LegacyUninstaller) {
                Invoke-LegacyUninstaller $LegacyUninstaller
            }
            Report-Progress 100 'Upgrade settings preserved.' '' -Force
            exit 0
        }
        $paths=@()
        if ($Mode -eq 'Initialize') {
            Report-Progress 70 'Initializing CLI tools...' 'Preparing the managed npm environment.' -Force
            $nodeSource=@()
            $pythonNode='runtime\node-runtime'
            $electronNodeRelative='resources\backend\runtime\node-runtime'
            $layouts=switch ($BundledNodeLayout) {
                'Auto' { $pythonNode; $electronNodeRelative }
                'Python' { $pythonNode }
                'Electron' { $electronNodeRelative }
            }
            foreach ($relative in $layouts) {
                $candidate=Full-Path (Join-Path $InstallDir $relative)
                Check-Parents $candidate
                $candidateIsDirectory=$false
                try { $candidateIsDirectory=(([IO.File]::GetAttributes((Long-Path $candidate)) -band [IO.FileAttributes]::Directory) -ne 0) }
                catch [IO.FileNotFoundException] { }
                catch [IO.DirectoryNotFoundException] {
                    # Same plain-path degrade hazard as Preserve-Prefix: a bundled
                    # Node runtime that really exists must never be silently dropped,
                    # or Initialize would report success without a managed CLI.
                    if (-not $script:DevicePathSupported -and (Test-DevicePathExists $candidate)) {
                        throw "Existing bundled Node runtime is unreachable through plain paths on this runtime: $candidate -- initialization would be skipped, aborting"
                    }
                }
                if ($candidateIsDirectory) {
                    $nodeSource += [pscustomobject]@{source=$candidate; digest=(Read-BundleDigest ($candidate+'.manifest.json'))}
                }
            }
            $globalPrefix=Join-Path $npmRoot 'global'
            Check-Parents $globalPrefix
            $requiredFiles=@('node.exe','node_modules\npm\bin\npm-cli.js','node_modules\npm\bin\npx-cli.js',
                'node_modules\npm\lib\cli.js','.workswarm-prefix.json')
            $repair=$null
            $prefixExists=Test-Path -LiteralPath $globalPrefix
            $incomplete=$false
            if ($prefixExists) {
                foreach ($required in $requiredFiles) {
                    if (-not (Test-Path -LiteralPath (Join-Path $globalPrefix $required) -PathType Leaf)) { $incomplete=$true; break }
                }
            }
            if ($incomplete -and -not $nodeSource.Count) { throw 'Managed npm prefix is incomplete and no bundled runtime is available for repair.' }
            if (-not $prefixExists -or $incomplete) {
                if ($nodeSource.Count) {
                    $selected=$nodeSource[-1]
                    Check-Parents $selected.source
                    Assert-PrefixIdle $selected.source
                    # The package manifest supplies the expected identity. Legacy
                    # layouts without one still need an inventory before copying.
                    $expectedDigest=$selected.digest
                    if (-not $expectedDigest) { $expectedDigest=Text-Hash (Inventory $selected.source) }
                    $stage=Join-Path $npmRoot ('.global-pending-'+[guid]::NewGuid().ToString('N'))
                    Copy-Tree $selected.source $stage
                    try {
                        if ((Text-Hash (Inventory $stage -Verify)) -cne $expectedDigest) {
                            if ($selected.digest -and
                                (Text-Hash (Inventory $selected.source -Verify)) -cne $expectedDigest) {
                                throw 'Bundled Node runtime differs from its package manifest.'
                            }
                            throw 'Managed npm prefix verification failed.'
                        }
                        if ((Text-Hash (Inventory $selected.source -Verify)) -cne $expectedDigest) {
                            throw 'Bundled Node runtime changed during initialization.'
                        }
                    } catch {
                        Remove-FailedInitializeStage $stage
                        throw
                    }
                    Assert-PrefixIdle $selected.source
                    Write-Json (Join-Path $stage '.workswarm-prefix.json') @{schema=1; source=$selected.source; node_sha256=(File-Hash (Join-Path $stage 'node.exe'))}
                    foreach ($required in $requiredFiles) {
                        if (-not [IO.File]::Exists((Long-Path (Join-Path $stage $required)))) { throw 'Bundled npm prefix is incomplete.' }
                    }
                    if ($incomplete) {
                        $repair=Preserve-Prefix $globalPrefix
                        Assert-PrefixIdle $globalPrefix
                        if ((Text-Hash (Inventory $globalPrefix -Verify)) -ne $repair.digest) { throw 'Managed npm prefix changed during repair.' }
                        # Make the verified working copy reachable before the switch.
                        # A retry may find a complete new global even after interruption.
                        $paths += $repair.target
                        $localBin=Join-Path $repair.target 'node_modules\.bin'
                        if (Test-Path -LiteralPath $localBin -PathType Container) { $paths += $localBin }
                        Add-UserPaths @($repair) (@($globalPrefix)+$paths) -PromotingManagedPrefix
                        if ($script:pathWarning) { throw $script:pathWarning }
                        $old=Join-Path (Split-Path -Parent $repair.backup) ('previous-live-'+[guid]::NewGuid().ToString('N'))
                        [IO.Directory]::Move((Long-Path $globalPrefix),(Long-Path $old))
                        try { [IO.Directory]::Move((Long-Path $stage),(Long-Path $globalPrefix)) }
                        catch {
                            if (-not (Test-Path -LiteralPath $globalPrefix)) { [IO.Directory]::Move((Long-Path $old),(Long-Path $globalPrefix)) }
                            throw
                        }
                    } else { [IO.Directory]::Move((Long-Path $stage),(Long-Path $globalPrefix)) }
                }
            }
            if (Test-Path -LiteralPath $globalPrefix) {
                $bin=Join-Path $npmRoot 'bin'
                Check-Parents $bin
                New-Item -ItemType Directory -Path $bin -Force | Out-Null
                foreach ($command in @('npm','npx')) {
                    $cli=if ($command -eq 'npm') {'npm-cli.js'} else {'npx-cli.js'}
                    $body='@"%~dp0..\global\node.exe" "%~dp0..\global\node_modules\npm\bin\'+$cli+'" %*'+"`r`n"
                    [IO.File]::WriteAllText((Join-Path $bin ($command+'.cmd')),$body,$utf8)
                    $sh='#!/bin/sh'+"`n"+'basedir=$(dirname "$0")'+"`n"+'exec "$basedir/../global/node.exe" "$basedir/../global/node_modules/npm/bin/'+$cli+'" "$@"'+"`n"
                    [IO.File]::WriteAllText((Join-Path $bin $command),$sh,$utf8)
                }
                $paths += $globalPrefix
            }
            # Only package-generated identities may enable the next upgrade's
            # fast path. Never bless the current directory by hashing user files.
            foreach ($bundle in $nodeSource) {
                if ($bundle.digest) { Register-Bundle $bundle.source $bundle.digest }
            }
            $repairedMappings=@()
            if ($repair) { $repairedMappings += $repair }
            else { Add-UserPaths @() $paths }
            Write-Json $ReportPath @{success=$true; mode=$Mode; device_path_supported=$script:DevicePathSupported; mappings=$repairedMappings; sdk_mappings=@(); npm_root=$npmRoot; path_warning=$script:pathWarning; timings=$timings}
            Report-Progress 100 'CLI environment ready.' '' -Force
            Write-PhaseTimings $ReportPath
            Record-AbsentUpgradeConfig
            exit 0
        }
        $mappings=@()
        $bundledChecks=@()
        $sdkMappings=@()
        foreach ($relative in @('runtime\node-runtime','resources\backend\runtime\node-runtime')) {
            $mapping=Preserve-Prefix (Join-Path $InstallDir $relative)
            if ($mapping) {
                if ($mapping.bundle_only) { $bundledChecks += $mapping }
                else { $mappings += $mapping }
            }
        }
        foreach ($relative in @('runtime\external-cli','resources\backend\runtime\external-cli')) {
            $sdkSource=Join-Path $InstallDir $relative
            try { $sdkAttributes=[IO.File]::GetAttributes((Long-Path $sdkSource)) }
            catch [IO.FileNotFoundException] { continue }
            catch [IO.DirectoryNotFoundException] {
                # Same plain-path degrade hazard as the CLI root above: an existing
                # SDK directory must not silently fall out of the backup inventory.
                if (-not $script:DevicePathSupported -and (Test-DevicePathExists $sdkSource)) {
                    throw "Existing SDK directory is unreachable through plain paths on this runtime: $sdkSource -- aborting to avoid cleanup data loss"
                }
                continue
            }
            if (-not ($sdkAttributes -band [IO.FileAttributes]::Directory)) { throw "Expected an SDK directory: $sdkSource" }
            Check-Parents $sdkSource
            # Setup's /DIR argument names the application too. At this level
            # only an executable inside the app proves that it is in use;
            # individual SDK/Node checks still inspect command-line references.
            Assert-PrefixIdle $InstallDir -ExecutableOnly
            foreach ($agentDirectory in [IO.Directory]::GetDirectories((Long-Path $sdkSource))) {
                Check-Parents (Normal-Path $agentDirectory)
                $name=[IO.Path]::GetFileName($agentDirectory)
                if ($name -notmatch '^[a-z0-9][a-z0-9_-]*$') { throw "Unrecognized SDK directory requires manual preservation: $agentDirectory" }
                $packages=Join-Path (Normal-Path $agentDirectory) 'site-packages'
                $sourceLock=$null
                $sourceLockPath=Join-Path (Normal-Path $agentDirectory) '.install.lock'
                if ([IO.File]::Exists((Long-Path $sourceLockPath))) {
                    $sourceLock=[IO.File]::Open((Long-Path $sourceLockPath),[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::None)
                }
                try {
                    $mapping=Preserve-Prefix $packages $name
                    if ($mapping) { $sdkMappings += $mapping }
                } finally { if ($sourceLock) { $sourceLock.Dispose() } }
            }
        }
        $paths=@()
        foreach ($mapping in $mappings) {
            $paths += $mapping.target
            $localBin=Join-Path $mapping.target 'node_modules\.bin'
            if (Test-Path -LiteralPath $localBin -PathType Container) { $paths += $localBin }
            # Keep earlier working copies as fallbacks for packages independently
            # installed/self-updated there, after the newest source generation.
            foreach ($previous in @($mapping.previous)) {
                if ([IO.Directory]::Exists((Long-Path $previous))) { $paths += $previous }
                $previousBin=Join-Path $previous 'node_modules\.bin'
                if ([IO.Directory]::Exists((Long-Path $previousBin))) { $paths += $previousBin }
            }
        }
        # Working/global copies can take time. Recheck every old source once all
        # copies finish so a late install cannot be erased by the next cleanup.
        foreach ($mapping in @($mappings)+@($sdkMappings)+@($bundledChecks)) {
            Report-Progress 90 'Verifying CLI environment...' 'Final checks before installation can continue.' -Force
            Check-Parents $mapping.source
            if ((Text-Hash (Inventory $mapping.source -Verify)) -ne $mapping.digest) { throw "Source changed before cleanup: $($mapping.source)" }
            Assert-PrefixIdle $mapping.source
        }
        if ($sdkMappings.Count) { Assert-PrefixIdle $InstallDir -ExecutableOnly }
        Add-UserPaths $mappings $paths
        Write-Json $ReportPath @{success=$true; mode=$Mode; device_path_supported=$script:DevicePathSupported; mappings=$mappings; sdk_mappings=$sdkMappings; unchanged_bundles=$bundledChecks; npm_root=$npmRoot; path_warning=$script:pathWarning; timings=$timings}
        if ($PreparingElectronNodeOverlay -and ($mappings | Where-Object { $_.source -ieq $electronNode })) {
            [IO.File]::WriteAllText("$ReportPath.node-overlay", $electronNode, $utf8)
        }
        Report-Progress 100 'CLI environment ready.' '' -Force
        Write-PhaseTimings $ReportPath
    } finally { if ($lock) { $lock.Dispose() } }
} catch {
    $message=$_.Exception.Message+"`r`n"+$_.ScriptStackTrace
    [IO.File]::WriteAllText($ReportPath,$message,$utf8)
    if ($safeRoot -and [IO.Directory]::Exists((Long-Path $npmRoot))) {
        $failure=Join-Path $npmRoot ('failure-'+[guid]::NewGuid().ToString('N')+'.log')
        [IO.File]::WriteAllText((Long-Path $failure),$message,$utf8)
    }
    exit 1
}
