; Inno Setup 6.3+  —  сборка: iscc /DAppVersion=3.0.0 installer\DeadlockMoments.iss
#ifndef AppVersion
  #define AppVersion "3.0.0"
#endif
#define AppName "Deadlock Moments"
#define AppExe  "DeadlockMoments.exe"

[Setup]
AppId={{6F1B7A52-3C0E-4D8B-9B7E-D1A0C5E4A7F3}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Deadlock Moments
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist_installer
OutputBaseFilename=DeadlockMoments-Setup-{#AppVersion}
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; только 64-бит Windows 10 1809+ / Windows 11 (требование Qt 6 и Python 3.12)
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
; без прав администратора — в профиль пользователя; при желании можно выбрать «для всех»
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\DeadlockMoments\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Удалить {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Запустить {#AppName}"; Flags: nowait postinstall skipifsilent

[Code]
// Настройки, шаблоны и журнал лежат в %LOCALAPPDATA%\DeadlockMoments — при удалении спрашиваем, что с ними делать.
// Записанные клипы никогда не удаляются.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent) then
  begin
    DataDir := ExpandConstant('{localappdata}\DeadlockMoments');
    if DirExists(DataDir) then
      if MsgBox('Удалить также настройки, шаблоны HUD и журнал?' + #13#10 + DataDir + #13#10#13#10 +
                'Ваши видеоклипы останутся нетронутыми.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
        DelTree(DataDir, True, True, True);
  end;
end;
