; Inno Setup 6 Installer Script for DADUS AI (Windows 10/11 64-bit)
#define MyAppName "DADUS AI"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "DADUS AI Project"
#define MyAppExeName "DADUS AI.exe"
#define SourceBundleDir "C:\Dadus AI Agent\release\v1.0.0\DADUS AI"
#define DocsDir "C:\Dadus AI Agent\release\v1.0.0"
#define OutputReleaseDir "C:\Dadus AI Agent\release\v1.0.0"
#define IconPath "C:\Dadus AI Agent\release\packaging\dadus_ai.ico"

[Setup]
AppId={{8E9B7D20-4F62-4A1E-9B42-DAD05A100001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputReleaseDir}
OutputBaseFilename=DADUS_AI_Setup_v{#MyAppVersion}
SetupIconFile={#IconPath}
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} v{#MyAppVersion}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
AppMutex=Local\DADUS_AI_AGENT_MUTEX
CloseApplications=yes
RestartApplications=no
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceBundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#DocsDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#DocsDir}\INSTALLATION.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#DocsDir}\TROUBLESHOOTING.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#DocsDir}\RELEASE_NOTES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{#IconPath}"
Name: "{group}\{#MyAppName} (System Tray)"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--tray"; IconFilename: "{#IconPath}"
Name: "{group}\{#MyAppName} Desktop Window"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--window"; IconFilename: "{#IconPath}"
Name: "{group}\User Data & Config Folder"; Filename: "{localappdata}\DADUS AI"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon; IconFilename: "{#IconPath}"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Preserve user database, memories, tasks, reminders, .hub_secret and .env in {localappdata}\DADUS AI intentionally!
