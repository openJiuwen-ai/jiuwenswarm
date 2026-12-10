// The install presentation stays on the wizard, outside all notebook pages.
type
  // Inno Setup 6 runs its script/DLL calls in a 32-bit process, including x64 installs.
  TCliStartupInfo = record
    Size: LongWord;
    Reserved, Desktop, Title: LongWord;
    X, Y, XSize, YSize, XChars, YChars, Fill, Flags: LongWord;
    ShowWindow, ReservedSize: Word;
    ReservedData, Input, Output, Error: LongWord;
  end;
  TCliProcessInfo = record
    Process, Thread: LongWord;
    ProcessId, ThreadId: LongWord;
  end;
  TCliMessage = record
    Window, Message, WParam, LParam, Time: LongWord;
    X, Y: Longint;
  end;

function CliCreateProcess(ApplicationName, CommandLine: String;
  ProcessAttributes, ThreadAttributes: LongWord; InheritHandles: Boolean;
  CreationFlags: LongWord; Environment, CurrentDirectory: LongWord;
  var StartupInfo: TCliStartupInfo; var ProcessInfo: TCliProcessInfo): Boolean;
  external 'CreateProcessW@kernel32.dll stdcall';
function CliWaitForSingleObject(Handle: LongWord; Milliseconds: LongWord): LongWord;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CliGetExitCodeProcess(Handle: LongWord; var Code: LongWord): Boolean;
  external 'GetExitCodeProcess@kernel32.dll stdcall';
function CliCloseHandle(Handle: LongWord): Boolean;
  external 'CloseHandle@kernel32.dll stdcall';
function CliPeekMessage(var Msg: TCliMessage; Window, Min, Max, Remove: LongWord): Boolean;
  external 'PeekMessageW@user32.dll stdcall';
function CliTranslateMessage(var Msg: TCliMessage): Boolean;
  external 'TranslateMessage@user32.dll stdcall';
function CliDispatchMessage(var Msg: TCliMessage): Longint;
  external 'DispatchMessageW@user32.dll stdcall';
function CliIsDialogMessage(Window: LongWord; var Msg: TCliMessage): Boolean;
  external 'IsDialogMessageW@user32.dll stdcall';
procedure CliPostQuitMessage(Code: Integer);
  external 'PostQuitMessage@user32.dll stdcall';

var
  CliProgressContainer: TPanel;
  CliStatusLabel, CliDetailLabel: TNewStaticText;
  CliProgressGauge: TNewProgressBar;
  CliTotalProgress: Integer;
  CliExtractionStart: Integer;
  CliStage: Integer; // 0: inactive, 1: preserve, 2: extract, 3: initialize, 4: done, 5: prerequisite
  CliHelperRunning: Boolean;
  ConfirmedLegacyUninstaller: String;
  LegacyMigrationFailure: String;
  #ifdef ReplacingElectronNode
  CliElectronNodeOverlayVerified: Boolean;
  #endif
  CliConfigRestoreUnnecessary: Boolean;

function TryRegisteredPerUserInstall(const Subkey: String; var InstallDir: String): Boolean;
var
  Uninstaller: String;
begin
  Result := False;
  if not RegQueryStringValue(HKCU, Subkey, 'UninstallString', Uninstaller) then Exit;
  Uninstaller := Trim(Uninstaller);
  if (Length(Uninstaller) >= 2) and (Uninstaller[1] = '"') and
     (Uninstaller[Length(Uninstaller)] = '"') then
    Uninstaller := Trim(Copy(Uninstaller, 2, Length(Uninstaller) - 2));
  if not RegQueryStringValue(HKCU, Subkey, 'InstallLocation', InstallDir) then Exit;
  Result := (Uninstaller <> '') and FileExists(Uninstaller) and
    (CompareText(RemoveBackslashUnlessRoot(ExtractFileDir(Uninstaller)),
      RemoveBackslashUnlessRoot(InstallDir)) = 0);
end;

function MatchesRegisteredPerUserInstall(const NativeSubkey, WowSubkey: String): Boolean;
var
  InstallDir: String;
