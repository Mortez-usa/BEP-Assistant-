; Inno Setup 6 script for BEP Assistant.
; Build:  ISCC.exe /DAppVersion=1.0.0 /DPythonDir=..\build\runtime\python /DEngineDir=..\build\engine installer.iss
;
; Layout: {app}\python\  signed embeddable Python + app (pure packages in one zip: fewer files = faster)
;         {app}\engine\  llama.cpp server (the offline AI engine)
;         {app}\model\   only if the model file was placed next to the setup .exe (offline installs)
; The AI model (2.3 GB) is otherwise downloaded by the app in the background on first start.

#ifndef AppVersion
  #define AppVersion "1.0.8"
#endif
#ifndef PythonDir
  #define PythonDir "..\build\runtime\python"
#endif
#ifndef EngineDir
  #define EngineDir "..\build\engine"
#endif
#define AppName "BEP Assistant"
#define AppArgs "-I -m bep_assistant"
#define ModelFile "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"

[Setup]
AppId={{3C1F6A0B-8E7D-4B0A-9C55-6F1B2E7A9D42}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=BEP Assistant
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\build\installer
OutputBaseFilename=BEP-Assistant-Setup-{#AppVersion}
SetupIconFile=app.ico
UninstallDisplayIcon={app}\app.ico
Compression=lzma2/normal
SolidCompression=yes
LZMANumBlockThreads=4
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
Type: filesandordirs; Name: "{app}\python"

[Files]
Source: "{#PythonDir}\*"; DestDir: "{app}\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#EngineDir}\*"; DestDir: "{app}\engine"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "app.ico"; DestDir: "{app}"; Flags: ignoreversion
; Offline install: put the model file next to the setup .exe and it is copied in (no download needed).
Source: "{src}\{#ModelFile}"; DestDir: "{app}\model"; Flags: external skipifsourcedoesntexist ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "{#AppArgs}"; WorkingDir: "{app}"; IconFilename: "{app}\app.ico"; AppUserModelID: "BEPAssistant.App"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "{#AppArgs}"; WorkingDir: "{app}"; IconFilename: "{app}\app.ico"; AppUserModelID: "BEPAssistant.App"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "{#AppArgs}"; WorkingDir: "{app}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\python"

[Code]
// Close a leftover engine of THIS app (only the one inside {app}\engine) so its files can be replaced.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  Exe: String;
begin
  Result := '';
  Exe := ExpandConstant('{app}\engine\llama-server.exe');
  if FileExists(Exe) then
    Exec(ExpandConstant('{sysnative}\WindowsPowerShell\v1.0\powershell.exe'),
      '-NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "Get-Process llama-server -ErrorAction SilentlyContinue | ' +
      'Where-Object { $_.Path -eq ''' + Exe + ''' } | Stop-Process -Force"',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{localappdata}\{#AppName}');
    if DirExists(DataDir) then
      if SuppressibleMsgBox('Also delete your document library and the downloaded offline AI (about 2.3 GB)?' + #13#10 +
         'Choose No to keep them for a later reinstall.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
