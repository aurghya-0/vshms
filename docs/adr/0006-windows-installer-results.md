# 0006. Windows installer results (C3)

Status: **builds, installs, starts and uninstalls on a GitHub `windows-latest` runner and on the developer's Windows 11 PC. Not yet tried on a clean Windows 10 PC or a 4 GB machine.**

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

## Update (06-12-2026)

The installed program could not have worked: nothing created its database tables (the
developer's `run.ps1` ran `alembic upgrade head`; the installed program had no such step), and
the CI workflow file had been emptied, so nothing built it any more. Fixed:

- At every start the launcher brings the database up to date (`vshms.dbupgrade`), copying it into
  `backups` first when it holds records. A database it did not make, or an update that fails,
  stops the program with a message box in the hospital's language; nothing runs on a
  half-updated file. Details go to `<data folder>\logs\launcher.log`.
- The release build is windowed. Uvicorn's console logging is switched off (it crashes when there
  is no console) and goes to the log file instead.
- The installer has a fixed `AppId` (so a newer version replaces the old one), needs Windows 10 or
  later, removes old program files before copying new ones, and offers to start VSHMS.
- `installer.yml` is back, and now installs, starts twice and uninstalls the real installer.

Measured on the developer's Windows 11 PC (Python 3.14 build): installer 34.6 MB, installed
85 MB; first start (database created) 2.05 s to `/health`, next start 0.84 s; uninstall keeps the
data. On the GitHub runner (run 47559884956, Python 3.12): installer 32.3 MB, installed 86.4 MB,
first start 1.16 s, next 0.75 s.

The window itself (pywebview, which needs Microsoft Edge WebView2) is still only checked by hand.