begin
  Result := False;
  if not TryRegisteredPerUserInstall(NativeSubkey, InstallDir) then
    if not TryRegisteredPerUserInstall(WowSubkey, InstallDir) then Exit;
  Result := CompareText(RemoveBackslashUnlessRoot(InstallDir),
    RemoveBackslashUnlessRoot(ExpandConstant('{app}'))) = 0;
end;

#ifdef ReplacingElectronNode
function QuarantineVerifiedElectronNodeOverlay(): Boolean;
var
  NodeDir, RetainedDir: String;
  Suffix: Integer;
begin
  Result := True;
  if not CliElectronNodeOverlayVerified then Exit;
  NodeDir := ExpandConstant('{app}\resources\backend\runtime\node-runtime');
  if not DirExists(NodeDir) then Exit;
  Suffix := 0;
  repeat
    Suffix := Suffix + 1;
    RetainedDir := ExpandConstant('{app}\.workswarm-previous-node-') + IntToStr(Suffix);
  until not DirExists(RetainedDir) and not FileExists(RetainedDir);
  // Leave the original intact even if it changed since backup or Setup is interrupted.
  Result := RenameFile(NodeDir, RetainedDir);
  if Result then Log('[CLI] Retained old Node directory at ' + RetainedDir);
end;
#endif

function GetLegacyAdminUninstaller(var ExePath: String): Boolean; forward;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  ExePath: String;
begin
  Result := True;
  if CurPageID <> wpReady then Exit;
  ConfirmedLegacyUninstaller := '';
  if not GetLegacyAdminUninstaller(ExePath) then Exit;
  Result := MsgBox('检测到旧版本（管理员安装，位于 Program Files）。' + #13#10 +
            '安装新版前将卸载旧版本，期间会弹出权限确认，请点击“是”。' + #13#10 +
            '若应用正在运行，请先关闭后再继续。' + #13#10 + #13#10 +
            '是否现在卸载旧版本？',
            mbConfirmation, MB_YESNO) = IDYES;
  if Result then
    ConfirmedLegacyUninstaller := ExePath
  else
    Log('User declined legacy uninstall.');
end;

procedure EnsureCliProgress;
begin
  if CliProgressContainer <> nil then Exit;
  CliProgressContainer := TPanel.Create(WizardForm);
  CliProgressContainer.Visible := False;
  CliProgressContainer.Parent := WizardForm;
  CliProgressContainer.BevelOuter := bvNone;
  CliProgressContainer.ParentBackground := False;
  // Notebook pages paint the window background through the theme, while their
  // Color property can still be clBtnFace. Copying that property leaves a gray
  // strip between the filename label and the progress bar on the common panel.
  CliProgressContainer.Color := clWindow;
  CliProgressContainer.SetBounds(
    WizardForm.OuterNotebook.Left + WizardForm.InnerPage.Left + WizardForm.InnerNotebook.Left,
    WizardForm.OuterNotebook.Top + WizardForm.InnerPage.Top + WizardForm.InnerNotebook.Top,
    WizardForm.InnerNotebook.Width,
    WizardForm.ProgressGauge.Top + WizardForm.ProgressGauge.Height);
  CliStatusLabel := TNewStaticText.Create(WizardForm);
  CliStatusLabel.Parent := CliProgressContainer;
  CliStatusLabel.AutoSize := False;
  CliStatusLabel.ShowAccelChar := False;
  CliStatusLabel.WordWrap := True;
  CliStatusLabel.Font.Assign(WizardForm.StatusLabel.Font);
  CliStatusLabel.SetBounds(WizardForm.StatusLabel.Left, WizardForm.StatusLabel.Top,
    WizardForm.StatusLabel.Width, WizardForm.StatusLabel.Height);
  CliDetailLabel := TNewStaticText.Create(WizardForm);
  CliDetailLabel.Parent := CliProgressContainer;
  CliDetailLabel.AutoSize := False;
  CliDetailLabel.ShowAccelChar := False;
  CliDetailLabel.Font.Assign(WizardForm.FilenameLabel.Font);
  CliDetailLabel.SetBounds(WizardForm.FilenameLabel.Left, WizardForm.FilenameLabel.Top,
    WizardForm.FilenameLabel.Width, WizardForm.FilenameLabel.Height);
  CliProgressGauge := TNewProgressBar.Create(WizardForm);
  CliProgressGauge.Parent := CliProgressContainer;
  CliProgressGauge.SetBounds(WizardForm.ProgressGauge.Left, WizardForm.ProgressGauge.Top,
    WizardForm.ProgressGauge.Width, WizardForm.ProgressGauge.Height);
  // Set Max once. Reparenting/recreating or resetting the range at transitions
  // can restart the native Windows progress animation from an empty bar.
  CliProgressGauge.Max := 1000;
  CliExtractionStart := 300;
