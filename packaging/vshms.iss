; Inno Setup script (task C3, docs/adr/0006). Built by packaging/build.ps1, which passes the
; version from pyproject.toml: iscc /DAppVersion=0.1.0 packaging/vshms.iss
; Uninstalling removes the program only: the hospital's data lives in the user's .vshms folder
; and is deliberately left alone. Installing a newer version over an older one keeps it too;
; the program updates the database itself at its next start, after copying it.
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; Never change AppId: it is how a newer installer finds the installed copy to replace.
AppId={{6C1E0F7A-3D52-4B9E-A8C4-2F7D19B05E63}
AppName=VSHMS
AppVersion={#AppVersion}
AppPublisher=VSHMS
DefaultDirName={autopf}\VSHMS
DefaultGroupName=VSHMS
DisableProgramGroupPage=yes
OutputDir=..\dist\installer
OutputBaseFilename=VSHMS-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Windows 10 or later.
MinVersion=10.0
UninstallDisplayIcon={app}\VSHMS.exe
SetupIconFile=vshms.ico
; Ask a running VSHMS to close before its files are replaced.
CloseApplications=yes
RestartApplications=no

[InstallDelete]
; Files from an older version must not linger next to the new ones.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\VSHMS\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"

[Icons]
Name: "{group}\VSHMS"; Filename: "{app}\VSHMS.exe"
Name: "{autodesktop}\VSHMS"; Filename: "{app}\VSHMS.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\VSHMS.exe"; Description: "Start VSHMS now"; Flags: nowait postinstall skipifsilent
