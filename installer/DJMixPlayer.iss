; DJ Mix Player — Inno Setup Script
; Instalar Inno Setup: https://jrsoftware.org/isdl.php
; Compilar: iscc installer\DJMixPlayer.iss

#define MyAppName      "DJ Mix Player"
#define MyAppVersion   "1.2.7"
#define MyAppPublisher "Rafael Lauriano"
#define MyAppURL       "https://github.com/rafalau/app-dj-mix"
#define MyAppExeName   "DJMixPlayer.exe"
#define MyDistDir      "..\dist\DJMixPlayer"

[Setup]
AppId={{A7B3C4D5-E6F7-4890-ABCD-1234567890AB}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
LicenseFile=..\LICENSE
OutputDir=..\dist\installer
OutputBaseFilename=DJMixPlayer_Setup_v{#MyAppVersion}
SetupIconFile=..\assets\icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
WizardSizePercent=130
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
VersionInfoVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=DJ Mix Player Installer
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=yes
CloseApplicationsFilter={#MyAppExeName}
RestartApplications=yes

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#MyDistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}";         Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\Desinstalar {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}";   Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{userappdata}\.djmixplayer"

[Code]
procedure TryUninstall(UninstallString: String);
var
  ResultCode: Integer;
begin
  UninstallString := RemoveQuotes(UninstallString);
  if FileExists(UninstallString) then
    Exec(UninstallString, '/SILENT /NORESTART', '', SW_HIDE,
         ewWaitUntilTerminated, ResultCode);
end;

function InitializeSetup(): Boolean;
var
  UninstallString: String;
  PossiblePaths: TArrayOfString;
  i: Integer;
begin
  // 1. Busca pelo AppId atual no registro (HKCU e HKLM)
  if RegQueryStringValue(HKCU,
      'Software\Microsoft\Windows\CurrentVersion\Uninstall\{A7B3C4D5-E6F7-4890-ABCD-1234567890AB}_is1',
      'UninstallString', UninstallString) then
    TryUninstall(UninstallString)
  else if RegQueryStringValue(HKLM,
      'Software\Microsoft\Windows\CurrentVersion\Uninstall\{A7B3C4D5-E6F7-4890-ABCD-1234567890AB}_is1',
      'UninstallString', UninstallString) then
    TryUninstall(UninstallString)
  else
  begin
    // 2. Fallback: procura unins000.exe nos diretórios de instalação conhecidos
    SetArrayLength(PossiblePaths, 4);
    PossiblePaths[0] := ExpandConstant('{localappdata}\Programs\DJ Mix Player\unins000.exe');
    PossiblePaths[1] := ExpandConstant('{localappdata}\Programs\DJMixPlayer\unins000.exe');
    PossiblePaths[2] := ExpandConstant('{pf}\DJ Mix Player\unins000.exe');
    PossiblePaths[3] := ExpandConstant('{pf32}\DJ Mix Player\unins000.exe');
    for i := 0 to GetArrayLength(PossiblePaths) - 1 do
    begin
      if FileExists(PossiblePaths[i]) then
      begin
        TryUninstall(PossiblePaths[i]);
        Break;
      end;
    end;
  end;
  Result := True;
end;