end;

procedure AbortCliProgress;
begin
  if CliProgressContainer <> nil then
  begin
    CliProgressContainer.Visible := False;
    CliProgressGauge.Position := 0;
  end;
  CliStage := 0;
  CliTotalProgress := 0;
  CliExtractionStart := 300;
end;

procedure PumpCliMessages;
var
  Msg: TCliMessage;
begin
  while CliPeekMessage(Msg, 0, 0, 0, 1) do
  begin
    if Msg.Message = $0012 then
    begin
      // Preserve a pending shutdown request for the outer installer loop.
      CliPostQuitMessage(Msg.WParam);
      Break;
    end;
    if not CliIsDialogMessage(WizardForm.Handle, Msg) then
    begin
      CliTranslateMessage(Msg);
      CliDispatchMessage(Msg);
    end;
  end;
end;

procedure SetCliProgress(const Value: Integer);
begin
  EnsureCliProgress;
  if Value > CliTotalProgress then
  begin
    CliTotalProgress := Value;
    CliProgressGauge.Position := CliTotalProgress;
    Log('[CLI] Overall progress: ' + IntToStr(Value) + '/1000');
  end;
end;

<event('CurInstallProgressChanged')>
procedure CliInstallProgressChanged(CurProgress, MaxProgress: Integer);
begin
  EnsureCliProgress;
  if (CliStage = 2) and (MaxProgress > 0) then
  begin
    if WizardForm.StatusLabel.Caption <> '' then
      CliStatusLabel.Caption := WizardForm.StatusLabel.Caption;
    CliDetailLabel.Caption := WizardForm.FilenameLabel.Caption;
    SetCliProgress(CliExtractionStart + Round((850.0 - CliExtractionStart) * CurProgress / MaxProgress));
  end;
end;

<event('CurPageChanged')>
procedure CliPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpInstalling then
  begin
    EnsureCliProgress;
    CliStage := 2;
    CliProgressContainer.Visible := True;
    CliProgressContainer.BringToFront;
    CliStatusLabel.Caption := 'Installing application files...';
    CliDetailLabel.Caption := '';
    SetCliProgress(CliExtractionStart);
  end
  else if (CurPageID = wpFinished) and (CliProgressContainer <> nil) then
    // Only retire the common presentation after installation has completed.
    CliProgressContainer.Visible := False
  else if (CurPageID < wpPreparing) and (CliStage <> 0) and not CliHelperRunning then
    AbortCliProgress;
end;

procedure ShowCliPrerequisiteStatus(const Status, Detail: String);
begin
  EnsureCliProgress;
  CliStage := 5;
  CliExtractionStart := 400;
  CliStatusLabel.Caption := Status;
  CliDetailLabel.Caption := Detail;
  WizardForm.Enabled := True;
  CliProgressContainer.Visible := True;
  CliProgressContainer.BringToFront;
end;

procedure UpdateCliPrerequisiteProgress(const Progress, MaxProgress: Int64);
begin
  if CliStage <> 5 then Exit;
  if MaxProgress > 0 then
    SetCliProgress(300 + Round(100.0 * Progress / MaxProgress));
end;

<event('CancelButtonClick')>
procedure CliCancelButtonClick(CurPageID: Integer; var Cancel, Confirm: Boolean);
begin
  // Pumping messages must not allow close/cancel to interrupt a recovery copy.
  if CliHelperRunning or (CliStage = 1) then begin Cancel := False; Confirm := False; end;
end;

