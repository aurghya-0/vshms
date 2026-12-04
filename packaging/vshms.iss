; Inno Setup script (task C3). NOT RUN OR VERIFIED ON WINDOWS.
; Uninstalling removes the program only: the hospital's data lives in the user's
; .vshms folder and is deliberately left alone.
[Setup]
AppName=VSHMS
AppVersion=0.1.0
DefaultDirName={autopf}\VSHMS
DefaultGroupName=VSHMS
OutputDir=..\dist\installer
OutputBaseFilename=VSHMS-Setup
Compression=lzma2
PrivilegesRequired=lowest

[Files]
Source: "..\dist\VSHMS\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\VSHMS"; Filename: "{app}\VSHMS.exe"
Name: "{autodesktop}\VSHMS"; Filename: "{app}\VSHMS.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"
