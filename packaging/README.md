# Packaging (task C3)

`vshms.spec` (PyInstaller one-folder, windowed), `vshms.iss` (Inno Setup) and `build.ps1` make
the Windows installer `dist\installer\VSHMS-Setup-<version>.exe`.

- **Make an installer for hospitals:** double-click `scripts\make-installer.cmd` (or run
  `scripts\make-installer.ps1`; add `-Check` to run lint, types and the quick tests first). It
  refuses changes that are not committed, installs Inno Setup with winget if you agree, builds,
  starts the built program once in a throwaway folder with none of your settings, and leaves
  `dist\installer\VSHMS-Setup-<version>-<commit>.exe` with a `.sha256` file beside it. One
  installer serves every hospital: each enters its details at the first start.
- **Build only:** install Inno Setup 6 or 7, then run `./packaging/build.ps1` from the project
  folder.
- **CI:** `.github/workflows/installer.yml` builds it, installs it silently, starts the installed
  program twice with `VSHMS.exe --check <file>` (database created, then found up to date), and
  uninstalls it, checking the data stays. Runs by hand or when packaging or start-up code
  changes; the installer is kept as the run's artifact.
- **Updates:** installing a newer version over an older one keeps the data. At its next start the
  program copies the database into `backups` and then updates it (`vshms.dbupgrade`). If that
  fails it says so and does not start; the copy can be restored with `vshms restore`.
- **Problems at start-up** show in a message box and go to `<data folder>\logs\launcher.log`.
  `VSHMS_CONSOLE=1` builds a console version that prints them instead.

Still to do, on real machines (docs/adr/0006): a clean Windows 10 PC and a 4 GB PC.