procedure InitializeHiddenCliStartup(var Startup: TCliStartupInfo);
begin
  Startup.Size := SizeOf(Startup);
  Startup.Reserved := 0;
  Startup.Desktop := 0;
  Startup.Title := 0;
  Startup.X := 0;
  Startup.Y := 0;
  Startup.XSize := 0;
  Startup.YSize := 0;
  Startup.XChars := 0;
  Startup.YChars := 0;
  Startup.Fill := 0;
  Startup.Flags := 1; // STARTF_USESHOWWINDOW
  Startup.ShowWindow := SW_HIDE;
  Startup.ReservedSize := 0;
  Startup.ReservedData := 0;
  Startup.Input := 0;
  Startup.Output := 0;
  Startup.Error := 0;
end;

function RunCliProcess(const Filename, Parameters, ProgressPath: String;
  const StartProgress, EndProgress: Integer; var ResultCode: Integer): Boolean;
var
  Startup: TCliStartupInfo;
  Child: TCliProcessInfo;
  ExitCode, WaitResult: LongWord;
  Lines: TArrayOfString;
  Percent: Integer;
  NextEnabled, BackEnabled, CancelEnabled: Boolean;
begin
  Result := False;
  ResultCode := -1;
  EnsureCliProgress;
  NextEnabled := WizardForm.NextButton.Enabled;
  BackEnabled := WizardForm.BackButton.Enabled;
  CancelEnabled := WizardForm.CancelButton.Enabled;
  if StartProgress >= 850 then CliStage := 3 else CliStage := 1;
  CliHelperRunning := True;
  try
    // PrepareToInstall normally disables the whole wizard. Only navigation is
    // locked here; the title bar stays available while the helper runs.
    WizardForm.Enabled := True;
    WizardForm.NextButton.Enabled := False;
    WizardForm.BackButton.Enabled := False;
    WizardForm.CancelButton.Enabled := False;
    CliProgressContainer.Visible := True;
    CliProgressContainer.BringToFront;
    SetCliProgress(StartProgress);
    PumpCliMessages;
    InitializeHiddenCliStartup(Startup);
    if not CliCreateProcess(Filename, '"' + Filename + '" ' + Parameters,
      0, 0, False, $08000000, 0, 0, Startup, Child) then Exit;
    CliCloseHandle(Child.Thread);
    try
      repeat
        WaitResult := CliWaitForSingleObject(Child.Process, 0);
        if WaitResult = $FFFFFFFF then Exit;
        if (ProgressPath <> '') and LoadStringsFromFile(ProgressPath, Lines) then
          if GetArrayLength(Lines) >= 3 then
          begin
            Percent := StrToIntDef(Lines[0], -1);
            if (Percent >= 0) and (Percent <= 100) then
            begin
              CliStatusLabel.Caption := Lines[1];
              CliDetailLabel.Caption := Lines[2];
              SetCliProgress(StartProgress + (EndProgress - StartProgress) * Percent div 100);
            end;
          end;
        // Keep the common controls alive and process title-bar input even when
        // no new progress report is available. Navigation remains locked.
        PumpCliMessages;
        if WaitResult <> 0 then Sleep(50);
      until WaitResult = 0;
      if CliGetExitCodeProcess(Child.Process, ExitCode) then
      begin
        ResultCode := ExitCode;
        Result := ExitCode = 0;
      end;
      if Result then SetCliProgress(EndProgress);
    finally
      CliCloseHandle(Child.Process);
    end;
  finally
    WizardForm.NextButton.Enabled := NextEnabled;
    WizardForm.BackButton.Enabled := BackEnabled;
    WizardForm.CancelButton.Enabled := CancelEnabled;
    CliHelperRunning := False;
    if not Result then
      AbortCliProgress;
  end;
end;

procedure ShowWindowsCliStatus(const Text: String);
begin
  EnsureCliProgress;
  CliStatusLabel.Caption := Text;
  CliDetailLabel.Caption := 'Please wait. Your CLI environment is being kept safe.';
  // Match the English-only wizard used by both installers.
  if WizardForm.CurPageID = wpInstalling then
  begin
    WizardForm.StatusLabel.Caption := Text;
    WizardForm.FilenameLabel.Caption := '';
    WizardForm.StatusLabel.Visible := True;
    WizardForm.FilenameLabel.Visible := True;
    WizardForm.StatusLabel.Repaint;
    WizardForm.FilenameLabel.Repaint;
  end;
