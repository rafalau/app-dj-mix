#define AppName "DJ Mix Player"
#define AppVersion "1.4.8"
#define AppExeName "DJMixPlayer.exe"

[Setup]
AppId={{A7B3C4D5-E6F7-4890-ABCD-1234567890AB}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Rafael Lauriano
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
LicenseFile=..\LICENSE
SetupIconFile=..\assets\icon.ico
OutputDir=..\dist\installer
OutputBaseFilename=DJMixPlayer-Instalador-{#AppVersion}-Windows-x64
Compression=lzma2/normal
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExeName}
VersionInfoVersion={#AppVersion}
VersionInfoCompany=Rafael Lauriano
VersionInfoDescription=DJ Mix Player Installer
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=yes
CloseApplicationsFilter={#AppExeName}
RestartApplications=no

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\DJMixPlayer.exe"; DestDir: "{app}"; DestName: "{#AppExeName}"; Flags: ignoreversion nocompression

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
