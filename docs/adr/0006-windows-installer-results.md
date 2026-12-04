# 0006. Windows installer results (C3)

Status: **builds and starts on a GitHub `windows-latest` runner. Not yet tried on a clean Windows 10 PC or a 4 GB machine.**

## Measured in CI (run 47336895838)

| Item | Result |
|---|---|
| Build (PyInstaller one-folder, then Inno Setup) | succeeds |
| Installer size | 35.0 MB (`VSHMS-Setup.exe`) |
| Installed folder size | 84.0 MB |
| Cold start to `/health` answering (`VSHMS.exe --check`) | 0.72 s, on a CI runner (SSD, several cores) |
| Window (pywebview), shortcuts, uninstall keeping data | **not tested** |

The smoke test found a real start-up crash that a plain "build succeeded" hid: SQLAdmin's templates were missing from the bundle. They and Babel's locale data are now collected in `packaging/vshms.spec`.

## Still to do (needs a person and real machines)

- Install on a clean Windows 10 PC and a 4 GB RAM PC; open the window; check the Start-menu shortcut; uninstall and confirm the data in `.vshms` stays. Record memory use.
- Antivirus and SmartScreen warnings: the installer is unsigned, so expect a SmartScreen warning. Not checked. Code signing is a separate decision.
- The CI build uses a console build (`VSHMS_CONSOLE=1`) so start-up errors are visible; the release build should be windowed and write errors to a log file.