end;

procedure RecordCliInitializationFailure(const ReportPath: String; const ResultCode: Integer);
var
  ReportLines, Failure: TArrayOfString;
  Directory, Path: String;
begin
  SetArrayLength(Failure, 1);
  Failure[0] := '[CLI] Initialize failed (helper result ' + IntToStr(ResultCode) + ').';
  if LoadStringsFromFile(ReportPath, ReportLines) and (GetArrayLength(ReportLines) > 0) then
    Failure[0] := Failure[0] + #13#10 + '[CLI] Initialize failure: ' + ReportLines[0];
  Log(Failure[0]);
  Directory := ExpandConstant('{localappdata}\WorkSwarm\Logs');
  Path := AddBackslash(Directory) + 'installer-cli-initialize.log';
  if ForceDirectories(Directory) and SaveStringsToUTF8File(Path, Failure, False) then
    Log('[CLI] Initialization failure saved to ' + Path)
  else
    Log('[CLI] Could not save initialization failure to ' + Path);
end;

function RunWindowsCli(const InstallDirectory, Mode, LegacyUninstaller, NativeSubkey, WowSubkey: String): Boolean;
var
  ScriptPath: String;
  ReportPath: String;
  ProgressPath: String;
  ResultCode: Integer;
  StartProgress, EndProgress: Integer;
  Parameters, ReplacementFlag, LayoutFlag: String;
  TimingPath: String;
  ReadTiming: Boolean;
  TimingLines: TArrayOfString;
  ReportLines: TArrayOfString;
  I: Integer;
  ReadRestoreCheck: Boolean;
  #ifdef ReplacingElectronNode
  VerifiedSource: AnsiString;
  #endif
