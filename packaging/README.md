# Packaging (task C3)

`vshms.spec` (PyInstaller one-folder, windowed), `vshms.iss` (Inno Setup) and `build.ps1` make
the Windows installer `dist\installer\VSHMS-Setup-<version>.exe`.

- **Build on a Windows PC:** install Inno Setup 6 or 7, then run `./packaging/build.ps1` from the
  project folder.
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