begin
  Result := False;
  ResultCode := -1;
  ScriptPath := ExpandConstant('{tmp}\preserve-windows-cli.ps1');
  if not FileExists(ScriptPath) then
    ExtractTemporaryFile('preserve-windows-cli.ps1');
  ReportPath := ExpandConstant('{tmp}\workswarm-cli-') + Mode + '.log';
  ProgressPath := ExpandConstant('{tmp}\workswarm-cli-progress.txt');
  DeleteFile(ProgressPath);
  StartProgress := 0;
  EndProgress := 300;
  ReplacementFlag := '';
  #ifdef ReplacingElectronNode
  if (Mode = 'Preserve') and
     (CompareText(RemoveBackslashUnlessRoot(InstallDirectory), RemoveBackslashUnlessRoot(ExpandConstant('{app}'))) = 0) then
  begin
    CliElectronNodeOverlayVerified := False;
    if IsExistingPerUserInstallDir() then
      ReplacementFlag := ' -ReplacingElectronNode'
    else if not FileExists(ReportPath + '.node-overlay') or DeleteFile(ReportPath + '.node-overlay') then
      ReplacementFlag := ' -PreparingElectronNodeOverlay';
  end;
  #endif
  TimingPath := ReportPath + '.timing';
  ReadTiming := not FileExists(TimingPath) or DeleteFile(TimingPath);
  ReadRestoreCheck := False;
  LayoutFlag := '';
  if Mode = 'Initialize' then
  begin
    #ifdef ReplacingElectronNode
    LayoutFlag := ' -BundledNodeLayout Electron';
    #elif defined(BundledPythonNode)
    LayoutFlag := ' -BundledNodeLayout Python';
    #else
    LayoutFlag := ' -BundledNodeLayout None';
    #endif
    CliConfigRestoreUnnecessary := False;
    ReadRestoreCheck := not FileExists(ReportPath + '.no-config-restore') or DeleteFile(ReportPath + '.no-config-restore');
    StartProgress := 850;
    EndProgress := 980;
    ShowWindowsCliStatus('Initializing CLI tools...');
  end
  else if Mode = 'PreserveConfig' then
    ShowWindowsCliStatus('Preserving upgrade settings...')
  else
    ShowWindowsCliStatus('Preserving CLI environment...');
  Log('[CLI] Begin ' + Mode);
  Parameters :=
      '-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
      ScriptPath + '" -InstallDir "' + RemoveBackslashUnlessRoot(InstallDirectory) +
      '" -Mode ' + Mode + ' -ReportPath "' + ReportPath +
      '" -ProgressPath "' + ProgressPath + '"' + ReplacementFlag + LayoutFlag;
  if LegacyUninstaller <> '' then
    Parameters := Parameters + ' -LegacyUninstaller "' + LegacyUninstaller +
      '" -LegacyNativeSubkey "' + NativeSubkey + '" -LegacyWowSubkey "' + WowSubkey + '"';
  Result := RunCliProcess(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      Parameters, ProgressPath, StartProgress, EndProgress, ResultCode);
  #ifdef ReplacingElectronNode
  if ReplacementFlag = ' -PreparingElectronNodeOverlay' then
    if Result and LoadStringFromFile(ReportPath + '.node-overlay', VerifiedSource) then
      CliElectronNodeOverlayVerified := CompareText(Utf8Decode(VerifiedSource),
        ExpandConstant('{app}\resources\backend\runtime\node-runtime')) = 0;
  #endif
  if Result and ReadRestoreCheck then
    CliConfigRestoreUnnecessary := FileExists(ReportPath + '.no-config-restore');
  Log('[CLI] End ' + Mode + '; success=' + IntToStr(Ord(Result)) +
    '; result code=' + IntToStr(ResultCode));
  if Result and ReadTiming then
    if LoadStringsFromFile(TimingPath, TimingLines) then
      for I := 0 to GetArrayLength(TimingLines) - 1 do
        Log('[CLI] ' + Mode + ' ' + TimingLines[I]);
  if not Result then
    if Mode = 'PreserveConfig' then
    begin
      LegacyMigrationFailure := 'Legacy configuration backup or uninstall failed (helper result ' + IntToStr(ResultCode) + ').';
      if (ResultCode > 0) and LoadStringsFromFile(ReportPath, ReportLines) and (GetArrayLength(ReportLines) > 0) then
        LegacyMigrationFailure := LegacyMigrationFailure + #13#10 + ReportLines[0];
      Log(LegacyMigrationFailure);
    end
    else if Mode = 'Initialize' then
      RecordCliInitializationFailure(ReportPath, ResultCode)
    else
      MsgBox('External CLI preservation failed. Installation will stop before cleanup.' +
        Chr(13) + Chr(10) + 'Details: ' + ReportPath, mbError, MB_OK);
end;

function PreserveWindowsCli(const InstallDirectory, Mode: String): Boolean;
begin
  Result := RunWindowsCli(InstallDirectory, Mode, '', '', '');
end;

function RunBoundedLegacyUninstall(const ExePath, NativeSubkey, WowSubkey: String): Boolean;
begin
  Result := RunWindowsCli(ExtractFileDir(ExePath), 'PreserveConfig', ExePath, NativeSubkey, WowSubkey);
  if Result then
    Result := not FileExists(ExePath) and not RegKeyExists(HKLM, NativeSubkey) and
      not RegKeyExists(HKLM, WowSubkey);
end;

function RestoreWindowsCliConfiguration(const BackendPath: String): Boolean;
var
  ResultCode: Integer;
begin
  if CliConfigRestoreUnnecessary then
  begin
    Log('[CLI] Skip RestoreConfiguration; no pending upgrade configuration');
    Result := True;
    Exit;
  end;
  ResultCode := -1;
  ShowWindowsCliStatus('Restoring upgrade settings. Please wait...');
  Log('[CLI] Begin RestoreConfiguration');
  Result := RunCliProcess(BackendPath, '--desktop-restore-upgrade-config', '',
    980, 990, ResultCode);
  Log('[CLI] End RestoreConfiguration; success=' + IntToStr(Ord(Result)) +
    '; result code=' + IntToStr(ResultCode));
end;

procedure FinishCliProgress;
begin
  EnsureCliProgress;
  CliStage := 4;
  SetCliProgress(1000);
  CliProgressGauge.Repaint;
end;
